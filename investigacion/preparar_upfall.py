from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd


BASE = Path(__file__).resolve().parents[1]

RAW_ROOT = BASE / "dataset_visionwarden_raw"
OUTPUT_ROOT = BASE / "dataset_visionwarden_ml"

CAMERA = 1

WINDOW_MS = 1500
STRIDE_MS = 250

MAX_INTERPOLATION_GAP = 5
MIN_VALID_RATIO = 0.80
MIN_VALID_FRAMES = 15

POSITIVE_FALL_RATIO = 0.40


TRAIN_SUBJECTS = {1, 2, 3, 4, 5}
VALIDATION_SUBJECTS = {6, 7}
TEST_SUBJECTS = {8, 9}


SEQ_COLS = [
    "subject",
    "activity",
    "trial",
    "camera",
]

FRAME_KEY = SEQ_COLS + ["frame_index"]


def split_for_subject(subject: int) -> str:
    if subject in TRAIN_SUBJECTS:
        return "train"

    if subject in VALIDATION_SUBJECTS:
        return "validation"

    if subject in TEST_SUBJECTS:
        return "test"

    return "unused"


def discover_runs():
    runs = []

    for resumen_path in RAW_ROOT.glob("*/resumen.json"):
        try:
            data = json.loads(
                resumen_path.read_text(
                    encoding="utf-8"
                )
            )
        except Exception:
            continue

        mode = data.get("mode")

        if mode not in {"full_90", "custom"}:
            continue

        folder = resumen_path.parent

        poses = folder / "poses_raw.csv"
        frames = folder / "frames_raw.csv"

        if not poses.is_file():
            continue

        if not frames.is_file():
            continue

        runs.append(
            {
                "folder": folder,
                "mode": mode,
                "poses": poses,
                "frames": frames,
                "mtime": folder.stat().st_mtime,
            }
        )

    if not runs:
        raise RuntimeError(
            f"No encontré ejecuciones full_90/custom en {RAW_ROOT}"
        )

    runs.sort(
        key=lambda r: r["mtime"]
    )

    return runs


def load_raw_data(runs):
    pose_parts = []
    frame_parts = []

    print()
    print("Ejecuciones encontradas:")

    for order, run in enumerate(runs):
        print(
            f"  {run['folder'].name} "
            f"[{run['mode']}]"
        )

        poses = pd.read_csv(
            run["poses"],
            low_memory=False,
        )

        frames = pd.read_csv(
            run["frames"],
            low_memory=False,
        )

        poses = poses[
            poses["camera"] == CAMERA
        ].copy()

        frames = frames[
            frames["camera"] == CAMERA
        ].copy()

        poses["_run_order"] = order
        frames["_run_order"] = order

        pose_parts.append(poses)
        frame_parts.append(frames)

    poses = pd.concat(
        pose_parts,
        ignore_index=True,
    )

    frames = pd.concat(
        frame_parts,
        ignore_index=True,
    )

    # Las ejecuciones custom más nuevas reemplazan
    # datos previos si una secuencia se repite.
    frames = (
        frames
        .sort_values("_run_order")
        .drop_duplicates(
            FRAME_KEY,
            keep="last",
        )
    )

    poses = (
        poses
        .sort_values("_run_order")
        .drop_duplicates(
            FRAME_KEY + ["pose_index_frame"],
            keep="last",
        )
    )

    frames.drop(
        columns=["_run_order"],
        inplace=True,
    )

    poses.drop(
        columns=["_run_order"],
        inplace=True,
    )

    return frames, poses


def visibility_columns(df):
    return [
        c
        for c in df.columns
        if c.endswith("_visibility")
        and c.startswith("lm")
    ]


def pose_quality(row, vis_cols):
    values = pd.to_numeric(
        row[vis_cols],
        errors="coerce",
    )

    visibility = float(
        values.mean()
    )

    bbox_h = float(
        row.get("bbox_height", 0) or 0
    )

    bbox_w = float(
        row.get("bbox_width", 0) or 0
    )

    area = max(
        0.0,
        bbox_h * bbox_w,
    )

    return visibility + 0.25 * math.sqrt(area)


