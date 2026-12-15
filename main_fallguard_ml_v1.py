"""
FallGuard - ML v1 + gestión de eventos + logging de pruebas reales

Flujo:
RTSP/OpenCV -> MediaPipe Pose -> persona principal -> ventana temporal 1.5 s
-> mismas 170 features usadas en entrenamiento -> Random Forest -> FALL / NO FALL

IMPORTANTE:
- Este primer paso de integración clasifica UNA PERSONA PRINCIPAL por frame.
- MediaPipe sigue detectando/dibujando múltiples personas.
- El modelo v1 fue entrenado con Camera1 de UP-Fall, donde el sujeto principal
  estaba aislado. La clasificación multipersona por track se integrará después.
- El threshold NO se ajusta aquí: se carga del bundle entrenado (0.48 en v1).
"""

from __future__ import annotations
from dotenv import load_dotenv

import os
import time
import math
import csv
from datetime import datetime
from collections import deque
from pathlib import Path

import cv2
import joblib
import mediapipe as mp
import numpy as np
import pandas as pd


# ============================================================
# RUTAS / CONFIGURACIÓN
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

POSE_MODEL_PATH = (
    BASE_DIR
    / "models"
    / "pose_landmarker_full.task"
)

CLASSIFIER_MODEL_PATH = (
    BASE_DIR
    / "modelos_fallguard"
    / "rf_20261004_113127"
    / "modelo_random_forest.joblib"
)

# Por seguridad, la URL RTSP ya no queda hardcodeada en el código.
# En PowerShell, antes de ejecutar:
#
#   $env:FALLGUARD_RTSP_URL="PEGA_ACA_TU_URL_RTSP_ACTUAL"
#   python main.py
#
RTSP_URL = os.getenv(
    "FALLGUARD_RTSP_URL",
    "",
).strip()

WINDOW_NAME = "FallGuard - ML v1 - Eventos"

# MediaPipe sigue pudiendo detectar varias personas.
MAX_POSES = 10

# Parámetros EXACTOS usados para construir el dataset ML v1.
WINDOW_MS = 1500
INFERENCE_STRIDE_MS = 250
MAX_INTERPOLATION_GAP = 5
MIN_VALID_RATIO = 0.80
MIN_VALID_FRAMES = 15

# UP-Fall Camera1 está aproximadamente en 20 FPS.
# Muestreamos las features aproximadamente cada 50 ms para reducir
# diferencias de frecuencia respecto del dataset de entrenamiento.
FEATURE_SAMPLE_INTERVAL_MS = 50

# Conservamos algo más que una ventana para simplificar el buffer.
BUFFER_KEEP_MS = 2500

# Selección de persona principal: si desaparece muchos frames,
# se pierde la referencia previa y se vuelve a seleccionar.
PRIMARY_RESET_AFTER_FRAMES = 10

# Solamente para visualización del último resultado.
RESULT_HOLD_SECONDS = 1.0


# ============================================================
# CAPA DE EVENTOS (NO MODIFICA EL RANDOM FOREST)
# ============================================================

# Para abrir un evento exigimos 2 inferencias positivas dentro
# de las últimas 3 inferencias. El modelo sigue usando threshold 0.48.
FALL_CONFIRM_POSITIVES = 2
FALL_CONFIRM_HISTORY = 3

# Una vez abierto un evento NO se genera otra alerta mientras siga activo.
# Se considera recuperación solamente si la persona vuelve a una postura
# claramente erguida y el modelo permanece con probabilidad baja.
RECOVERY_MIN_SECONDS = 2.0
RECOVERY_MAX_PROBABILITY = 0.30
RECOVERY_MIN_TORSO_ANGLE_DEG = 55.0

# Logging de pruebas reales. Se crea una carpeta nueva por sesión.
REALTIME_LOG_ROOT = BASE_DIR / "logs_fallguard_realtime"

# Etiquetas manuales para la batería de pruebas.
TEST_LABELS = {
    ord("0"): "NEUTRAL",
    ord("1"): "FALL_SIMULATED",
    ord("2"): "LIE_DOWN_SLOW",
    ord("3"): "SIT",
    ord("4"): "CROUCH",
    ord("5"): "STAND_UP",
}


# ============================================================
# FEATURES: DEBEN COINCIDIR CON EL ENTRENAMIENTO
# ============================================================

SIGNALS = [
    "center_x",
    "center_y",
    "bbox_width",
    "bbox_height",
    "bbox_aspect_ratio_width_height",
    "torso_angle_deg",
    "torso_min_visibility",
    "mean_landmark_visibility",
    "torso_scale",
    "nose_rel_x",
    "nose_rel_y",
    "shoulder_rel_x",
    "shoulder_rel_y",
    "knee_rel_x",
    "knee_rel_y",
    "ankle_rel_x",
    "ankle_rel_y",
]

STATS = [
    "mean",
    "std",
    "min",
    "max",
    "start",
    "end",
    "delta",
    "range",
    "slope",
    "max_abs_velocity",
]

EXPECTED_FEATURE_NAMES = [
    f"f_{signal}_{stat}"
    for signal in SIGNALS
    for stat in STATS
]


# ============================================================
# MEDIAPIPE
# ============================================================

BaseOptions = mp.tasks.BaseOptions
PoseLandmarker = mp.tasks.vision.PoseLandmarker
PoseLandmarkerOptions = mp.tasks.vision.PoseLandmarkerOptions
VisionRunningMode = mp.tasks.vision.RunningMode


POSE_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3),
    (0, 4), (4, 5), (5, 6),

    (9, 10),

    (11, 12),

    (11, 13), (13, 15),
    (12, 14), (14, 16),

    (11, 23),
    (12, 24),
    (23, 24),

    (23, 25), (25, 27),
    (24, 26), (26, 28),

    (27, 29), (29, 31),
    (28, 30), (30, 32),
]


# ============================================================
# UTILIDADES DE LANDMARKS
# ============================================================

