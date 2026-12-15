"""
VisionWarden - Motor multipersona + low latency

Versión integrada del prototipo:
- RTSP desde .env
- MediaPipe Pose Landmarker Full
- Detección y tracking multipersona persistente (hasta MAX_POSES por frame)
- Random Forest v3 independiente por track/persona
- Random Forest v3 seleccionado tras la evaluación y prueba funcional
- Threshold cargado desde el propio bundle .joblib
- Ventana temporal de 1.5 s / inferencia cada 250 ms
- Mismas 170 features usadas en entrenamiento
- Filtro de calidad de pose para bloquear esqueletos parciales/inestables
- Gestión de eventos para evitar duplicados
- Recuperación: probabilidad baja + torso nuevamente vertical sostenido
- Logging CSV de inferencias y eventos

IMPORTANTE:
- Los IDs son temporales para tracking; NO representan identidad biométrica.
- Si un track normal se pierde puede reaparecer con otro ID.
- Si un track con caída activa se pierde, el evento NO se cierra automáticamente.

Requisitos:
    pip install opencv-python mediapipe numpy pandas joblib python-dotenv

.env en la raíz del proyecto:
    VISIONWARDEN_RTSP_URL=rtsp://...

Modelo esperado:
    modelos_visionwarden/
      rf_v3_20261206_001/
        modelo_random_forest_v3.joblib
"""

from __future__ import annotations

import csv
import math
import os
import time
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

import cv2
import joblib
import mediapipe as mp
import numpy as np
import pandas as pd
from dotenv import load_dotenv


# ============================================================
# CONFIGURACIÓN
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

RTSP_URL = os.getenv(
    "VISIONWARDEN_RTSP_URL",
    "",
).strip()

POSE_MODEL_PATH = (
    BASE_DIR
    / "models"
    / "pose_landmarker_full.task"
)

CLASSIFIER_PATH = (
    BASE_DIR
    / "models"
    / "random_forest_v3.joblib"
)

WINDOW_NAME = "VisionWarden - Deteccion de caidas"

MAX_POSES = 10

# Pipeline temporal (igual al usado para preparar los datos)
WINDOW_MS = 1500
INFERENCE_STRIDE_MS = 250
MAX_INTERPOLATION_GAP = 5
MIN_VALID_RATIO = 0.80
MIN_VALID_FRAMES = 15

# Buffer algo mayor que la ventana para tener margen.
BUFFER_KEEP_MS = 2200

# Gestión de eventos
EVENT_CONFIRM_HISTORY = 3
EVENT_CONFIRM_REQUIRED = 2

# Para cerrar un evento:
# - probabilidad claramente por debajo del threshold
# - torso nuevamente bastante vertical
# - condición sostenida
RECOVERY_PROB_MAX = 0.30
RECOVERY_TORSO_ANGLE_MIN = 55.0
RECOVERY_HOLD_SECONDS = 2.0

# ------------------------------------------------------------
# Control de calidad / observabilidad de pose
#
# Esta capa NO modifica el modelo RF ni su threshold.
# Su función es bloquear frames donde MediaPipe produce una pose
# parcial o geométricamente inestable (el típico "esqueleto bugueado").
# Esos frames se tratan como pose faltante.
# ------------------------------------------------------------

POSE_QUALITY_TORSO_VIS_MIN = 0.45
POSE_QUALITY_LOWER_VIS_MIN = 0.35
POSE_QUALITY_MIN_LOWER_POINTS = 2
POSE_QUALITY_MIN_KEYPOINTS_IN_FRAME = 6
POSE_QUALITY_MIN_BBOX_HEIGHT = 0.15

# Umbrales muy permisivos para detectar saltos físicamente absurdos
# entre frames sin bloquear movimientos reales rápidos.
POSE_QUALITY_MAX_CENTER_JUMP = 0.22
POSE_QUALITY_MAX_MEDIAN_KEYPOINT_JUMP = 0.18
POSE_QUALITY_MAX_TORSO_ANGLE_JUMP = 70.0
POSE_QUALITY_MAX_BBOX_HEIGHT_RATIO = 2.5

# Se exigen algunos frames consecutivos confiables antes de volver
# a alimentar el clasificador después de una pose inválida.
POSE_QUALITY_STABLE_FRAMES_REQUIRED = 3


# ------------------------------------------------------------
# Tracking multipersona
# ------------------------------------------------------------

# Un track normal se elimina luego de varios frames sin match.
# A ~15 FPS, 18 frames son aproximadamente 1.2 s.
TRACK_MAX_MISSING_FRAMES = 18

# Distancia normalizada máxima para asociar una pose a un track.
TRACK_MATCH_MAX_DISTANCE = 0.30

# Para un evento de caída perdido permitimos buscar un poco más
# alrededor de la última posición conocida.
TRACK_EVENT_MATCH_MAX_DISTANCE = 0.40

# Cambio de escala máximo razonable entre poses asociadas.
TRACK_MAX_LOG_SCALE_CHANGE = 1.20

# Pesos de la función de costo de asociación.
TRACK_COST_DISTANCE_WEIGHT = 4.0
TRACK_COST_SCALE_WEIGHT = 0.55
TRACK_COST_SHAPE_WEIGHT = 0.25
TRACK_DIRECTION_PENALTY = 0.25

# Suavizado de velocidad.
TRACK_VELOCITY_ALPHA = 0.55

# Keypoints usados como descriptor geométrico aproximado.
TRACK_SHAPE_KEYPOINTS = (
    11, 12, 23, 24, 25, 26, 27, 28
)

# ------------------------------------------------------------
# Robustez RTSP
# ------------------------------------------------------------

RTSP_RECONNECT_ATTEMPTS = 8
RTSP_RECONNECT_DELAY_SECONDS = 0.35
RTSP_BUFFER_SIZE = 2
RTSP_RECONNECT_MAX_WAIT = 2.5
RTSP_STARTUP_WAIT_SECONDS = 15.0
RTSP_FRAME_WAIT_SECONDS = 0.45

# Configurable desde .env. 0 conserva resolución original.
# Empezar con 960 y, si se degradan keypoints, repetir con 1280.
# clean: imagen original | skeleton: solo esqueletos | debug: indicadores completos
VIDEO_MODE = os.getenv("VISIONWARDEN_VIDEO_MODE", "debug").strip().lower()
if VIDEO_MODE not in ("clean", "skeleton", "debug"):
    raise ValueError("VISIONWARDEN_VIDEO_MODE debe ser clean, skeleton o debug")

PROCESS_WIDTH = int(os.getenv("VISIONWARDEN_PROCESS_WIDTH", "960"))
if PROCESS_WIDTH < 0 or (0 < PROCESS_WIDTH < 320):
    raise ValueError("VISIONWARDEN_PROCESS_WIDTH debe ser 0 o al menos 320")

# Protección temporal ante muestreo insuficiente / reconexiones.
MIN_WINDOW_COVERAGE_MS = 950
MAX_WINDOW_FRAME_GAP_MS = 450

# Logging
LOG_ROOT = BASE_DIR / "logs_visionwarden_realtime"


# ============================================================
# FEATURES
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

