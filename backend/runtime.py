
"""Runtime de VisionWarden.

Ejecuta el detector validado en un hilo independiente por cámara.
Cada cámara comparte su captura RTSP con su MJPEG.

Monitoring OFF:
    Video RTSP limpio, sin inferencia.

Monitoring ON + show_keypoints=True:
    Detección activa y esqueleto visible.

Monitoring ON + show_keypoints=False:
    Detección activa y video limpio.
"""

from __future__ import annotations

import importlib
import os
import threading
import time

from pathlib import Path
from typing import Any

from . import database as db
from . import notifications
from .capture import capture_service, resolved_url
from .runtime_logging import RuntimeEventLogger, RuntimePerformanceMonitor
from .operational_logs import technical
from .operation_gate import gate


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENGINE_MODULE = "main_fallguard_v2_multipersona_visual"


class CameraRuntime:

    def __init__(self, camera_id, capture, model_provider):
        self.capture = capture
        self.model_provider = model_provider
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self._status = "STOPPED"
        self._error: str | None = None
        self._snapshot: dict[str, Any] = {}

        self._track_manager = None
        self._session_id: str | None = None
        self._event_ids: dict[tuple[int, int], int] = {}
        self._camera_id = camera_id
        self._metrics_at = None

        self._video_mode = "clean"

        # Preferencia visual controlada desde React.
        self._show_keypoints = True

        # Último JPEG dibujado por el detector.
        self._annotated_jpeg = None
        self._annotated_seq = 0
        self._annotated_at = 0.0

        # Secuencia única para alternar video limpio/procesado.
        self._display_seq = 0
        self._display_key = None

    # ========================================================
    # ESTADO
    # ========================================================

    def status(self):
        with self._lock:
            return {
                "status": self._status,
                "error": self._error,
                "camera_id": self._camera_id,
                "session_id": self._session_id,
                "frame_seq": self.capture.status()[
                    "capture_frame_seq"
                ],
                "video_mode": self._video_mode,
                "show_keypoints": self._show_keypoints,
                **self._snapshot,
            }

    def mark_unobserved(self):
        for event_id in set(self._event_ids.values()):
            try:
                current = db.get_event(event_id)
                if current and current['status'] != 'UNKNOWN':
                    db.update_engine_event(event_id, 'TRACK_LOST')
            except Exception:
                technical('event_store_error', self._camera_id)

    # ========================================================
    # CONFIGURACIÓN VISUAL
    # ========================================================

    def set_show_keypoints(self, enabled: bool):
        """Aplica la preferencia sin reiniciar la IA ni RTSP."""
        enabled = bool(enabled)

        with self._lock:
            if self._show_keypoints == enabled:
                return

            self._show_keypoints = enabled

            # Evitar mostrar un JPEG antiguo cuando se vuelve
            # a habilitar la visualización del esqueleto.
            self._annotated_jpeg = None
            self._annotated_at = 0.0

    # ========================================================
    # VIDEO PARA REACT
    # ========================================================

    def latest_frame(self, camera_id=None):
        """Devuelve JPEG limpio o procesado según el estado."""
        with self._lock:
            selected_id = self._camera_id
            if camera_id is None:
                camera_id = selected_id
            if camera_id is None or camera_id != selected_id:
                return self._display_seq, None
            use_annotated = (
                self._status == "RUNNING"
                and self._camera_id == camera_id
                and self._show_keypoints
                and self._video_mode in ("skeleton", "debug")
                and self._annotated_jpeg is not None
                and (
                    time.monotonic() - self._annotated_at
                    < 2.0
                )
            )

            if use_annotated:
                key = ("ai", self._annotated_seq)
                jpeg = self._annotated_jpeg
            else:
                raw_seq, jpeg = self.capture.latest_jpeg(camera_id)
                key = ("raw", raw_seq)

            if key != self._display_key:
                self._display_key = key
                self._display_seq += 1

            return self._display_seq, jpeg

    # ========================================================
    # INICIO DEL MONITOREO
    # ========================================================

    def start(self):
        if gate.blocked:
            raise RuntimeError("Restablecimiento pendiente")
        camera = db.get_camera(self._camera_id)

        if camera is None or not camera["enabled"]:
            raise RuntimeError(
                "No hay ninguna cámara habilitada."
            )

        url = resolved_url(camera)

        if not url:
            raise RuntimeError(
                "Configurá la conexión RTSP de esta cámara."
            )

        with self._lock:
            if self._thread and self._thread.is_alive():
                return False

            self._stop.clear()
            self._status = "STARTING"
            self._error = None
            self._snapshot = {}

            self._annotated_jpeg = None
            self._annotated_at = 0.0

            self._event_ids.clear()
            self._camera_id = camera["id"]

            self._thread = threading.Thread(
                target=self._run,
                name=f"VisionWarden-Detector-{self._camera_id}",
                daemon=True,
            )

            self._thread.start()

            return True

    # ========================================================
    # DETENCIÓN DEL MONITOREO
    # ========================================================

    def stop(self):
        with self._lock:
            if self._status == "STOPPED":
                return False

            self._stop.set()
            self._status = "STOPPING"
            thread = self._thread

        if thread is not None:
            thread.join(timeout=8.0)

        # La captura RTSP compartida no se detiene.
        return True

    # ========================================================
    # MOTOR DE DETECCIÓN
    # ========================================================

    def _run(self):
        engine = None
        capture = None
        landmarker = None
        performance = None
        logger = None

        try:
            engine, classifier, feature_columns, threshold = self.model_provider()
            # Experimental engine prints include per-person data. Backend output
            # is provided by structured technical messages and optional CSVs.
            engine.print = lambda *args, **kwargs: None

            # Reutilizamos el detector validado sin ejecutar
            # el main() original con cv2.imshow().
            camera_id = self._camera_id
            camera = db.get_camera(camera_id)
            if camera is None or not camera["enabled"]:
                raise RuntimeError("La cámara seleccionada ya no está disponible")
            selected_url = resolved_url(camera)

            if not selected_url:
                raise RuntimeError(
                    "No hay URL RTSP configurada para esta cámara."
                )


            selected_mode = os.getenv(
                "FALLGUARD_VIDEO_MODE",
                "skeleton",
            ).strip().lower()

            if selected_mode not in (
                "clean",
                "skeleton",
                "debug",
            ):
                selected_mode = "skeleton"

            with self._lock:
                self._video_mode = selected_mode

            # El modelo RF seleccionado y su threshold se cargan
            # desde el bundle validado, sin modificaciones.

            landmarker = engine.create_landmarker()

            logger = RuntimeEventLogger(engine, camera_id, self._event_ids)
            with self._lock:
                self._session_id = logger.session_id
            performance = RuntimePerformanceMonitor(engine, logger)

            track_manager = engine.PersonTrackManager(
                feature_columns=feature_columns,
                classifier=classifier,
                threshold=threshold,
                logger=logger,
            )

            with self._lock:
                self._track_manager = track_manager

            # Una sola captura alimenta al detector
            # y al stream MJPEG.
            self.capture.sync_from_database()
            capture = self.capture

            start_monotonic = time.monotonic()
            mp_last_ts = -1

            frame_index = 0
            last_seq = 0

            cv2 = engine.cv2
            mp = engine.mp

            with self._lock:
                self._status = "RUNNING"

            # ====================================================
            # BUCLE PRINCIPAL
            # ====================================================

            while not self._stop.is_set():

                packet = capture.next_frame(last_seq)

                if packet is None:
                    now = time.monotonic()
                    if now - start_monotonic > 2.5 and not capture.status()['video_available']:
                        # Missing observations are per-camera, never a recovery.
                        track_manager.update(candidates=[], frame_index=frame_index,
                            elapsed_ms=int((now-start_monotonic)*1000), now=now, detected_people=0)
                        self.mark_unobserved()
                        with self._lock:
                            self._annotated_jpeg = None
                            self._snapshot['observation_available'] = False
                            self._snapshot['tracks'] = []
                            self._snapshot['people_detected'] = None
                        frame_index += 1
                    continue

                seq, captured_at, frame = packet

                if seq <= last_seq:
                    continue

                last_seq = seq

                # Nunca modificar el frame original compartido.
                frame = frame.copy()

                begun = time.monotonic()

                elapsed_ms = max(
                    0,
                    int(round(
                        (captured_at - start_monotonic)
                        * 1000
                    )),
                )

                mp_timestamp_ms = max(
                    elapsed_ms,
                    mp_last_ts + 1,
                )

                mp_last_ts = mp_timestamp_ms

                # Mantener resolución validada del detector.
                if (
                    engine.PROCESS_WIDTH > 0
                    and frame.shape[1] > engine.PROCESS_WIDTH
                ):
                    height = max(
                        1,
                        round(
                            frame.shape[0]
                            * engine.PROCESS_WIDTH
                            / frame.shape[1]
                        ),
                    )

                    frame = cv2.resize(
                        frame,
                        (engine.PROCESS_WIDTH, height),
                        interpolation=cv2.INTER_AREA,
                    )

                height, width = frame.shape[:2]

                # =================================================
                # MEDIAPIPE
                # =================================================

                rgb = cv2.cvtColor(
                    frame,
                    cv2.COLOR_BGR2RGB,
                )

                rgb.flags.writeable = False

                mp_image = mp.Image(
                    image_format=mp.ImageFormat.SRGB,
                    data=rgb,
                )

                result = landmarker.detect_for_video(
                    mp_image,
                    mp_timestamp_ms,
                )

                pose_ms = (
                    time.monotonic() - begun
                ) * 1000

                candidates = []

                for pose_index, landmarks in enumerate(
                    result.pose_landmarks
                ):
                    candidate = (
                        engine.raw_pose_from_landmarks(
                            landmarks=landmarks,
                            pose_index=pose_index,
                            width=width,
                            height=height,
                        )
                    )

                    if candidate is not None:
                        candidates.append(candidate)

                # =================================================
                # TRACKING + RANDOM FOREST V2
                # =================================================

                visible = track_manager.update(
                    candidates=candidates,
                    frame_index=frame_index,
                    elapsed_ms=elapsed_ms,
                    now=captured_at,
                    detected_people=len(
                        result.pose_landmarks
                    ),
                )

                tracking_ms = (
                    (time.monotonic() - begun) * 1000
                    - pose_ms
                )

                # =================================================
                # PREFERENCIA DEL ESQUELETO
                # =================================================

                with self._lock:
                    show_overlay = (
                        self._show_keypoints
                        and self._video_mode in (
                            "skeleton",
                            "debug",
                        )
                    )

                    debug_overlay = (
                        show_overlay
                        and self._video_mode == "debug"
                    )

                # Mostrar u ocultar esqueleto NO modifica
                # tracking, RF v2 ni gestión de eventos.
                if show_overlay:
                    for track, candidate in visible:
                        index = int(
                            candidate["pose_index_frame"]
                        )

                        if (
                            0 <= index
                            < len(result.pose_landmarks)
                        ):
                            engine.draw_track_pose(
                                frame=frame,
                                landmarks=(
                                    result.pose_landmarks[index]
                                ),
                                track=track,
                                width=width,
                                height=height,
                                show_label=debug_overlay,
                            )

                if debug_overlay:
                    engine.draw_global_panel(
                        frame,
                        detected_people=len(
                            result.pose_landmarks
                        ),
                        tracks=track_manager.active_tracks(),
                        threshold=threshold,
                    )

                # =================================================
                # MÉTRICAS
                # =================================================

                metrics = performance.update(
                    capture=capture,
                    seq=seq,
                    captured_at=captured_at,
                    pose_ms=pose_ms,
                    tracking_ms=tracking_ms,
                    process_ms=(
                        time.monotonic() - begun
                    ) * 1000,
                    width=width,
                    height=height,
                    people=len(result.pose_landmarks),
                )

                if debug_overlay:
                    engine.draw_performance(
                        frame,
                        metrics,
                    )

                # =================================================
                # PUBLICAR VIDEO CON ESQUELETO
                # =================================================

                if show_overlay:
                    valid, encoded = cv2.imencode(
                        ".jpg",
                        frame,
                        [
                            int(cv2.IMWRITE_JPEG_QUALITY),
                            75,
                        ],
                    )

                    if valid:
                        with self._lock:
                            # No republicar si el usuario acaba
                            # de desactivar el switch.
                            if (
                                self._show_keypoints
                                and self._status == "RUNNING"
                                and not self._stop.is_set()
                            ):
                                self._annotated_jpeg = (
                                    encoded.tobytes()
                                )

                                self._annotated_seq += 1
                                self._annotated_at = (
                                    time.monotonic()
                                )

                # =================================================
                # ESTADO DE SEGUIMIENTO
                # =================================================

                active_tracks = []

                for track in track_manager.active_tracks():
                    state = (
                        track.event_manager.current_state(
                            captured_at
                        )
                    )

                    active_tracks.append({
                        "id": track.track_id,
                        "window_status": getattr(track, 'window_meta', {}).get('status'),
                        "window_frames": getattr(track, 'window_meta', {}).get('n_frames', 0),
                        "window_valid_frames": getattr(track, 'window_meta', {}).get('n_valid', 0),
                        "window_valid_ratio": getattr(track, 'window_meta', {}).get('valid_ratio', 0.0),
                        "visible": track.visible,
                        "pose_valid": bool(
                            track.pose_quality.get(
                                "accepted"
                            )
                        ),
                        "prob_fall": track.prob_fall,
                        "event_active": state["active"],
                        "event_id": state["event_id"],
                        "event_elapsed_s": round(
                            state["elapsed"],
                            2,
                        ),
                        "missing_frames": (
                            track.missing_frames
                        ),
                    })

                with self._lock:
                    self._metrics_at = time.monotonic()
                    self._snapshot = {
                        "observation_available": True,
                        "people_detected": len(
                            result.pose_landmarks
                        ),
                        "tracks": active_tracks,
                        "metrics": metrics,
                        "threshold": threshold,
                    }

                frame_index += 1

        # ========================================================
        # ERRORES
        # ========================================================

        except Exception as exc:
            self.mark_unobserved()
            technical('runtime_error', self._camera_id)

            with self._lock:
                self._status = "ERROR"
                self._error = "No se pudo iniciar o continuar el procesamiento"

        # ========================================================
        # LIMPIEZA
        # ========================================================

        finally:
            # Stop Monitoring NO detiene la captura RTSP.
            for resource in (landmarker, performance, logger):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception:
                        technical('runtime_error', self._camera_id)
                        with self._lock:
                            self._status = 'ERROR'
                            self._error = 'No se pudo cerrar un recurso de procesamiento'

            if not gate.blocked:
                self.mark_unobserved()

            with self._lock:
                self._track_manager = None

                if self._status != "ERROR":
                    self._status = "STOPPED"

                self._stop.clear()

                # Nunca mostrar un esqueleto de una
                # sesión de IA que ya terminó.
                self._annotated_jpeg = None
                self._annotated_at = 0.0