def safe_visibility(landmark) -> float:
    try:
        return float(landmark.visibility)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def mean_xy(
    landmarks,
    indexes,
    min_visibility=0.20,
):
    """
    Replica la función usada durante la extracción de UP-Fall.
    """
    points = []

    for idx in indexes:
        lm = landmarks[idx]

        if safe_visibility(lm) >= min_visibility:
            points.append(
                (
                    float(lm.x),
                    float(lm.y),
                )
            )

    if not points:
        return None

    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def pose_bbox(
    landmarks,
    min_visibility=0.20,
):
    """
    Bounding box normalizado de landmarks visibles.
    Replica la extracción usada para entrenar el modelo.
    """
    points = [
        (
            float(lm.x),
            float(lm.y),
        )
        for lm in landmarks
        if safe_visibility(lm) >= min_visibility
    ]

    if not points:
        return None

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]

    x1 = min(xs)
    x2 = max(xs)
    y1 = min(ys)
    y2 = max(ys)

    return {
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "width": max(0.0, x2 - x1),
        "height": max(0.0, y2 - y1),
        "center_x": (x1 + x2) / 2.0,
        "center_y": (y1 + y2) / 2.0,
    }


def pose_center(landmarks):
    """
    Centro representativo usado en dataset:
      1) caderas
      2) hombros
      3) bounding box visible
    """
    hips = mean_xy(
        landmarks,
        [23, 24],
    )

    if hips is not None:
        return hips, "hips"

    shoulders = mean_xy(
        landmarks,
        [11, 12],
    )

    if shoulders is not None:
        return shoulders, "shoulders"

    bbox = pose_bbox(
        landmarks
    )

    if bbox is not None:
        return (
            (
                bbox["center_x"],
                bbox["center_y"],
            ),
            "bbox",
        )

    return None, "none"


def torso_angle(
    landmarks,
    width: int,
    height: int,
):
    """
    Ángulo 2D respecto de la horizontal CORREGIDO por tamaño real
    del frame.

    90° ~= torso vertical en la proyección
     0° ~= torso horizontal
    """
    shoulders = mean_xy(
        landmarks,
        [11, 12],
        min_visibility=0.0,
    )

    hips = mean_xy(
        landmarks,
        [23, 24],
        min_visibility=0.0,
    )

    if shoulders is None or hips is None:
        return np.nan

    sx, sy = shoulders
    hx, hy = hips

    dx = (sx - hx) * width
    dy = (sy - hy) * height

    if math.hypot(dx, dy) <= 1e-6:
        return np.nan

    return math.degrees(
        math.atan2(
            abs(dy),
            abs(dx),
        )
    )


def torso_min_visibility(
    landmarks,
):
    return min(
        safe_visibility(
            landmarks[i]
        )
        for i in (
            11,
            12,
            23,
            24,
        )
    )


def pose_quality(
    raw_pose: dict,
):
    """
    Misma idea usada al preparar Camera1:
    visibilidad media + pequeña preferencia por la pose corporal mayor.
    """
    visibilities = [
        raw_pose[
            f"lm{i:02d}_visibility"
        ]
        for i in range(33)
    ]

    visibility = float(
        np.mean(
            visibilities
        )
    )

    area = max(
        0.0,
        float(
            raw_pose["bbox_width"]
        )
        * float(
            raw_pose["bbox_height"]
        ),
    )

    return (
        visibility
        + 0.25
        * math.sqrt(area)
    )


# ============================================================
# CONVERSIÓN DE POSE A FILA RAW
# ============================================================

def raw_pose_from_landmarks(
    landmarks,
    pose_index: int,
    width: int,
    height: int,
):
    center, center_source = (
        pose_center(
            landmarks
        )
    )

    bbox = pose_bbox(
        landmarks
    )

    if (
        center is None
        or bbox is None
    ):
        return None

    bbox_height = float(
        bbox["height"]
    )

    if bbox_height > 1e-8:
        aspect = (
            float(
                bbox["width"]
            )
            / bbox_height
        )
    else:
        aspect = np.nan

    row = {
        "pose_index_frame": int(
            pose_index
        ),
        "center_x": float(
            center[0]
        ),
        "center_y": float(
            center[1]
        ),
        "center_source": (
            center_source
        ),
        "bbox_width": float(
            bbox["width"]
        ),
        "bbox_height": (
            bbox_height
        ),
        "bbox_aspect_ratio_width_height": (
            aspect
        ),
        "torso_angle_deg": (
            torso_angle(
                landmarks,
                width,
                height,
            )
        ),
        "torso_min_visibility": (
            torso_min_visibility(
                landmarks
            )
        ),
    }

    for i, lm in enumerate(
        landmarks
    ):
        row[
            f"lm{i:02d}_x"
        ] = float(lm.x)

        row[
            f"lm{i:02d}_y"
        ] = float(lm.y)

        row[
            f"lm{i:02d}_visibility"
        ] = safe_visibility(
            lm
        )

    return row


# ============================================================
# PERSONA PRINCIPAL
# ============================================================

