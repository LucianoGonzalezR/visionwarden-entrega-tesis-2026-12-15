r"""
FallGuard - Crear dataset intermedio de poses con tracking simple (modo prueba)

Objetivo de esta etapa:
1) Leer imágenes de UP-Fall.
2) Sincronizarlas por timestamp con el CSV original.
3) Ejecutar MediaPipe Pose Landmarker.
4) Asociar detecciones entre frames con un track_id temporal simple.
5) Guardar poses/keypoints y resúmenes para revisar el tracking ANTES de entrenar.

IMPORTANTE:
- original_upfall_label es la etiqueta temporal original de UP-Fall.
- frame_fall_context vale 1 para etiquetas 1..5 y 0 para 6..11.
- frame_fall_context NO es todavía una etiqueta de persona. Si hay varias personas
  en el frame, no hay que asumir que todas están cayéndose.
- Este script NO entrena ni clasifica caídas.

Por defecto (modo prueba) procesa:
    Subject 1 - Activity 1 - Trial 1 - Camera1 y Camera2
    Subject 1 - Activity 8 - Trial 1 - Camera1 y Camera2

Estructura esperada:
UPFALL/
    1.1.1\
        Subject1Activity1Trial1.csv
        test 1\
        test 2\
    1.8.1\
        ...

Modelo esperado:
<carpeta del script>\models\pose_landmarker_full.task

Ejecutar:
    python crear_dataset_fallguard.py

Sin previews:
    python crear_dataset_fallguard.py --no-preview

Más adelante, para las 90 combinaciones:
    python crear_dataset_fallguard.py --full --cameras 1 --no-preview

Secuencias concretas / recuperación:
    python crear_dataset_fallguard.py --sequences 5.2.1 7.2.1 --cameras 1 --no-preview
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import re
import statistics
import time
from typing import Optional

BASE = Path(__file__).resolve().parent

DEFAULT_DATASET_ROOT = Path(str(__import__('pathlib').Path(__file__).resolve().parent / 'UPFALL'))
DEFAULT_MODEL = BASE / "models" / "pose_landmarker_full.task"
DEFAULT_OUTPUT_ROOT = BASE / "dataset_fallguard_raw"

TEST_SEQUENCES = [
    (1, 1, 1),   # caída hacia adelante usando manos
    (1, 8, 1),   # sentado / actividad no caída
]

FULL_SUBJECTS = range(1, 10)
FULL_ACTIVITIES = [1, 2, 3, 4, 5, 6, 8, 9, 10, 11]
FULL_TRIALS = [1]

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}

# Conexiones principales del esqueleto MediaPipe.
CONNECTIONS = [
    (0, 1), (1, 2), (2, 3),
    (0, 4), (4, 5), (5, 6),
    (9, 10),
    (11, 12),
    (11, 13), (13, 15),
    (12, 14), (14, 16),
    (11, 23), (12, 24), (23, 24),
    (23, 25), (25, 27), (27, 29), (29, 31),
    (24, 26), (26, 28), (28, 30), (30, 32),
]

# El tracker puede mantener un track vivo algunos frames si MediaPipe pierde la pose.
MAX_MISSING_FRAMES = 10


# ---------------------------------------------------------------------------
# TIMESTAMPS / CSV
# ---------------------------------------------------------------------------

def image_time(path: Path) -> datetime:
    """
    Mismo formato que el test_upfall.py ya validado.
    Ejemplo: 2018-07-04T12_04_17.738369.png
    """
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2})T(\d{2})[_:](\d{2})[_:](\d{2})(\.\d{1,6})?",
        path.stem,
    )
    if not match:
        raise ValueError(f"Nombre sin timestamp reconocido: {path.name}")

    date, hour, minute, second, fraction = match.groups()
    return datetime.fromisoformat(
        f"{date}T{hour}:{minute}:{second}{fraction or ''}"
    )


def collect_images(folder: Path):
    """
    Devuelve imágenes válidas ordenadas y una lista de nombres ignorados.
    Los archivos con nombre sin timestamp se IGNORAN y se registran.
    """
    if not folder.is_dir():
        raise FileNotFoundError(f"No existe la carpeta de cámara: {folder}")

    valid = []
    ignored = []

    for path in folder.iterdir():
        if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue

        try:
            stamp = image_time(path)
            valid.append((stamp, path))
        except ValueError:
            ignored.append(path.name)

    if not valid:
        raise ValueError(f"No hay imágenes con timestamp válido en {folder}")

    valid.sort(key=lambda item: item[0])

    # Detectar duplicados exactos.
    for i in range(1, len(valid)):
        if valid[i][0] <= valid[i - 1][0]:
            raise ValueError(
                f"Timestamps duplicados/no crecientes en {folder}: "
                f"{valid[i - 1][1].name} / {valid[i][1].name}"
            )

    origin = valid[0][0]
    frames = []

    previous_ms = -1

    for stamp, path in valid:
        elapsed_ms = round((stamp - origin).total_seconds() * 1000)

        # MediaPipe VIDEO exige timestamp estrictamente creciente.
        if elapsed_ms <= previous_ms:
            elapsed_ms = previous_ms + 1

        frames.append((stamp, path, elapsed_ms))
        previous_ms = elapsed_ms

    return frames, sorted(ignored)


def try_parse_csv_timestamp(value: str) -> Optional[datetime]:
    value = value.strip().strip('"').strip()

    if not value:
        return None

    # CSV observado: ISO 8601 con microsegundos.
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None
        )
    except ValueError:
        return None


def try_parse_label(value: str) -> Optional[int]:
    try:
        label = int(float(value.strip()))
    except (ValueError, TypeError):
        return None

    if 1 <= label <= 11 or label == 20:
        return label

    return None


def load_upfall_labels(csv_path: Path):
    """
    Lee únicamente filas de datos:
    - primera columna = timestamp ISO
    - última columna = etiqueta temporal 1..11 o etiqueta especial 20

    Esto replica la estructura ya validada en UP-Fall.
    """
    if not csv_path.is_file():
        raise FileNotFoundError(f"No existe CSV: {csv_path}")

    labels = {}
    data_rows = 0
    duplicated = 0

    with csv_path.open("r", newline="", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)

        for row in reader:
            if not row:
                continue

            stamp = try_parse_csv_timestamp(row[0])
            if stamp is None:
                # Encabezados u otras filas no-dato.
                continue

            label = try_parse_label(row[-1])
            if label is None:
                raise ValueError(
                    f"Fila con timestamp válido pero etiqueta final inválida "
                    f"en {csv_path.name}: {row[-1]!r}"
                )

            if stamp in labels:
                duplicated += 1

            labels[stamp] = label
            data_rows += 1

    if not labels:
        raise ValueError(f"No se encontraron filas de datos válidas en {csv_path}")

    return labels, data_rows, duplicated


# ---------------------------------------------------------------------------
# GEOMETRÍA DE POSE
# ---------------------------------------------------------------------------

def safe_visibility(lm) -> float:
    try:
        return float(lm.visibility)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def safe_presence(lm) -> float:
    try:
        return float(lm.presence)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def mean_xy(landmarks, indexes, min_visibility=0.20):
    points = []

    for idx in indexes:
        lm = landmarks[idx]
        if safe_visibility(lm) >= min_visibility:
            points.append((float(lm.x), float(lm.y)))

    if not points:
        return None

    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def pose_bbox(landmarks, min_visibility=0.20):
    points = [
        (float(lm.x), float(lm.y))
        for lm in landmarks
        if safe_visibility(lm) >= min_visibility
    ]

    if not points:
        return None

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]

    x1, x2 = min(xs), max(xs)
    y1, y2 = min(ys), max(ys)

    return {
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "width": max(0.0, x2 - x1),
        "height": max(0.0, y2 - y1),
        "center_x": (x1 + x2) / 2,
        "center_y": (y1 + y2) / 2,
    }


def pose_center(landmarks):
    """
    Centro representativo para tracking:
    1) centro de caderas
    2) centro de hombros
    3) centro del bounding box visible
    """
    hips = mean_xy(landmarks, [23, 24])
    if hips is not None:
        return hips, "hips"

    shoulders = mean_xy(landmarks, [11, 12])
    if shoulders is not None:
        return shoulders, "shoulders"

    bbox = pose_bbox(landmarks)
    if bbox is not None:
        return (bbox["center_x"], bbox["center_y"]), "bbox"

    return None, "none"


def torso_angle(landmarks, width: int, height: int):
    """
    Ángulo 2D respecto del eje horizontal, corrigiendo la relación ancho/alto.
    90° ~= torso vertical en la proyección; 0° ~= horizontal.
    """
    shoulders = mean_xy(landmarks, [11, 12], min_visibility=0.0)
    hips = mean_xy(landmarks, [23, 24], min_visibility=0.0)

    if shoulders is None or hips is None:
        return None

    sx, sy = shoulders
    hx, hy = hips

    dx = (sx - hx) * width
    dy = (sy - hy) * height

    if math.hypot(dx, dy) <= 1e-6:
        return None

    return math.degrees(math.atan2(abs(dy), abs(dx)))


def torso_min_visibility(landmarks):
    return min(safe_visibility(landmarks[i]) for i in (11, 12, 23, 24))


@dataclass
class Detection:
    pose_index: int
    landmarks: list
    center_x: float
    center_y: float
    center_source: str
    bbox_x1: float
    bbox_y1: float
    bbox_x2: float
    bbox_y2: float
    bbox_width: float
    bbox_height: float
    torso_angle_deg: Optional[float]
    torso_min_visibility: float


def build_detection(pose_index, landmarks, width, height):
    center, source = pose_center(landmarks)
    bbox = pose_bbox(landmarks)

    if center is None or bbox is None:
        return None

    angle = torso_angle(landmarks, width, height)

    return Detection(
        pose_index=pose_index,
        landmarks=landmarks,
        center_x=center[0],
        center_y=center[1],
        center_source=source,
        bbox_x1=bbox["x1"],
        bbox_y1=bbox["y1"],
        bbox_x2=bbox["x2"],
        bbox_y2=bbox["y2"],
        bbox_width=bbox["width"],
        bbox_height=bbox["height"],
        torso_angle_deg=angle,
        torso_min_visibility=torso_min_visibility(landmarks),
    )


# ---------------------------------------------------------------------------
# TRACKING SIMPLE
# ---------------------------------------------------------------------------

@dataclass
class TrackState:
    track_id: int
    last_center_x: float
    last_center_y: float
    last_bbox_height: float
    last_frame: int
    velocity_x: float = 0.0
    velocity_y: float = 0.0


class SimplePoseTracker:
    """
    Asociación greedy basada en centro corporal + predicción corta de movimiento.

    NO es un tracker definitivo de producción. Sirve para construir y revisar
    el dataset intermedio antes de decidir si necesitamos un método más complejo.
    """

    def __init__(self, max_missing_frames=MAX_MISSING_FRAMES):
        self.max_missing_frames = max_missing_frames
        self.next_id = 1
        self.active: dict[int, TrackState] = {}

    def _expire(self, frame_index: int):
        expired = [
            track_id
            for track_id, state in self.active.items()
            if frame_index - state.last_frame > self.max_missing_frames
        ]
        for track_id in expired:
            del self.active[track_id]

    def _cost(self, state: TrackState, det: Detection, frame_index: int):
        gap = max(1, frame_index - state.last_frame)

        pred_x = state.last_center_x + state.velocity_x * gap
        pred_y = state.last_center_y + state.velocity_y * gap

        distance = math.hypot(
            det.center_x - pred_x,
            det.center_y - pred_y,
        )

        # Gate adaptativo: una persona grande/cercana puede desplazarse más
        # en coordenadas normalizadas entre frames.
        body_h = max(det.bbox_height, state.last_bbox_height, 0.05)
        gate = max(0.10, min(0.30, 0.60 * body_h))

        if distance > gate:
            return None

        # Penalización suave por cambios de escala muy grandes.
        old_h = max(state.last_bbox_height, 1e-4)
        new_h = max(det.bbox_height, 1e-4)
        scale_penalty = 0.03 * abs(math.log(new_h / old_h))

        return distance + scale_penalty

    def assign(self, detections: list[Detection], frame_index: int):
        self._expire(frame_index)

        assignments: dict[int, int] = {}

        candidates = []

        for track_id, state in self.active.items():
            for det_idx, det in enumerate(detections):
                cost = self._cost(state, det, frame_index)
                if cost is not None:
                    candidates.append((cost, track_id, det_idx))

        candidates.sort(key=lambda x: x[0])

        used_tracks = set()
        used_detections = set()

        # Greedy global: primero las asociaciones de menor costo.
        for _, track_id, det_idx in candidates:
            if track_id in used_tracks or det_idx in used_detections:
                continue

            assignments[det_idx] = track_id
            used_tracks.add(track_id)
            used_detections.add(det_idx)

        # Detecciones sin asociación -> tracks nuevos.
        for det_idx in range(len(detections)):
            if det_idx not in assignments:
                track_id = self.next_id
                self.next_id += 1
                assignments[det_idx] = track_id

        # Actualizar estados.
        for det_idx, track_id in assignments.items():
            det = detections[det_idx]

            if track_id in self.active:
                old = self.active[track_id]
                gap = max(1, frame_index - old.last_frame)

                instantaneous_vx = (det.center_x - old.last_center_x) / gap
                instantaneous_vy = (det.center_y - old.last_center_y) / gap

                velocity_x = 0.65 * old.velocity_x + 0.35 * instantaneous_vx
                velocity_y = 0.65 * old.velocity_y + 0.35 * instantaneous_vy
            else:
                velocity_x = 0.0
                velocity_y = 0.0

            self.active[track_id] = TrackState(
                track_id=track_id,
                last_center_x=det.center_x,
                last_center_y=det.center_y,
                last_bbox_height=det.bbox_height,
                last_frame=frame_index,
                velocity_x=velocity_x,
                velocity_y=velocity_y,
            )

        return assignments


# ---------------------------------------------------------------------------
# TRACK STATS
# ---------------------------------------------------------------------------

def new_track_stat():
    return {
        "frames": 0,
        "first_frame": None,
        "last_frame": None,
        "first_timestamp": None,
        "last_timestamp": None,
        "first_center": None,
        "last_center": None,
        "previous_center": None,
        "path_length": 0.0,
        "labels": Counter(),
        "fall_context_frames": 0,
        "bbox_heights": [],
        "torso_angles": [],
    }


def update_track_stat(stat, frame_index, stamp, det: Detection, label):
    center = (det.center_x, det.center_y)

    if stat["frames"] == 0:
        stat["first_frame"] = frame_index
        stat["first_timestamp"] = stamp.isoformat()
        stat["first_center"] = center

    if stat["previous_center"] is not None:
        px, py = stat["previous_center"]
        stat["path_length"] += math.hypot(
            center[0] - px,
            center[1] - py,
        )

    stat["frames"] += 1
    stat["last_frame"] = frame_index
    stat["last_timestamp"] = stamp.isoformat()
    stat["last_center"] = center
    stat["previous_center"] = center

    if label is not None:
        stat["labels"][label] += 1
        if 1 <= label <= 5:
            stat["fall_context_frames"] += 1

    stat["bbox_heights"].append(det.bbox_height)

    if det.torso_angle_deg is not None:
        stat["torso_angles"].append(det.torso_angle_deg)


# ---------------------------------------------------------------------------
# CSV OUTPUT
# ---------------------------------------------------------------------------

def pose_header():
    header = [
        "subject",
        "activity",
        "trial",
        "camera",
        "frame_index",
        "filename",
        "timestamp",
        "elapsed_ms",
        "original_upfall_label",
        "frame_fall_context",
        "pose_index_frame",
        "track_id",
        "track_uid",
        "center_x",
        "center_y",
        "center_source",
        "bbox_x1",
        "bbox_y1",
        "bbox_x2",
        "bbox_y2",
        "bbox_width",
        "bbox_height",
        "bbox_aspect_ratio_width_height",
        "torso_angle_deg",
        "torso_min_visibility",
    ]

    for i in range(33):
        header.extend([
            f"lm{i:02d}_x",
            f"lm{i:02d}_y",
            f"lm{i:02d}_z",
            f"lm{i:02d}_visibility",
            f"lm{i:02d}_presence",
        ])

    return header


def detection_to_row(
    subject,
    activity,
    trial,
    camera,
    frame_index,
    path,
    stamp,
    elapsed_ms,
    label,
    det: Detection,
    track_id,
):
    track_uid = (
        f"S{subject:02d}_A{activity:02d}_T{trial:02d}_"
        f"C{camera}_TR{track_id:03d}"
    )

    aspect = (
        det.bbox_width / det.bbox_height
        if det.bbox_height > 1e-8
        else None
    )

    row = [
        subject,
        activity,
        trial,
        camera,
        frame_index,
        path.name,
        stamp.isoformat(),
        elapsed_ms,
        label if label is not None else "",
        (
            int(1 <= label <= 5)
            if label is not None
            else ""
        ),
        det.pose_index,
        track_id,
        track_uid,
        det.center_x,
        det.center_y,
        det.center_source,
        det.bbox_x1,
        det.bbox_y1,
        det.bbox_x2,
        det.bbox_y2,
        det.bbox_width,
        det.bbox_height,
        aspect if aspect is not None else "",
        (
            det.torso_angle_deg
            if det.torso_angle_deg is not None
            else ""
        ),
        det.torso_min_visibility,
    ]

    for lm in det.landmarks:
        row.extend([
            float(lm.x),
            float(lm.y),
            float(lm.z),
            safe_visibility(lm),
            safe_presence(lm),
        ])

    return row


# ---------------------------------------------------------------------------
# PREVIEW
# ---------------------------------------------------------------------------

def draw_detection(cv2, frame, det: Detection, track_id: int):
    height, width = frame.shape[:2]

    def point(index):
        lm = det.landmarks[index]
        return (
            int(lm.x * width),
            int(lm.y * height),
        )

    for a, b in CONNECTIONS:
        if min(
            safe_visibility(det.landmarks[a]),
            safe_visibility(det.landmarks[b]),
        ) >= 0.50:
            cv2.line(frame, point(a), point(b), (0, 255, 0), 2)

    for lm in det.landmarks:
        if safe_visibility(lm) >= 0.50:
            p = (
                int(lm.x * width),
                int(lm.y * height),
            )
            cv2.circle(frame, p, 3, (0, 0, 255), -1)

    cx = int(det.center_x * width)
    cy = int(det.center_y * height)

    cv2.circle(frame, (cx, cy), 6, (255, 255, 0), -1)
    cv2.putText(
        frame,
        f"Track {track_id}",
        (max(0, cx - 35), max(20, cy - 12)),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.60,
        (255, 255, 0),
        2,
    )


# ---------------------------------------------------------------------------
# PROCESAMIENTO DE UNA CÁMARA
# ---------------------------------------------------------------------------

def process_camera(
    mp,
    cv2,
    np,
    subject,
    activity,
    trial,
    camera,
    trial_folder: Path,
    csv_labels,
    output_dir: Path,
    poses_writer,
    frames_writer,
    max_poses: int,
    make_preview: bool,
):
    camera_folder = trial_folder / f"test {camera}"

    frames, ignored_files = collect_images(camera_folder)

    options = mp.tasks.vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(
            model_asset_path=str(DEFAULT_MODEL)
        ),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        num_poses=max_poses,
        min_pose_detection_confidence=0.5,
        min_pose_presence_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    tracker = SimplePoseTracker()

    track_stats = defaultdict(new_track_stat)

    processed = 0
    unreadable = 0
    with_pose = 0
    pose_rows = 0
    missing_csv_label = 0
    inference_times = []

    preview_writer = None
    preview_path = None

    sequence_name = (
        f"S{subject:02d}_A{activity:02d}_T{trial:02d}_C{camera}"
    )

    try:
        with mp.tasks.vision.PoseLandmarker.create_from_options(options) as detector:
            for frame_index, (stamp, path, elapsed_ms) in enumerate(frames):
                frame = cv2.imdecode(
                    np.fromfile(str(path), dtype=np.uint8),
                    cv2.IMREAD_COLOR,
                )

                label = csv_labels.get(stamp)

                if label is None:
                    missing_csv_label += 1

                if frame is None:
                    unreadable += 1
                    frames_writer.writerow([
                        subject,
                        activity,
                        trial,
                        camera,
                        frame_index,
                        path.name,
                        stamp.isoformat(),
                        elapsed_ms,
                        "unreadable",
                        "",
                        "",
                        label if label is not None else "",
                    ])
                    continue

                height, width = frame.shape[:2]

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

                start = time.perf_counter()

                result = detector.detect_for_video(
                    mp.Image(
                        image_format=mp.ImageFormat.SRGB,
                        data=rgb,
                    ),
                    elapsed_ms,
                )

                inference_ms = (time.perf_counter() - start) * 1000
                inference_times.append(inference_ms)

                raw_poses = result.pose_landmarks

                detections = []

                for pose_index, landmarks in enumerate(raw_poses):
                    det = build_detection(
                        pose_index,
                        landmarks,
                        width,
                        height,
                    )
                    if det is not None:
                        detections.append(det)

                assignments = tracker.assign(
                    detections,
                    frame_index,
                )

                processed += 1

                if detections:
                    with_pose += 1

                frames_writer.writerow([
                    subject,
                    activity,
                    trial,
                    camera,
                    frame_index,
                    path.name,
                    stamp.isoformat(),
                    elapsed_ms,
                    "ok",
                    len(raw_poses),
                    len(detections),
                    label if label is not None else "",
                ])

                for det_idx, det in enumerate(detections):
                    track_id = assignments[det_idx]

                    poses_writer.writerow(
                        detection_to_row(
                            subject,
                            activity,
                            trial,
                            camera,
                            frame_index,
                            path,
                            stamp,
                            elapsed_ms,
                            label,
                            det,
                            track_id,
                        )
                    )

                    pose_rows += 1

                    update_track_stat(
                        track_stats[track_id],
                        frame_index,
                        stamp,
                        det,
                        label,
                    )

                    if make_preview:
                        draw_detection(
                            cv2,
                            frame,
                            det,
                            track_id,
                        )

                if make_preview:
                    if preview_writer is None:
                        preview_path = output_dir / "previews" / f"{sequence_name}.mp4"
                        preview_path.parent.mkdir(
                            parents=True,
                            exist_ok=True,
                        )

                        # FPS estimado desde timestamps reales.
                        if len(frames) >= 2:
                            duration_s = (
                                frames[-1][0] - frames[0][0]
                            ).total_seconds()
                            fps = (
                                (len(frames) - 1) / duration_s
                                if duration_s > 0
                                else 20.0
                            )
                        else:
                            fps = 20.0

                        fps = max(1.0, min(60.0, fps))

                        preview_writer = cv2.VideoWriter(
                            str(preview_path),
                            cv2.VideoWriter_fourcc(*"mp4v"),
                            fps,
                            (width, height),
                        )

                        if not preview_writer.isOpened():
                            raise RuntimeError(
                                f"No se pudo crear preview: {preview_path}"
                            )

                    fall_text = (
                        f"UPFall label={label} | frame context="
                        f"{'FALL' if label is not None and 1 <= label <= 5 else 'NO-FALL'}"
                        if label is not None
                        else "UPFall label=NO MATCH"
                    )

                    cv2.putText(
                        frame,
                        sequence_name,
                        (15, 28),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.65,
                        (255, 255, 255),
                        2,
                    )

                    cv2.putText(
                        frame,
                        fall_text,
                        (15, 56),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.60,
                        (255, 255, 255),
                        2,
                    )

                    cv2.putText(
                        frame,
                        f"Frame {frame_index + 1}/{len(frames)} | Poses {len(detections)}",
                        (15, 84),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.60,
                        (255, 255, 255),
                        2,
                    )

                    preview_writer.write(frame)

                if (
                    frame_index == 0
                    or (frame_index + 1) % 100 == 0
                    or frame_index + 1 == len(frames)
                ):
                    print(
                        f"      {frame_index + 1:>5}/{len(frames)} "
                        f"| poses={len(detections)} "
                        f"| tracks_creados={tracker.next_id - 1}"
                    )

    finally:
        if preview_writer is not None:
            preview_writer.release()

    track_rows = []

    for track_id in sorted(track_stats):
        stat = track_stats[track_id]

        first_center = stat["first_center"]
        last_center = stat["last_center"]

        net_displacement = (
            math.hypot(
                last_center[0] - first_center[0],
                last_center[1] - first_center[1],
            )
            if first_center is not None and last_center is not None
            else 0.0
        )

        labels_string = ";".join(
            f"{label}:{count}"
            for label, count in sorted(stat["labels"].items())
        )

        track_uid = (
            f"S{subject:02d}_A{activity:02d}_T{trial:02d}_"
            f"C{camera}_TR{track_id:03d}"
        )

        track_rows.append([
            subject,
            activity,
            trial,
            camera,
            track_id,
            track_uid,
            stat["frames"],
            stat["first_frame"],
            stat["last_frame"],
            stat["first_timestamp"],
            stat["last_timestamp"],
            stat["fall_context_frames"],
            labels_string,
            round(stat["path_length"], 6),
            round(net_displacement, 6),
            (
                round(stat["path_length"] / max(1, stat["frames"] - 1), 8)
            ),
            (
                round(statistics.mean(stat["bbox_heights"]), 6)
                if stat["bbox_heights"]
                else ""
            ),
            (
                round(statistics.mean(stat["torso_angles"]), 4)
                if stat["torso_angles"]
                else ""
            ),
        ])

    summary = {
        "sequence": sequence_name,
        "subject": subject,
        "activity": activity,
        "trial": trial,
        "camera": camera,
        "images_valid": len(frames),
        "ignored_bad_filename_count": len(ignored_files),
        "ignored_bad_filenames": ignored_files,
        "processed_frames": processed,
        "unreadable_frames": unreadable,
        "frames_with_pose": with_pose,
        "frames_without_pose": processed - with_pose,
        "pose_coverage_percent": (
            round(100 * with_pose / processed, 2)
            if processed
            else None
        ),
        "pose_rows": pose_rows,
        "tracks_created": len(track_stats),
        "missing_csv_label_frames": missing_csv_label,
        "mean_inference_ms": (
            round(statistics.mean(inference_times), 3)
            if inference_times
            else None
        ),
        "preview": str(preview_path) if preview_path else None,
    }

    return track_rows, summary


# ---------------------------------------------------------------------------
# SECUENCIAS PERSONALIZADAS
# ---------------------------------------------------------------------------

def parse_sequence_spec(value: str):
    """
    Acepta:
        5.2.1
        5,2,1
        S05_A02_T01
    """
    value = value.strip()

    match = re.fullmatch(
        r"S?(\d+)[._,-]?A?(\d+)[._,-]?T?(\d+)",
        value,
        flags=re.IGNORECASE,
    )

    if not match:
        raise argparse.ArgumentTypeError(
            f"Secuencia inválida: {value!r}. Usa por ejemplo 5.2.1"
        )

    subject, activity, trial = map(int, match.groups())

    if not (1 <= subject <= 17):
        raise argparse.ArgumentTypeError("Subject debe estar entre 1 y 17.")
    if not (1 <= activity <= 11):
        raise argparse.ArgumentTypeError("Activity debe estar entre 1 y 11.")
    if not (1 <= trial <= 3):
        raise argparse.ArgumentTypeError("Trial debe estar entre 1 y 3.")

    return (subject, activity, trial)


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="Crea dataset intermedio de poses/tracks para FallGuard."
    )

    parser.add_argument(
        "--dataset-root",
        type=Path,
        default=DEFAULT_DATASET_ROOT,
        help=f"Raíz de UP-Fall. Default: {DEFAULT_DATASET_ROOT}",
    )

    parser.add_argument(
        "--model",
        type=Path,
        default=DEFAULT_MODEL,
        help=f"Modelo MediaPipe. Default: {DEFAULT_MODEL}",
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help=f"Carpeta de resultados. Default: {DEFAULT_OUTPUT_ROOT}",
    )

    parser.add_argument(
        "--max-poses",
        type=int,
        default=10,
        help="Máximo de poses por frame. Default: 10",
    )

    parser.add_argument(
        "--full",
        action="store_true",
        help=(
            "Procesa las 90 combinaciones iniciales. "
            "NO usar todavía hasta validar el modo prueba."
        ),
    )

    parser.add_argument(
        "--no-preview",
        action="store_true",
        help="No genera videos MP4 de tracking.",
    )

    parser.add_argument(
        "--cameras",
        type=int,
        nargs="+",
        choices=[1, 2],
        default=[1, 2],
        help=(
            "Cámaras a procesar. Ejemplos: --cameras 1 "
            "o --cameras 1 2. Default: 1 2"
        ),
    )

    parser.add_argument(
        "--sequences",
        type=parse_sequence_spec,
        nargs="+",
        help=(
            "Procesa únicamente secuencias concretas. "
            "Ejemplo: --sequences 5.2.1 7.2.1"
        ),
    )

    return parser.parse_args()


def main():
    args = parse_args()

    dataset_root = args.dataset_root.resolve()
    model_path = args.model.resolve()
    output_root = args.output_root.resolve()

    if not dataset_root.is_dir():
        raise FileNotFoundError(
            f"No existe dataset root: {dataset_root}"
        )

    if not model_path.is_file():
        raise FileNotFoundError(
            f"No existe modelo MediaPipe: {model_path}"
        )

    if args.max_poses < 1:
        raise ValueError("--max-poses debe ser >= 1")

    cameras = tuple(dict.fromkeys(args.cameras))

    if args.sequences:
        sequences = list(dict.fromkeys(args.sequences))
        mode = "custom"
        make_preview = not args.no_preview
    elif args.full:
        sequences = [
            (subject, activity, trial)
            for subject in FULL_SUBJECTS
            for activity in FULL_ACTIVITIES
            for trial in FULL_TRIALS
        ]
        mode = "full_90"
        # Para full, por defecto NO hacemos previews.
        make_preview = False
    else:
        sequences = TEST_SEQUENCES
        mode = "test"
        make_preview = not args.no_preview

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = output_root / f"{mode}_{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=False)

    print()
    print("=" * 78)
    print("FALLGUARD - CREAR DATASET INTERMEDIO")
    print("=" * 78)
    print(f"Modo:          {mode}")
    print(f"Dataset:       {dataset_root}")
    print(f"Modelo:        {model_path}")
    print(f"Salida:        {output_dir}")
    print(f"Secuencias:    {len(sequences)}")
    print(f"Cámaras:       {', '.join(map(str, cameras))}")
    print(f"Max poses:     {args.max_poses}")
    print(f"Preview MP4:   {'SI' if make_preview else 'NO'}")
    print()
    print(
        "ATENCION: frame_fall_context es etiqueta temporal del FRAME, "
        "NO etiqueta final de cada persona."
    )
    print()

    import cv2
    import mediapipe as mp
    import numpy as np

    poses_path = output_dir / "poses_raw.csv"
    frames_path = output_dir / "frames_raw.csv"
    tracks_path = output_dir / "tracks_summary.csv"
    summary_path = output_dir / "resumen.json"

    frames_header = [
        "subject",
        "activity",
        "trial",
        "camera",
        "frame_index",
        "filename",
        "timestamp",
        "elapsed_ms",
        "status",
        "raw_poses",
        "usable_detections",
        "original_upfall_label",
    ]

    tracks_header = [
        "subject",
        "activity",
        "trial",
        "camera",
        "track_id",
        "track_uid",
        "frames_detected",
        "first_frame",
        "last_frame",
        "first_timestamp",
        "last_timestamp",
        "fall_context_frames",
        "label_counts",
        "path_length_normalized",
        "net_displacement_normalized",
        "mean_step_displacement",
        "mean_bbox_height",
        "mean_torso_angle_deg",
    ]

    all_track_rows = []
    sequence_summaries = []
    errors = []

    start_total = time.perf_counter()

    with poses_path.open(
        "w", newline="", encoding="utf-8"
    ) as poses_file, frames_path.open(
        "w", newline="", encoding="utf-8"
    ) as frames_file:

        poses_writer = csv.writer(poses_file)
        frames_writer = csv.writer(frames_file)

        poses_writer.writerow(pose_header())
        frames_writer.writerow(frames_header)

        total_cameras = len(sequences) * len(cameras)
        current_camera = 0

        for subject, activity, trial in sequences:
            trial_folder = (
                dataset_root / f"{subject}.{activity}.{trial}"
            )

            csv_path = (
                trial_folder
                / f"Subject{subject}Activity{activity}Trial{trial}.csv"
            )

            print()
            print("-" * 78)
            print(
                f"Trial S{subject:02d} A{activity:02d} T{trial:02d}"
            )
            print("-" * 78)

            try:
                csv_labels, csv_rows, duplicated = load_upfall_labels(
                    csv_path
                )
                print(
                    f"  CSV: {csv_rows} filas válidas "
                    f"| timestamps únicos={len(csv_labels)} "
                    f"| duplicados={duplicated}"
                )
            except Exception as exc:
                message = (
                    f"S{subject:02d} A{activity:02d} "
                    f"T{trial:02d} CSV: {exc}"
                )
                errors.append(message)
                print(f"  ERROR CSV: {exc}")
                continue

            for camera in cameras:
                current_camera += 1

                print()
                print(
                    f"  [{current_camera}/{total_cameras}] Camera{camera}"
                )

                try:
                    track_rows, camera_summary = process_camera(
                        mp=mp,
                        cv2=cv2,
                        np=np,
                        subject=subject,
                        activity=activity,
                        trial=trial,
                        camera=camera,
                        trial_folder=trial_folder,
                        csv_labels=csv_labels,
                        output_dir=output_dir,
                        poses_writer=poses_writer,
                        frames_writer=frames_writer,
                        max_poses=args.max_poses,
                        make_preview=make_preview,
                    )

                    all_track_rows.extend(track_rows)
                    sequence_summaries.append(camera_summary)

                    print(
                        f"    OK | frames={camera_summary['processed_frames']} "
                        f"| cobertura={camera_summary['pose_coverage_percent']}% "
                        f"| filas_pose={camera_summary['pose_rows']} "
                        f"| tracks={camera_summary['tracks_created']} "
                        f"| sin_label={camera_summary['missing_csv_label_frames']}"
                    )

                except Exception as exc:
                    message = (
                        f"S{subject:02d} A{activity:02d} T{trial:02d} "
                        f"C{camera}: {exc}"
                    )
                    errors.append(message)
                    print(f"    ERROR: {exc}")

    with tracks_path.open(
        "w", newline="", encoding="utf-8"
    ) as f:
        writer = csv.writer(f)
        writer.writerow(tracks_header)
        writer.writerows(all_track_rows)

    elapsed_total = time.perf_counter() - start_total

    final_summary = {
        "mode": mode,
        "created_at": datetime.now().isoformat(),
        "dataset_root": str(dataset_root),
        "model": str(model_path),
        "mediapipe_version": mp.__version__,
        "max_poses": args.max_poses,
        "cameras": list(cameras),
        "selected_sequences": [list(x) for x in sequences],
        "test_sequences": (
            [list(x) for x in TEST_SEQUENCES]
            if mode == "test"
            else None
        ),
        "sequence_camera_runs_expected": len(sequences) * len(cameras),
        "sequence_camera_runs_ok": len(sequence_summaries),
        "errors_count": len(errors),
        "errors": errors,
        "elapsed_total_seconds": round(elapsed_total, 3),
        "outputs": {
            "poses_raw_csv": str(poses_path),
            "frames_raw_csv": str(frames_path),
            "tracks_summary_csv": str(tracks_path),
            "preview_folder": (
                str(output_dir / "previews")
                if make_preview
                else None
            ),
        },
        "sequence_summaries": sequence_summaries,
        "notes": [
            "Este dataset es intermedio; todavía no es el dataset final de entrenamiento.",
            "frame_fall_context proviene de la etiqueta temporal UP-Fall del frame: 1-5=FALL; 6-11 y 20=NO-FALL/TRANSICION.",
            "frame_fall_context NO debe usarse todavía como etiqueta de cada persona en escenas multipersona.",
            "track_id proviene de un tracker geométrico simple y debe validarse visualmente antes de escalar.",
        ],
    }

    summary_path.write_text(
        json.dumps(
            final_summary,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print()
    print("=" * 78)
    print("FINALIZADO")
    print("=" * 78)
    print(
        f"Camera-runs OK: {len(sequence_summaries)}/{len(sequences) * len(cameras)}"
    )
    print(f"Errores:        {len(errors)}")
    print(f"Tracks totales: {len(all_track_rows)}")
    print(f"Tiempo total:   {elapsed_total:.1f} s")
    print()
    print(f"Poses:   {poses_path}")
    print(f"Frames:  {frames_path}")
    print(f"Tracks:  {tracks_path}")
    print(f"Resumen: {summary_path}")

    if make_preview:
        print(f"Previews: {output_dir / 'previews'}")

    if errors:
        print()
        print("ERRORES:")
        for error in errors:
            print(f" - {error}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("\nCancelado por el usuario.")
    except Exception as exc:
        raise SystemExit(f"\nError: {exc}")
