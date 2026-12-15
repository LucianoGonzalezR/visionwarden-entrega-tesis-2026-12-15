"""
FallGuard - Main tiempo real v2 + gestión de eventos

Versión integrada del prototipo:
- RTSP desde .env
- MediaPipe Pose Landmarker Full
- Detección multipersona visual (hasta MAX_POSES)
- Selección de una persona principal para el clasificador temporal
- Random Forest v2 congelado
- Threshold cargado desde el propio bundle .joblib
- Ventana temporal de 1.5 s / inferencia cada 250 ms
- Mismas 170 features usadas en entrenamiento
- Filtro de calidad de pose para bloquear esqueletos parciales/inestables
- Gestión de eventos para evitar duplicados
- Recuperación: probabilidad baja + torso nuevamente vertical sostenido
- Logging CSV de inferencias y eventos

IMPORTANTE:
- El clasificador v2 todavía evalúa UNA persona principal por vez.
- El resto de las personas sí se dibujan, pero la clasificación multipersona
  persistente queda para la siguiente etapa de integración.

Requisitos:
    pip install opencv-python mediapipe numpy pandas joblib python-dotenv

.env en la raíz del proyecto:
    FALLGUARD_RTSP_URL=rtsp://...

Modelo esperado:
    modelos_fallguard/
      rf_v2_20261006_115336/
        modelo_random_forest_v2.joblib
"""

from __future__ import annotations

import csv
import math
import os
import time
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
    "FALLGUARD_RTSP_URL",
    "",
).strip()

POSE_MODEL_PATH = (
    BASE_DIR
    / "models"
    / "pose_landmarker_full.task"
)

CLASSIFIER_PATH = (
    BASE_DIR
    / "modelos_fallguard"
    / "rf_v2_20261006_115336"
    / "modelo_random_forest_v2.joblib"
)

WINDOW_NAME = "FallGuard v2 - Deteccion de caidas"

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
# Esta capa NO modifica el modelo v2 ni su threshold.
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

# Logging
LOG_ROOT = BASE_DIR / "logs_fallguard_realtime"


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
# CARGA DEL MODELO v2
# ============================================================