class PrimaryPoseSelector:
    """
    Replica la lógica usada para seleccionar la pose principal
    en Camera1 durante la preparación del dataset.

    NO es todavía tracking multipersona de producción.
    """

    def __init__(
        self,
        reset_after_frames=PRIMARY_RESET_AFTER_FRAMES,
    ):
        self.reset_after_frames = (
            reset_after_frames
        )

        self.previous_center = None
        self.previous_bbox_h = None
        self.previous_frame = None

    def select(
        self,
        candidates: list[dict],
        frame_index: int,
    ):
        if not candidates:

            if (
                self.previous_frame
                is not None
                and (
                    frame_index
                    - self.previous_frame
                )
                > self.reset_after_frames
            ):
                self.previous_center = None
                self.previous_bbox_h = None

            return None

        if len(candidates) == 1:
            chosen = candidates[0]

        elif self.previous_center is None:
            chosen = max(
                candidates,
                key=pose_quality,
            )

        else:
            best_score = None
            chosen = None

            for candidate in candidates:
                cx = float(
                    candidate[
                        "center_x"
                    ]
                )

                cy = float(
                    candidate[
                        "center_y"
                    ]
                )

                distance = math.hypot(
                    cx
                    - self.previous_center[0],
                    cy
                    - self.previous_center[1],
                )

                bbox_h = max(
                    float(
                        candidate[
                            "bbox_height"
                        ]
                    ),
                    1e-5,
                )

                scale_penalty = 0.0

                if self.previous_bbox_h:
                    scale_penalty = abs(
                        math.log(
                            bbox_h
                            / self.previous_bbox_h
                        )
                    )

                quality = (
                    pose_quality(
                        candidate
                    )
                )

                score = (
                    4.0 * distance
                    + 0.25
                    * scale_penalty
                    - 0.30
                    * quality
                )

                if (
                    best_score is None
                    or score
                    < best_score
                ):
                    best_score = score
                    chosen = candidate

        self.previous_center = (
            float(
                chosen["center_x"]
            ),
            float(
                chosen["center_y"]
            ),
        )

        self.previous_bbox_h = float(
            chosen["bbox_height"]
        )

        self.previous_frame = int(
            frame_index
        )

        return chosen



# ============================================================
# GESTIÓN DE EVENTOS
# ============================================================

class FallEventManager:
    """
    Convierte inferencias FALL/NO FALL en eventos únicos.

    Estados:
      NORMAL
      ACTIVE
      RECOVERY_PENDING

    Mientras el evento está activo, nuevas predicciones FALL pertenecen
    al mismo evento y NO generan una segunda alerta.
    """

    def __init__(self, threshold: float):
        self.threshold = float(threshold)
        self.recent_positive = deque(maxlen=FALL_CONFIRM_HISTORY)
        self.state = "NORMAL"
        self.event_id = 0
        self.event_started_monotonic = None
        self.event_started_timestamp_ms = None
        self.recovery_since = None

    @property
    def is_active(self):
        return self.state in {"ACTIVE", "RECOVERY_PENDING"}

    def elapsed_seconds(self, now_monotonic):
        if not self.is_active or self.event_started_monotonic is None:
            return 0.0
        return max(0.0, now_monotonic - self.event_started_monotonic)

    def update(self, probability, selected_pose, now_monotonic, timestamp_ms):
        result = {
            "opened": False,
            "closed": False,
            "raw_positive": False,
            "state": self.state,
            "event_id": self.event_id if self.is_active else None,
            "elapsed_seconds": self.elapsed_seconds(now_monotonic),
            "torso_angle_deg": None,
        }

        if probability is None:
            return result

        raw_positive = float(probability) >= self.threshold
        result["raw_positive"] = bool(raw_positive)

        torso_angle_value = None
        if selected_pose is not None:
            value = selected_pose.get("torso_angle_deg")
            if value is not None and np.isfinite(value):
                torso_angle_value = float(value)

        result["torso_angle_deg"] = torso_angle_value

        if self.state == "NORMAL":
            self.recent_positive.append(1 if raw_positive else 0)
            confirmed = (
                raw_positive
                and len(self.recent_positive) >= FALL_CONFIRM_POSITIVES
                and sum(self.recent_positive) >= FALL_CONFIRM_POSITIVES
            )

            if confirmed:
                self.event_id += 1
                self.state = "ACTIVE"
                self.event_started_monotonic = now_monotonic
                self.event_started_timestamp_ms = int(timestamp_ms)
                self.recovery_since = None
                self.recent_positive.clear()
                result["opened"] = True

        else:
            recovery_condition = (
                not raw_positive
                and float(probability) <= RECOVERY_MAX_PROBABILITY
                and torso_angle_value is not None
                and torso_angle_value >= RECOVERY_MIN_TORSO_ANGLE_DEG
            )

            if recovery_condition:
                if self.recovery_since is None:
                    self.recovery_since = now_monotonic
                    self.state = "RECOVERY_PENDING"
                elif now_monotonic - self.recovery_since >= RECOVERY_MIN_SECONDS:
                    old_event_id = self.event_id
                    self.state = "NORMAL"
                    self.recovery_since = None
                    self.event_started_monotonic = None
                    self.event_started_timestamp_ms = None
                    self.recent_positive.clear()
                    result["closed"] = True
                    result["closed_event_id"] = old_event_id
            else:
                self.recovery_since = None
                self.state = "ACTIVE"

        result["state"] = self.state
        result["event_id"] = self.event_id if self.is_active else None
        result["elapsed_seconds"] = self.elapsed_seconds(now_monotonic)
        return result


# ============================================================
# ETIQUETADO MANUAL Y LOGGING DE PRUEBAS REALES
# ============================================================

class TestLabeler:
    def __init__(self):
        self.label = "NEUTRAL"
        self.trial_id = 0

    def handle_key(self, key):
        if key not in TEST_LABELS:
            return False
        new_label = TEST_LABELS[key]
        if new_label == "NEUTRAL":
            self.label = "NEUTRAL"
        else:
            self.trial_id += 1
            self.label = new_label
        return True