EXPECTED_FEATURE_COLUMNS = [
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


def create_landmarker():
    if not POSE_MODEL_PATH.is_file():
        raise FileNotFoundError(
            "No encontré el modelo de MediaPipe:\n"
            f"{POSE_MODEL_PATH}"
        )

    options = PoseLandmarkerOptions(
        base_options=BaseOptions(
            model_asset_path=str(
                POSE_MODEL_PATH
            )
        ),
        running_mode=VisionRunningMode.VIDEO,
        num_poses=MAX_POSES,
        min_pose_detection_confidence=0.5,
        min_pose_presence_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    return PoseLandmarker.create_from_options(
        options
    )


# ============================================================
# CARGA DEL MODELO RF
# ============================================================

def load_classifier():
    if not CLASSIFIER_PATH.is_file():
        raise FileNotFoundError(
            "No encontré el modelo RF seleccionado:\n"
            f"{CLASSIFIER_PATH}"
        )

    bundle = joblib.load(
        CLASSIFIER_PATH
    )

    if not isinstance(
        bundle,
        dict,
    ):
        raise RuntimeError(
            "El .joblib no tiene el formato bundle esperado."
        )

    required = {
        "model",
        "feature_columns",
        "threshold",
    }

    missing = (
        required
        - set(bundle.keys())
    )

    if missing:
        raise RuntimeError(
            "Al bundle del modelo le faltan: "
            f"{sorted(missing)}"
        )

    feature_columns = list(
        bundle["feature_columns"]
    )

    if len(feature_columns) != 170:
        raise RuntimeError(
            "El modelo no tiene 170 features. "
            f"Tiene {len(feature_columns)}."
        )

    if feature_columns != EXPECTED_FEATURE_COLUMNS:
        raise RuntimeError(
            "Las features/orden del modelo RF no coinciden "
            "con las esperadas por este main."
        )

    threshold = float(
        bundle["threshold"]
    )

    return (
        bundle["model"],
        feature_columns,
        threshold,
    )


# ============================================================
# GEOMETRÍA / POSE
# ============================================================

def safe_visibility(
    landmark,
):
    try:
        return float(
            landmark.visibility
        )
    except (
        AttributeError,
        TypeError,
        ValueError,
    ):
        return 0.0


def mean_xy(
    landmarks,
    indexes,
    min_visibility=0.20,
):
    points = []

    for idx in indexes:
        lm = landmarks[idx]

        if (
            safe_visibility(lm)
            >= min_visibility
        ):
            points.append(
                (
                    float(lm.x),
                    float(lm.y),
                )
            )

    if not points:
        return None

    return (
        sum(p[0] for p in points)
        / len(points),
        sum(p[1] for p in points)
        / len(points),
    )


def pose_bbox(
    landmarks,
    min_visibility=0.20,
):
    points = [
        (
            float(lm.x),
            float(lm.y),
        )
        for lm in landmarks
        if (
            safe_visibility(lm)
            >= min_visibility
        )
    ]

    if not points:
        return None

    xs = [
        p[0]
        for p in points
    ]

    ys = [
        p[1]
        for p in points
    ]

    x1 = min(xs)
    x2 = max(xs)
    y1 = min(ys)
    y2 = max(ys)

    return {
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "width": max(
            0.0,
            x2 - x1,
        ),
        "height": max(
            0.0,
            y2 - y1,
        ),
        "center_x": (
            x1 + x2
        ) / 2.0,
        "center_y": (
            y1 + y2
        ) / 2.0,
    }


def pose_center(
    landmarks,
):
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
        return (
            shoulders,
            "shoulders",
        )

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


def calculate_torso_angle(
    landmarks,
    width,
    height,
):
    """
    Ángulo respecto de la horizontal, corrigiendo el aspect ratio
    del frame mediante coordenadas en píxeles.

      90° ~ vertical
       0° ~ horizontal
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

    if (
        shoulders is None
        or hips is None
    ):
        return np.nan

    sx, sy = shoulders
    hx, hy = hips

    dx = (
        sx - hx
    ) * width

    dy = (
        sy - hy
    ) * height

    if math.hypot(
        dx,
        dy,
    ) <= 1e-6:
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


def raw_pose_from_landmarks(
    landmarks,
    pose_index,
    width,
    height,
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
            calculate_torso_angle(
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
        ] = float(
            lm.x
        )

        row[
            f"lm{i:02d}_y"
        ] = float(
            lm.y
        )

        row[
            f"lm{i:02d}_visibility"
        ] = (
            safe_visibility(
                lm
            )
        )

    return row


def pose_quality(
    raw_pose,
):
    visibility = float(
        np.mean(
            [
                raw_pose[
                    f"lm{i:02d}_visibility"
                ]
                for i in range(33)
            ]
        )
    )

    area = max(
        0.0,
        float(
            raw_pose[
                "bbox_width"
            ]
        )
        * float(
            raw_pose[
                "bbox_height"
            ]
        ),
    )

    return (
        visibility
        + 0.25
        * math.sqrt(
            area
        )
    )



# ============================================================
# CONTROL DE CALIDAD DE POSE
# ============================================================

class PoseQualityGate:
    """
    Filtra poses parciales o físicamente inestables antes de que
    entren al buffer temporal del clasificador.

    IMPORTANTE:
    - Si la pose no es confiable, el frame se trata como "missing".
    - Si ya existe un evento de caída activo, este filtro NO lo cierra.
      Solo evita que una pose basura pueda iniciar un evento nuevo.
    """

    KEYPOINTS = (
        0,          # nariz
        11, 12,     # hombros
        23, 24,     # caderas
        25, 26,     # rodillas
        27, 28,     # tobillos
    )

    TORSO_POINTS = (
        11, 12, 23, 24,
    )

    LOWER_POINTS = (
        25, 26, 27, 28,
    )

    def __init__(self):
        self.previous_candidate = None
        self.stable_streak = 0

    @staticmethod
    def _lm_xy(
        pose,
        index,
    ):
        return np.array(
            [
                float(
                    pose[
                        f"lm{index:02d}_x"
                    ]
                ),
                float(
                    pose[
                        f"lm{index:02d}_y"
                    ]
                ),
            ],
            dtype=float,
        )

    @staticmethod
    def _lm_visibility(
        pose,
        index,
    ):
        return float(
            pose[
                f"lm{index:02d}_visibility"
            ]
        )

    def reset(self):
        self.previous_candidate = None
        self.stable_streak = 0

    def evaluate(
        self,
        pose,
    ):
        if pose is None:
            self.stable_streak = 0

            return {
                "accepted": False,
                "reason": "SIN POSE",
                "stable_streak": 0,
                "torso_min_visibility": 0.0,
                "lower_visible_points": 0,
                "keypoints_in_frame": 0,
                "center_jump": None,
                "median_keypoint_jump": None,
                "torso_angle_jump": None,
                "bbox_height_ratio": None,
            }

        # --------------------------------------------------------
        # 1) Observabilidad actual
        # --------------------------------------------------------

        torso_vis = [
            self._lm_visibility(
                pose,
                idx,
            )
            for idx in self.TORSO_POINTS
        ]

        torso_min_vis = min(
            torso_vis
        )

        lower_visible = sum(
            1
            for idx in self.LOWER_POINTS
            if self._lm_visibility(
                pose,
                idx,
            )
            >= POSE_QUALITY_LOWER_VIS_MIN
        )

        keypoints_in_frame = 0

        for idx in self.KEYPOINTS:
            x, y = self._lm_xy(
                pose,
                idx,
            )

            visibility = (
                self._lm_visibility(
                    pose,
                    idx,
                )
            )

            if (
                visibility >= 0.20
                and -0.05 <= x <= 1.05
                and -0.05 <= y <= 1.05
            ):
                keypoints_in_frame += 1

        bbox_height = float(
            pose[
                "bbox_height"
            ]
        )

        static_reason = None

        if (
            torso_min_vis
            < POSE_QUALITY_TORSO_VIS_MIN
        ):
            static_reason = (
                "TORSO POCO VISIBLE"
            )

        elif (
            lower_visible
            < POSE_QUALITY_MIN_LOWER_POINTS
        ):
            static_reason = (
                "CUERPO INCOMPLETO"
            )

        elif (
            keypoints_in_frame
            < POSE_QUALITY_MIN_KEYPOINTS_IN_FRAME
        ):
            static_reason = (
                "POSE FUERA DE CUADRO"
            )

        elif (
            not np.isfinite(
                bbox_height
            )
            or bbox_height
            < POSE_QUALITY_MIN_BBOX_HEIGHT
        ):
            static_reason = (
                "POSE DEMASIADO PARCIAL"
            )

        # Si falla la observabilidad básica, no usamos la pose como
        # referencia temporal confiable.
        if static_reason is not None:
            self.stable_streak = 0

            return {
                "accepted": False,
                "reason": static_reason,
                "stable_streak": 0,
                "torso_min_visibility": float(
                    torso_min_vis
                ),
                "lower_visible_points": int(
                    lower_visible
                ),
                "keypoints_in_frame": int(
                    keypoints_in_frame
                ),
                "center_jump": None,
                "median_keypoint_jump": None,
                "torso_angle_jump": None,
                "bbox_height_ratio": None,
            }

        # --------------------------------------------------------
        # 2) Estabilidad entre frames
        # --------------------------------------------------------

        center_jump = None
        median_keypoint_jump = None
        torso_angle_jump = None
        bbox_height_ratio = None

        temporal_reason = None

        if (
            self.previous_candidate
            is not None
        ):
            previous = (
                self.previous_candidate
            )

            center_jump = math.hypot(
                float(
                    pose[
                        "center_x"
                    ]
                )
                - float(
                    previous[
                        "center_x"
                    ]
                ),
                float(
                    pose[
                        "center_y"
                    ]
                )
                - float(
                    previous[
                        "center_y"
                    ]
                ),
            )

            displacements = []

            for idx in self.KEYPOINTS:
                current_vis = (
                    self._lm_visibility(
                        pose,
                        idx,
                    )
                )

                previous_vis = (
                    self._lm_visibility(
                        previous,
                        idx,
                    )
                )

                if (
                    current_vis >= 0.30
                    and previous_vis >= 0.30
                ):
                    current_xy = (
                        self._lm_xy(
                            pose,
                            idx,
                        )
                    )

                    previous_xy = (
                        self._lm_xy(
                            previous,
                            idx,
                        )
                    )

                    displacements.append(
                        float(
                            np.linalg.norm(
                                current_xy
                                - previous_xy
                            )
                        )
                    )

            if displacements:
                median_keypoint_jump = (
                    float(
                        np.median(
                            displacements
                        )
                    )
                )

            current_angle = float(
                pose[
                    "torso_angle_deg"
                ]
            )

            previous_angle = float(
                previous[
                    "torso_angle_deg"
                ]
            )

            if (
                np.isfinite(
                    current_angle
                )
                and np.isfinite(
                    previous_angle
                )
            ):
                torso_angle_jump = abs(
                    current_angle
                    - previous_angle
                )

            previous_bbox_h = float(
                previous[
                    "bbox_height"
                ]
            )

            if (
                bbox_height > 1e-6
                and previous_bbox_h > 1e-6
            ):
                bbox_height_ratio = max(
                    bbox_height
                    / previous_bbox_h,
                    previous_bbox_h
                    / bbox_height,
                )

            if (
                center_jump
                > POSE_QUALITY_MAX_CENTER_JUMP
            ):
                temporal_reason = (
                    "CENTRO INESTABLE"
                )

            elif (
                median_keypoint_jump
                is not None
                and median_keypoint_jump
                > POSE_QUALITY_MAX_MEDIAN_KEYPOINT_JUMP
            ):
                temporal_reason = (
                    "KEYPOINTS INESTABLES"
                )

            elif (
                torso_angle_jump
                is not None
                and torso_angle_jump
                > POSE_QUALITY_MAX_TORSO_ANGLE_JUMP
            ):
                temporal_reason = (
                    "TORSO INESTABLE"
                )

            elif (
                bbox_height_ratio
                is not None
                and bbox_height_ratio
                > POSE_QUALITY_MAX_BBOX_HEIGHT_RATIO
            ):
                temporal_reason = (
                    "ESCALA INESTABLE"
                )

        # Guardamos el candidato observable para comparar el siguiente
        # frame. Si hay jitter continuo, seguirá rompiendo los límites.
        self.previous_candidate = dict(
            pose
        )

        if temporal_reason is not None:
            self.stable_streak = 0

            return {
                "accepted": False,
                "reason": temporal_reason,
                "stable_streak": 0,
                "torso_min_visibility": float(
                    torso_min_vis
                ),
                "lower_visible_points": int(
                    lower_visible
                ),
                "keypoints_in_frame": int(
                    keypoints_in_frame
                ),
                "center_jump": (
                    None
                    if center_jump is None
                    else float(
                        center_jump
                    )
                ),
                "median_keypoint_jump": (
                    None
                    if median_keypoint_jump is None
                    else float(
                        median_keypoint_jump
                    )
                ),
                "torso_angle_jump": (
                    None
                    if torso_angle_jump is None
                    else float(
                        torso_angle_jump
                    )
                ),
                "bbox_height_ratio": (
                    None
                    if bbox_height_ratio is None
                    else float(
                        bbox_height_ratio
                    )
                ),
            }

        # --------------------------------------------------------
        # 3) Streak mínimo antes de volver a confiar
        # --------------------------------------------------------

        self.stable_streak += 1

        accepted = (
            self.stable_streak
            >= POSE_QUALITY_STABLE_FRAMES_REQUIRED
        )

        reason = (
            "OK"
            if accepted
            else "ESTABILIZANDO"
        )

        return {
            "accepted": bool(
                accepted
            ),
            "reason": reason,
            "stable_streak": int(
                self.stable_streak
            ),
            "torso_min_visibility": float(
                torso_min_vis
            ),
            "lower_visible_points": int(
                lower_visible
            ),
            "keypoints_in_frame": int(
                keypoints_in_frame
            ),
            "center_jump": (
                None
                if center_jump is None
                else float(
                    center_jump
                )
            ),
            "median_keypoint_jump": (
                None
                if median_keypoint_jump is None
                else float(
                    median_keypoint_jump
                )
            ),
            "torso_angle_jump": (
                None
                if torso_angle_jump is None
                else float(
                    torso_angle_jump
                )
            ),
            "bbox_height_ratio": (
                None
                if bbox_height_ratio is None
                else float(
                    bbox_height_ratio
                )
            ),
        }


# ============================================================
# BUFFER / FEATURES TEMPORALES
# ============================================================

def empty_pose_row():
    row = {
        "pose_source": "missing",
        "center_x": np.nan,
        "center_y": np.nan,
        "bbox_width": np.nan,
        "bbox_height": np.nan,
        "bbox_aspect_ratio_width_height": np.nan,
        "torso_angle_deg": np.nan,
        "torso_min_visibility": np.nan,
    }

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


def selected_pose_to_row(
    selected_pose,
):
    row = empty_pose_row()

    if selected_pose is None:
        return row

    for key in row:
        if key == "pose_source":
            continue

        if key in selected_pose:
            row[key] = (
                selected_pose[
                    key
                ]
            )

    row["pose_source"] = (
        "detected"
    )

    return row


def interpolate_and_derive(
    frames_df,
):
    df = frames_df.copy()

    original_detected = (
        df["pose_source"]
        == "detected"
    )

    numeric_pose_cols = [
        column
        for column in df.columns
        if column.startswith(
            "lm"
        )
        or column in {
            "center_x",
            "center_y",
            "bbox_width",
            "bbox_height",
            "bbox_aspect_ratio_width_height",
            "torso_angle_deg",
            "torso_min_visibility",
        }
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
        df[
            "center_x"
        ]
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

    # --------------------------------------------------------
    # Features derivadas construidas de una sola vez.
    #
    # En la versión anterior se insertaban muchas columnas una
    # por una en un DataFrame con >100 columnas. Pandas terminaba
    # altamente fragmentado y generaba PerformanceWarning, además
    # de introducir pausas perceptibles en tiempo real.
    # --------------------------------------------------------

    shoulder_x = (
        df["lm11_x"]
        + df["lm12_x"]
    ) / 2.0

    shoulder_y = (
        df["lm11_y"]
        + df["lm12_y"]
    ) / 2.0

    hip_x = (
        df["lm23_x"]
        + df["lm24_x"]
    ) / 2.0

    hip_y = (
        df["lm23_y"]
        + df["lm24_y"]
    ) / 2.0

    knee_x = (
        df["lm25_x"]
        + df["lm26_x"]
    ) / 2.0

    knee_y = (
        df["lm25_y"]
        + df["lm26_y"]
    ) / 2.0

    ankle_x = (
        df["lm27_x"]
        + df["lm28_x"]
    ) / 2.0

    ankle_y = (
        df["lm27_y"]
        + df["lm28_y"]
    ) / 2.0

    nose_x = df["lm00_x"]
    nose_y = df["lm00_y"]

    dx = (
        shoulder_x
        - hip_x
    )

    dy = (
        shoulder_y
        - hip_y
    )

    torso_scale = np.sqrt(
        dx * dx
        + dy * dy
    )

    torso_scale = (
        torso_scale
        .mask(
            torso_scale < 0.01
        )
    )

    visibility_cols = [
        f"lm{i:02d}_visibility"
        for i in range(33)
    ]

    mean_landmark_visibility = (
        df[
            visibility_cols
        ]
        .mean(
            axis=1
        )
    )

    derived = pd.DataFrame(
        {
            "shoulder_x": shoulder_x,
            "shoulder_y": shoulder_y,
            "hip_x": hip_x,
            "hip_y": hip_y,
            "knee_x": knee_x,
            "knee_y": knee_y,
            "ankle_x": ankle_x,
            "ankle_y": ankle_y,
            "nose_x": nose_x,
            "nose_y": nose_y,
            "torso_scale": torso_scale,
            "mean_landmark_visibility": (
                mean_landmark_visibility
            ),
            "nose_rel_x": (
                nose_x
                - hip_x
            ) / torso_scale,
            "nose_rel_y": (
                nose_y
                - hip_y
            ) / torso_scale,
            "shoulder_rel_x": (
                shoulder_x
                - hip_x
            ) / torso_scale,
            "shoulder_rel_y": (
                shoulder_y
                - hip_y
            ) / torso_scale,
            "knee_rel_x": (
                knee_x
                - hip_x
            ) / torso_scale,
            "knee_rel_y": (
                knee_y
                - hip_y
            ) / torso_scale,
            "ankle_rel_x": (
                ankle_x
                - hip_x
            ) / torso_scale,
            "ankle_rel_y": (
                ankle_y
                - hip_y
            ) / torso_scale,
        },
        index=df.index,
    )

    df = pd.concat(
        [
            df,
            derived,
        ],
        axis=1,
    ).copy()

    return df


def signal_features(
    values,
    times_seconds,
):
    mask = (
        np.isfinite(
            values
        )
        & np.isfinite(
            times_seconds
        )
    )

    values = values[
        mask
    ]

    times_seconds = (
        times_seconds[
            mask
        ]
    )

    if len(
        values
    ) == 0:
        return None

    result = {
        "mean": float(
            np.mean(
                values
            )
        ),
        "std": float(
            np.std(
                values
            )
        ),
        "min": float(
            np.min(
                values
            )
        ),
        "max": float(
            np.max(
                values
            )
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
            np.max(
                values
            )
            - np.min(
                values
            )
        ),
    }

    if (
        len(
            values
        )
        >= 2
        and (
            times_seconds[-1]
            > times_seconds[0]
        )
    ):
        centered_t = (
            times_seconds
            - times_seconds[0]
        )

        result[
            "slope"
        ] = float(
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
            dt
            > 1e-6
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
        result[
            "slope"
        ] = np.nan

        result[
            "max_abs_velocity"
        ] = np.nan

    return result


class RealtimeTemporalBuffer:
    def __init__(
        self,
        feature_columns,
    ):
        self.feature_columns = list(
            feature_columns
        )

        self.rows = deque()

    def append(
        self,
        elapsed_ms,
        selected_pose,
    ):
        row = {
            "elapsed_ms": int(
                elapsed_ms
            )
        }

        row.update(
            selected_pose_to_row(
                selected_pose
            )
        )

        self.rows.append(
            row
        )

        cutoff = (
            int(
                elapsed_ms
            )
            - BUFFER_KEEP_MS
        )

        while (
            self.rows
            and self.rows[0][
                "elapsed_ms"
            ]
            < cutoff
        ):
            self.rows.popleft()

    def build_features(
        self,
        now_ms,
    ):
        window_start = (
            int(
                now_ms
            )
            - WINDOW_MS
        )

        selected = [
            row
            for row in self.rows
            if (
                row[
                    "elapsed_ms"
                ]
                >= window_start
                and row[
                    "elapsed_ms"
                ]
                <= now_ms
            )
        ]

        if len(
            selected
        ) < MIN_VALID_FRAMES:
            return None, {
                "status": "VENTANA CORTA",
                "n_frames": int(
                    len(
                        selected
                    )
                ),
                "n_valid": 0,
                "valid_ratio": 0.0,
            }

        # Una sucesión de frames rápidos tras una interrupción no debe
        # confundirse con una caída observada durante 1.5 s completos.
        frame_times_ms = np.array(
            [row["elapsed_ms"] for row in selected], dtype=np.int64
        )
        coverage_ms = int(frame_times_ms[-1] - frame_times_ms[0])
        largest_gap_ms = int(np.diff(frame_times_ms).max())
        if coverage_ms < MIN_WINDOW_COVERAGE_MS or largest_gap_ms > MAX_WINDOW_FRAME_GAP_MS:
            return None, {
                "status": "MUESTREO INSUFICIENTE",
                "n_frames": len(selected),
                "n_valid": sum(row["pose_source"] == "detected" for row in selected),
                "valid_ratio": sum(row["pose_source"] == "detected" for row in selected) / len(selected),
                "coverage_ms": coverage_ms,
                "max_gap_ms": largest_gap_ms,
            }

        df = pd.DataFrame(
            selected
        )

        df = (
            interpolate_and_derive(
                df
            )
        )

        valid_mask = (
            df[
                "pose_source"
            ]
            != "missing"
        )

        n_valid = int(
            valid_mask.sum()
        )

        valid_ratio = float(
            valid_mask.mean()
        )

        meta = {
            "status": "OK",
            "n_frames": int(
                len(
                    df
                )
            ),
            "n_valid": (
                n_valid
            ),
            "valid_ratio": (
                valid_ratio
            ),
        }

        if (
            n_valid
            < MIN_VALID_FRAMES
            or valid_ratio
            < MIN_VALID_RATIO
        ):
            meta[
                "status"
            ] = "POSE INSUFICIENTE"

            return None, meta

        usable = (
            df[
                valid_mask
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

        feature_values = {}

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

            stats = (
                signal_features(
                    values,
                    times_seconds,
                )
            )

            if stats is None:
                meta[
                    "status"
                ] = (
                    "FEATURE INVALIDA"
                )

                return None, meta

            for (
                stat_name,
                value,
            ) in stats.items():
                feature_values[
                    f"f_{signal}_{stat_name}"
                ] = value

        vector = np.array(
            [
                feature_values[
                    feature
                ]
                for feature
                in self.feature_columns
            ],
            dtype=float,
        )

        if not np.isfinite(
            vector
        ).all():
            meta[
                "status"
            ] = "NAN/INF"

            return None, meta

        feature_frame = (
            pd.DataFrame(
                [
                    feature_values
                ],
                columns=(
                    self.feature_columns
                ),
            )
        )

        return (
            feature_frame,
            meta,
        )


# ============================================================
# GESTIÓN DE EVENTOS
# ============================================================

class EventManager:
    def __init__(self):
        self.active = False
        self.event_id = 0
        self.opened_at = None
        self.recovery_started_at = None

        self.recent_raw = deque(
            maxlen=(
                EVENT_CONFIRM_HISTORY
            )
        )

    def update(
        self,
        now,
        prob_fall,
        threshold,
        torso_angle,
        inference_valid=True,
    ):
        opened = False
        closed = False
        closed_event_id = None
        closed_elapsed = None

        raw_positive = False

        if (
            inference_valid
            and prob_fall
            is not None
        ):
            raw_positive = bool(
                prob_fall
                >= threshold
            )

            self.recent_raw.append(
                raw_positive
            )

        elif not self.active:
            # Una pose inválida corta la secuencia de confirmación.
            # Así dos positivos separados por un tramo de esqueleto
            # bugueado no pueden abrir una caída.
            self.recent_raw.append(
                False
            )

        if not self.active:
            if (
                inference_valid
                and raw_positive
                and sum(
                    self.recent_raw
                )
                >= EVENT_CONFIRM_REQUIRED
            ):
                self.active = True
                self.event_id += 1
                self.opened_at = now
                self.recovery_started_at = None
                opened = True


        else:
            recovery_condition = False

            if (
                inference_valid
                and prob_fall
                is not None
                and torso_angle
                is not None
                and np.isfinite(
                    torso_angle
                )
            ):
                recovery_condition = (
                    prob_fall
                    <= RECOVERY_PROB_MAX
                    and torso_angle
                    >= (
                        RECOVERY_TORSO_ANGLE_MIN
                    )
                )

            if recovery_condition:
                if (
                    self.recovery_started_at
                    is None
                ):
                    self.recovery_started_at = (
                        now
                    )

                elif (
                    now
                    - self.recovery_started_at
                ) >= (
                    RECOVERY_HOLD_SECONDS
                ):
                    closed = True
                    closed_event_id = (
                        self.event_id
                    )

                    elapsed = (
                        now
                        - self.opened_at
                    )
                    closed_elapsed = float(elapsed)

                    self.active = False
                    self.opened_at = None
                    self.recovery_started_at = None
                    self.recent_raw.clear()

            else:
                self.recovery_started_at = None

        event_elapsed = 0.0

        if (
            self.active
            and self.opened_at
            is not None
        ):
            event_elapsed = (
                now
                - self.opened_at
            )

        return {
            "raw_positive": (
                raw_positive
            ),
            "opened": opened,
            "closed": closed,
            "closed_event_id": (
                closed_event_id
            ),
            "active": (
                self.active
            ),
            "event_id": (
                self.event_id
                if self.active
                else None
            ),
            "elapsed": float(
                closed_elapsed if closed_elapsed is not None else event_elapsed
            ),
        }

    def current_state(
        self,
        now,
    ):
        elapsed = 0.0

        if (
            self.active
            and self.opened_at
            is not None
        ):
            elapsed = (
                now
                - self.opened_at
            )

        return {
            "active": (
                self.active
            ),
            "event_id": (
                self.event_id
                if self.active
                else None
            ),
            "elapsed": float(
                elapsed
            ),
        }




# ============================================================
# TRACKING MULTIPERSONA
# ============================================================

def _safe_log_ratio(
    a,
    b,
):
    a = max(
        float(a),
        1e-6,
    )

    b = max(
        float(b),
        1e-6,
    )

    return abs(
        math.log(
            a / b
        )
    )


def _pose_shape_distance(
    previous,
    candidate,
):
    """
    Compara la forma aproximada del esqueleto, normalizada por
    centro y altura del bbox. Tiene peso bajo: ayuda en cruces,
    pero no debe impedir cambios reales de postura/caídas.
    """
    if (
        previous is None
        or candidate is None
    ):
        return 0.0

    prev_h = max(
        float(
            previous[
                "bbox_height"
            ]
        ),
        1e-4,
    )

    cand_h = max(
        float(
            candidate[
                "bbox_height"
            ]
        ),
        1e-4,
    )

    prev_center = np.array(
        [
            float(
                previous[
                    "center_x"
                ]
            ),
            float(
                previous[
                    "center_y"
                ]
            ),
        ],
        dtype=float,
    )

    cand_center = np.array(
        [
            float(
                candidate[
                    "center_x"
                ]
            ),
            float(
                candidate[
                    "center_y"
                ]
            ),
        ],
        dtype=float,
    )

    distances = []

    for idx in TRACK_SHAPE_KEYPOINTS:
        prev_vis = float(
            previous[
                f"lm{idx:02d}_visibility"
            ]
        )

        cand_vis = float(
            candidate[
                f"lm{idx:02d}_visibility"
            ]
        )

        if (
            prev_vis < 0.30
            or cand_vis < 0.30
        ):
            continue

        prev_xy = np.array(
            [
                float(
                    previous[
                        f"lm{idx:02d}_x"
                    ]
                ),
                float(
                    previous[
                        f"lm{idx:02d}_y"
                    ]
                ),
            ],
            dtype=float,
        )

        cand_xy = np.array(
            [
                float(
                    candidate[
                        f"lm{idx:02d}_x"
                    ]
                ),
                float(
                    candidate[
                        f"lm{idx:02d}_y"
                    ]
                ),
            ],
            dtype=float,
        )

        prev_rel = (
            prev_xy
            - prev_center
        ) / prev_h

        cand_rel = (
            cand_xy
            - cand_center
        ) / cand_h

        distances.append(
            float(
                np.linalg.norm(
                    prev_rel
                    - cand_rel
                )
            )
        )

    if not distances:
        return 0.0

    return float(
        np.median(
            distances
        )
    )


class PersonTrack:
    """
    Estado independiente de una persona temporal.

    Cada track posee:
    - pose/posición/velocidad
    - filtro de calidad propio
    - buffer temporal propio
    - Random Forest v2 propio (mismo modelo compartido)
    - EventManager propio
    """

    def __init__(
        self,
        track_id,
        feature_columns,
    ):
        self.track_id = int(
            track_id
        )

        self.feature_columns = list(
            feature_columns
        )

        self.quality_gate = (
            PoseQualityGate()
        )

        self.temporal_buffer = (
            RealtimeTemporalBuffer(
                feature_columns
            )
        )

        self.event_manager = (
            EventManager()
        )

        self.center = None
        self.velocity = np.array(
            [0.0, 0.0],
            dtype=float,
        )

        self.bbox_height = None
        self.last_pose = None

        self.last_seen_frame = None
        self.last_seen_time = None

        self.visible = False
        self.missing_frames = 0

        self.last_inference_ms = (
            -10**9
        )

        self.prob_fall = None
        self.raw_fall = False

        self.window_meta = {
            "status": "CALIBRANDO",
            "n_frames": 0,
            "n_valid": 0,
            "valid_ratio": 0.0,
        }

        self.pose_quality = {
            "accepted": False,
            "reason": "CALIBRANDO",
            "stable_streak": 0,
            "lower_visible_points": 0,
            "keypoints_in_frame": 0,
            "center_jump": None,
            "median_keypoint_jump": None,
            "torso_angle_jump": None,
        }

        self.track_lost_logged = False
        self.ever_seen = False

    def event_state(
        self,
        now,
    ):
        return (
            self.event_manager
            .current_state(
                now
            )
        )

    def predicted_center(
        self,
    ):
        if self.center is None:
            return None

        # Si lleva varios frames perdido, no extrapolamos demasiado.
        steps = min(
            self.missing_frames + 1,
            3,
        )

        if self.missing_frames >= 4:
            steps = 0

        return (
            self.center
            + self.velocity
            * float(
                steps
            )
        )

    def match_cost(
        self,
        candidate,
    ):
        if self.center is None:
            return None

        predicted = (
            self.predicted_center()
        )

        candidate_center = np.array(
            [
                float(
                    candidate[
                        "center_x"
                    ]
                ),
                float(
                    candidate[
                        "center_y"
                    ]
                ),
            ],
            dtype=float,
        )

        distance = float(
            np.linalg.norm(
                candidate_center
                - predicted
            )
        )

        active_event = (
            self.event_manager.active
        )

        max_distance = (
            TRACK_EVENT_MATCH_MAX_DISTANCE
            if active_event
            else TRACK_MATCH_MAX_DISTANCE
        )

        # Algo más de tolerancia cuando se perdió brevemente.
        max_distance += min(
            0.08,
            0.01
            * self.missing_frames,
        )

        if distance > max_distance:
            return None

        scale_change = 0.0

        if self.bbox_height is not None:
            scale_change = (
                _safe_log_ratio(
                    candidate[
                        "bbox_height"
                    ],
                    self.bbox_height,
                )
            )

            if (
                scale_change
                > TRACK_MAX_LOG_SCALE_CHANGE
            ):
                return None

        shape_distance = (
            _pose_shape_distance(
                self.last_pose,
                candidate,
            )
        )

        direction_penalty = 0.0

        velocity_norm = float(
            np.linalg.norm(
                self.velocity
            )
        )

        if (
            velocity_norm > 0.008
            and self.center
            is not None
        ):
            observed_delta = (
                candidate_center
                - self.center
            )

            observed_norm = float(
                np.linalg.norm(
                    observed_delta
                )
            )

            if observed_norm > 0.02:
                cosine = float(
                    np.dot(
                        observed_delta,
                        self.velocity,
                    )
                    / (
                        observed_norm
                        * velocity_norm
                    )
                )

                if cosine < -0.20:
                    direction_penalty = (
                        TRACK_DIRECTION_PENALTY
                    )

        cost = (
            TRACK_COST_DISTANCE_WEIGHT
            * distance
            + TRACK_COST_SCALE_WEIGHT
            * scale_change
            + TRACK_COST_SHAPE_WEIGHT
            * shape_distance
            + direction_penalty
        )

        # Cuando hay una caída activa, damos una pequeña prioridad
        # a reenganchar una pose cercana al track perdido.
        if active_event:
            cost -= 0.08

        return float(
            max(
                cost,
                0.0,
            )
        )

    def _update_motion(
        self,
        candidate,
        frame_index,
        now,
    ):
        new_center = np.array(
            [
                float(
                    candidate[
                        "center_x"
                    ]
                ),
                float(
                    candidate[
                        "center_y"
                    ]
                ),
            ],
            dtype=float,
        )

        if (
            self.center is not None
            and self.last_seen_frame
            is not None
        ):
            frame_gap = max(
                1,
                int(
                    frame_index
                    - self.last_seen_frame
                ),
            )

            measured_velocity = (
                new_center
                - self.center
            ) / float(
                frame_gap
            )

            self.velocity = (
                TRACK_VELOCITY_ALPHA
                * self.velocity
                + (
                    1.0
                    - TRACK_VELOCITY_ALPHA
                )
                * measured_velocity
            )

        self.center = (
            new_center
        )

        self.bbox_height = float(
            candidate[
                "bbox_height"
            ]
        )

        self.last_pose = dict(
            candidate
        )

        self.last_seen_frame = int(
            frame_index
        )

        self.last_seen_time = float(
            now
        )

    def _run_inference(
        self,
        *,
        elapsed_ms,
        now,
        classifier,
        threshold,
        detected_people,
        logger,
        pose_for_event,
        inference_allowed,
    ):
        if (
            elapsed_ms
            - self.last_inference_ms
        ) < INFERENCE_STRIDE_MS:
            return

        self.last_inference_ms = int(
            elapsed_ms
        )

        if inference_allowed:
            (
                feature_frame,
                self.window_meta,
            ) = (
                self.temporal_buffer
                .build_features(
                    elapsed_ms
                )
            )

            inference_valid = (
                feature_frame
                is not None
            )

        else:
            feature_frame = None
            inference_valid = False

            # No tiene sentido reconstruir las 170 features si
            # el track está perdido o la pose actual fue bloqueada.
            # Conservamos el buffer con missing para que, si vuelve,
            # la ventana temporal represente correctamente el hueco.
            self.window_meta = {
                "status": (
                    "TRACK PERDIDO"
                    if not self.visible
                    else "POSE BLOQUEADA"
                ),
                "n_frames": 0,
                "n_valid": 0,
                "valid_ratio": 0.0,
            }

        if inference_valid:
            self.prob_fall = float(
                classifier
                .predict_proba(
                    feature_frame
                )[0, 1]
            )

            self.raw_fall = bool(
                self.prob_fall
                >= threshold
            )

        else:
            self.prob_fall = None
            self.raw_fall = False

        torso_angle = None

        if (
            pose_for_event is not None
            and inference_allowed
        ):
            value = (
                pose_for_event.get(
                    "torso_angle_deg"
                )
            )

            if (
                value is not None
                and np.isfinite(
                    value
                )
            ):
                torso_angle = float(
                    value
                )

        event_result = (
            self.event_manager
            .update(
                now=now,
                prob_fall=(
                    self.prob_fall
                ),
                threshold=(
                    threshold
                ),
                torso_angle=(
                    torso_angle
                ),
                inference_valid=(
                    inference_valid
                ),
            )
        )

        state = (
            self.event_manager
            .current_state(
                now
            )
        )

        logger.log_inference(
            elapsed_ms=(
                elapsed_ms
            ),
            detected_people=(
                detected_people
            ),
            track=self,
            threshold=(
                threshold
            ),
            event_state=(
                state
            ),
        )

        if event_result[
            "opened"
        ]:
            print(
                f"[EVENT OPEN] "
                f"Track #{self.track_id} "
                f"| Evento "
                f"#{self.event_manager.event_id} "
                f"| P(CAIDA)="
                f"{self.prob_fall:.3f}"
            )

            logger.log_event(
                action="OPEN",
                track=self,
                event_id=(
                    self.event_manager
                    .event_id
                ),
                prob_fall=(
                    self.prob_fall
                ),
                torso_angle=(
                    torso_angle
                ),
                event_elapsed=0.0,
            )

        if event_result[
            "closed"
        ]:
            closed_event_id = (
                event_result[
                    "closed_event_id"
                ]
            )

            print(
                f"[EVENT CLOSE] "
                f"Track #{self.track_id} "
                f"| Evento "
                f"#{closed_event_id}"
            )

            logger.log_event(
                action="CLOSE",
                track=self,
                event_id=(
                    closed_event_id
                ),
                prob_fall=(
                    self.prob_fall
                ),
                torso_angle=(
                    torso_angle
                ),
                event_elapsed=(
                    event_result[
                        "elapsed"
                    ]
                ),
            )

    def update_visible(
        self,
        *,
        candidate,
        frame_index,
        elapsed_ms,
        now,
        classifier,
        threshold,
        detected_people,
        logger,
    ):
        was_missing = (
            self.missing_frames > 0
        )

        active_before = (
            self.event_manager.active
        )

        self._update_motion(
            candidate,
            frame_index,
            now,
        )

        self.visible = True
        self.missing_frames = 0
        self.ever_seen = True

        self.pose_quality = (
            self.quality_gate
            .evaluate(
                candidate
            )
        )

        pose_for_ml = (
            candidate
            if self.pose_quality[
                "accepted"
            ]
            else None
        )

        self.temporal_buffer.append(
            elapsed_ms,
            pose_for_ml,
        )

        if (
            was_missing
            and active_before
            and self.track_lost_logged
        ):
            print(
                f"[TRACK REACQUIRED] "
                f"Track #{self.track_id}"
            )

            logger.log_event(
                action="TRACK_REACQUIRED",
                track=self,
                event_id=(
                    self.event_manager
                    .event_id
                ),
                prob_fall=(
                    self.prob_fall
                ),
                torso_angle=(
                    candidate.get(
                        "torso_angle_deg"
                    )
                ),
                event_elapsed=(
                    self.event_manager
                    .current_state(
                        now
                    )[
                        "elapsed"
                    ]
                ),
            )

            self.track_lost_logged = False

        self._run_inference(
            elapsed_ms=(
                elapsed_ms
            ),
            now=(
                now
            ),
            classifier=(
                classifier
            ),
            threshold=(
                threshold
            ),
            detected_people=(
                detected_people
            ),
            logger=(
                logger
            ),
            pose_for_event=(
                candidate
            ),
            inference_allowed=(
                bool(
                    self.pose_quality[
                        "accepted"
                    ]
                )
            ),
        )

    def update_missing(
        self,
        *,
        elapsed_ms,
        now,
        classifier,
        threshold,
        detected_people,
        logger,
    ):
        self.visible = False
        self.missing_frames += 1

        self.pose_quality = (
            self.quality_gate
            .evaluate(
                None
            )
        )

        self.temporal_buffer.append(
            elapsed_ms,
            None,
        )

        if (
            self.event_manager.active
            and not self.track_lost_logged
        ):
            self.track_lost_logged = True

            print(
                f"[TRACK LOST] "
                f"Track #{self.track_id} "
                f"| evento sigue ACTIVO"
            )

            logger.log_event(
                action="TRACK_LOST",
                track=self,
                event_id=(
                    self.event_manager
                    .event_id
                ),
                prob_fall=(
                    self.prob_fall
                ),
                torso_angle=None,
                event_elapsed=(
                    self.event_manager
                    .current_state(
                        now
                    )[
                        "elapsed"
                    ]
                ),
            )

        self._run_inference(
            elapsed_ms=(
                elapsed_ms
            ),
            now=(
                now
            ),
            classifier=(
                classifier
            ),
            threshold=(
                threshold
            ),
            detected_people=(
                detected_people
            ),
            logger=(
                logger
            ),
            pose_for_event=None,
            inference_allowed=False,
        )

    def should_remove(
        self,
    ):
        # Un evento activo jamás se marca como recuperado por desaparecer.
        # Conservamos el track pendiente para reacople / futura resolución manual.
        if self.event_manager.active:
            return False

        return (
            self.missing_frames
            > TRACK_MAX_MISSING_FRAMES
        )


def solve_global_assignment(
    tracks,
    candidates,
):
    """
    Asignación exacta de costo mínimo, sin SciPy.

    Como MAX_POSES=10, una DP con bitmask sobre candidatos es pequeña:
    máximo 2^10 estados por track.

    Prioridad:
    1) maximizar cantidad de matches válidos;
    2) minimizar costo total.
    """
    n_tracks = len(
        tracks
    )

    n_candidates = len(
        candidates
    )

    if (
        n_tracks == 0
        or n_candidates == 0
    ):
        return []

    costs = []

    for track in tracks:
        row = []

        for candidate in candidates:
            row.append(
                track.match_cost(
                    candidate
                )
            )

        costs.append(
            row
        )

    memo = {}

    def dp(
        track_index,
        used_mask,
    ):
        key = (
            track_index,
            used_mask,
        )

        if key in memo:
            return memo[key]

        if (
            track_index
            >= n_tracks
        ):
            result = (
                0,
                0.0,
                (),
            )

            memo[
                key
            ] = result

            return result

        # Opción: track sin match.
        best_matches, best_cost, best_pairs = (
            dp(
                track_index + 1,
                used_mask,
            )
        )

        for candidate_index in range(
            n_candidates
        ):
            if (
                used_mask
                & (
                    1
                    << candidate_index
                )
            ):
                continue

            cost = costs[
                track_index
            ][
                candidate_index
            ]

            if cost is None:
                continue

            (
                rest_matches,
                rest_cost,
                rest_pairs,
            ) = dp(
                track_index + 1,
                used_mask
                | (
                    1
                    << candidate_index
                ),
            )

            candidate_matches = (
                rest_matches + 1
            )

            candidate_cost = (
                rest_cost
                + cost
            )

            candidate_pairs = (
                (
                    (
                        track_index,
                        candidate_index,
                        cost,
                    ),
                )
                + rest_pairs
            )

            better = False

            if (
                candidate_matches
                > best_matches
            ):
                better = True

            elif (
                candidate_matches
                == best_matches
                and candidate_cost
                < best_cost
            ):
                better = True

            if better:
                best_matches = (
                    candidate_matches
                )

                best_cost = (
                    candidate_cost
                )

                best_pairs = (
                    candidate_pairs
                )

        result = (
            best_matches,
            best_cost,
            best_pairs,
        )

        memo[
            key
        ] = result

        return result

    _, _, pairs = dp(
        0,
        0,
    )

    return list(
        pairs
    )


class PersonTrackManager:
    def __init__(
        self,
        *,
        feature_columns,
        classifier,
        threshold,
        logger,
    ):
        self.feature_columns = list(
            feature_columns
        )

        self.classifier = (
            classifier
        )

        self.threshold = float(
            threshold
        )

        self.logger = (
            logger
        )

        self.tracks = {}
        self.next_track_id = 1

    def _create_track(
        self,
    ):
        track_id = (
            self.next_track_id
        )

        self.next_track_id += 1

        track = PersonTrack(
            track_id=(
                track_id
            ),
            feature_columns=(
                self.feature_columns
            ),
        )

        self.tracks[
            track_id
        ] = track

        print(
            f"[TRACK NEW] "
            f"Persona #{track_id}"
        )

        return track

    def update(
        self,
        *,
        candidates,
        frame_index,
        elapsed_ms,
        now,
        detected_people,
    ):
        existing_tracks = list(
            self.tracks.values()
        )

        pairs = (
            solve_global_assignment(
                existing_tracks,
                candidates,
            )
        )

        matched_track_indexes = set()
        matched_candidate_indexes = set()

        visible_pairs = []

        for (
            track_index,
            candidate_index,
            _cost,
        ) in pairs:
            track = (
                existing_tracks[
                    track_index
                ]
            )

            candidate = (
                candidates[
                    candidate_index
                ]
            )

            matched_track_indexes.add(
                track_index
            )

            matched_candidate_indexes.add(
                candidate_index
            )

            track.update_visible(
                candidate=(
                    candidate
                ),
                frame_index=(
                    frame_index
                ),
                elapsed_ms=(
                    elapsed_ms
                ),
                now=(
                    now
                ),
                classifier=(
                    self.classifier
                ),
                threshold=(
                    self.threshold
                ),
                detected_people=(
                    detected_people
                ),
                logger=(
                    self.logger
                ),
            )

            visible_pairs.append(
                (
                    track,
                    candidate,
                )
            )

        for track_index, track in enumerate(
            existing_tracks
        ):
            if (
                track_index
                in matched_track_indexes
            ):
                continue

            track.update_missing(
                elapsed_ms=(
                    elapsed_ms
                ),
                now=(
                    now
                ),
                classifier=(
                    self.classifier
                ),
                threshold=(
                    self.threshold
                ),
                detected_people=(
                    detected_people
                ),
                logger=(
                    self.logger
                ),
            )

        for candidate_index, candidate in enumerate(
            candidates
        ):
            if (
                candidate_index
                in matched_candidate_indexes
            ):
                continue

            track = (
                self._create_track()
            )

            track.update_visible(
                candidate=(
                    candidate
                ),
                frame_index=(
                    frame_index
                ),
                elapsed_ms=(
                    elapsed_ms
                ),
                now=(
                    now
                ),
                classifier=(
                    self.classifier
                ),
                threshold=(
                    self.threshold
                ),
                detected_people=(
                    detected_people
                ),
                logger=(
                    self.logger
                ),
            )

            visible_pairs.append(
                (
                    track,
                    candidate,
                )
            )

        remove_ids = [
            track_id
            for track_id, track
            in self.tracks.items()
            if track.should_remove()
        ]

        for track_id in remove_ids:
            print(
                f"[TRACK END] "
                f"Persona #{track_id}"
            )

            del self.tracks[
                track_id
            ]

        return visible_pairs

    def active_tracks(
        self,
    ):
        return list(
            self.tracks.values()
        )


# ============================================================
# LOGGING MULTIPERSONA
# ============================================================

class RealtimeLogger:
    def __init__(self):
        stamp = datetime.now().strftime(
            "%Y%m%d_%H%M%S"
        )

        self.folder = (
            LOG_ROOT
            / f"multiperson_session_{stamp}"
        )

        self.folder.mkdir(
            parents=True,
            exist_ok=False,
        )

        self.inference_path = (
            self.folder
            / "inferencias_multipersona.csv"
        )

        self.event_path = (
            self.folder
            / "eventos_multipersona.csv"
        )

        self.inference_file = (
            self.inference_path.open(
                "w",
                newline="",
                encoding="utf-8",
            )
        )

        self.event_file = (
            self.event_path.open(
                "w",
                newline="",
                encoding="utf-8",
            )
        )

        self.inference_fields = [
            "timestamp",
            "elapsed_ms",
            "detected_people",
            "track_id",
            "track_visible",
            "missing_frames",
            "prob_fall",
            "threshold",
            "raw_fall",
            "event_active",
            "event_id",
            "event_elapsed_s",
            "torso_angle_deg",
            "bbox_width",
            "bbox_height",
            "bbox_aspect_ratio_width_height",
            "window_frames",
            "window_valid_frames",
            "window_valid_ratio",
            "window_status",
            "pose_quality_ok",
            "pose_quality_reason",
            "pose_quality_stable_streak",
            "pose_quality_lower_visible_points",
            "pose_quality_keypoints_in_frame",
            "pose_quality_center_jump",
            "pose_quality_median_keypoint_jump",
            "pose_quality_torso_angle_jump",
        ]

        self.event_fields = [
            "timestamp",
            "action",
            "track_id",
            "event_id",
            "prob_fall",
            "torso_angle_deg",
            "event_elapsed_s",
        ]

        self.inference_writer = (
            csv.DictWriter(
                self.inference_file,
                fieldnames=(
                    self.inference_fields
                ),
            )
        )

        self.event_writer = (
            csv.DictWriter(
                self.event_file,
                fieldnames=(
                    self.event_fields
                ),
            )
        )

        self.inference_writer.writeheader()
        self.event_writer.writeheader()

        self.inference_file.flush()
        self.event_file.flush()

    def log_inference(
        self,
        *,
        elapsed_ms,
        detected_people,
        track,
        threshold,
        event_state,
    ):
        pose = (
            track.last_pose
            if track.visible
            else None
        )

        quality = (
            track.pose_quality
        )

        meta = (
            track.window_meta
        )

        self.inference_writer.writerow({
            "timestamp": (
                datetime.now()
                .isoformat()
            ),
            "elapsed_ms": int(
                elapsed_ms
            ),
            "detected_people": int(
                detected_people
            ),
            "track_id": int(
                track.track_id
            ),
            "track_visible": int(
                bool(
                    track.visible
                )
            ),
            "missing_frames": int(
                track.missing_frames
            ),
            "prob_fall": (
                ""
                if track.prob_fall
                is None
                else float(
                    track.prob_fall
                )
            ),
            "threshold": float(
                threshold
            ),
            "raw_fall": int(
                bool(
                    track.raw_fall
                )
            ),
            "event_active": int(
                bool(
                    event_state[
                        "active"
                    ]
                )
            ),
            "event_id": (
                ""
                if event_state[
                    "event_id"
                ]
                is None
                else int(
                    event_state[
                        "event_id"
                    ]
                )
            ),
            "event_elapsed_s": float(
                event_state[
                    "elapsed"
                ]
            ),
            "torso_angle_deg": (
                ""
                if pose is None
                else pose.get(
                    "torso_angle_deg",
                    "",
                )
            ),
            "bbox_width": (
                ""
                if pose is None
                else pose.get(
                    "bbox_width",
                    "",
                )
            ),
            "bbox_height": (
                ""
                if pose is None
                else pose.get(
                    "bbox_height",
                    "",
                )
            ),
            "bbox_aspect_ratio_width_height": (
                ""
                if pose is None
                else pose.get(
                    "bbox_aspect_ratio_width_height",
                    "",
                )
            ),
            "window_frames": int(
                meta.get(
                    "n_frames",
                    0,
                )
            ),
            "window_valid_frames": int(
                meta.get(
                    "n_valid",
                    0,
                )
            ),
            "window_valid_ratio": float(
                meta.get(
                    "valid_ratio",
                    0.0,
                )
            ),
            "window_status": str(
                meta.get(
                    "status",
                    "",
                )
            ),
            "pose_quality_ok": int(
                bool(
                    quality.get(
                        "accepted",
                        False,
                    )
                )
            ),
            "pose_quality_reason": str(
                quality.get(
                    "reason",
                    "",
                )
            ),
            "pose_quality_stable_streak": int(
                quality.get(
                    "stable_streak",
                    0,
                )
            ),
            "pose_quality_lower_visible_points": int(
                quality.get(
                    "lower_visible_points",
                    0,
                )
            ),
            "pose_quality_keypoints_in_frame": int(
                quality.get(
                    "keypoints_in_frame",
                    0,
                )
            ),
            "pose_quality_center_jump": (
                ""
                if quality.get(
                    "center_jump"
                )
                is None
                else float(
                    quality[
                        "center_jump"
                    ]
                )
            ),
            "pose_quality_median_keypoint_jump": (
                ""
                if quality.get(
                    "median_keypoint_jump"
                )
                is None
                else float(
                    quality[
                        "median_keypoint_jump"
                    ]
                )
            ),
            "pose_quality_torso_angle_jump": (
                ""
                if quality.get(
                    "torso_angle_jump"
                )
                is None
                else float(
                    quality[
                        "torso_angle_jump"
                    ]
                )
            ),
        })

        self.inference_file.flush()

    def log_event(
        self,
        *,
        action,
        track,
        event_id,
        prob_fall,
        torso_angle,
        event_elapsed,
    ):
        self.event_writer.writerow({
            "timestamp": (
                datetime.now()
                .isoformat()
            ),
            "action": str(
                action
            ),
            "track_id": int(
                track.track_id
            ),
            "event_id": int(
                event_id
            ),
            "prob_fall": (
                ""
                if prob_fall
                is None
                else float(
                    prob_fall
                )
            ),
            "torso_angle_deg": (
                ""
                if torso_angle
                is None
                or not np.isfinite(
                    torso_angle
                )
                else float(
                    torso_angle
                )
            ),
            "event_elapsed_s": float(
                event_elapsed
            ),
        })

        self.event_file.flush()

    def close(self):
        self.inference_file.close()
        self.event_file.close()


# ============================================================
# DIBUJO MULTIPERSONA
# ============================================================

def draw_track_pose(
    frame,
    landmarks,
    track,
    width,
    height,
    show_label=True,
):
    event_active = (
        track.event_manager.active
    )

    quality_ok = bool(
        track.pose_quality.get(
            "accepted",
            False,
        )
    )

    if event_active:
        line_color = (
            0,
            0,
            255,
        )

        point_color = (
            0,
            0,
            255,
        )

    elif not quality_ok:
        line_color = (
            0,
            255,
            255,
        )

        point_color = (
            0,
            165,
            255,
        )

    else:
        line_color = (
            0,
            255,
            0,
        )

        point_color = (
            255,
            255,
            0,
        )

    for (
        start_idx,
        end_idx,
    ) in POSE_CONNECTIONS:
        a = landmarks[
            start_idx
        ]

        b = landmarks[
            end_idx
        ]

        cv2.line(
            frame,
            (
                int(
                    a.x
                    * width
                ),
                int(
                    a.y
                    * height
                ),
            ),
            (
                int(
                    b.x
                    * width
                ),
                int(
                    b.y
                    * height
                ),
            ),
            line_color,
            2,
        )

    for landmark in landmarks:
        cv2.circle(
            frame,
            (
                int(
                    landmark.x
                    * width
                ),
                int(
                    landmark.y
                    * height
                ),
            ),
            4,
            point_color,
            -1,
        )

    if not show_label:
        return

    pose = (
        track.last_pose
    )

    if pose is None:
        return

    x = int(
        max(
            0.0,
            float(
                pose[
                    "center_x"
                ]
            )
            - 0.12,
        )
        * width
    )

    y = int(
        max(
            0.05,
            float(
                pose[
                    "center_y"
                ]
            )
            - 0.18,
        )
        * height
    )

    prob_text = (
        "--"
        if track.prob_fall
        is None
        else f"{track.prob_fall:.2f}"
    )

    if event_active:
        state_text = (
            "CAIDA"
        )

    elif not quality_ok:
        state_text = (
            "POSE BLOQ."
        )

    elif track.raw_fall:
        state_text = (
            "POSIBLE CAIDA"
        )

    else:
        state_text = (
            "NORMAL"
        )

    cv2.putText(
        frame,
        (
            f"Persona #{track.track_id} "
            f"| P={prob_text} "
            f"| {state_text}"
        ),
        (
            x,
            y,
        ),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (
            255,
            255,
            255,
        ),
        2,
    )


def draw_global_panel(
    frame,
    *,
    detected_people,
    tracks,
    threshold,
):
    active_events = [
        track
        for track in tracks
        if track.event_manager.active
    ]

    visible_tracks = [
        track
        for track in tracks
        if track.visible
    ]

    lost_events = [
        track
        for track in active_events
        if not track.visible
    ]

    panel_h = (
        105
        + 28
        * min(
            len(
                active_events
            ),
            4,
        )
    )

    cv2.rectangle(
        frame,
        (0, 0),
        (
            frame.shape[1],
            panel_h,
        ),
        (
            0,
            0,
            0,
        ),
        -1,
    )

    cv2.putText(
        frame,
        (
            "VisionWarden - Deteccion multipersona"
        ),
        (
            20,
            30,
        ),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.72,
        (
            255,
            255,
            255,
        ),
        2,
    )

    cv2.putText(
        frame,
        (
            f"MediaPipe: "
            f"{detected_people} poses "
            f"| personas visibles: "
            f"{len(visible_tracks)} "
            f"| eventos activos: "
            f"{len(active_events)} "
            f"| umbral={threshold:.2f}"
        ),
        (
            20,
            60,
        ),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (
            220,
            220,
            220,
        ),
        1,
    )

    if not active_events:
        cv2.putText(
            frame,
            "SIN CAIDAS ACTIVAS",
            (
                20,
                88,
            ),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.58,
            (
                0,
                255,
                0,
            ),
            2,
        )

    else:
        y = 88

        for track in (
            active_events[:4]
        ):
            state = (
                track.event_manager
                .current_state(
                    time.monotonic()
                )
            )

            lost_text = (
                " | TRACK PERDIDO"
                if not track.visible
                else ""
            )

            cv2.putText(
                frame,
                (
                    f"ALERTA Persona "
                    f"#{track.track_id} "
                    f"| {state['elapsed']:.1f}s"
                    f"{lost_text}"
                ),
                (
                    20,
                    y,
                ),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.56,
                (
                    0,
                    0,
                    255,
                ),
                2,
            )

            y += 28

    if lost_events:
        cv2.putText(
            frame,
            (
                "No se asume recuperacion "
                "si un track desaparece."
            ),
            (
                max(
                    20,
                    frame.shape[1]
                    - 410,
                ),
                30,
            ),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (
                0,
                255,
                255,
            ),
            1,
        )


# ============================================================
# RTSP: decodificación en thread + última imagen disponible
# ============================================================

def open_rtsp_capture():
    cap = cv2.VideoCapture(RTSP_URL, cv2.CAP_FFMPEG)
    if not cap.isOpened():
        # Algunas instalaciones Windows usan otro backend.
        cap.release()
        cap = cv2.VideoCapture(RTSP_URL)
    if cap.isOpened():
        cap.set(cv2.CAP_PROP_BUFFERSIZE, RTSP_BUFFER_SIZE)
    return cap


class LatestFrameCapture:
    """Un hilo lee RTSP continuamente y conserva SOLO el último frame.

    seq permite contar cuántos frames decodificados se descartaron mientras
    MediaPipe estaba ocupado. No asegura que el frame ya esté 'en vivo'
    respecto al sensor, pues puede existir latencia en cámara/red/FFmpeg.
    """
    def __init__(self):
        self._cv = threading.Condition()
        self._stop = threading.Event()
        self._thread = None
        self._frame = None
        self._frame_at = None
        self._seq = 0
        self._status = "INICIANDO"
        self._reconnects = 0
        self._read_times = deque(maxlen=200)

    def start(self):
        self._thread = threading.Thread(
            target=self._reader, name="VisionWarden-RTSP", daemon=True
        )
        self._thread.start()

    def _reader(self):
        cap = None
        try:
            while not self._stop.is_set():
                try:
                    if cap is None or not cap.isOpened():
                        with self._cv:
                            self._status = "CONECTANDO"
                            self._frame = None
                            self._cv.notify_all()
                        cap = open_rtsp_capture()
                        if not cap.isOpened():
                            cap.release()
                            cap = None
                            with self._cv:
                                self._status = "REINTENTANDO"
                            self._stop.wait(RTSP_RECONNECT_DELAY_SECONDS)
                            continue
                        print("[RTSP] Stream conectado/reconectado.")

                    ok, frame = cap.read()
                    timestamp = time.monotonic()
                    if not ok or frame is None:
                        with self._cv:
                            self._status = "RECONEXION"
                            self._frame = None
                            self._reconnects += 1
                            self._cv.notify_all()
                        print("[RTSP] Lectura fallida. Reconectando en segundo plano...")
                        cap.release()
                        cap = None
                        self._stop.wait(RTSP_RECONNECT_DELAY_SECONDS)
                        continue

                    with self._cv:
                        self._seq += 1
                        self._frame = frame
                        self._frame_at = timestamp
                        self._status = "OK"
                        self._read_times.append(timestamp)
                        self._cv.notify_all()
                except Exception as exc:
                    # Nunca imprimir RTSP_URL (puede contener credenciales).
                    print(f"[RTSP] Error de captura ({type(exc).__name__}). Reintentando...")
                    if cap is not None:
                        try:
                            cap.release()
                        except Exception:
                            pass
                        cap = None
                    with self._cv:
                        self._status = "RECONEXION"
                        self._frame = None
                        self._reconnects += 1
                        self._cv.notify_all()
                    self._stop.wait(RTSP_RECONNECT_DELAY_SECONDS)
        finally:
            if cap is not None:
                cap.release()
            with self._cv:
                self._status = "DETENIDA"
                self._cv.notify_all()

    def next_frame(self, last_seq, timeout=RTSP_FRAME_WAIT_SECONDS):
        with self._cv:
            if self._seq <= last_seq or self._frame is None:
                self._cv.wait_for(
                    lambda: self._stop.is_set() or (
                        self._seq > last_seq and self._frame is not None
                    ),
                    timeout=timeout,
                )
            if self._seq <= last_seq or self._frame is None:
                return None
            # .read devuelve un nuevo array por frame; no se modifica después.
            return (self._seq, self._frame_at, self._frame)

    def stats(self):
        with self._cv:
            now = time.monotonic()
            recent = [t for t in self._read_times if t >= now - 5.0]
            fps = (
                (len(recent) - 1) / max(recent[-1] - recent[0], 1e-6)
                if len(recent) >= 2 else 0.0
            )
            return self._status, fps, self._reconnects

    def stop(self):
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                print("[RTSP] El lector sigue liberando el stream en segundo plano.")


class PerformanceMonitor:
    def __init__(self, folder):
        self.times = deque()
        self.last_seq = 0
        self.skipped = 0
        self.latest = {}
        self.log_path = folder / "rendimiento_multipersona.csv"
        self.file = self.log_path.open("w", newline="", encoding="utf-8")
        self.writer = csv.DictWriter(self.file, fieldnames=[
            "timestamp", "processed_fps", "rtsp_read_fps", "pose_ms",
            "tracking_ms", "process_ms", "decoded_frame_age_ms",
            "skipped_decoded_frames", "rtsp_status", "rtsp_reconnects",
            "width", "height", "people",
        ])
        self.writer.writeheader()
        self.next_log_at = 0.0

    def update(self, capture, seq, captured_at, pose_ms, tracking_ms,
               process_ms, width, height, people):
        now = time.monotonic()
        self.times.append(now)
        while self.times and self.times[0] < now - 5.0:
            self.times.popleft()
        fps = (len(self.times) - 1) / (self.times[-1] - self.times[0]) if len(self.times) > 1 else 0.0
        if self.last_seq:
            self.skipped += max(0, seq - self.last_seq - 1)
        self.last_seq = seq
        status, read_fps, reconnects = capture.stats()
        age_ms = max(0.0, (now - captured_at) * 1000.0)
        values = {
            "timestamp": datetime.now().isoformat(),
            "processed_fps": round(fps, 2), "rtsp_read_fps": round(read_fps, 2),
            "pose_ms": round(pose_ms, 1), "tracking_ms": round(tracking_ms, 1),
            "process_ms": round(process_ms, 1),
            "decoded_frame_age_ms": round(age_ms, 1),
            "skipped_decoded_frames": self.skipped,
            "rtsp_status": status, "rtsp_reconnects": reconnects,
            "width": width, "height": height, "people": people,
        }
        self.latest = values
        if now >= self.next_log_at:
            self.writer.writerow(values)
            self.file.flush()
            self.next_log_at = now + 1.0
        return values

    def close(self):
        self.file.close()


def draw_performance(frame, data):
    if not data:
        return
    text = (
        f"FPS IA={data['processed_fps']:.1f} "
        f"RTSP={data['rtsp_read_fps']:.1f} | "
        f"Pose={data['pose_ms']:.0f}ms "
        f"Tracking/ML={data['tracking_ms']:.0f}ms | "
        f"Edad decode={data['decoded_frame_age_ms']:.0f}ms "
        f"| Saltados={data['skipped_decoded_frames']}"
    )
    h, w = frame.shape[:2]
    cv2.rectangle(frame, (0, h - 31), (w, h), (0, 0, 0), -1)
    cv2.putText(frame, text, (12, h-10), cv2.FONT_HERSHEY_SIMPLEX,
                0.47, (255, 255, 255), 1, cv2.LINE_AA)


# ============================================================
# MAIN
# ============================================================

def main():
    if not RTSP_URL:
        raise RuntimeError(
            "Falta VISIONWARDEN_RTSP_URL en el archivo .env de la raíz del proyecto."
        )

    classifier, feature_columns, threshold = load_classifier()
    landmarker = create_landmarker()
    logger = RealtimeLogger()
    performance = PerformanceMonitor(logger.folder)
    track_manager = PersonTrackManager(
        feature_columns=feature_columns,
        classifier=classifier,
        threshold=threshold,
        logger=logger,
    )
    capture = LatestFrameCapture()
    capture.start()

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(WINDOW_NAME, 1200, 700)

    print("\n" + "=" * 70)
    print("VISIONWARDEN v2 MULTIPERSONA - LOW LATENCY")
    print("=" * 70)
    print(f"Modelo RF: {CLASSIFIER_PATH.name} | umbral={threshold:.2f}")
    print(f"Procesamiento: {'original' if PROCESS_WIDTH == 0 else str(PROCESS_WIDTH) + ' px ancho'}")
    print("Captura: hilo independiente, solo último frame, sin cola acumulada.")
    print("Ventanas sin cobertura temporal suficiente: bloqueadas.")
    print("Los eventos activos NO se cierran por pérdida de track o RTSP.")
    print(f"Logs: {logger.folder}")
    print("Q = salir | R = mostrar última métrica")

    start_monotonic = time.monotonic()
    last_mp_timestamp_ms = -1
    frame_index = 0
    last_seq = 0
    last_received_at = time.monotonic()
    last_rtsp_status = None

    try:
        while True:
            packet = capture.next_frame(last_seq)
            if packet is None:
                status, read_fps, reconnects = capture.stats()
                if status != last_rtsp_status:
                    print(f"[RTSP] Estado: {status} | reconexiones: {reconnects}")
                    last_rtsp_status = status
                if time.monotonic() - last_received_at > RTSP_STARTUP_WAIT_SECONDS and last_seq == 0:
                    print("[RTSP] Todavía sin frames; se siguen intentando reconexiones.")
                    last_received_at = time.monotonic()
                # Se preservan alertas abiertas; NO se inventan recuperaciones.
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
                continue

            seq, captured_at, frame = packet
            if seq <= last_seq:
                continue
            last_seq = seq
            last_received_at = time.monotonic()
            process_started_at = time.monotonic()
            now = captured_at
            elapsed_ms = max(0, int(round((captured_at - start_monotonic)*1000)))
            mp_timestamp_ms = max(elapsed_ms, last_mp_timestamp_ms + 1)
            last_mp_timestamp_ms = mp_timestamp_ms

            if PROCESS_WIDTH > 0 and frame.shape[1] > PROCESS_WIDTH:
                new_height = max(1, round(frame.shape[0] * PROCESS_WIDTH / frame.shape[1]))
                frame = cv2.resize(frame, (PROCESS_WIDTH, new_height), interpolation=cv2.INTER_AREA)

            height, width = frame.shape[:2]
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            rgb.flags.writeable = False
            mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
            result = landmarker.detect_for_video(mp_image, mp_timestamp_ms)
            pose_ms = (time.monotonic() - process_started_at) * 1000

            detected_people = len(result.pose_landmarks)
            candidates = []
            for pose_index, landmarks in enumerate(result.pose_landmarks):
                candidate = raw_pose_from_landmarks(
                    landmarks=landmarks, pose_index=pose_index,
                    width=width, height=height,
                )
                if candidate is not None:
                    candidates.append(candidate)

            visible_pairs = track_manager.update(
                candidates=candidates, frame_index=frame_index,
                elapsed_ms=elapsed_ms, now=now,
                detected_people=detected_people,
            )
            tracking_ms = (time.monotonic() - process_started_at)*1000 - pose_ms

            if VIDEO_MODE != "clean":
                for track, candidate in visible_pairs:
                    pose_index = int(candidate["pose_index_frame"])
                    if 0 <= pose_index < len(result.pose_landmarks):
                        draw_track_pose(frame=frame,
                                        landmarks=result.pose_landmarks[pose_index],
                                        track=track, width=width, height=height,
                                        show_label=(VIDEO_MODE == "debug"))

            if VIDEO_MODE == "debug":
                draw_global_panel(
                    frame, detected_people=detected_people,
                    tracks=track_manager.active_tracks(), threshold=threshold,
                )
            data = performance.update(
                capture=capture, seq=seq, captured_at=captured_at,
                pose_ms=pose_ms, tracking_ms=tracking_ms,
                process_ms=(time.monotonic()-process_started_at)*1000,
                width=width, height=height, people=detected_people,
            )
            if VIDEO_MODE == "debug":
                draw_performance(frame, data)
            cv2.imshow(WINDOW_NAME, frame)
            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            if key == ord("r"):
                print("[PERF]", data)
            frame_index += 1
    finally:
        capture.stop()
        landmarker.close()
        performance.close()
        logger.close()
        cv2.destroyAllWindows()
        print("VisionWarden low-latency finalizado.")
        print(f"Logs guardados en: {logger.folder}")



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