def select_main_pose(
    frames_seq,
    poses_seq,
):
    vis_cols = visibility_columns(
        poses_seq
    )

    poses_grouped = {
        int(frame_index): group.copy()
        for frame_index, group
        in poses_seq.groupby("frame_index")
    }

    selected_rows = []

    previous_center = None
    previous_bbox_h = None
    previous_frame = None

    for _, frame in frames_seq.iterrows():

        frame_index = int(
            frame["frame_index"]
        )

        candidates = poses_grouped.get(
            frame_index
        )

        record = frame.to_dict()

        if (
            candidates is None
            or len(candidates) == 0
        ):
            record["pose_source"] = "missing"

            selected_rows.append(
                record
            )

            if (
                previous_frame is not None
                and frame_index - previous_frame > 10
            ):
                previous_center = None
                previous_bbox_h = None

            continue

        if len(candidates) == 1:
            chosen = candidates.iloc[0]

        elif previous_center is None:

            scores = candidates.apply(
                lambda row: pose_quality(
                    row,
                    vis_cols,
                ),
                axis=1,
            )

            chosen = candidates.loc[
                scores.idxmax()
            ]

        else:

            best_score = None
            chosen = None

            for _, candidate in candidates.iterrows():

                cx = float(
                    candidate["center_x"]
                )

                cy = float(
                    candidate["center_y"]
                )

                distance = math.hypot(
                    cx - previous_center[0],
                    cy - previous_center[1],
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

                if previous_bbox_h:
                    scale_penalty = abs(
                        math.log(
                            bbox_h
                            / previous_bbox_h
                        )
                    )

                quality = pose_quality(
                    candidate,
                    vis_cols,
                )

                score = (
                    4.0 * distance
                    + 0.25 * scale_penalty
                    - 0.30 * quality
                )

                if (
                    best_score is None
                    or score < best_score
                ):
                    best_score = score
                    chosen = candidate

        for column, value in chosen.items():

            if column in FRAME_KEY:
                continue

            if column in {
                "filename",
                "timestamp",
                "elapsed_ms",
                "original_upfall_label",
            }:
                continue

            record[column] = value

        record["selected_track_id"] = chosen.get(
            "track_id",
            np.nan,
        )

        record["pose_source"] = "detected"

        previous_center = (
            float(chosen["center_x"]),
            float(chosen["center_y"]),
        )

        previous_bbox_h = float(
            chosen["bbox_height"]
        )

        previous_frame = frame_index

        selected_rows.append(
            record
        )

    result = pd.DataFrame(
        selected_rows
    )

    # IMPORTANTE:
    # Si una secuencia completa no tuvo ninguna pose,
    # las columnas de pose nunca se agregaron.
    # Las creamos como NaN para que el pipeline pueda
    # continuar y simplemente descarte esas ventanas.
    for column in poses_seq.columns:

        if column not in result.columns:
            result[column] = np.nan

    # Algunas columnas pueden no existir si no hubo
    # ninguna detección en toda la secuencia.
    required_pose_columns = [
        "center_x",
        "center_y",
        "bbox_width",
        "bbox_height",
        "bbox_aspect_ratio_width_height",
        "torso_angle_deg",
        "torso_min_visibility",
    ]

    for column in required_pose_columns:

        if column not in result.columns:
            result[column] = np.nan

    for i in range(33):

        for suffix in [
            "x",
            "y",
            "z",
            "visibility",
            "presence",
        ]:

            column = f"lm{i:02d}_{suffix}"

            if column not in result.columns:
                result[column] = np.nan

    return result

def interpolate_short_gaps(df):
    df = df.copy()

    original_detected = (
        df["pose_source"] == "detected"
    )

    excluded = {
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
        "frame_fall_context",
        "pose_source",
        "selected_track_id",
        "track_id",
        "track_uid",
        "pose_index_frame",
    }

    numeric_pose_cols = []

    for column in df.columns:

        if column in excluded:
            continue

        converted = pd.to_numeric(
            df[column],
            errors="coerce",
        )

        if converted.notna().any():
            df[column] = converted
            numeric_pose_cols.append(
                column
            )

    if numeric_pose_cols:

        df[numeric_pose_cols] = (
            df[numeric_pose_cols]
            .interpolate(
                method="linear",
                limit=MAX_INTERPOLATION_GAP,
                limit_area="inside",
            )
        )

    now_valid = df["center_x"].notna()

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

    return df


def midpoint(df, a, b, axis):
    c1 = f"lm{a:02d}_{axis}"
    c2 = f"lm{b:02d}_{axis}"

    return (
        pd.to_numeric(
            df[c1],
            errors="coerce",
        )
        +
        pd.to_numeric(
            df[c2],
            errors="coerce",
        )
    ) / 2.0


def add_derived_features(df):
    df = df.copy()

    df["shoulder_x"] = midpoint(
        df, 11, 12, "x"
    )

    df["shoulder_y"] = midpoint(
        df, 11, 12, "y"
    )

    df["hip_x"] = midpoint(
        df, 23, 24, "x"
    )

    df["hip_y"] = midpoint(
        df, 23, 24, "y"
    )

    df["knee_x"] = midpoint(
        df, 25, 26, "x"
    )

    df["knee_y"] = midpoint(
        df, 25, 26, "y"
    )

    df["ankle_x"] = midpoint(
        df, 27, 28, "x"
    )

    df["ankle_y"] = midpoint(
        df, 27, 28, "y"
    )

    df["nose_x"] = pd.to_numeric(
        df["lm00_x"],
        errors="coerce",
    )

    df["nose_y"] = pd.to_numeric(
        df["lm00_y"],
        errors="coerce",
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
        dx * dx + dy * dy
    )

    df.loc[
        df["torso_scale"] < 0.01,
        "torso_scale",
    ] = np.nan

    visibility_cols = [
        f"lm{i:02d}_visibility"
        for i in range(33)
        if f"lm{i:02d}_visibility"
        in df.columns
    ]

    df["mean_landmark_visibility"] = (
        df[visibility_cols]
        .apply(
            pd.to_numeric,
            errors="coerce",
        )
        .mean(axis=1)
    )

    # Puntos corporales normalizados:
    # centro de cadera = origen,
    # largo del torso = escala.
    for name in [
        "nose",
        "shoulder",
        "knee",
        "ankle",
    ]:

        df[f"{name}_rel_x"] = (
            df[f"{name}_x"]
            - df["hip_x"]
        ) / df["torso_scale"]

        df[f"{name}_rel_y"] = (
            df[f"{name}_y"]
            - df["hip_y"]
        ) / df["torso_scale"]

    return df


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


def signal_features(
    values,
    times_seconds,
):
    mask = (
        np.isfinite(values)
        & np.isfinite(times_seconds)
    )

    values = values[mask]
    times_seconds = times_seconds[mask]

    if len(values) == 0:
        return {
            "mean": np.nan,
            "std": np.nan,
            "min": np.nan,
            "max": np.nan,
            "start": np.nan,
            "end": np.nan,
            "delta": np.nan,
            "range": np.nan,
            "slope": np.nan,
            "max_abs_velocity": np.nan,
        }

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
            values[-1] - values[0]
        ),
        "range": float(
            np.max(values)
            - np.min(values)
        ),
    }

    if (
        len(values) >= 2
        and times_seconds[-1]
        > times_seconds[0]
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

        valid_velocity = dt > 1e-6

        if valid_velocity.any():

            velocity = (
                dv[valid_velocity]
                / dt[valid_velocity]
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


def build_windows(frames_clean):
    windows = []

    counters = {
        "created": 0,
        "dropped_invalid_pose": 0,
        "dropped_ambiguous": 0,
        "dropped_short": 0,
    }

    groups = frames_clean.groupby(
        SEQ_COLS,
        sort=True,
    )

    for seq_key, seq in groups:

        seq = (
            seq
            .sort_values("elapsed_ms")
            .reset_index(drop=True)
        )

        subject = int(seq_key[0])
        activity = int(seq_key[1])
        trial = int(seq_key[2])
        camera = int(seq_key[3])

        if len(seq) < 2:
            continue

        max_ms = int(
            seq["elapsed_ms"].max()
        )

        next_end = WINDOW_MS
        window_number = 0

        while next_end <= max_ms:

            start_ms = (
                next_end
                - WINDOW_MS
            )

            window = seq[
                (
                    seq["elapsed_ms"]
                    >= start_ms
                )
                &
                (
                    seq["elapsed_ms"]
                    <= next_end
                )
            ].copy()

            if len(window) < MIN_VALID_FRAMES:
                counters[
                    "dropped_short"
                ] += 1

                next_end += STRIDE_MS
                continue

            valid = (
                window["pose_source"]
                != "missing"
            )

            valid_ratio = float(
                valid.mean()
            )

            if (
                valid_ratio
                < MIN_VALID_RATIO
                or valid.sum()
                < MIN_VALID_FRAMES
            ):
                counters[
                    "dropped_invalid_pose"
                ] += 1

                next_end += STRIDE_MS
                continue

            labels = pd.to_numeric(
                window[
                    "original_upfall_label"
                ],
                errors="coerce",
            )

            fall_mask = (
                labels.between(
                    1,
                    5,
                    inclusive="both",
                )
            )

            fall_ratio = float(
                fall_mask.mean()
            )

            if (
                fall_ratio
                >= POSITIVE_FALL_RATIO
            ):
                target = 1

            elif fall_ratio == 0:
                target = 0

            else:
                counters[
                    "dropped_ambiguous"
                ] += 1

                next_end += STRIDE_MS
                continue

            usable = window[
                valid
            ].copy()

            times = (
                pd.to_numeric(
                    usable["elapsed_ms"],
                    errors="coerce",
                )
                .to_numpy(
                    dtype=float
                )
                / 1000.0
            )

            row = {
                "window_id": (
                    f"S{subject:02d}_"
                    f"A{activity:02d}_"
                    f"T{trial:02d}_"
                    f"C{camera}_"
                    f"W{window_number:05d}"
                ),
                "split": split_for_subject(
                    subject
                ),
                "subject": subject,
                "activity": activity,
                "trial": trial,
                "camera": camera,
                "start_ms": start_ms,
                "end_ms": next_end,
                "n_frames": len(window),
                "n_valid_frames": int(
                    valid.sum()
                ),
                "valid_ratio": valid_ratio,
                "fall_ratio": fall_ratio,
                "end_label": int(
                    labels.iloc[-1]
                ),
                "target_fall": target,
            }

            for signal in SIGNALS:

                if signal not in usable:
                    continue

                values = (
                    pd.to_numeric(
                        usable[signal],
                        errors="coerce",
                    )
                    .to_numpy(
                        dtype=float
                    )
                )

                features = signal_features(
                    values,
                    times,
                )

                for stat_name, value \
                        in features.items():

                    row[
                        f"f_{signal}_"
                        f"{stat_name}"
                    ] = value

            windows.append(
                row
            )

            counters["created"] += 1

            window_number += 1
            next_end += STRIDE_MS

    return (
        pd.DataFrame(windows),
        counters,
    )


def count_nested(df):
    result = {}

    for split in [
        "train",
        "validation",
        "test",
    ]:

        subset = df[
            df["split"] == split
        ]

        result[split] = {
            "total": int(
                len(subset)
            ),
            "fall": int(
                (
                    subset[
                        "target_fall"
                    ] == 1
                ).sum()
            ),
            "no_fall": int(
                (
                    subset[
                        "target_fall"
                    ] == 0
                ).sum()
            ),
        }

    return result


def main():

    print()
    print("=" * 78)
    print(
        "VISIONWARDEN - PREPARACION DATASET ML"
    )
    print("=" * 78)

    if not RAW_ROOT.is_dir():
        raise RuntimeError(
            f"No existe: {RAW_ROOT}"
        )

    runs = discover_runs()

    frames, poses = load_raw_data(
        runs
    )

    print()
    print(
        f"Frames RAW únicos: {len(frames)}"
    )

    print(
        f"Filas de poses RAW: {len(poses)}"
    )

    sequence_keys = (
        frames[SEQ_COLS]
        .drop_duplicates()
    )

    print(
        f"Secuencias Camera1: "
        f"{len(sequence_keys)}"
    )

    cleaned_sequences = []

    sequence_summary = []

    for index, seq_values \
            in sequence_keys.iterrows():

        subject = int(
            seq_values["subject"]
        )

        activity = int(
            seq_values["activity"]
        )

        trial = int(
            seq_values["trial"]
        )

        camera = int(
            seq_values["camera"]
        )

        mask_frames = (
            (frames["subject"] == subject)
            &
            (frames["activity"] == activity)
            &
            (frames["trial"] == trial)
            &
            (frames["camera"] == camera)
        )

        mask_poses = (
            (poses["subject"] == subject)
            &
            (poses["activity"] == activity)
            &
            (poses["trial"] == trial)
            &
            (poses["camera"] == camera)
        )

        frames_seq = (
            frames[
                mask_frames
            ]
            .sort_values(
                "frame_index"
            )
            .copy()
        )

        poses_seq = (
            poses[
                mask_poses
            ]
            .sort_values(
                [
                    "frame_index",
                    "pose_index_frame",
                ]
            )
            .copy()
        )

        selected = select_main_pose(
            frames_seq,
            poses_seq,
        )

        selected = (
            interpolate_short_gaps(
                selected
            )
        )

        selected = (
            add_derived_features(
                selected
            )
        )

        detected = int(
            (
                selected[
                    "pose_source"
                ]
                == "detected"
            ).sum()
        )

        interpolated = int(
            (
                selected[
                    "pose_source"
                ]
                == "interpolated"
            ).sum()
        )

        missing = int(
            (
                selected[
                    "pose_source"
                ]
                == "missing"
            ).sum()
        )

        sequence_summary.append(
            {
                "subject": subject,
                "activity": activity,
                "trial": trial,
                "camera": camera,
                "frames": len(selected),
                "detected": detected,
                "interpolated": interpolated,
                "missing": missing,
                "usable_percent": round(
                    100
                    * (
                        detected
                        + interpolated
                    )
                    / len(selected),
                    2,
                ),
            }
        )

        cleaned_sequences.append(
            selected
        )

        print(
            f"S{subject:02d} "
            f"A{activity:02d} "
            f"T{trial:02d} "
            f"| det={detected} "
            f"| int={interpolated} "
            f"| miss={missing}"
        )

    frames_clean = pd.concat(
        cleaned_sequences,
        ignore_index=True,
    )

    print()
    print("Generando ventanas...")

    windows, counters = (
        build_windows(
            frames_clean
        )
    )

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    output = (
        OUTPUT_ROOT
        / f"prep_{timestamp}"
    )

    output.mkdir(
        parents=True,
        exist_ok=False,
    )

    frames_path = (
        output
        / "frames_limpios.csv"
    )

    windows_path = (
        output
        / "ventanas.csv"
    )

    sequence_path = (
        output
        / "resumen_secuencias.csv"
    )

    summary_path = (
        output
        / "resumen_preparacion.json"
    )

    frames_clean.to_csv(
        frames_path,
        index=False,
    )

    windows.to_csv(
        windows_path,
        index=False,
    )

    pd.DataFrame(
        sequence_summary
    ).to_csv(
        sequence_path,
        index=False,
    )

    summary = {
        "created_at": (
            datetime.now()
            .isoformat()
        ),
        "camera": CAMERA,
        "window_ms": WINDOW_MS,
        "stride_ms": STRIDE_MS,
        "max_interpolation_gap_frames": (
            MAX_INTERPOLATION_GAP
        ),
        "min_valid_ratio": (
            MIN_VALID_RATIO
        ),
        "positive_fall_ratio": (
            POSITIVE_FALL_RATIO
        ),
        "split": {
            "train_subjects": sorted(
                TRAIN_SUBJECTS
            ),
            "validation_subjects": sorted(
                VALIDATION_SUBJECTS
            ),
            "test_subjects": sorted(
                TEST_SUBJECTS
            ),
        },
        "runs_used": [
            str(
                run["folder"]
            )
            for run in runs
        ],
        "sequence_count": int(
            len(sequence_keys)
        ),
        "frames_clean": int(
            len(frames_clean)
        ),
        "windows": int(
            len(windows)
        ),
        "window_counters": counters,
        "class_distribution": (
            count_nested(
                windows
            )
        ),
        "outputs": {
            "frames_clean": str(
                frames_path
            ),
            "windows": str(
                windows_path
            ),
            "sequence_summary": str(
                sequence_path
            ),
        },
    }

    summary_path.write_text(
        json.dumps(
            summary,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print()
    print("=" * 78)
    print("PREPARACION FINALIZADA")
    print("=" * 78)

    print(
        f"Secuencias: "
        f"{len(sequence_keys)}"
    )

    print(
        f"Frames limpios: "
        f"{len(frames_clean)}"
    )

    print(
        f"Ventanas ML: "
        f"{len(windows)}"
    )

    print()

    distribution = (
        count_nested(
            windows
        )
    )

    for split, values \
            in distribution.items():

        print(
            f"{split.upper():10} "
            f"| total={values['total']} "
            f"| fall={values['fall']} "
            f"| no_fall="
            f"{values['no_fall']}"
        )

    print()
    print(
        f"Ambiguas descartadas: "
        f"{counters['dropped_ambiguous']}"
    )

    print(
        f"Por pose insuficiente: "
        f"{counters['dropped_invalid_pose']}"
    )

    print()
    print(
        f"Frames:   {frames_path}"
    )

    print(
        f"Ventanas: {windows_path}"
    )

    print(
        f"Resumen:  {summary_path}"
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