def load_classifier():
    if not CLASSIFIER_PATH.is_file():
        raise FileNotFoundError(
            "No encontré el modelo v2 congelado:\n"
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
            "Las features/orden del modelo v2 no coinciden "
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
# SELECCIÓN DE PERSONA PRINCIPAL
# ============================================================

class PrimaryPoseSelector:
    def __init__(
        self,
        reset_after_frames=10,
    ):
        self.reset_after_frames = (
            reset_after_frames
        )

        self.previous_center = None
        self.previous_bbox_h = None
        self.previous_frame = None

    def select(
        self,
        candidates,
        frame_index,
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

        elif (
            self.previous_center
            is None
        ):
            chosen = max(
                candidates,
                key=pose_quality,
            )

        else:
            chosen = None
            best_score = None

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

                quality = pose_quality(
                    candidate
                )

                score = (
                    4.0
                    * distance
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
                chosen[
                    "center_x"
                ]
            ),
            float(
                chosen[
                    "center_y"
                ]
            ),
        )

        self.previous_bbox_h = float(
            chosen[
                "bbox_height"
            ]
        )

        self.previous_frame = int(
            frame_index
        )

        return chosen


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

    df["torso_scale"] = (
        np.sqrt(
            dx * dx
            + dy * dy
        )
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
            - df[
                "hip_x"
            ]
        ) / df[
            "torso_scale"
        ]

        df[
            f"{name}_rel_y"
        ] = (
            df[
                f"{name}_y"
            ]
            - df[
                "hip_y"
            ]
        ) / df[
            "torso_scale"
        ]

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

                print(
                    f"[EVENT OPEN] "
                    f"#{self.event_id} "
                    f"P(FALL)="
                    f"{prob_fall:.3f}"
                )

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

                    print(
                        f"[EVENT CLOSE] "
                        f"#{closed_event_id} "
                        f"duracion="
                        f"{elapsed:.2f}s"
                    )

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
                event_elapsed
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
# LOGGING
# ============================================================

class RealtimeLogger:
    def __init__(self):
        stamp = datetime.now().strftime(
            "%Y%m%d_%H%M%S"
        )

        self.folder = (
            LOG_ROOT
            / f"session_{stamp}"
        )

        self.folder.mkdir(
            parents=True,
            exist_ok=False,
        )

        self.inference_path = (
            self.folder
            / "inferencias_realtime.csv"
        )

        self.event_path = (
            self.folder
            / "eventos_realtime.csv"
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
        prob_fall,
        threshold,
        raw_fall,
        event_state,
        selected_pose,
        window_meta,
        pose_quality,
    ):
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
            "prob_fall": (
                ""
                if prob_fall
                is None
                else float(
                    prob_fall
                )
            ),
            "threshold": float(
                threshold
            ),
            "raw_fall": int(
                bool(
                    raw_fall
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
                if selected_pose
                is None
                else selected_pose.get(
                    "torso_angle_deg",
                    "",
                )
            ),
            "bbox_width": (
                ""
                if selected_pose
                is None
                else selected_pose.get(
                    "bbox_width",
                    "",
                )
            ),
            "bbox_height": (
                ""
                if selected_pose
                is None
                else selected_pose.get(
                    "bbox_height",
                    "",
                )
            ),
            "bbox_aspect_ratio_width_height": (
                ""
                if selected_pose
                is None
                else selected_pose.get(
                    "bbox_aspect_ratio_width_height",
                    "",
                )
            ),
            "window_frames": int(
                window_meta.get(
                    "n_frames",
                    0,
                )
            ),
            "window_valid_frames": int(
                window_meta.get(
                    "n_valid",
                    0,
                )
            ),
            "window_valid_ratio": float(
                window_meta.get(
                    "valid_ratio",
                    0.0,
                )
            ),
            "window_status": str(
                window_meta.get(
                    "status",
                    "",
                )
            ),
            "pose_quality_ok": int(
                bool(
                    pose_quality.get(
                        "accepted",
                        False,
                    )
                )
            ),
            "pose_quality_reason": str(
                pose_quality.get(
                    "reason",
                    "",
                )
            ),
            "pose_quality_stable_streak": int(
                pose_quality.get(
                    "stable_streak",
                    0,
                )
            ),
            "pose_quality_lower_visible_points": int(
                pose_quality.get(
                    "lower_visible_points",
                    0,
                )
            ),
            "pose_quality_keypoints_in_frame": int(
                pose_quality.get(
                    "keypoints_in_frame",
                    0,
                )
            ),
            "pose_quality_center_jump": (
                ""
                if pose_quality.get(
                    "center_jump"
                )
                is None
                else float(
                    pose_quality[
                        "center_jump"
                    ]
                )
            ),
            "pose_quality_median_keypoint_jump": (
                ""
                if pose_quality.get(
                    "median_keypoint_jump"
                )
                is None
                else float(
                    pose_quality[
                        "median_keypoint_jump"
                    ]
                )
            ),
            "pose_quality_torso_angle_jump": (
                ""
                if pose_quality.get(
                    "torso_angle_jump"
                )
                is None
                else float(
                    pose_quality[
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
# DIBUJO
# ============================================================

def draw_pose(
    frame,
    landmarks,
    pose_index,
    width,
    height,
    is_primary=False,
):
    line_color = (
        (0, 255, 255)
        if is_primary
        else (0, 255, 0)
    )

    point_color = (
        (0, 165, 255)
        if is_primary
        else (0, 0, 255)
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
            4,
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
        hip_x
        * width
    )

    hip_pixel_y = int(
        hip_y
        * height
    )

    angle = (
        calculate_torso_angle(
            landmarks,
            width,
            height,
        )
    )

    label = (
        f"Pose {pose_index + 1}"
    )

    if is_primary:
        label += " [ML]"

    cv2.putText(
        frame,
        label,
        (
            hip_pixel_x - 55,
            hip_pixel_y - 30,
        ),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.62,
        (255, 255, 255),
        2,
    )

    if np.isfinite(
        angle
    ):
        cv2.putText(
            frame,
            f"{angle:.1f} deg",
            (
                hip_pixel_x - 55,
                hip_pixel_y,
            ),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 255),
            2,
        )


def draw_status_panel(
    frame,
    *,
    detected_people,
    threshold,
    prob_fall,
    raw_fall,
    event_state,
    window_status,
    pose_quality,
):
    panel_h = 225

    cv2.rectangle(
        frame,
        (0, 0),
        (
            frame.shape[1],
            panel_h,
        ),
        (0, 0, 0),
        -1,
    )

    cv2.putText(
        frame,
        (
            f"FallGuard v2 | "
            f"Personas: "
            f"{detected_people}"
        ),
        (20, 34),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.75,
        (255, 255, 255),
        2,
    )

    if prob_fall is None:
        prob_text = (
            "P(FALL): --"
        )
    else:
        prob_text = (
            f"P(FALL): "
            f"{prob_fall:.3f} "
            f"| threshold="
            f"{threshold:.2f}"
        )

    cv2.putText(
        frame,
        prob_text,
        (20, 72),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.68,
        (
            (0, 0, 255)
            if raw_fall
            else (
                255,
                255,
                255,
            )
        ),
        2,
    )

    raw_text = (
        "ML RAW: FALL"
        if raw_fall
        else "ML RAW: NORMAL"
    )

    cv2.putText(
        frame,
        raw_text,
        (20, 108),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.68,
        (
            (0, 0, 255)
            if raw_fall
            else (
                0,
                255,
                0,
            )
        ),
        2,
    )

    if event_state[
        "active"
    ]:
        event_text = (
            f"EVENTO #{event_state['event_id']} "
            f"ACTIVO | "
            f"{event_state['elapsed']:.1f}s"
        )

        event_color = (
            0,
            0,
            255,
        )

    else:
        event_text = (
            "EVENTO: SIN CAIDA ACTIVA"
        )

        event_color = (
            0,
            255,
            0,
        )

    cv2.putText(
        frame,
        event_text,
        (20, 144),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.68,
        event_color,
        2,
    )

    cv2.putText(
        frame,
        (
            f"Ventana temporal: "
            f"{window_status}"
        ),
        (20, 176),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (200, 200, 200),
        1,
    )

    quality_ok = bool(
        pose_quality.get(
            "accepted",
            False,
        )
    )

    quality_reason = str(
        pose_quality.get(
            "reason",
            "",
        )
    )

    quality_text = (
        "POSE: OK"
        if quality_ok
        else f"POSE: BLOQUEADA - {quality_reason}"
    )

    quality_color = (
        (0, 255, 0)
        if quality_ok
        else (0, 255, 255)
    )

    cv2.putText(
        frame,
        quality_text,
        (20, 208),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        quality_color,
        1,
    )


# ============================================================
# MAIN
# ============================================================

def main():
    if not RTSP_URL:
        raise RuntimeError(
            "\nFalta FALLGUARD_RTSP_URL.\n"
            "Definila en el archivo .env "
            "de la raíz del proyecto."
        )

    (
        classifier,
        feature_columns,
        threshold,
    ) = load_classifier()

    landmarker = (
        create_landmarker()
    )

    cap = cv2.VideoCapture(
        RTSP_URL
    )

    if not cap.isOpened():
        landmarker.close()

        raise RuntimeError(
            "No se pudo abrir el stream RTSP."
        )

    logger = (
        RealtimeLogger()
    )

    selector = (
        PrimaryPoseSelector()
    )

    pose_quality_gate = (
        PoseQualityGate()
    )

    temporal_buffer = (
        RealtimeTemporalBuffer(
            feature_columns
        )
    )

    event_manager = (
        EventManager()
    )

    cv2.namedWindow(
        WINDOW_NAME,
        cv2.WINDOW_NORMAL,
    )

    cv2.resizeWindow(
        WINDOW_NAME,
        1100,
        650,
    )

    print()
    print("=" * 78)
    print(
        "FALLGUARD v2 - TIEMPO REAL"
    )
    print("=" * 78)

    print(
        "Stream RTSP conectado."
    )

    print(
        "MediaPipe Pose Landmarker cargado."
    )

    print(
        f"Modelo v2: "
        f"{CLASSIFIER_PATH}"
    )

    print(
        f"Threshold cargado del bundle: "
        f"{threshold:.2f}"
    )

    print(
        f"Features: "
        f"{len(feature_columns)}"
    )

    print(
        "Evento: requiere "
        f"{EVENT_CONFIRM_REQUIRED}/"
        f"{EVENT_CONFIRM_HISTORY} "
        "predicciones positivas."
    )

    print(
        "Filtro de pose: activo "
        f"(estabilidad mínima: "
        f"{POSE_QUALITY_STABLE_FRAMES_REQUIRED} frames)."
    )

    print(
        f"Logs: {logger.folder}"
    )

    print(
        "Q = salir"
    )

    start_monotonic = (
        time.monotonic()
    )

    last_mp_timestamp_ms = -1
    last_inference_ms = -10**9
    frame_index = 0

    prob_fall = None
    raw_fall = False

    window_meta = {
        "status": (
            "CALIBRANDO"
        ),
        "n_frames": 0,
        "n_valid": 0,
        "valid_ratio": 0.0,
    }

    pose_quality = {
        "accepted": False,
        "reason": "CALIBRANDO",
        "stable_streak": 0,
        "lower_visible_points": 0,
        "keypoints_in_frame": 0,
        "center_jump": None,
        "median_keypoint_jump": None,
        "torso_angle_jump": None,
    }

    try:
        while True:
            ret, frame = cap.read()

            if not ret:
                print(
                    "No se pudo leer el frame."
                )
                break

            now_monotonic = (
                time.monotonic()
            )

            elapsed_ms = int(
                round(
                    (
                        now_monotonic
                        - start_monotonic
                    )
                    * 1000.0
                )
            )

            mp_timestamp_ms = max(
                elapsed_ms,
                last_mp_timestamp_ms + 1,
            )

            last_mp_timestamp_ms = (
                mp_timestamp_ms
            )

            height, width = (
                frame.shape[:2]
            )

            rgb_frame = cv2.cvtColor(
                frame,
                cv2.COLOR_BGR2RGB,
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
                    mp_timestamp_ms,
                )
            )

            detected_people = len(
                result.pose_landmarks
            )

            candidates = []

            for (
                pose_index,
                landmarks,
            ) in enumerate(
                result.pose_landmarks
            ):
                candidate = (
                    raw_pose_from_landmarks(
                        landmarks=landmarks,
                        pose_index=pose_index,
                        width=width,
                        height=height,
                    )
                )

                if candidate is not None:
                    candidates.append(
                        candidate
                    )

            selected_pose = (
                selector.select(
                    candidates,
                    frame_index,
                )
            )

            selected_pose_index = None

            if selected_pose is not None:
                selected_pose_index = int(
                    selected_pose[
                        "pose_index_frame"
                    ]
                )

            for (
                pose_index,
                landmarks,
            ) in enumerate(
                result.pose_landmarks
            ):
                draw_pose(
                    frame=frame,
                    landmarks=landmarks,
                    pose_index=pose_index,
                    width=width,
                    height=height,
                    is_primary=(
                        pose_index
                        == selected_pose_index
                    ),
                )

            pose_quality = (
                pose_quality_gate
                .evaluate(
                    selected_pose
                )
            )

            pose_for_ml = (
                selected_pose
                if pose_quality[
                    "accepted"
                ]
                else None
            )

            temporal_buffer.append(
                elapsed_ms,
                pose_for_ml,
            )

            # ----------------------------------------------------
            # INFERENCIA cada 250 ms
            # ----------------------------------------------------

            if (
                elapsed_ms
                - last_inference_ms
            ) >= INFERENCE_STRIDE_MS:
                last_inference_ms = (
                    elapsed_ms
                )

                (
                    feature_frame,
                    window_meta,
                ) = (
                    temporal_buffer
                    .build_features(
                        elapsed_ms
                    )
                )

                inference_valid = (
                    feature_frame
                    is not None
                    and pose_quality[
                        "accepted"
                    ]
                )

                if inference_valid:
                    prob_fall = float(
                        classifier
                        .predict_proba(
                            feature_frame
                        )[0, 1]
                    )

                    raw_fall = bool(
                        prob_fall
                        >= threshold
                    )

                else:
                    prob_fall = None
                    raw_fall = False

                torso_angle = None

                if (
                    selected_pose is not None
                    and pose_quality[
                        "accepted"
                    ]
                ):
                    torso_angle = (
                        selected_pose.get(
                            "torso_angle_deg"
                        )
                    )

                event_result = (
                    event_manager.update(
                        now=now_monotonic,
                        prob_fall=prob_fall,
                        threshold=threshold,
                        torso_angle=torso_angle,
                        inference_valid=(
                            inference_valid
                        ),
                    )
                )

                event_state = (
                    event_manager
                    .current_state(
                        now_monotonic
                    )
                )

                logger.log_inference(
                    elapsed_ms=(
                        elapsed_ms
                    ),
                    detected_people=(
                        detected_people
                    ),
                    prob_fall=(
                        prob_fall
                    ),
                    threshold=(
                        threshold
                    ),
                    raw_fall=(
                        raw_fall
                    ),
                    event_state=(
                        event_state
                    ),
                    selected_pose=(
                        selected_pose
                    ),
                    window_meta=(
                        window_meta
                    ),
                    pose_quality=(
                        pose_quality
                    ),
                )

                if event_result[
                    "opened"
                ]:
                    logger.log_event(
                        action="OPEN",
                        event_id=(
                            event_manager
                            .event_id
                        ),
                        prob_fall=(
                            prob_fall
                        ),
                        torso_angle=(
                            torso_angle
                        ),
                        event_elapsed=0.0,
                    )

                if event_result[
                    "closed"
                ]:
                    logger.log_event(
                        action="CLOSE",
                        event_id=(
                            event_result[
                                "closed_event_id"
                            ]
                        ),
                        prob_fall=(
                            prob_fall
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

            event_state = (
                event_manager
                .current_state(
                    now_monotonic
                )
            )

            draw_status_panel(
                frame,
                detected_people=(
                    detected_people
                ),
                threshold=(
                    threshold
                ),
                prob_fall=(
                    prob_fall
                ),
                raw_fall=(
                    raw_fall
                ),
                event_state=(
                    event_state
                ),
                window_status=(
                    window_meta.get(
                        "status",
                        "",
                    )
                ),
                pose_quality=(
                    pose_quality
                ),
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

            frame_index += 1

    finally:
        cap.release()
        landmarker.close()
        logger.close()
        cv2.destroyAllWindows()

        print()
        print(
            "FallGuard finalizado."
        )

        print(
            f"Logs guardados en: "
            f"{logger.folder}"
        )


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
