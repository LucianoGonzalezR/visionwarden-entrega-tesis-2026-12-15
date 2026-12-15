"""
FallGuard - Evaluación final de TEST REAL
Compara modelo v1 vs modelo v2 SIN reentrenar ni ajustar thresholds.

Requisitos en la raíz del proyecto:
    procesar_dataset_real.py
    modelos_fallguard/
    dataset_real_fallguard/test/session_*/

La sesión TEST debe contener:
    manifest.csv
    anotaciones_caidas.csv
    videos

Uso:
    python evaluar_test_real_v1_vs_v2.py

Opcional:
    python evaluar_test_real_v1_vs_v2.py --session "ruta\\session_20261006_195458"

Salida:
    evaluacion_v1_vs_v2_YYYYMMDD_HHMMSS/
        ventanas_test_real.csv
        predicciones_test_real.csv
        resumen_tomas_v1_vs_v2.csv
        metricas_test_real_v1_vs_v2.json

IMPORTANTE:
- NO entrena.
- NO busca threshold.
- Usa los thresholds guardados de cada modelo.
- El TEST REAL queda completamente fuera del entrenamiento/validation.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

# Reutilizamos EXACTAMENTE el mismo pipeline de features
# que ya usamos para procesar el dataset real de entrenamiento.
from procesar_dataset_real import (
    FEATURE_COLUMNS,
    load_manifest,
    process_video,
    build_windows_for_video,
)


# ============================================================
# CONFIGURACION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

TEST_ROOT = (
    BASE_DIR
    / "dataset_real_fallguard"
    / "test"
)

MODEL_ROOT = (
    BASE_DIR
    / "modelos_fallguard"
)


# ============================================================
# ARGUMENTOS / RUTAS
# ============================================================

def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Evalúa TEST REAL final comparando "
            "FallGuard v1 vs v2."
        )
    )

    parser.add_argument(
        "--session",
        type=str,
        default="",
        help=(
            "Ruta opcional a session_*. "
            "Si se omite usa la sesión TEST más reciente."
        ),
    )

    return parser.parse_args()


def latest_session():
    sessions = [
        p
        for p in TEST_ROOT.glob("session_*")
        if p.is_dir()
        and (p / "manifest.csv").is_file()
        and (p / "anotaciones_caidas.csv").is_file()
    ]

    if not sessions:
        raise FileNotFoundError(
            "No encontré una sesión TEST completa en:\n"
            f"{TEST_ROOT}"
        )

    sessions.sort(
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    return sessions[0]


def resolve_session(value):
    if not value:
        return latest_session()

    path = Path(value)

    if not path.is_absolute():
        path = BASE_DIR / path

    path = path.resolve()

    if path.is_file():
        path = path.parent

    if not path.is_dir():
        raise FileNotFoundError(
            f"No existe la sesión:\n{path}"
        )

    return path


def latest_file(root, pattern):
    files = list(root.glob(pattern))

    if not files:
        raise FileNotFoundError(
            f"No encontré:\n{root / pattern}"
        )

    files.sort(
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    return files[0]


def find_v1_model():
    # El nombre interno de v1 NO tiene _v2.
    return latest_file(
        MODEL_ROOT,
        "rf_*/modelo_random_forest.joblib",
    )


def find_v2_model():
    return latest_file(
        MODEL_ROOT,
        "rf_v2_*/modelo_random_forest_v2.joblib",
    )



# ============================================================
# ANOTACIONES TEST
# ============================================================

def load_test_annotations(
    session_dir,
    expected_fall_takes,
):
    """
    Loader flexible para TEST REAL.

    A diferencia del procesador de TRAIN, NO asume que haya 10 caídas.
    Valida que la cantidad de anotaciones coincida con la cantidad real
    de tomas FALL_SIMULATED presentes en el manifest de esta sesión.
    """
    path = (
        session_dir
        / "anotaciones_caidas.csv"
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

    if len(df) != int(expected_fall_takes):
        raise RuntimeError(
            "La cantidad de anotaciones no coincide "
            "con las caídas del TEST.\n"
            f"Caídas en manifest: {expected_fall_takes}\n"
            f"Anotaciones encontradas: {len(df)}"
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
            "Hay alguna anotación con inicio >= fin."
        )

    if not (
        df["fall_start_s"]
        < df["fall_end_s"]
    ).all():
        raise RuntimeError(
            "Hay alguna anotación temporal con inicio >= fin."
        )

    return df.set_index(
        "take_id",
        drop=False,
    )


# ============================================================
# METRICAS
# ============================================================

def binary_metrics(
    y_true,
    probabilities,
    threshold,
):
    y_true = np.asarray(
        y_true,
        dtype=int,
    )

    probabilities = np.asarray(
        probabilities,
        dtype=float,
    )

    y_pred = (
        probabilities
        >= float(threshold)
    ).astype(int)

    tn, fp, fn, tp = confusion_matrix(
        y_true,
        y_pred,
        labels=[0, 1],
    ).ravel()

    specificity = (
        tn / (tn + fp)
        if (tn + fp) > 0
        else 0.0
    )

    result = {
        "threshold": float(threshold),
        "windows": int(len(y_true)),
        "fall_windows": int((y_true == 1).sum()),
        "no_fall_windows": int((y_true == 0).sum()),
        "accuracy": float(
            accuracy_score(
                y_true,
                y_pred,
            )
        ),
        "precision": float(
            precision_score(
                y_true,
                y_pred,
                zero_division=0,
            )
        ),
        "recall": float(
            recall_score(
                y_true,
                y_pred,
                zero_division=0,
            )
        ),
        "f1": float(
            f1_score(
                y_true,
                y_pred,
                zero_division=0,
            )
        ),
        "specificity": float(
            specificity
        ),
        "tn": int(tn),
        "fp": int(fp),
        "fn": int(fn),
        "tp": int(tp),
    }

    if len(np.unique(y_true)) == 2:
        result["average_precision"] = float(
            average_precision_score(
                y_true,
                probabilities,
            )
        )

        result["roc_auc"] = float(
            roc_auc_score(
                y_true,
                probabilities,
            )
        )
    else:
        result["average_precision"] = None
        result["roc_auc"] = None

    return result


def take_level_summary(
    windows_df,
    probabilities,
    threshold,
    model_name,
):
    work = windows_df.copy()

    work["prob_fall"] = np.asarray(
        probabilities,
        dtype=float,
    )

    work["pred_fall"] = (
        work["prob_fall"]
        >= float(threshold)
    ).astype(int)

    rows = []

    for (
        take_id,
        class_take,
        label,
    ), group in work.groupby(
        [
            "take_id",
            "class_take",
            "label",
        ],
        sort=True,
    ):
        group = group.sort_values(
            "start_ms"
        )

        is_fall_take = (
            str(label)
            == "FALL_SIMULATED"
        )

        if is_fall_take:
            actual_fall_windows = (
                group["target_fall"]
                .astype(int)
                == 1
            )

            evaluable = bool(
                actual_fall_windows.any()
            )

            detected = bool(
                (
                    group.loc[
                        actual_fall_windows,
                        "pred_fall",
                    ]
                    == 1
                ).any()
            ) if evaluable else False

            # FP fuera del segmento de caída de una toma positiva.
            false_positive_outside_fall = int(
                (
                    (
                        group["target_fall"]
                        .astype(int)
                        == 0
                    )
                    &
                    (
                        group["pred_fall"]
                        == 1
                    )
                ).sum()
            )

            false_alarm = False

        else:
            evaluable = True
            detected = False
            false_positive_outside_fall = 0

            false_alarm = bool(
                (
                    group["pred_fall"]
                    == 1
                ).any()
            )

        rows.append({
            "take_id": int(take_id),
            "class_take": int(class_take),
            "label": str(label),
            "is_fall_take": bool(is_fall_take),
            "evaluable": bool(evaluable),
            f"{model_name}_fall_detected": bool(detected),
            f"{model_name}_false_alarm": bool(false_alarm),
            f"{model_name}_max_prob_fall": float(
                group["prob_fall"].max()
            ),
            f"{model_name}_positive_windows": int(
                group["pred_fall"].sum()
            ),
            f"{model_name}_true_fall_windows": int(
                group["target_fall"].sum()
            ),
            f"{model_name}_fp_outside_fall_in_fall_take": int(
                false_positive_outside_fall
            ),
        })

    return pd.DataFrame(rows)


def summarize_events(
    take_df,
    prefix,
):
    fall = take_df[
        take_df["is_fall_take"]
        & take_df["evaluable"]
    ]

    normal = take_df[
        ~take_df["is_fall_take"]
    ]

    fall_total = int(len(fall))

    fall_detected = int(
        fall[
            f"{prefix}_fall_detected"
        ].sum()
    )

    normal_total = int(len(normal))

    false_alarm_takes = int(
        normal[
            f"{prefix}_false_alarm"
        ].sum()
    )

    by_label = {}

    for label, group in normal.groupby(
        "label"
    ):
        by_label[str(label)] = {
            "takes": int(len(group)),
            "takes_with_false_alarm": int(
                group[
                    f"{prefix}_false_alarm"
                ].sum()
            ),
            "max_probability": float(
                group[
                    f"{prefix}_max_prob_fall"
                ].max()
            ),
            "mean_take_max_probability": float(
                group[
                    f"{prefix}_max_prob_fall"
                ].mean()
            ),
        }

    return {
        "fall_takes": fall_total,
        "fall_takes_detected": fall_detected,
        "fall_event_recall": (
            float(
                fall_detected
                / fall_total
            )
            if fall_total > 0
            else None
        ),
        "normal_takes": normal_total,
        "normal_takes_with_false_alarm": (
            false_alarm_takes
        ),
        "normal_take_false_alarm_rate": (
            float(
                false_alarm_takes
                / normal_total
            )
            if normal_total > 0
            else None
        ),
        "normal_by_label": by_label,
    }


def predict_probability(
    bundle,
    df,
):
    model = bundle["model"]
    features = list(
        bundle["feature_columns"]
    )

    X = df[features].copy()

    return (
        model
        .predict_proba(X)[:, 1]
    )


# ============================================================
# PROCESAR TEST REAL
# ============================================================

def process_test_session(
    session_dir,
):
    manifest = load_manifest(
        session_dir
    ).sort_values(
        "take_id"
    ).reset_index(
        drop=True
    )

    fall_ids = set(
        manifest.loc[
            manifest["label"]
            == "FALL_SIMULATED",
            "take_id",
        ]
        .astype(int)
        .tolist()
    )

    annotations = load_test_annotations(
        session_dir,
        expected_fall_takes=len(fall_ids),
    )

    annotation_ids = set(
        annotations["take_id"]
        .astype(int)
        .tolist()
    )

    if fall_ids != annotation_ids:
        raise RuntimeError(
            "Las anotaciones no coinciden "
            "con las caídas del TEST.\n"
            f"Manifest: {sorted(fall_ids)}\n"
            f"Anotaciones: {sorted(annotation_ids)}"
        )

    all_windows = []
    video_summary = []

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

        video_path = (
            session_dir
            / str(row["video_path"])
        ).resolve()

        if not video_path.is_file():
            raise FileNotFoundError(
                f"No encontré video:\n{video_path}"
            )

        annotation = None

        if label == "FALL_SIMULATED":
            annotation = annotations.loc[
                take_id
            ]

        print(
            f"[{i + 1:02d}/{len(manifest):02d}] "
            f"take {take_id:03d} "
            f"| {label:<15} ...",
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
            split="test",
            annotation=annotation,
        )

        (
            windows,
            dropped,
        ) = build_windows_for_video(
            clean_df=clean_df,
            session_name=session_dir.name,
            take_id=take_id,
            class_take=class_take,
            label=label,
            split="test",
        )

        all_windows.extend(
            windows
        )

        detected_frames = int(
            (
                clean_df["pose_source"]
                == "detected"
            ).sum()
        )

        interpolated_frames = int(
            (
                clean_df["pose_source"]
                == "interpolated"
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

        fall_windows = sum(
            int(
                x["target_fall"]
            )
            for x in windows
        )

        video_summary.append({
            "take_id": take_id,
            "class_take": class_take,
            "label": label,
            "frames": int(
                len(clean_df)
            ),
            "usable_percent": float(
                usable_percent
            ),
            "windows": int(
                len(windows)
            ),
            "fall_windows": int(
                fall_windows
            ),
            "no_fall_windows": int(
                len(windows)
                - fall_windows
            ),
            "dropped_short": int(
                dropped["dropped_short"]
            ),
            "dropped_invalid": int(
                dropped["dropped_invalid"]
            ),
            "dropped_ambiguous": int(
                dropped["dropped_ambiguous"]
            ),
            "fps": float(fps),
            "width": int(width),
            "height": int(height),
        })

        print(
            f" OK | usable={usable_percent:.1f}% "
            f"| windows={len(windows)} "
            f"(fall={fall_windows}, "
            f"no={len(windows) - fall_windows})"
        )

    if not all_windows:
        raise RuntimeError(
            "No se generaron ventanas de TEST."
        )

    windows_df = pd.DataFrame(
        all_windows
    )

    summary_df = pd.DataFrame(
        video_summary
    )

    # Salud final.
    missing_features = [
        c
        for c in FEATURE_COLUMNS
        if c not in windows_df.columns
    ]

    if missing_features:
        raise RuntimeError(
            "Faltan features en TEST: "
            f"{missing_features[:10]}"
        )

    feature_matrix = (
        windows_df[
            FEATURE_COLUMNS
        ]
        .to_numpy(
            dtype=float
        )
    )

    if not np.isfinite(
        feature_matrix
    ).all():
        raise RuntimeError(
            "Hay NaN/inf en features del TEST."
        )

    return (
        windows_df,
        summary_df,
    )


# ============================================================
# MAIN
# ============================================================

def main():
    args = parse_args()

    session_dir = resolve_session(
        args.session
    )

    v1_path = find_v1_model()
    v2_path = find_v2_model()

    v1 = joblib.load(
        v1_path
    )

    v2 = joblib.load(
        v2_path
    )

    for name, bundle in [
        ("v1", v1),
        ("v2", v2),
    ]:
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
                f"Bundle {name}: faltan "
                f"{sorted(missing)}"
            )

        if len(
            bundle["feature_columns"]
        ) != 170:
            raise RuntimeError(
                f"{name}: esperaba 170 features."
            )

    if list(
        v1["feature_columns"]
    ) != list(
        v2["feature_columns"]
    ):
        raise RuntimeError(
            "v1 y v2 no usan exactamente "
            "las mismas features/orden."
        )

    print()
    print("=" * 78)
    print(
        "FALLGUARD - TEST REAL FINAL "
        "v1 vs v2"
    )
    print("=" * 78)

    print(
        f"Sesión TEST: {session_dir}"
    )

    print(
        f"Modelo v1: {v1_path}"
    )

    print(
        f"Threshold v1: "
        f"{float(v1['threshold']):.2f}"
    )

    print(
        f"Modelo v2: {v2_path}"
    )

    print(
        f"Threshold v2: "
        f"{float(v2['threshold']):.2f}"
    )

    print()
    print(
        "IMPORTANTE: no se entrena ni "
        "se ajusta ningún threshold."
    )

    print()
    print(
        "Procesando TEST REAL con "
        "MediaPipe + mismas 170 features..."
    )

    (
        windows_df,
        video_summary_df,
    ) = process_test_session(
        session_dir
    )

    y_true = (
        windows_df[
            "target_fall"
        ]
        .astype(int)
        .to_numpy()
    )

    prob_v1 = predict_probability(
        v1,
        windows_df,
    )

    prob_v2 = predict_probability(
        v2,
        windows_df,
    )

    threshold_v1 = float(
        v1["threshold"]
    )

    threshold_v2 = float(
        v2["threshold"]
    )

    metrics_v1 = binary_metrics(
        y_true,
        prob_v1,
        threshold_v1,
    )

    metrics_v2 = binary_metrics(
        y_true,
        prob_v2,
        threshold_v2,
    )

    take_v1 = take_level_summary(
        windows_df,
        prob_v1,
        threshold_v1,
        "v1",
    )

    take_v2 = take_level_summary(
        windows_df,
        prob_v2,
        threshold_v2,
        "v2",
    )

    take_compare = pd.merge(
        take_v1,
        take_v2,
        on=[
            "take_id",
            "class_take",
            "label",
            "is_fall_take",
            "evaluable",
        ],
        how="outer",
        validate="one_to_one",
    )

    event_v1 = summarize_events(
        take_compare,
        "v1",
    )

    event_v2 = summarize_events(
        take_compare,
        "v2",
    )

    stamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    output_dir = (
        session_dir
        / f"evaluacion_v1_vs_v2_{stamp}"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=False,
    )

    windows_path = (
        output_dir
        / "ventanas_test_real.csv"
    )

    predictions_path = (
        output_dir
        / "predicciones_test_real.csv"
    )

    takes_path = (
        output_dir
        / "resumen_tomas_v1_vs_v2.csv"
    )

    video_summary_path = (
        output_dir
        / "resumen_procesamiento_test.csv"
    )

    metrics_path = (
        output_dir
        / "metricas_test_real_v1_vs_v2.json"
    )

    windows_df.to_csv(
        windows_path,
        index=False,
    )

    predictions = windows_df.copy()

    predictions[
        "prob_fall_v1"
    ] = prob_v1

    predictions[
        "pred_fall_v1"
    ] = (
        prob_v1
        >= threshold_v1
    ).astype(int)

    predictions[
        "prob_fall_v2"
    ] = prob_v2

    predictions[
        "pred_fall_v2"
    ] = (
        prob_v2
        >= threshold_v2
    ).astype(int)

    predictions.to_csv(
        predictions_path,
        index=False,
    )

    take_compare.to_csv(
        takes_path,
        index=False,
    )

    video_summary_df.to_csv(
        video_summary_path,
        index=False,
    )

    payload = {
        "created_at": (
            datetime.now()
            .isoformat()
        ),
        "session_test": str(
            session_dir
        ),
        "test_policy": {
            "trained_on_test": False,
            "threshold_tuned_on_test": False,
            "features_changed_for_test": False,
            "note": (
                "Evaluación ciega del TEST REAL "
                "con modelos y thresholds previamente congelados."
            ),
        },
        "test_dataset": {
            "takes": int(
                take_compare[
                    "take_id"
                ].nunique()
            ),
            "fall_takes": int(
                (
                    take_compare[
                        "label"
                    ]
                    == "FALL_SIMULATED"
                ).sum()
            ),
            "normal_takes": int(
                (
                    take_compare[
                        "label"
                    ]
                    != "FALL_SIMULATED"
                ).sum()
            ),
            "windows": int(
                len(windows_df)
            ),
            "fall_windows": int(
                (
                    y_true
                    == 1
                ).sum()
            ),
            "no_fall_windows": int(
                (
                    y_true
                    == 0
                ).sum()
            ),
        },
        "v1": {
            "model_path": str(
                v1_path
            ),
            "threshold": (
                threshold_v1
            ),
            "window_metrics": (
                metrics_v1
            ),
            "event_metrics": (
                event_v1
            ),
        },
        "v2": {
            "model_path": str(
                v2_path
            ),
            "threshold": (
                threshold_v2
            ),
            "window_metrics": (
                metrics_v2
            ),
            "event_metrics": (
                event_v2
            ),
        },
        "outputs": {
            "windows": str(
                windows_path
            ),
            "predictions": str(
                predictions_path
            ),
            "takes": str(
                takes_path
            ),
            "processing_summary": str(
                video_summary_path
            ),
        },
    }

    metrics_path.write_text(
        json.dumps(
            payload,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print()
    print("=" * 78)
    print(
        "TEST REAL FINALIZADO"
    )
    print("=" * 78)

    print()
    print(
        "DATASET TEST"
    )

    print(
        f"Tomas: "
        f"{payload['test_dataset']['takes']} "
        f"| caídas="
        f"{payload['test_dataset']['fall_takes']} "
        f"| normales="
        f"{payload['test_dataset']['normal_takes']}"
    )

    print(
        f"Ventanas: "
        f"{payload['test_dataset']['windows']} "
        f"| fall="
        f"{payload['test_dataset']['fall_windows']} "
        f"| no="
        f"{payload['test_dataset']['no_fall_windows']}"
    )

    print()
    print(
        "MODELO v1"
    )

    print(
        f"Threshold : "
        f"{threshold_v1:.2f}"
    )

    print(
        f"Precision : "
        f"{metrics_v1['precision']:.4f}"
    )

    print(
        f"Recall    : "
        f"{metrics_v1['recall']:.4f}"
    )

    print(
        f"F1        : "
        f"{metrics_v1['f1']:.4f}"
    )

    print(
        f"FP={metrics_v1['fp']} "
        f"FN={metrics_v1['fn']}"
    )

    print(
        "Caídas detectadas: "
        f"{event_v1['fall_takes_detected']}/"
        f"{event_v1['fall_takes']}"
    )

    print(
        "Tomas normales con falsa alarma: "
        f"{event_v1['normal_takes_with_false_alarm']}/"
        f"{event_v1['normal_takes']}"
    )

    print()
    print(
        "MODELO v2"
    )

    print(
        f"Threshold : "
        f"{threshold_v2:.2f}"
    )

    print(
        f"Precision : "
        f"{metrics_v2['precision']:.4f}"
    )

    print(
        f"Recall    : "
        f"{metrics_v2['recall']:.4f}"
    )

    print(
        f"F1        : "
        f"{metrics_v2['f1']:.4f}"
    )

    print(
        f"FP={metrics_v2['fp']} "
        f"FN={metrics_v2['fn']}"
    )

    print(
        "Caídas detectadas: "
        f"{event_v2['fall_takes_detected']}/"
        f"{event_v2['fall_takes']}"
    )

    print(
        "Tomas normales con falsa alarma: "
        f"{event_v2['normal_takes_with_false_alarm']}/"
        f"{event_v2['normal_takes']}"
    )

    print()
    print(
        "FALSAS ALARMAS v2 POR TIPO:"
    )

    for label, stats in (
        event_v2[
            "normal_by_label"
        ].items()
    ):
        print(
            f"  {label:<15}: "
            f"{stats['takes_with_false_alarm']}/"
            f"{stats['takes']}"
        )

    print()
    print(
        f"Métricas: {metrics_path}"
    )

    print(
        f"Resumen tomas: {takes_path}"
    )

    print(
        f"Predicciones: {predictions_path}"
    )

    print()
    print(
        "No se modificó ningún modelo."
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
