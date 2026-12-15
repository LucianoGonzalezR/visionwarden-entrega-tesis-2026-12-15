"""Captura RTSP independiente de la detección: un lector y un JPEG compartido.

Una captura compartida independiente por cámara habilitada. No inicializa MediaPipe ni el Random Forest.
Cada lector permanece activo mientras su cámara esté habilitada.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from pathlib import Path

from dotenv import load_dotenv

from . import database as db
from .camera_connections import resolve
from .camera_credentials import CredentialError
from .operation_gate import gate
from .operational_logs import technical

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FRAME_FRESH_SECONDS = 2.5
PREVIEW_FPS = 10.0
RETRY_SECONDS = 0.65
PREVIEW_WIDTH = 960
# Native FFmpeg/OpenCV diagnostics may contain authenticated URLs.
os.environ['OPENCV_FFMPEG_LOGLEVEL'] = '-8'
os.environ['OPENCV_LOG_LEVEL'] = 'SILENT'


def resolved_url(camera):
    """Obtiene la URL sin publicarla en API, logs ni excepciones."""
    return resolve(camera)


def open_rtsp(url, *, bounded=False):
    """OpenCV+FFmpeg, con timeouts de apertura/lectura si la build los admite."""
    import cv2
    # This optional logging API is absent in some builds, including OpenCV 5.
    # Environment-based log suppression above remains enabled in those builds.
    set_log_level = getattr(cv2, 'setLogLevel', None)
    if callable(set_log_level):
        set_log_level(0)
    opts = []
    if hasattr(cv2, 'CAP_PROP_OPEN_TIMEOUT_MSEC'):
        opts.extend([cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 2500 if bounded else 4000])
    if hasattr(cv2, 'CAP_PROP_READ_TIMEOUT_MSEC'):
        opts.extend([cv2.CAP_PROP_READ_TIMEOUT_MSEC, 2500 if bounded else 4000])
    try:
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG, opts)
    except (TypeError, cv2.error):
        if bounded:
            raise
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
    if not cap.isOpened() and not bounded:
        cap.release()
        # Compatibilidad con instalaciones de Windows sin backend FFMPEG.
        cap = cv2.VideoCapture(url)
    if cap.isOpened():
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
    return cap


class SharedCameraCapture:
    """Frames crudos para IA y JPEG limpio para todos los clientes MJPEG."""

    def __init__(self, camera_id):
        self.camera_id = camera_id
        self._cv = threading.Condition(threading.RLock())
        self._lifecycle = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._raw = None
        self._jpeg = None
        self._raw_seq = 0
        self._jpeg_seq = 0
        self._captured_at = None
        self._status = 'STOPPED'
        self._reconnects = 0
        self._read_times = deque(maxlen=150)
        self._url = ''
        self._camera_id = None
        self._frame_width = None
        self._frame_height = None

    def start(self):
        with self._lifecycle:
            if gate.blocked:
                return False
            camera = db.get_camera(self.camera_id)
            if not camera or not camera['enabled']:
                return False
            try:
                url = resolved_url(camera)
            except CredentialError:
                with self._cv:
                    self._status = 'ERROR'
                return False
            if not url:
                with self._cv:
                    self._status = 'ERROR'
                return False
            with self._cv:
                if self._thread and self._thread.is_alive():
                    return False
                self._stop.clear()
                self._url = url
                self._camera_id = camera['id']
                self._status = 'CONNECTING'
                self._raw = self._jpeg = None
                self._captured_at = None
                self._frame_width = self._frame_height = None
                self._thread = threading.Thread(target=self._reader, args=(url,),
                                                name=f'VisionWarden-RTSP-{self.camera_id}', daemon=True)
                self._thread.start()
                technical('capture_start', self.camera_id)
                return True

    def stop(self):
        with self._lifecycle:
            with self._cv:
                thread = self._thread
                self._stop.set()
                self._status = 'STOPPING' if thread and thread.is_alive() else 'STOPPED'
                self._raw = self._jpeg = None
                self._captured_at = None
                self._camera_id = None
                self._cv.notify_all()
            technical('capture_stop', self.camera_id)
            if thread and thread.is_alive():
                thread.join(timeout=7.0)
            with self._cv:
                if not thread or not thread.is_alive():
                    self._status = 'STOPPED'
                    self._thread = None
                    self._url = ''
                self._cv.notify_all()

    def sync_from_database(self):
        """Aplicar habilitación o cambio de fuente al lector existente."""
        if gate.blocked:
            return
        camera = db.get_camera(self.camera_id)
        if not camera or not camera['enabled']:
            self.stop()
            return
        try:
            new_url = resolved_url(camera)
        except CredentialError:
            with self._cv:
                self._status = 'ERROR'
            return
        with self._cv:
            alive = bool(self._thread and self._thread.is_alive())
            same_url = self._url == new_url and self._camera_id == camera['id']
        if alive and same_url:
            return
        if alive:
            self.stop()
        self.start()

    def _reader(self, url):
        import cv2
        cap = None
        last_encoded_at = 0.0
        try:
            while not self._stop.is_set():
                try:
                    if cap is None or not cap.isOpened():
                        with self._cv:
                            self._status = 'CONNECTING' if self._raw_seq == 0 else 'RECONNECTING'
                        cap = open_rtsp(url)
                        if not cap.isOpened():
                            cap.release()
                            cap = None
                            with self._cv:
                                self._status = 'RECONNECTING'
                                self._raw = self._jpeg = None
                                self._captured_at = None
                            self._stop.wait(RETRY_SECONDS)
                            continue
                        technical('capture_connected', self.camera_id)
                    ok, frame = cap.read()
                    if self._stop.is_set():
                        break
                    captured_at = time.monotonic()
                    if not ok or frame is None:
                        technical('capture_reconnecting', self.camera_id)
                        with self._cv:
                            self._status = 'RECONNECTING'
                            self._reconnects += 1
                            self._raw = self._jpeg = None
                            self._captured_at = None
                            self._cv.notify_all()
                        cap.release()
                        cap = None
                        self._stop.wait(RETRY_SECONDS)
                        continue
                    with self._cv:
                        self._raw_seq += 1
                        self._raw = frame
                        self._captured_at = captured_at
                        self._read_times.append(captured_at)
                        self._status = 'CONNECTED'
                        self._frame_height, self._frame_width = frame.shape[:2]
                        self._cv.notify_all()
                    # Un JPEG precomprimido cada ~100ms. Nunca dibujar sobre frame.
                    if captured_at - last_encoded_at >= 1 / PREVIEW_FPS:
                        preview = frame
                        h, w = frame.shape[:2]
                        if w > PREVIEW_WIDTH:
                            preview = cv2.resize(frame, (PREVIEW_WIDTH, max(1, round(h*PREVIEW_WIDTH/w))),
                                                 interpolation=cv2.INTER_AREA)
                        valid, encoded = cv2.imencode('.jpg', preview,
                                                     [int(cv2.IMWRITE_JPEG_QUALITY), 73])
                        if valid:
                            with self._cv:
                                self._jpeg = encoded.tobytes()
                                self._jpeg_seq += 1
                            last_encoded_at = captured_at
                except Exception as exc:
                    # Jamás incluir URL/contraseña en errores, frontend o consola.
                    technical('capture_retry', self.camera_id)
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
                        cap = None
                    with self._cv:
                        self._status = 'RECONNECTING'
                        self._reconnects += 1
                        self._raw = self._jpeg = None
                        self._captured_at = None
                    self._stop.wait(RETRY_SECONDS)
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    technical('capture_retry', self.camera_id)
            with self._cv:
                self._status = 'STOPPED'
                self._raw = self._jpeg = None
                self._captured_at = None
                self._cv.notify_all()

    def next_frame(self, last_seq, timeout=0.45):
        """Misma firma de LatestFrameCapture para reutilizar el motor RF v2."""
        with self._cv:
            if self._raw_seq <= last_seq or self._raw is None:
                self._cv.wait_for(lambda: self._stop.is_set() or
                                  (self._raw_seq > last_seq and self._raw is not None),
                                  timeout=timeout)
            if (self._raw_seq <= last_seq or self._raw is None or
                self._captured_at is None or time.monotonic()-self._captured_at > FRAME_FRESH_SECONDS):
                return None
            return self._raw_seq, self._captured_at, self._raw

    def latest_jpeg(self, camera_id=None):
        with self._cv:
            if camera_id is not None and camera_id != self._camera_id:
                return self._jpeg_seq, None
            if self._captured_at is None or time.monotonic()-self._captured_at > FRAME_FRESH_SECONDS:
                return self._jpeg_seq, None
            return self._jpeg_seq, self._jpeg

    def stats(self):
        with self._cv:
            recent = [v for v in self._read_times if v >= time.monotonic()-5]
            fps = ((len(recent)-1) / max(recent[-1]-recent[0],1e-6)) if len(recent)>1 else 0.0
            return self._status, fps, self._reconnects

    def status(self):
        with self._cv:
            age = int((time.monotonic()-self._captured_at)*1000) if self._captured_at else None
            available = self._jpeg is not None and age is not None and age < FRAME_FRESH_SECONDS*1000
            return {'capture_status': self._status, 'video_available': available,
                    'camera_id': self._camera_id,
                    'frame_age_ms': age, 'capture_frame_seq': self._jpeg_seq,
                    'width': self._frame_width, 'height': self._frame_height}


class CaptureManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._sync = threading.RLock()
        self._workers = {}

    def get(self, camera_id):
        with self._lock:
            return self._workers.get(camera_id)

    def sync_from_database(self):
        if gate.blocked:
            return
        with self._sync:
            enabled = {c['id'] for c in db.list_cameras() if c['enabled']}
            with self._lock:
                old = [(key,worker) for key,worker in self._workers.items() if key not in enabled]
            self._stop_workers([worker for _,worker in old])
            with self._lock:
                for key,worker in old:
                    if not worker._thread or not worker._thread.is_alive():
                        self._workers.pop(key, None)
                for key in enabled:
                    self._workers.setdefault(key, SharedCameraCapture(key))
                workers = [self._workers[key] for key in enabled]
            # Camera opening happens in its own reader; a dead endpoint cannot
            # delay the opening of other cameras.
            for worker in workers:
                worker.sync_from_database()

    @staticmethod
    def _stop_workers(workers):
        from concurrent.futures import ThreadPoolExecutor
        for worker in workers:
            worker._stop.set()
        if workers:
            with ThreadPoolExecutor(max_workers=len(workers)) as pool:
                list(pool.map(lambda worker: worker.stop(), workers))

    def stop(self):
        with self._sync:
            with self._lock:
                workers = list(self._workers.values())
            self._stop_workers(workers)

    def has_live_threads(self):
        with self._lock:
            return any(worker._thread and worker._thread.is_alive() for worker in self._workers.values())

    def clear(self):
        if self.has_live_threads():
            raise RuntimeError('Capturas aún activas')
        with self._lock:
            self._workers.clear()

    def status(self, camera_id=None):
        if camera_id is None:
            camera_id = db.selected_camera_id()  # Deprecated compatibility view.
        worker = self.get(camera_id)
        if worker:
            return worker.status()
        return dict(camera_id=camera_id, capture_status='STOPPED', video_available=False,
                    frame_age_ms=None, capture_frame_seq=0, width=None, height=None)

    def latest_jpeg(self, camera_id=None):
        if camera_id is None:
            camera_id = db.selected_camera_id()
        worker = self.get(camera_id)
        return worker.latest_jpeg(camera_id) if worker else (0,None)


capture_service = CaptureManager()


_PROBE_LIMIT = threading.BoundedSemaphore(2)


def probe_url(url, camera_id=None):
    """Hard timeout also covers OpenCV builds that ignore native timeouts."""
    import json
    import subprocess
    import sys
    result = dict(camera_id=camera_id, connected=False, video_available=False,
                  width=None, height=None, latency_ms=None, error_code='SOURCE_NOT_CONFIGURED')
    if not url:
        return result
    if not _PROBE_LIMIT.acquire(blocking=False):
        result['error_code'] = 'TEST_BUSY'
        return result
    try:
        command = [str(Path(sys.executable).with_name('VisionWardenProbe.exe'))] if getattr(sys,'frozen',False) else [sys.executable, '-m', 'backend.rtsp_probe']
        process = subprocess.run(
            command,
            input=json.dumps(url), text=True, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=6.5, cwd=str(PROJECT_ROOT),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        data = json.loads(process.stdout)
        result.update({key: data[key] for key in result if key != 'camera_id'})
    except subprocess.TimeoutExpired:
        result['error_code'] = 'TIMEOUT'
    except Exception:
        result['error_code'] = 'RTSP_ERROR'
    finally:
        _PROBE_LIMIT.release()
    return result


def test_connection(camera):
    camera_id = int(camera['id'])
    if camera["enabled"]:
        state = capture_service.status(camera_id)
        if state['video_available'] and state['camera_id'] == camera_id:
            return dict(camera_id=camera_id, connected=True, video_available=True,
                        width=state['width'], height=state['height'],
                        latency_ms=None, error_code=None)
    return probe_url(resolved_url(camera), camera_id)