class RealtimeLogger:
    def __init__(self):
        session_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.folder = REALTIME_LOG_ROOT / f"session_{session_stamp}"
        self.folder.mkdir(parents=True, exist_ok=False)

        self.inference_path = self.folder / "inferencias_realtime.csv"
        self.events_path = self.folder / "eventos_realtime.csv"

        self.inference_file = self.inference_path.open(
            "w", newline="", encoding="utf-8"
        )
        self.events_file = self.events_path.open(
            "w", newline="", encoding="utf-8"
        )

        self.inference_fields = [
            "wall_time", "timestamp_ms", "test_label", "trial_id",
            "detected_people", "prob_fall", "raw_fall", "event_state",
            "event_id", "event_elapsed_seconds", "torso_angle_deg",
            "bbox_width", "bbox_height", "bbox_aspect_ratio_width_height",
            "pose_valid_ratio",
        ]

        self.event_fields = [
            "wall_time", "timestamp_ms", "action", "event_id",
            "test_label", "trial_id", "prob_fall", "torso_angle_deg",
        ]

        self.inference_writer = csv.DictWriter(
            self.inference_file, fieldnames=self.inference_fields
        )
        self.event_writer = csv.DictWriter(
            self.events_file, fieldnames=self.event_fields
        )
        self.inference_writer.writeheader()
        self.event_writer.writeheader()

    def log_inference(
        self, timestamp_ms, test_label, trial_id, detected_people, probability,
        event_result, selected_pose, ml_info
    ):
        if probability is None:
            return

        selected_pose = selected_pose or {}
        self.inference_writer.writerow({
            "wall_time": datetime.now().isoformat(),
            "timestamp_ms": int(timestamp_ms),
            "test_label": test_label,
            "trial_id": int(trial_id),
            "detected_people": int(detected_people),
            "prob_fall": float(probability),
            "raw_fall": int(event_result["raw_positive"]),
            "event_state": event_result["state"],
            "event_id": event_result.get("event_id"),
            "event_elapsed_seconds": float(event_result.get("elapsed_seconds", 0.0)),
            "torso_angle_deg": selected_pose.get("torso_angle_deg"),
            "bbox_width": selected_pose.get("bbox_width"),
            "bbox_height": selected_pose.get("bbox_height"),
            "bbox_aspect_ratio_width_height": selected_pose.get("bbox_aspect_ratio_width_height"),
            "pose_valid_ratio": float(ml_info.get("valid_ratio", 0.0)),
        })
        self.inference_file.flush()

    def log_event(
        self, action, timestamp_ms, event_id, test_label, trial_id,
        probability, torso_angle_deg
    ):
        self.event_writer.writerow({
            "wall_time": datetime.now().isoformat(),
            "timestamp_ms": int(timestamp_ms),
            "action": action,
            "event_id": event_id,
            "test_label": test_label,
            "trial_id": int(trial_id),
            "prob_fall": probability,
            "torso_angle_deg": torso_angle_deg,
        })
        self.events_file.flush()

    def close(self):
        try:
            self.inference_file.close()
        finally:
            self.events_file.close()


# ============================================================
# BUFFER TEMPORAL
# ============================================================

def empty_sample(
    timestamp_ms: int,
):
    row = {
        "elapsed_ms": int(
            timestamp_ms
        ),
        "pose_source": "missing",
    }

    # Columnas que después se interpolan.
    for column in [
        "center_x",
        "center_y",
        "bbox_width",
        "bbox_height",
        "bbox_aspect_ratio_width_height",
        "torso_angle_deg",
        "torso_min_visibility",
    ]:
        row[column] = np.nan

    for i in range(33):
        row[
            f"lm{i:02d}_x"
        ] = np.nan

        row[
            f"lm{i:02d}_y"
        ] = np.nan

        row[
            f"lm{i:02d}_visibility"
        ] = np.nan

    return row


def make_sample(
    timestamp_ms: int,
    selected_pose: dict | None,
):
    row = empty_sample(
        timestamp_ms
    )

    if selected_pose is None:
        return row

    for key, value in (
        selected_pose.items()
    ):
        if key in row:
            row[key] = value

    row["pose_source"] = (
        "detected"
    )

    return row


def interpolate_and_derive(
    frame_window: pd.DataFrame,
):
    """
    Reproduce el preprocesamiento usado en preparar_dataset_fallguard.py:
    - interpolación lineal de huecos cortos (<=5)
    - derivación de puntos corporales
    - normalización respecto de cadera + largo del torso
    """
    df = frame_window.copy()

    original_detected = (
        df["pose_source"]
        == "detected"
    )

    numeric_pose_cols = [
        column
        for column
        in df.columns
        if (
            column
            not in {
                "elapsed_ms",
                "pose_source",
            }
        )
    ]

    df[
        numeric_pose_cols
    ] = (
        df[
            numeric_pose_cols
        ]
        .apply(
            pd.to_numeric,
            errors="coerce",
        )
        .interpolate(
            method="linear",
            limit=MAX_INTERPOLATION_GAP,
            limit_area="inside",
        )
    )

    now_valid = (
        df["center_x"]
        .notna()
    )

    interpolated = (
        ~original_detected
        & now_valid
    )

    df.loc[
        interpolated,
        "pose_source",
    ] = "interpolated"

    df.loc[
        ~now_valid,
        "pose_source",
    ] = "missing"

    # Midpoints: igual que en preparación del dataset.
    df["shoulder_x"] = (
        df["lm11_x"]
        + df["lm12_x"]
    ) / 2.0

    df["shoulder_y"] = (
        df["lm11_y"]
        + df["lm12_y"]
    ) / 2.0

    df["hip_x"] = (
        df["lm23_x"]
        + df["lm24_x"]
    ) / 2.0

    df["hip_y"] = (
        df["lm23_y"]
        + df["lm24_y"]
    ) / 2.0

    df["knee_x"] = (
        df["lm25_x"]
        + df["lm26_x"]
    ) / 2.0

    df["knee_y"] = (
        df["lm25_y"]
        + df["lm26_y"]
    ) / 2.0

    df["ankle_x"] = (
        df["lm27_x"]
        + df["lm28_x"]
    ) / 2.0

    df["ankle_y"] = (
        df["lm27_y"]
        + df["lm28_y"]
    ) / 2.0

    df["nose_x"] = (
        df["lm00_x"]
    )

    df["nose_y"] = (
        df["lm00_y"]
    )

    dx = (
        df["shoulder_x"]
        - df["hip_x"]
    )

    dy = (
        df["shoulder_y"]
        - df["hip_y"]
    )

    df["torso_scale"] = np.sqrt(
        dx * dx
        + dy * dy
    )

    df.loc[
        df["torso_scale"]
        < 0.01,
        "torso_scale",
    ] = np.nan

    visibility_cols = [
        f"lm{i:02d}_visibility"
        for i in range(33)
    ]

    df[
        "mean_landmark_visibility"
    ] = (
        df[
            visibility_cols
        ]
        .mean(
            axis=1
        )
    )

    for name in [
        "nose",
        "shoulder",
        "knee",
        "ankle",
    ]:
        df[
            f"{name}_rel_x"
        ] = (
            df[
                f"{name}_x"
            ]
            - df["hip_x"]
        ) / df["torso_scale"]

        df[
            f"{name}_rel_y"
        ] = (
            df[
                f"{name}_y"
            ]
            - df["hip_y"]
        ) / df["torso_scale"]

    return df


