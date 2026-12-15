"""
VisionWarden - Procesamiento del dataset real para ML v2

Lee automáticamente la sesión TRAIN más reciente:
    dataset_real_visionwarden/train/session_*/

Requiere dentro de la sesión:
    manifest.csv
    anotaciones_caidas.csv
    videos grabados

Procesa cada video con MediaPipe Pose Landmarker y genera:
    - ventanas_real.csv
    - frames_real.csv
    - resumen_videos.csv
    - resumen_procesamiento.json

Las ventanas usan la misma representación del modelo v1:
    - ventana temporal: 1.5 s
    - stride: 0.25 s
    - 170 features
    - interpolación de huecos cortos <= 5 frames
    - mínimo 80% de pose válida
    - FALL si fall_ratio >= 0.40
    - NO FALL si fall_ratio == 0
    - ventanas ambiguas 0 < fall_ratio < 0.40 se excluyen

Split real interno (solo para desarrollar v2):
    VALIDATION:
        FALL_SIMULATED class_take 3 y 8
        LIE_DOWN_SLOW class_take 3 y 8
        SIT class_take 3
        CROUCH class_take 3
        STAND_UP class_take 3
    resto -> TRAIN

Este validation real NO será el test final.
El test real final se grabará luego en una sesión --mode test separada.

Uso:
    python procesamiento_base.py

Opcional:
    python procesamiento_base.py --session "ruta\\session_20261006_110048"
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import datetime
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
import pandas as pd


# ============================================================
# CONFIGURACION
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[1]

DATASET_TRAIN_ROOT = (
    BASE_DIR
    / "dataset_real_visionwarden"
    / "train"
)

POSE_MODEL_PATH = (
    BASE_DIR
    / "models"
    / "pose_landmarker_full.task"
)

MANIFEST_FILENAME = "manifest.csv"
ANNOTATIONS_FILENAME = "anotaciones_caidas.csv"

WINDOW_MS = 1500
STRIDE_MS = 250
MAX_INTERPOLATION_GAP = 5
MIN_VALID_RATIO = 0.80
MIN_VALID_FRAMES = 15
POSITIVE_FALL_RATIO = 0.40

MAX_POSES = 10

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

FEATURE_COLUMNS = [
    f"f_{signal}_{stat}"
    for signal in SIGNALS
    for stat in STATS
]

VALIDATION_CLASS_TAKES = {
    "FALL_SIMULATED": {3, 8},
    "LIE_DOWN_SLOW": {3, 8},
    "SIT": {3},
    "CROUCH": {3},
    "STAND_UP": {3},
}


# ============================================================
# MEDIAPIPE
# ============================================================

BaseOptions = mp.tasks.BaseOptions
PoseLandmarker = mp.tasks.vision.PoseLandmarker
PoseLandmarkerOptions = mp.tasks.vision.PoseLandmarkerOptions
VisionRunningMode = mp.tasks.vision.RunningMode


def create_landmarker():
    options = PoseLandmarkerOptions(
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

    return (
        PoseLandmarker
        .create_from_options(
            options
        )
    )


# ============================================================
# ARGUMENTOS / RUTAS
# ============================================================

def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Procesa el dataset real de VisionWarden "
            "y genera ventanas de 170 features."
        )
    )

    parser.add_argument(
        "--session",
        type=str,
        default="",
        help=(
            "Ruta opcional a la carpeta session_*. "
            "Si se omite, usa la TRAIN más reciente."
        ),
    )

    return parser.parse_args()


def find_latest_session():
    sessions = [
        p
        for p in DATASET_TRAIN_ROOT.glob(
            "session_*"
        )
        if p.is_dir()
        and (
            p
            / MANIFEST_FILENAME
        ).is_file()
    ]

    if not sessions:
        raise FileNotFoundError(
            "No encontré sesiones TRAIN en:\n"
            f"{DATASET_TRAIN_ROOT}"
        )

    sessions.sort(
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    return sessions[0]


def resolve_session(arg_value):
    if not arg_value:
        return find_latest_session()

    path = Path(arg_value)

    if not path.is_absolute():
        path = (
            BASE_DIR
            / path
        )

    path = path.resolve()

    if path.is_file():
        path = path.parent

    if not path.is_dir():
        raise FileNotFoundError(
            f"No existe la sesión:\n{path}"
        )

    return path


# ============================================================
# CARGA Y VALIDACION DE METADATA
# ============================================================

def load_manifest(session_dir):
    path = (
        session_dir
        / MANIFEST_FILENAME
    )

    if not path.is_file():
        raise FileNotFoundError(
            f"Falta:\n{path}"
        )

    df = pd.read_csv(
        path,
        encoding="utf-8-sig",
    )

    required = {
        "take_id",
        "class_take",
        "class_total",
        "label",
        "target_fall",
        "status",
        "video_path",
    }

    missing = (
        required
        - set(df.columns)
    )

    if missing:
        raise RuntimeError(
            "Al manifest le faltan columnas: "
            f"{sorted(missing)}"
        )

    df = df[
        df["status"]
        .astype(str)
        .str.startswith(
            "recorded"
        )
    ].copy()

    if df.empty:
        raise RuntimeError(
            "El manifest no contiene tomas grabadas."
        )

    df["take_id"] = (
        df["take_id"]
        .astype(int)
    )

    df["class_take"] = (
        df["class_take"]
        .astype(int)
    )

    df["class_total"] = (
        df["class_total"]
        .astype(int)
    )

    df["target_fall"] = (
        df["target_fall"]
        .astype(int)
    )

    if (
        df["take_id"]
        .duplicated()
        .any()
    ):
        raise RuntimeError(
            "Hay take_id duplicados en manifest.csv."
        )

    return df


def load_annotations(
    session_dir,
):
    path = (
        session_dir
        / ANNOTATIONS_FILENAME
    )

    if not path.is_file():
        raise FileNotFoundError(
            f"Falta:\n{path}"
        )

    df = pd.read_csv(
        path,
        encoding="utf-8-sig",
    )

    required = {
        "take_id",
        "fall_start_frame",
        "fall_end_frame",
        "fall_start_s",
        "fall_end_s",
        "status",
    }

    missing = (
        required
        - set(df.columns)
    )

    if missing:
        raise RuntimeError(
            "A anotaciones_caidas.csv le faltan: "
            f"{sorted(missing)}"
        )

    if len(df) != 10:
        raise RuntimeError(
            "Esperaba 10 anotaciones de caída "
            f"y encontré {len(df)}."
        )

    if not (
        df["status"]
        .astype(str)
        == "annotated"
    ).all():
        raise RuntimeError(
            "Hay caídas sin estado 'annotated'."
        )

    for column in [
        "take_id",
        "fall_start_frame",
        "fall_end_frame",
    ]:
        df[column] = (
            df[column]
            .astype(int)
        )

    for column in [
        "fall_start_s",
        "fall_end_s",
    ]:
        df[column] = pd.to_numeric(
            df[column],
            errors="raise",
        )

    if not (
        df["fall_start_frame"]
        < df["fall_end_frame"]
    ).all():
        raise RuntimeError(
            "Hay alguna anotación con "
            "inicio >= fin."
        )

    if not (
        df["fall_start_s"]
        < df["fall_end_s"]
    ).all():
        raise RuntimeError(
            "Hay alguna anotación temporal "
            "con inicio >= fin."
        )

    return df.set_index(
        "take_id",
        drop=False,
    )


def assign_split(
    label,
    class_take,
):
    validation_takes = (
        VALIDATION_CLASS_TAKES
        .get(
            str(label),
            set(),
        )
    )

    if int(class_take) in validation_takes:
        return "validation"

    return "train"


# ============================================================
# POSE / GEOMETRIA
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


def torso_angle(
    landmarks,
    width,
    height,
):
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
        ] = (
            safe_visibility(lm)
        )

    return row


def pose_quality(
    raw_pose,
):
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
        * math.sqrt(area)
    )


# ============================================================
# PERSONA PRINCIPAL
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

                distance = (
                    math.hypot(
                        cx
                        - self.previous_center[0],
                        cy
                        - self.previous_center[1],
                    )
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
# FRAME VACIO / INTERPOLACION / FEATURES DERIVADAS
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
                selected_pose[key]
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


# ============================================================
# EXTRACCION DE UN VIDEO
# ============================================================

def process_video(
    video_path,
    take_id,
    label,
    split,
    annotation,
):
    cap = cv2.VideoCapture(
        str(video_path)
    )

    if not cap.isOpened():
        raise RuntimeError(
            f"No pude abrir:\n{video_path}"
        )

    fps = float(
        cap.get(
            cv2.CAP_PROP_FPS
        )
    )

    if fps <= 0:
        fps = 15.0

    width = int(
        cap.get(
            cv2.CAP_PROP_FRAME_WIDTH
        )
    )

    height = int(
        cap.get(
            cv2.CAP_PROP_FRAME_HEIGHT
        )
    )

    selector = (
        PrimaryPoseSelector()
    )

    landmarker = (
        create_landmarker()
    )

    rows = []
    frame_index = 0

    try:
        while True:
            ok, frame = cap.read()

            if not ok:
                break

            elapsed_ms = int(
                round(
                    frame_index
                    * 1000.0
                    / fps
                )
            )

            rgb = cv2.cvtColor(
                frame,
                cv2.COLOR_BGR2RGB,
            )

            mp_image = mp.Image(
                image_format=(
                    mp.ImageFormat.SRGB
                ),
                data=rgb,
            )

            result = (
                landmarker
                .detect_for_video(
                    mp_image,
                    elapsed_ms,
                )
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

            selected = (
                selector.select(
                    candidates,
                    frame_index,
                )
            )

            row = {
                "take_id": int(
                    take_id
                ),
                "label": str(
                    label
                ),
                "split": str(
                    split
                ),
                "frame_index": int(
                    frame_index
                ),
                "elapsed_ms": int(
                    elapsed_ms
                ),
            }

            row.update(
                selected_pose_to_row(
                    selected
                )
            )

            if (
                label
                == "FALL_SIMULATED"
            ):
                if annotation is None:
                    raise RuntimeError(
                        "Falta anotación para "
                        f"take_id={take_id}"
                    )

                fall_start = int(
                    annotation[
                        "fall_start_frame"
                    ]
                )

                fall_end = int(
                    annotation[
                        "fall_end_frame"
                    ]
                )

                row["fall_frame"] = int(
                    fall_start
                    <= frame_index
                    <= fall_end
                )

            else:
                row["fall_frame"] = 0

            rows.append(
                row
            )

            frame_index += 1

    finally:
        cap.release()
        landmarker.close()

    if not rows:
        raise RuntimeError(
            f"El video quedó sin frames: {video_path}"
        )

    raw_df = pd.DataFrame(
        rows
    )

    clean_df = (
        interpolate_and_derive(
            raw_df
        )
    )

    return (
        clean_df,
        fps,
        width,
        height,
    )


# ============================================================
# FEATURES DE VENTANA
# ============================================================

def signal_features(
    values,
    times_seconds,
):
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


def build_windows_for_video(
    clean_df,
    session_name,
    take_id,
    class_take,
    label,
    split,
):
    windows = []

    max_ms = int(
        clean_df[
            "elapsed_ms"
        ].max()
    )

    dropped_short = 0
    dropped_invalid = 0
    dropped_ambiguous = 0

    start_ms = 0
    window_number = 1

    while (
        start_ms
        + WINDOW_MS
        <= max_ms
    ):
        end_ms = (
            start_ms
            + WINDOW_MS
        )

        window = (
            clean_df[
                (
                    clean_df[
                        "elapsed_ms"
                    ]
                    >= start_ms
                )
                &
                (
                    clean_df[
                        "elapsed_ms"
                    ]
                    <= end_ms
                )
            ]
            .copy()
        )

        if len(window) < MIN_VALID_FRAMES:
            dropped_short += 1
            start_ms += STRIDE_MS
            continue

        valid = (
            window[
                "pose_source"
            ]
            != "missing"
        )

        n_valid = int(
            valid.sum()
        )

        valid_ratio = float(
            valid.mean()
        )

        if (
            n_valid
            < MIN_VALID_FRAMES
            or valid_ratio
            < MIN_VALID_RATIO
        ):
            dropped_invalid += 1
            start_ms += STRIDE_MS
            continue

        fall_ratio = float(
            pd.to_numeric(
                window[
                    "fall_frame"
                ],
                errors="coerce",
            )
            .fillna(0)
            .mean()
        )

        if fall_ratio >= (
            POSITIVE_FALL_RATIO
        ):
            target_fall = 1

        elif fall_ratio == 0.0:
            target_fall = 0

        else:
            dropped_ambiguous += 1
            start_ms += STRIDE_MS
            continue

        usable = (
            window[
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

        feature_values = {}
        invalid_feature = False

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
                invalid_feature = True
                break

            for stat_name, value in (
                stats.items()
            ):
                feature_values[
                    f"f_{signal}_{stat_name}"
                ] = value

        if invalid_feature:
            dropped_invalid += 1
            start_ms += STRIDE_MS
            continue

        feature_array = np.array(
            [
                feature_values[
                    feature
                ]
                for feature in FEATURE_COLUMNS
            ],
            dtype=float,
        )

        if not (
            np.isfinite(
                feature_array
            ).all()
        ):
            dropped_invalid += 1
            start_ms += STRIDE_MS
            continue

        end_row = (
            window
            .sort_values(
                "elapsed_ms"
            )
            .iloc[-1]
        )

        row = {
            "window_id": (
                f"REAL_"
                f"{session_name}_"
                f"T{int(take_id):03d}_"
                f"W{window_number:03d}"
            ),
            "source": "real",
            "session": (
                session_name
            ),
            "split": split,
            "take_id": int(
                take_id
            ),
            "class_take": int(
                class_take
            ),
            "label": label,
            "start_ms": int(
                start_ms
            ),
            "end_ms": int(
                end_ms
            ),
            "n_frames": int(
                len(window)
            ),
            "n_valid_frames": int(
                n_valid
            ),
            "valid_ratio": float(
                valid_ratio
            ),
            "fall_ratio": float(
                fall_ratio
            ),
            "end_fall_frame": int(
                end_row[
                    "fall_frame"
                ]
            ),
            "target_fall": int(
                target_fall
            ),
        }

        row.update(
            feature_values
        )

        windows.append(
            row
        )

        window_number += 1
        start_ms += STRIDE_MS

    return (
        windows,
        {
            "dropped_short": int(
                dropped_short
            ),
            "dropped_invalid": int(
                dropped_invalid
            ),
            "dropped_ambiguous": int(
                dropped_ambiguous
            ),
        },
    )


# ============================================================
# MAIN
# ============================================================

def main():
    args = parse_args()

    if not (
        POSE_MODEL_PATH
        .is_file()
    ):
        raise FileNotFoundError(
            "No encontré el modelo MediaPipe:\n"
            f"{POSE_MODEL_PATH}"
        )

    session_dir = resolve_session(
        args.session
    )

    manifest = load_manifest(
        session_dir
    )

    annotations = load_annotations(
        session_dir
    )

    fall_manifest_ids = set(
        manifest.loc[
            manifest[
                "label"
            ]
            == "FALL_SIMULATED",
            "take_id",
        ]
        .astype(int)
        .tolist()
    )

    annotation_ids = set(
        annotations[
            "take_id"
        ]
        .astype(int)
        .tolist()
    )

    if (
        fall_manifest_ids
        != annotation_ids
    ):
        raise RuntimeError(
            "Las anotaciones no coinciden "
            "exactamente con las caídas del manifest.\n"
            f"Caídas manifest: {sorted(fall_manifest_ids)}\n"
            f"Anotaciones: {sorted(annotation_ids)}"
        )

    timestamp = (
        datetime.now()
        .strftime(
            "%Y%m%d_%H%M%S"
        )
    )

    output_dir = (
        session_dir
        / f"procesado_ml_{timestamp}"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=False,
    )

    print()
    print("=" * 78)
    print(
        "VISIONWARDEN - PROCESAMIENTO "
        "DATASET REAL"
    )
    print("=" * 78)

    print(
        f"Sesión: {session_dir}"
    )

    print(
        f"Tomas grabadas: "
        f"{len(manifest)}"
    )

    print(
        f"Caídas anotadas: "
        f"{len(annotations)}"
    )

    print(
        f"Features por ventana: "
        f"{len(FEATURE_COLUMNS)}"
    )

    print(
        f"Salida: {output_dir}"
    )

    print()
    print(
        "Split interno real:"
    )

    print(
        "  validation: "
        "fall 3/8, lie 3/8, "
        "sit 3, crouch 3, stand_up 3"
    )

    print(
        "  resto: train"
    )

    all_windows = []
    all_frames_export = []
    video_summaries = []

    total_dropped = {
        "short": 0,
        "invalid": 0,
        "ambiguous": 0,
    }

    manifest = manifest.sort_values(
        "take_id"
    ).reset_index(
        drop=True
    )

    for i, row in manifest.iterrows():
        take_id = int(
            row["take_id"]
        )

        class_take = int(
            row["class_take"]
        )

        label = str(
            row["label"]
        )

        split = assign_split(
            label,
            class_take,
        )

        video_path = (
            session_dir
            / str(
                row["video_path"]
            )
        )

        video_path = (
            video_path.resolve()
        )

        if not (
            video_path.is_file()
        ):
            raise FileNotFoundError(
                f"No encontré video:\n"
                f"{video_path}"
            )

        annotation = None

        if (
            label
            == "FALL_SIMULATED"
        ):
            annotation = (
                annotations
                .loc[
                    take_id
                ]
            )

        print(
            f"[{i + 1:02d}/"
            f"{len(manifest):02d}] "
            f"take {take_id:03d} "
            f"| {label:<15} "
            f"| {split:<10} ...",
            end="",
            flush=True,
        )

        (
            clean_df,
            fps,
            width,
            height,
        ) = process_video(
            video_path=video_path,
            take_id=take_id,
            label=label,
            split=split,
            annotation=annotation,
        )

        (
            windows,
            dropped,
        ) = build_windows_for_video(
            clean_df=clean_df,
            session_name=(
                session_dir.name
            ),
            take_id=take_id,
            class_take=class_take,
            label=label,
            split=split,
        )

        all_windows.extend(
            windows
        )

        total_dropped[
            "short"
        ] += (
            dropped[
                "dropped_short"
            ]
        )

        total_dropped[
            "invalid"
        ] += (
            dropped[
                "dropped_invalid"
            ]
        )

        total_dropped[
            "ambiguous"
        ] += (
            dropped[
                "dropped_ambiguous"
            ]
        )

        detected_frames = int(
            (
                clean_df[
                    "pose_source"
                ]
                == "detected"
            ).sum()
        )

        interpolated_frames = int(
            (
                clean_df[
                    "pose_source"
                ]
                == "interpolated"
            ).sum()
        )

        missing_frames = int(
            (
                clean_df[
                    "pose_source"
                ]
                == "missing"
            ).sum()
        )

        usable_frames = (
            detected_frames
            + interpolated_frames
        )

        usable_percent = (
            100.0
            * usable_frames
            / len(clean_df)
        )

        pos_windows = sum(
            int(
                w[
                    "target_fall"
                ]
            )
            for w in windows
        )

        neg_windows = (
            len(windows)
            - pos_windows
        )

        video_summaries.append({
            "take_id": (
                take_id
            ),
            "class_take": (
                class_take
            ),
            "label": label,
            "split": split,
            "video_path": (
                str(
                    row[
                        "video_path"
                    ]
                )
            ),
            "fps": float(
                fps
            ),
            "width": int(
                width
            ),
            "height": int(
                height
            ),
            "frames_total": int(
                len(clean_df)
            ),
            "frames_detected": (
                detected_frames
            ),
            "frames_interpolated": (
                interpolated_frames
            ),
            "frames_missing": (
                missing_frames
            ),
            "usable_percent": float(
                usable_percent
            ),
            "windows_total": int(
                len(windows)
            ),
            "windows_fall": int(
                pos_windows
            ),
            "windows_no_fall": int(
                neg_windows
            ),
            "dropped_short": (
                dropped[
                    "dropped_short"
                ]
            ),
            "dropped_invalid": (
                dropped[
                    "dropped_invalid"
                ]
            ),
            "dropped_ambiguous": (
                dropped[
                    "dropped_ambiguous"
                ]
            ),
        })

        frame_export_columns = [
            "take_id",
            "label",
            "split",
            "frame_index",
            "elapsed_ms",
            "fall_frame",
            "pose_source",
        ] + SIGNALS

        available_export = [
            c
            for c in frame_export_columns
            if c in clean_df.columns
        ]

        all_frames_export.append(
            clean_df[
                available_export
            ].copy()
        )

        print(
            f" OK "
            f"| frames={len(clean_df)} "
            f"| usable={usable_percent:.1f}% "
            f"| windows={len(windows)} "
            f"(fall={pos_windows}, "
            f"no={neg_windows})"
        )

    if not all_windows:
        raise RuntimeError(
            "No se generó ninguna ventana ML."
        )

    windows_df = pd.DataFrame(
        all_windows
    )

    frames_df = pd.concat(
        all_frames_export,
        ignore_index=True,
    )

    summary_df = pd.DataFrame(
        video_summaries
    )

    expected_features = set(
        FEATURE_COLUMNS
    )

    generated_features = {
        c
        for c in windows_df.columns
        if c.startswith(
            "f_"
        )
    }

    if (
        generated_features
        != expected_features
    ):
        missing = sorted(
            expected_features
            - generated_features
        )

        extra = sorted(
            generated_features
            - expected_features
        )

        raise RuntimeError(
            "Las features generadas no coinciden.\n"
            f"Faltan: {missing[:10]}\n"
            f"Sobran: {extra[:10]}"
        )

    feature_matrix = (
        windows_df[
            FEATURE_COLUMNS
        ]
        .to_numpy(
            dtype=float
        )
    )

    if not (
        np.isfinite(
            feature_matrix
        ).all()
    ):
        raise RuntimeError(
            "Hay NaN/inf en las features finales."
        )

    windows_path = (
        output_dir
        / "ventanas_real.csv"
    )

    frames_path = (
        output_dir
        / "frames_real.csv"
    )

    summary_path = (
        output_dir
        / "resumen_videos.csv"
    )

    json_path = (
        output_dir
        / "resumen_procesamiento.json"
    )

    windows_df.to_csv(
        windows_path,
        index=False,
    )

    frames_df.to_csv(
        frames_path,
        index=False,
    )

    summary_df.to_csv(
        summary_path,
        index=False,
    )

    split_counts = {}

    for split_name in [
        "train",
        "validation",
    ]:
        part = (
            windows_df[
                windows_df[
                    "split"
                ]
                == split_name
            ]
        )

        split_counts[
            split_name
        ] = {
            "windows": int(
                len(part)
            ),
            "fall": int(
                part[
                    "target_fall"
                ].sum()
            ),
            "no_fall": int(
                (
                    part[
                        "target_fall"
                    ]
                    == 0
                ).sum()
            ),
            "takes": int(
                part[
                    "take_id"
                ].nunique()
            ),
        }

    label_counts = {}

    for label, part in (
        windows_df.groupby(
            "label"
        )
    ):
        label_counts[
            str(label)
        ] = {
            "windows": int(
                len(part)
            ),
            "fall": int(
                part[
                    "target_fall"
                ].sum()
            ),
            "no_fall": int(
                (
                    part[
                        "target_fall"
                    ]
                    == 0
                ).sum()
            ),
            "takes": int(
                part[
                    "take_id"
                ].nunique()
            ),
        }

    payload = {
        "created_at": (
            datetime.now()
            .isoformat()
        ),
        "session": str(
            session_dir
        ),
        "pose_model": str(
            POSE_MODEL_PATH
        ),
        "parameters": {
            "window_ms": (
                WINDOW_MS
            ),
            "stride_ms": (
                STRIDE_MS
            ),
            "max_interpolation_gap_frames": (
                MAX_INTERPOLATION_GAP
            ),
            "min_valid_ratio": (
                MIN_VALID_RATIO
            ),
            "min_valid_frames": (
                MIN_VALID_FRAMES
            ),
            "positive_fall_ratio": (
                POSITIVE_FALL_RATIO
            ),
            "features": int(
                len(
                    FEATURE_COLUMNS
                )
            ),
        },
        "takes": {
            "total": int(
                len(manifest)
            ),
            "train": int(
                summary_df[
                    summary_df[
                        "split"
                    ]
                    == "train"
                ][
                    "take_id"
                ]
                .nunique()
            ),
            "validation": int(
                summary_df[
                    summary_df[
                        "split"
                    ]
                    == "validation"
                ][
                    "take_id"
                ]
                .nunique()
            ),
        },
        "windows": {
            "total": int(
                len(windows_df)
            ),
            "fall": int(
                windows_df[
                    "target_fall"
                ].sum()
            ),
            "no_fall": int(
                (
                    windows_df[
                        "target_fall"
                    ]
                    == 0
                ).sum()
            ),
            "by_split": (
                split_counts
            ),
            "by_label": (
                label_counts
            ),
        },
        "dropped_windows": {
            "short": int(
                total_dropped[
                    "short"
                ]
            ),
            "invalid_pose_or_features": int(
                total_dropped[
                    "invalid"
                ]
            ),
            "ambiguous_fall_ratio": int(
                total_dropped[
                    "ambiguous"
                ]
            ),
        },
        "validation_policy": (
            VALIDATION_CLASS_TAKES
        ),
        "outputs": {
            "windows": str(
                windows_path
            ),
            "frames": str(
                frames_path
            ),
            "video_summary": str(
                summary_path
            ),
        },
        "note": (
            "Este validation pertenece a la misma sesión "
            "real y se usa para desarrollo de v2. "
            "No reemplaza al futuro TEST REAL separado."
        ),
    }

    json_path.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
            default=lambda x: (
                sorted(x)
                if isinstance(
                    x,
                    set,
                )
                else x
            ),
        ),
        encoding="utf-8",
    )

    print()
    print("=" * 78)
    print(
        "PROCESAMIENTO REAL FINALIZADO"
    )
    print("=" * 78)

    print(
        f"Tomas: {len(manifest)} "
        f"| train="
        f"{payload['takes']['train']} "
        f"| validation="
        f"{payload['takes']['validation']}"
    )

    print(
        f"Ventanas: "
        f"{len(windows_df)} "
        f"| FALL="
        f"{int(windows_df['target_fall'].sum())} "
        f"| NO FALL="
        f"{int((windows_df['target_fall'] == 0).sum())}"
    )

    for split_name in [
        "train",
        "validation",
    ]:
        stats = (
            split_counts[
                split_name
            ]
        )

        print(
            f"{split_name.upper():10s}: "
            f"{stats['windows']} ventanas "
            f"| fall={stats['fall']} "
            f"| no_fall={stats['no_fall']} "
            f"| takes={stats['takes']}"
        )

    print()
    print(
        "Ventanas descartadas:"
    )

    print(
        f"  cortas: "
        f"{total_dropped['short']}"
    )

    print(
        f"  pose/features inválidas: "
        f"{total_dropped['invalid']}"
    )

    print(
        f"  ambiguas 0<fall_ratio<0.40: "
        f"{total_dropped['ambiguous']}"
    )

    print()
    print(
        f"Ventanas: {windows_path}"
    )

    print(
        f"Frames:   {frames_path}"
    )

    print(
        f"Resumen:  {summary_path}"
    )

    print(
        f"JSON:     {json_path}"
    )

    print()
    print(
        "Siguiente paso: revisar este resumen "
        "y luego entrenar Random Forest v2 "
        "con UP-Fall + real TRAIN, ajustando "
        "solo contra VALIDATION."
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