class MonitoringRuntime:
    """Global AI intent, independent worker/landmarker/tracking per camera."""
    def __init__(self):
        self._lock = threading.RLock()
        self._control = threading.RLock()
        self._model_lock = threading.Lock()
        self._model = None
        self._workers = {}
        self._enabled = False
        self._show_keypoints = True
        self._session_id = None

    def model(self):
        with self._model_lock:
            if self._model is None:
                engine = importlib.import_module(ENGINE_MODULE)
                engine.RTSP_URL = ''  # Backend capture never uses the experimental global.
                classifier, features, threshold = engine.load_classifier()
                self._model = engine, classifier, features, threshold
            return self._model

    def get(self, camera_id):
        with self._lock:
            return self._workers.get(camera_id)

    def has_live_threads(self):
        with self._lock:
            return any(worker._thread and worker._thread.is_alive() for worker in self._workers.values())

    def is_busy(self):
        with self._lock:
            return self._enabled or self.has_live_threads()

    def set_show_keypoints(self, enabled):
        with self._lock:
            self._show_keypoints = bool(enabled)
            for worker in self._workers.values():
                worker.set_show_keypoints(enabled)

    def camera_status(self, camera_id):
        camera = db.get_camera(camera_id)
        if not camera or not camera['enabled']:
            return dict(camera_id=camera_id, status='DISABLED', error=None,
                        session_id=None, frame_seq=0, show_keypoints=self._show_keypoints)
        worker = self.get(camera_id)
        if worker:
            info = worker.status()
            capture_info = worker.capture.status()
            metrics = dict(info.get('metrics', {}))
            metrics.update(rtsp_read_fps=worker.capture.stats()[1],
                           rtsp_status=capture_info['capture_status'],
                           decoded_frame_age_ms=capture_info['frame_age_ms'])
            if worker._metrics_at is None or time.monotonic()-worker._metrics_at > 5:
                metrics['processed_fps'] = 0.0
            info['metrics'] = metrics
            if not self._enabled and not (worker._thread and worker._thread.is_alive()):
                info.update(status='STOPPED', tracks=[], people_detected=0, error=None)
                metrics['processed_fps'] = 0.0
            return info
        return dict(camera_id=camera_id, status='STOPPED', error=None, session_id=None,
                    frame_seq=capture_service.status(camera_id)['capture_frame_seq'],
                    show_keypoints=self._show_keypoints)

    def status(self):
        cameras = [self.camera_status(camera['id']) for camera in db.list_cameras()]
        enabled = [info for info in cameras if info['status'] != 'DISABLED']
        states = [info['status'] for info in enabled]
        if not self._enabled:
            state = 'STOPPING' if self.has_live_threads() else 'STOPPED'
        elif 'RUNNING' in states:
            state = 'RUNNING'
        elif 'STARTING' in states:
            state = 'STARTING'
        else:
            state = 'ERROR'
        first = min(enabled, key=lambda info:info['camera_id']) if enabled else {}
        # Singular fields remain only as a compatibility view, never selection.
        return dict(status=state, monitoring_enabled=self._enabled,
                    error='No hay procesamiento activo' if state=='ERROR' else None,
                    camera_id=first.get('camera_id'), camera_ids=[c['camera_id'] for c in enabled],
                    session_id=self._session_id, frame_seq=first.get('frame_seq',0),
                    show_keypoints=self._show_keypoints, video_mode=first.get('video_mode','clean'),
                    cameras=cameras, running_cameras=sum(s=='RUNNING' for s in states),
                    failed_cameras=sum(s=='ERROR' for s in states))

    def start(self):
        import uuid
        with self._control:
            if gate.blocked:
                raise RuntimeError('Restablecimiento pendiente')
            if self.is_busy():
                return False
            cameras = [camera for camera in db.list_cameras() if camera['enabled']]
            if not cameras:
                raise RuntimeError('No hay ninguna cámara habilitada')
            capture_service.sync_from_database()
            with self._lock:
                self._enabled = True
                self._session_id = uuid.uuid4().hex
                self._workers = {camera['id']: CameraRuntime(camera['id'],
                    capture_service.get(camera['id']), self.model) for camera in cameras}
                workers = list(self._workers.values())
            for worker in workers:
                worker.set_show_keypoints(self._show_keypoints)
                try:
                    worker.start()
                except Exception:
                    with worker._lock:
                        worker._status = 'ERROR'
                        worker._error = 'No se pudo iniciar el procesamiento de esta cámara'
            return True

    def stop(self):
        with self._control:
            with self._lock:
                workers = list(self._workers.values())
                was_enabled = self._enabled
                self._enabled = False
            for worker in workers:
                worker._stop.set()
            from concurrent.futures import ThreadPoolExecutor
            if workers:
                with ThreadPoolExecutor(max_workers=len(workers)) as pool:
                    list(pool.map(lambda worker: worker.stop(), workers))
            return was_enabled

    def latest_frame(self, camera_id=None):
        if camera_id is None:
            camera_id = db.selected_camera_id()
        camera = db.get_camera(camera_id)
        if not camera or not camera['enabled']:
            return 0, None
        worker = self.get(camera_id)
        if worker:
            return worker.latest_frame(camera_id)
        return capture_service.latest_jpeg(camera_id)

    def clear(self):
        if self.has_live_threads():
            raise RuntimeError('Procesamiento aún activo')
        with self._lock:
            self._workers.clear()
            self._enabled, self._show_keypoints, self._session_id = False, True, None


runtime = MonitoringRuntime()