def signal_features(
    values: np.ndarray,
    times_seconds: np.ndarray,
):
    """
    Exactamente las 10 estadísticas usadas en ventanas.csv.
    """
    mask = (
        np.isfinite(values)
        & np.isfinite(
            times_seconds
        )
    )

    values = values[mask]
    times_seconds = (
        times_seconds[mask]
    )

    if len(values) == 0:
        return None

    result = {
        "mean": float(
            np.mean(values)
        ),
        "std": float(
            np.std(values)
        ),
        "min": float(
            np.min(values)
        ),
        "max": float(
            np.max(values)
        ),
        "start": float(
            values[0]
        ),
        "end": float(
            values[-1]
        ),
        "delta": float(
            values[-1]
            - values[0]
        ),
        "range": float(
            np.max(values)
            - np.min(values)
        ),
    }

    if (
        len(values) >= 2
        and (
            times_seconds[-1]
            > times_seconds[0]
        )
    ):
        centered_t = (
            times_seconds
            - times_seconds[0]
        )

        result["slope"] = float(
            np.polyfit(
                centered_t,
                values,
                1,
            )[0]
        )

        dt = np.diff(
            times_seconds
        )

        dv = np.diff(
            values
        )

        valid_velocity = (
            dt > 1e-6
        )

        if valid_velocity.any():
            velocity = (
                dv[
                    valid_velocity
                ]
                / dt[
                    valid_velocity
                ]
            )

            result[
                "max_abs_velocity"
            ] = float(
                np.max(
                    np.abs(
                        velocity
                    )
                )
            )
        else:
            result[
                "max_abs_velocity"
            ] = np.nan

    else:
        result["slope"] = np.nan
        result[
            "max_abs_velocity"
        ] = np.nan

    return result


def build_ml_features(
    samples: deque,
    current_timestamp_ms: int,
):
    """
    Construye las 170 features para los últimos 1.5 s.

    Devuelve:
        feature_dict | None,
        info_dict
    """
    start_ms = (
        current_timestamp_ms
        - WINDOW_MS
    )

    window_rows = [
        row
        for row in samples
        if (
            row["elapsed_ms"]
            >= start_ms
            and row["elapsed_ms"]
            <= current_timestamp_ms
        )
    ]

    info = {
        "total_frames": len(
            window_rows
        ),
        "valid_frames": 0,
        "valid_ratio": 0.0,
        "coverage_ms": 0,
        "reason": "",
    }

    if (
        len(window_rows)
        < MIN_VALID_FRAMES
    ):
        info["reason"] = (
            "pocos frames"
        )
        return None, info

    coverage_ms = (
        window_rows[-1][
            "elapsed_ms"
        ]
        - window_rows[0][
            "elapsed_ms"
        ]
    )

    info["coverage_ms"] = int(
        coverage_ms
    )

    # Queremos que la ventana ya cubra aproximadamente 1.5 s.
    if coverage_ms < 1400:
        info["reason"] = (
            "calentando ventana"
        )
        return None, info

    df = pd.DataFrame(
        window_rows
    )

    df = interpolate_and_derive(
        df
    )

    valid = (
        df["pose_source"]
        != "missing"
    )

    valid_frames = int(
        valid.sum()
    )

    valid_ratio = float(
        valid.mean()
    )

    info[
        "valid_frames"
    ] = valid_frames

    info[
        "valid_ratio"
    ] = valid_ratio

    if (
        valid_ratio
        < MIN_VALID_RATIO
        or valid_frames
        < MIN_VALID_FRAMES
    ):
        info["reason"] = (
            "pose insuficiente"
        )
        return None, info

    usable = (
        df[
            valid
        ]
        .copy()
    )

    times_seconds = (
        pd.to_numeric(
            usable[
                "elapsed_ms"
            ],
            errors="coerce",
        )
        .to_numpy(
            dtype=float
        )
        / 1000.0
    )

    features = {}

    for signal in SIGNALS:
        values = (
            pd.to_numeric(
                usable[
                    signal
                ],
                errors="coerce",
            )
            .to_numpy(
                dtype=float
            )
        )

        stats = signal_features(
            values,
            times_seconds,
        )

        if stats is None:
            info["reason"] = (
                f"signal invalida: "
                f"{signal}"
            )
            return None, info

        for stat_name, value in (
            stats.items()
        ):
            features[
                f"f_{signal}_{stat_name}"
            ] = value

    # El modelo v1 no fue entrenado con NaN/inf.
    values = np.array(
        [
            features[name]
            for name
            in EXPECTED_FEATURE_NAMES
        ],
        dtype=float,
    )

    if not np.isfinite(
        values
    ).all():
        info["reason"] = (
            "feature no finita"
        )
        return None, info

    info["reason"] = "ok"

    return features, info


# ============================================================
# DIBUJO
# ============================================================

def draw_pose(
    frame,
    landmarks,
    pose_index,
    width,
    height,
    is_primary=False,
    probability=None,
):
    if is_primary:
        line_color = (
            0,
            255,
            0,
        )

        point_color = (
            0,
            0,
            255,
        )
    else:
        line_color = (
            180,
            180,
            180,
        )

        point_color = (
            120,
            120,
            120,
        )

    for (
        start_idx,
        end_idx,
    ) in POSE_CONNECTIONS:
        start_landmark = (
            landmarks[
                start_idx
            ]
        )

        end_landmark = (
            landmarks[
                end_idx
            ]
        )

        x1 = int(
            start_landmark.x
            * width
        )

        y1 = int(
            start_landmark.y
            * height
        )

        x2 = int(
            end_landmark.x
            * width
        )

        y2 = int(
            end_landmark.y
            * height
        )

        cv2.line(
            frame,
            (x1, y1),
            (x2, y2),
            line_color,
            2,
        )

    for landmark in landmarks:
        x = int(
            landmark.x
            * width
        )

        y = int(
            landmark.y
            * height
        )

        cv2.circle(
            frame,
            (x, y),
            3,
            point_color,
            -1,
        )

    hips = mean_xy(
        landmarks,
        [23, 24],
        min_visibility=0.0,
    )

    if hips is None:
        return

    hip_x, hip_y = hips

    hip_pixel_x = int(
        hip_x * width
    )

    hip_pixel_y = int(
        hip_y * height
    )

    angle = torso_angle(
        landmarks,
        width,
        height,
    )

    if is_primary:
        label = (
            f"PRINCIPAL "
            f"(Pose {pose_index + 1})"
        )
    else:
        label = (
            f"Pose {pose_index + 1}"
        )

    cv2.putText(
        frame,
        label,
        (
            hip_pixel_x - 70,
            hip_pixel_y - 35,
        ),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (
            255,
            255,
            255,
        ),
        2,
    )

    if np.isfinite(angle):
        cv2.putText(
            frame,
            f"{angle:.1f} deg",
            (
                hip_pixel_x - 70,
                hip_pixel_y - 12,
            ),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.50,
            (
                255,
                255,
                255,
            ),
            2,
        )

    if (
        is_primary
        and probability
        is not None
    ):
        cv2.putText(
            frame,
            f"P(FALL)={probability:.3f}",
            (
                hip_pixel_x - 70,
                hip_pixel_y + 14,
            ),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.50,
            (
                255,
                255,
                255,
            ),
            2,
        )


def draw_status_panel(
    frame,
    detected_people,
    threshold,
    probability,
    event_result,
    ml_info,
    fps,
    test_label,
    trial_id,
):
    x = 25
    y = 35
    line_h = 29

    cv2.putText(
        frame, f"Personas detectadas: {detected_people}", (x, y),
        cv2.FONT_HERSHEY_SIMPLEX, 0.72, (255, 255, 255), 2,
    )

    y += line_h
    cv2.putText(
        frame, f"ML v1 | threshold: {threshold:.2f}", (x, y),
        cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 2,
    )

    y += line_h
    valid_ratio = float(ml_info.get("valid_ratio", 0.0))
    coverage_ms = int(ml_info.get("coverage_ms", 0))
    cv2.putText(
        frame,
        f"Ventana: {coverage_ms / 1000.0:.2f}s | pose valida: {valid_ratio * 100:.0f}%",
        (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.57, (255, 255, 255), 2,
    )

    y += line_h
    if probability is None:
        reason = ml_info.get("reason", "sin datos")
        cv2.putText(
            frame, f"ML: {reason.upper()}", (x, y),
            cv2.FONT_HERSHEY_SIMPLEX, 0.62, (0, 255, 255), 2,
        )
    else:
        raw_positive = bool(event_result.get("raw_positive", False))
        raw_text = "FALL" if raw_positive else "NORMAL"
        raw_color = (0, 0, 255) if raw_positive else (0, 255, 0)
        cv2.putText(
            frame, f"ML RAW: {raw_text} | P={probability:.3f}", (x, y),
            cv2.FONT_HERSHEY_SIMPLEX, 0.65, raw_color, 2,
        )

    y += line_h
    state = event_result.get("state", "NORMAL")
    event_id = event_result.get("event_id")
    elapsed = float(event_result.get("elapsed_seconds", 0.0))

    if state == "NORMAL":
        event_text = "EVENTO: SIN CAIDA ACTIVA"
        event_color = (0, 255, 0)
    elif state == "RECOVERY_PENDING":
        event_text = f"EVENTO #{event_id}: RECUPERACION... {elapsed:.1f}s"
        event_color = (0, 255, 255)
    else:
        event_text = f"EVENTO #{event_id}: CAIDA ACTIVA {elapsed:.1f}s"
        event_color = (0, 0, 255)
        h, w = frame.shape[:2]
        cv2.rectangle(frame, (4, 4), (w - 5, h - 5), (0, 0, 255), 5)

    cv2.putText(
        frame, event_text, (x, y), cv2.FONT_HERSHEY_SIMPLEX,
        0.64, event_color, 2,
    )

    y += line_h
    cv2.putText(
        frame, f"PRUEBA: {test_label} | trial #{trial_id}", (x, y),
        cv2.FONT_HERSHEY_SIMPLEX, 0.53, (255, 255, 0), 2,
    )

    y += line_h
    cv2.putText(
        frame, f"FPS procesamiento: {fps:.1f}", (x, y),
        cv2.FONT_HERSHEY_SIMPLEX, 0.50, (255, 255, 255), 1,
    )

    cv2.putText(
        frame,
        "Teclas: 0 neutral | 1 caida | 2 acostarse | 3 sentarse | 4 agacharse | 5 levantarse | Q salir",
        (25, frame.shape[0] - 12), cv2.FONT_HERSHEY_SIMPLEX,
        0.39, (255, 255, 255), 1,
    )


# ============================================================
# CARGA DEL MODELO ML
# ============================================================

def load_classifier_bundle():
    if not (
        CLASSIFIER_MODEL_PATH
        .is_file()
    ):
        raise FileNotFoundError(
            "No encontré el modelo ML en:\n"
            f"{CLASSIFIER_MODEL_PATH}"
        )

    bundle = joblib.load(
        CLASSIFIER_MODEL_PATH
    )

    if not isinstance(
        bundle,
        dict,
    ):
        raise RuntimeError(
            "El archivo del clasificador "
            "no tiene el formato esperado."
        )

    required = {
        "model",
        "feature_columns",
        "threshold",
    }

    missing = (
        required
        - set(
            bundle.keys()
        )
    )

    if missing:
        raise RuntimeError(
            "Al bundle ML le faltan: "
            f"{sorted(missing)}"
        )

    feature_columns = list(
        bundle[
            "feature_columns"
        ]
    )

    if len(
        feature_columns
    ) != 170:
        raise RuntimeError(
            "El modelo no tiene 170 "
            "features como la v1 esperada."
        )

    expected_set = set(
        EXPECTED_FEATURE_NAMES
    )

    model_set = set(
        feature_columns
    )

    if (
        expected_set
        != model_set
    ):
        missing_in_live = sorted(
            model_set
            - expected_set
        )

        extra_in_live = sorted(
            expected_set
            - model_set
        )

        raise RuntimeError(
            "Las features de tiempo real "
            "no coinciden con el modelo.\n"
            f"Faltan: {missing_in_live[:10]}\n"
            f"Sobran: {extra_in_live[:10]}"
        )

    return (
        bundle["model"],
        feature_columns,
        float(
            bundle[
                "threshold"
            ]
        ),
    )


# ============================================================
# MAIN
# ============================================================

def main():
    if not RTSP_URL:
        raise RuntimeError(
            "\nFalta FALLGUARD_RTSP_URL.\n"
            "Definila en el archivo .env de la raíz del proyecto:\n"
            "FALLGUARD_RTSP_URL=rtsp://...\n"
            "y después ejecutá nuevamente el programa."
        )

    if not (
        POSE_MODEL_PATH
        .is_file()
    ):
        raise FileNotFoundError(
            "No encontré Pose Landmarker en:\n"
            f"{POSE_MODEL_PATH}"
        )

    (
        classifier,
        feature_columns,
        threshold,
    ) = load_classifier_bundle()

    options = (
        PoseLandmarkerOptions(
            base_options=BaseOptions(
                model_asset_path=str(
                    POSE_MODEL_PATH
                )
            ),
            running_mode=(
                VisionRunningMode.VIDEO
            ),
            num_poses=MAX_POSES,
            min_pose_detection_confidence=0.5,
            min_pose_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
    )

    landmarker = (
        PoseLandmarker
        .create_from_options(
            options
        )
    )

    cap = cv2.VideoCapture(
        RTSP_URL
    )

    if not cap.isOpened():
        landmarker.close()

        raise RuntimeError(
            "No se pudo abrir "
            "el stream RTSP."
        )

    print(
        "Stream RTSP conectado correctamente."
    )

    print(
        "Pose Landmarker inicializado correctamente."
    )

    print(
        "Random Forest v1 cargado correctamente."
    )

    print(
        f"Features ML: {len(feature_columns)}"
    )

    print(
        f"Threshold fijo: {threshold:.2f}"
    )

    print(
        "Modo inicial: clasificación de "
        "PERSONA PRINCIPAL."
    )

    cv2.namedWindow(
        WINDOW_NAME,
        cv2.WINDOW_NORMAL,
    )

    cv2.resizeWindow(
        WINDOW_NAME,
        960,
        540,
    )

    selector = (
        PrimaryPoseSelector()
    )

    feature_buffer = deque()

    frame_index = 0

    start_monotonic = (
        time.monotonic()
    )

    last_mp_timestamp_ms = -1
    last_feature_sample_ms = None
    last_inference_ms = None

    last_probability = None
    last_prediction = False

    last_ml_info = {
        "valid_ratio": 0.0,
        "coverage_ms": 0,
        "reason": (
            "calentando"
        ),
    }

    event_manager = FallEventManager(
        threshold=threshold
    )

    event_result = {
        "opened": False,
        "closed": False,
        "raw_positive": False,
        "state": "NORMAL",
        "event_id": None,
        "elapsed_seconds": 0.0,
        "torso_angle_deg": None,
    }

    test_labeler = TestLabeler()
    realtime_logger = RealtimeLogger()

    print(
        f"Logs de esta sesión: "
        f"{realtime_logger.folder}"
    )

    fps_last_time = (
        time.monotonic()
    )

    fps_counter = 0
    fps_value = 0.0

    try:
        while True:
            ret, frame = (
                cap.read()
            )

            if not ret:
                print(
                    "No se pudo leer "
                    "el frame."
                )
                break

            frame_index += 1

            now_monotonic = (
                time.monotonic()
            )

            timestamp_ms = int(
                (
                    now_monotonic
                    - start_monotonic
                )
                * 1000
            )

            # VIDEO mode necesita timestamps crecientes.
            if (
                timestamp_ms
                <= last_mp_timestamp_ms
            ):
                timestamp_ms = (
                    last_mp_timestamp_ms
                    + 1
                )

            last_mp_timestamp_ms = (
                timestamp_ms
            )

            rgb_frame = (
                cv2.cvtColor(
                    frame,
                    cv2.COLOR_BGR2RGB,
                )
            )

            mp_image = mp.Image(
                image_format=(
                    mp.ImageFormat.SRGB
                ),
                data=rgb_frame,
            )

            result = (
                landmarker
                .detect_for_video(
                    mp_image,
                    timestamp_ms,
                )
            )

            height, width = (
                frame.shape[:2]
            )

            detected_people = len(
                result.pose_landmarks
            )

            candidates = []

            for pose_index, landmarks in enumerate(
                result.pose_landmarks
            ):
                raw_pose = (
                    raw_pose_from_landmarks(
                        landmarks=landmarks,
                        pose_index=pose_index,
                        width=width,
                        height=height,
                    )
                )

                if raw_pose is not None:
                    candidates.append(
                        raw_pose
                    )

            selected_pose = (
                selector.select(
                    candidates,
                    frame_index,
                )
            )

            selected_pose_index = (
                int(
                    selected_pose[
                        "pose_index_frame"
                    ]
                )
                if selected_pose
                is not None
                else None
            )

            # ----------------------------------------------------
            # Muestreo temporal para features (~20 Hz)
            # ----------------------------------------------------

            should_sample = (
                last_feature_sample_ms
                is None
                or (
                    timestamp_ms
                    - last_feature_sample_ms
                )
                >= FEATURE_SAMPLE_INTERVAL_MS
            )

            if should_sample:
                sample = make_sample(
                    timestamp_ms=(
                        timestamp_ms
                    ),
                    selected_pose=(
                        selected_pose
                    ),
                )

                feature_buffer.append(
                    sample
                )

                last_feature_sample_ms = (
                    timestamp_ms
                )

                min_keep_ms = (
                    timestamp_ms
                    - BUFFER_KEEP_MS
                )

                while (
                    feature_buffer
                    and feature_buffer[0][
                        "elapsed_ms"
                    ]
                    < min_keep_ms
                ):
                    feature_buffer.popleft()

            # ----------------------------------------------------
            # Inferencia cada 250 ms
            # ----------------------------------------------------

            should_infer = (
                last_inference_ms
                is None
                or (
                    timestamp_ms
                    - last_inference_ms
                )
                >= INFERENCE_STRIDE_MS
            )

            if should_infer:
                (
                    feature_dict,
                    last_ml_info,
                ) = build_ml_features(
                    samples=feature_buffer,
                    current_timestamp_ms=(
                        timestamp_ms
                    ),
                )

                last_inference_ms = (
                    timestamp_ms
                )

                if (
                    feature_dict
                    is not None
                ):
                    vector = np.array(
                        [
                            feature_dict[
                                feature
                            ]
                            for feature
                            in feature_columns
                        ],
                        dtype=float,
                    ).reshape(
                        1,
                        -1,
                    )

                    probability = float(
                        classifier
                        .predict_proba(
                            vector
                        )[0, 1]
                    )

                    last_probability = (
                        probability
                    )

                    event_result = (
                        event_manager.update(
                            probability=probability,
                            selected_pose=selected_pose,
                            now_monotonic=now_monotonic,
                            timestamp_ms=timestamp_ms,
                        )
                    )

                    last_prediction = bool(
                        event_result["raw_positive"]
                    )

                    realtime_logger.log_inference(
                        timestamp_ms=timestamp_ms,
                        test_label=test_labeler.label,
                        trial_id=test_labeler.trial_id,
                        detected_people=detected_people,
                        probability=probability,
                        event_result=event_result,
                        selected_pose=selected_pose,
                        ml_info=last_ml_info,
                    )

                    if event_result["opened"]:
                        print(
                            "[EVENT OPEN] "
                            f"#{event_result['event_id']} "
                            f"| P={probability:.3f} "
                            f"| prueba={test_labeler.label}"
                        )

                        realtime_logger.log_event(
                            action="OPEN",
                            timestamp_ms=timestamp_ms,
                            event_id=event_result["event_id"],
                            test_label=test_labeler.label,
                            trial_id=test_labeler.trial_id,
                            probability=probability,
                            torso_angle_deg=event_result.get("torso_angle_deg"),
                        )

                    if event_result["closed"]:
                        closed_event_id = event_result.get("closed_event_id")
                        print(
                            "[EVENT CLOSE] "
                            f"#{closed_event_id} "
                            "| recuperación confirmada"
                        )

                        realtime_logger.log_event(
                            action="CLOSE_RECOVERED",
                            timestamp_ms=timestamp_ms,
                            event_id=closed_event_id,
                            test_label=test_labeler.label,
                            trial_id=test_labeler.trial_id,
                            probability=probability,
                            torso_angle_deg=event_result.get("torso_angle_deg"),
                        )

                else:
                    last_probability = None
                    last_prediction = False

                    event_result = {
                        **event_result,
                        "raw_positive": False,
                        "state": event_manager.state,
                        "event_id": (
                            event_manager.event_id
                            if event_manager.is_active
                            else None
                        ),
                        "elapsed_seconds": event_manager.elapsed_seconds(
                            now_monotonic
                        ),
                    }

            # ----------------------------------------------------
            # Dibujar todas las poses
            # ----------------------------------------------------

            for pose_index, landmarks in enumerate(
                result.pose_landmarks
            ):
                is_primary = (
                    selected_pose_index
                    is not None
                    and pose_index
                    == selected_pose_index
                )

                draw_pose(
                    frame=frame,
                    landmarks=landmarks,
                    pose_index=pose_index,
                    width=width,
                    height=height,
                    is_primary=is_primary,
                    probability=(
                        last_probability
                        if is_primary
                        else None
                    ),
                )

            # ----------------------------------------------------
            # FPS
            # ----------------------------------------------------

            fps_counter += 1

            elapsed_fps = (
                now_monotonic
                - fps_last_time
            )

            if elapsed_fps >= 1.0:
                fps_value = (
                    fps_counter
                    / elapsed_fps
                )

                fps_counter = 0

                fps_last_time = (
                    now_monotonic
                )

            # ----------------------------------------------------
            # Panel general
            # ----------------------------------------------------

            draw_status_panel(
                frame=frame,
                detected_people=(
                    detected_people
                ),
                threshold=threshold,
                probability=(
                    last_probability
                ),
                event_result=event_result,
                ml_info=last_ml_info,
                fps=fps_value,
                test_label=test_labeler.label,
                trial_id=test_labeler.trial_id,
            )

            if detected_people > 1:
                cv2.putText(
                    frame,
                    (
                        "ML v1: se clasifica "
                        "solo la persona principal"
                    ),
                    (
                        25,
                        frame.shape[0] - 25,
                    ),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.52,
                    (
                        0,
                        255,
                        255,
                    ),
                    2,
                )

            cv2.imshow(
                WINDOW_NAME,
                frame,
            )

            key = (
                cv2.waitKey(1)
                & 0xFF
            )

            if key == ord("q"):
                break

            if test_labeler.handle_key(
                key
            ):
                print(
                    "[TEST] "
                    f"trial #{test_labeler.trial_id} "
                    f"-> {test_labeler.label}"
                )

    finally:
        cap.release()
        landmarker.close()

        try:
            realtime_logger.close()
        except Exception:
            pass

        cv2.destroyAllWindows()


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        raise SystemExit(
            "\nCancelado por el usuario."
        )

    except Exception as exc:
        raise SystemExit(
            f"\nError: {exc}"
        )
