"""
FallGuard - Entrenamiento Random Forest v2
UP-Fall + dataset real propio

Objetivo:
- Mantener el conocimiento general aprendido con UP-Fall.
- Adaptar el clasificador al dominio real de FallGuard.
- Evaluar SOLO contra:
    1) UP-Fall VALIDATION (Subjects 6-7)
    2) REAL VALIDATION (tomas reservadas de la sesión real)
- NO tocar UP-Fall TEST.
- NO usar todavía un TEST REAL final.

Estrategia:
- TRAIN = UP-Fall train + real train.
- Las muestras reales reciben un sample_weight mayor para que el
  pequeño dataset real tenga un peso total similar al bloque UP-Fall.
- class_weight="balanced_subsample" sigue corrigiendo el desbalance FALL/NO FALL.
- El threshold se selecciona maximizando el F1 medio entre ambos dominios
  de VALIDATION, para no optimizar sólo para UP-Fall ni sólo para real.

También evalúa el modelo v1, sin modificarlo, sobre REAL VALIDATION para
medir cuánto mejora la v2 respecto del baseline original.

Uso:
    python entrenar_modelo_fallguard_v2.py
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)


# ============================================================
# CONFIGURACION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

UPFALL_ROOT = (
    BASE_DIR
    / "dataset_fallguard_ml"
)

REAL_ROOT = (
    BASE_DIR
    / "dataset_real_fallguard"
    / "train"
)

MODEL_ROOT = (
    BASE_DIR
    / "modelos_fallguard"
)

THRESHOLDS = np.round(
    np.arange(
        0.05,
        0.951,
        0.01,
    ),
    2,
)

RANDOM_STATE = 42


# ============================================================
# BUSQUEDA DE ARCHIVOS
# ============================================================

def latest_file(pattern_root, pattern):
    candidates = list(
        pattern_root.glob(pattern)
    )

    if not candidates:
        raise FileNotFoundError(
            f"No encontré archivos con:\n"
            f"{pattern_root / pattern}"
        )

    candidates.sort(
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    return candidates[0]


def find_upfall_windows():
    return latest_file(
        UPFALL_ROOT,
        "prep_*/ventanas.csv",
    )


def find_real_windows():
    return latest_file(
        REAL_ROOT,
        "session_*/procesado_ml_*/ventanas_real.csv",
    )


def find_v1_model():
    return latest_file(
        MODEL_ROOT,
        "rf_*/modelo_random_forest.joblib",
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

    metrics = {
        "threshold": float(
            threshold
        ),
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

    if len(
        np.unique(
            y_true
        )
    ) == 2:
        metrics[
            "average_precision"
        ] = float(
            average_precision_score(
                y_true,
                probabilities,
            )
        )

        metrics[
            "roc_auc"
        ] = float(
            roc_auc_score(
                y_true,
                probabilities,
            )
        )

    else:
        metrics[
            "average_precision"
        ] = None

        metrics[
            "roc_auc"
        ] = None

    return metrics


def threshold_search(
    up_y,
    up_prob,
    real_y,
    real_prob,
):
    rows = []

    for threshold in THRESHOLDS:
        up_m = binary_metrics(
            up_y,
            up_prob,
            threshold,
        )

        real_m = binary_metrics(
            real_y,
            real_prob,
            threshold,
        )

        macro_f1 = (
            up_m["f1"]
            + real_m["f1"]
        ) / 2.0

        macro_recall = (
            up_m["recall"]
            + real_m["recall"]
        ) / 2.0

        macro_precision = (
            up_m["precision"]
            + real_m["precision"]
        ) / 2.0

        min_domain_f1 = min(
            up_m["f1"],
            real_m["f1"],
        )

        rows.append({
            "threshold": float(
                threshold
            ),
            "upfall_f1": (
                up_m["f1"]
            ),
            "upfall_precision": (
                up_m["precision"]
            ),
            "upfall_recall": (
                up_m["recall"]
            ),
            "real_f1": (
                real_m["f1"]
            ),
            "real_precision": (
                real_m["precision"]
            ),
            "real_recall": (
                real_m["recall"]
            ),
            "macro_f1": float(
                macro_f1
            ),
            "min_domain_f1": float(
                min_domain_f1
            ),
            "macro_recall": float(
                macro_recall
            ),
            "macro_precision": float(
                macro_precision
            ),
        })

    df = pd.DataFrame(
        rows
    )

    ranked = df.sort_values(
        by=[
            "macro_f1",
            "min_domain_f1",
            "macro_recall",
            "macro_precision",
            "threshold",
        ],
        ascending=[
            False,
            False,
            False,
            False,
            True,
        ],
    )

    best = ranked.iloc[0]

    return (
        float(
            best["threshold"]
        ),
        df,
    )


# ============================================================
# EVENTOS EN REAL VALIDATION
# ============================================================

def real_event_metrics(
    real_df,
    probabilities,
    threshold,
):
    work = real_df.copy()

    work[
        "prob_fall"
    ] = np.asarray(
        probabilities,
        dtype=float,
    )

    work[
        "pred_fall"
    ] = (
        work[
            "prob_fall"
        ]
        >= float(threshold)
    ).astype(int)

    rows = []

    for (
        take_id,
        label,
    ), group in work.groupby(
        [
            "take_id",
            "label",
        ],
        sort=True,
    ):
        is_fall_take = (
            str(label)
            == "FALL_SIMULATED"
        )

        if is_fall_take:
            positive_truth = (
                group[
                    "target_fall"
                ].astype(int)
                == 1
            )

            evaluable = bool(
                positive_truth.any()
            )

            detected = bool(
                (
                    group.loc[
                        positive_truth,
                        "pred_fall",
                    ]
                    == 1
                ).any()
            ) if evaluable else False

            false_alarm = False

        else:
            evaluable = True
            detected = False

            false_alarm = bool(
                (
                    group[
                        "pred_fall"
                    ]
                    == 1
                ).any()
            )

        rows.append({
            "take_id": int(
                take_id
            ),
            "label": str(
                label
            ),
            "is_fall_take": (
                is_fall_take
            ),
            "evaluable": (
                evaluable
            ),
            "fall_detected": (
                detected
            ),
            "false_alarm": (
                false_alarm
            ),
            "max_prob_fall": float(
                group[
                    "prob_fall"
                ].max()
            ),
            "predicted_positive_windows": int(
                group[
                    "pred_fall"
                ].sum()
            ),
            "true_positive_windows": int(
                group[
                    "target_fall"
                ].sum()
            ),
        })

    events = pd.DataFrame(
        rows
    )

    fall_events = events[
        events[
            "is_fall_take"
        ]
        & events[
            "evaluable"
        ]
    ]

    normal_events = events[
        ~events[
            "is_fall_take"
        ]
    ]

    fall_total = int(
        len(fall_events)
    )

    fall_detected = int(
        fall_events[
            "fall_detected"
        ].sum()
    )

    normal_total = int(
        len(normal_events)
    )

    normal_false_alarm = int(
        normal_events[
            "false_alarm"
        ].sum()
    )

    summary = {
        "fall_takes": (
            fall_total
        ),
        "fall_takes_detected": (
            fall_detected
        ),
        "fall_event_recall": (
            float(
                fall_detected
                / fall_total
            )
            if fall_total > 0
            else None
        ),
        "normal_takes": (
            normal_total
        ),
        "normal_takes_with_false_alarm": (
            normal_false_alarm
        ),
        "normal_take_false_alarm_rate": (
            float(
                normal_false_alarm
                / normal_total
            )
            if normal_total > 0
            else None
        ),
    }

    return (
        summary,
        events,
    )


# ============================================================
# CARGA / VALIDACIONES
# ============================================================

def load_data():
    up_path = (
        find_upfall_windows()
    )

    real_path = (
        find_real_windows()
    )

    v1_path = (
        find_v1_model()
    )

    up = pd.read_csv(
        up_path,
        low_memory=False,
    )

    real = pd.read_csv(
        real_path,
        low_memory=False,
    )

    v1_bundle = joblib.load(
        v1_path
    )

    if not isinstance(
        v1_bundle,
        dict,
    ):
        raise RuntimeError(
            "El modelo v1 no tiene "
            "el formato esperado."
        )

    required_bundle = {
        "model",
        "feature_columns",
        "threshold",
    }

    missing_bundle = (
        required_bundle
        - set(
            v1_bundle.keys()
        )
    )

    if missing_bundle:
        raise RuntimeError(
            "Al bundle v1 le faltan: "
            f"{sorted(missing_bundle)}"
        )

    features = list(
        v1_bundle[
            "feature_columns"
        ]
    )

    if len(features) != 170:
        raise RuntimeError(
            f"Esperaba 170 features "
            f"y encontré {len(features)}."
        )

    for name, df in [
        ("UP-Fall", up),
        ("REAL", real),
    ]:
        missing = [
            c
            for c in features
            if c not in df.columns
        ]

        if missing:
            raise RuntimeError(
                f"{name}: faltan features: "
                f"{missing[:10]}"
            )

        matrix = (
            df[
                features
            ]
            .apply(
                pd.to_numeric,
                errors="coerce",
            )
            .to_numpy(
                dtype=float
            )
        )

        if not (
            np.isfinite(
                matrix
            ).all()
        ):
            raise RuntimeError(
                f"{name}: hay NaN/inf "
                "en features."
            )

    return (
        up_path,
        real_path,
        v1_path,
        up,
        real,
        v1_bundle,
        features,
    )


# ============================================================
# PREDICCIONES
# ============================================================

def predict_prob(
    model,
    df,
    features,
):
    X = df[
        features
    ].copy()

    return (
        model
        .predict_proba(
            X
        )[:, 1]
    )


# ============================================================
# MAIN
# ============================================================

def main():
    (
        up_path,
        real_path,
        v1_path,
        up,
        real,
        v1_bundle,
        features,
    ) = load_data()

    up_train = (
        up[
            up[
                "split"
            ]
            == "train"
        ]
        .copy()
        .reset_index(
            drop=True
        )
    )

    up_val = (
        up[
            up[
                "split"
            ]
            == "validation"
        ]
        .copy()
        .reset_index(
            drop=True
        )
    )

    # NO SE TOCA UP-FALL TEST
    up_test_rows = int(
        (
            up[
                "split"
            ]
            == "test"
        ).sum()
    )

    real_train = (
        real[
            real[
                "split"
            ]
            == "train"
        ]
        .copy()
        .reset_index(
            drop=True
        )
    )

    real_val = (
        real[
            real[
                "split"
            ]
            == "validation"
        ]
        .copy()
        .reset_index(
            drop=True
        )
    )

    if (
        up_train.empty
        or up_val.empty
        or real_train.empty
        or real_val.empty
    ):
        raise RuntimeError(
            "Algún split requerido está vacío."
        )

    print()
    print("=" * 78)
    print(
        "FALLGUARD - ENTRENAMIENTO "
        "RANDOM FOREST v2"
    )
    print("=" * 78)

    print(
        f"UP-Fall: {up_path}"
    )

    print(
        f"REAL:    {real_path}"
    )

    print(
        f"Modelo v1: {v1_path}"
    )

    print()
    print(
        "TRAIN:"
    )

    print(
        f"  UP-Fall: "
        f"{len(up_train)} ventanas "
        f"| fall="
        f"{int(up_train['target_fall'].sum())} "
        f"| no="
        f"{int((up_train['target_fall'] == 0).sum())}"
    )

    print(
        f"  REAL:    "
        f"{len(real_train)} ventanas "
        f"| fall="
        f"{int(real_train['target_fall'].sum())} "
        f"| no="
        f"{int((real_train['target_fall'] == 0).sum())}"
    )

    print()
    print(
        "VALIDATION:"
    )

    print(
        f"  UP-Fall: "
        f"{len(up_val)} ventanas"
    )

    print(
        f"  REAL:    "
        f"{len(real_val)} ventanas"
    )

    print()
    print(
        f"UP-Fall TEST reservado y NO usado: "
        f"{up_test_rows} ventanas"
    )

    # ========================================================
    # V1 SOBRE REAL VALIDATION
    # ========================================================

    v1_model = (
        v1_bundle[
            "model"
        ]
    )

    v1_threshold = float(
        v1_bundle[
            "threshold"
        ]
    )

    v1_real_prob = (
        predict_prob(
            v1_model,
            real_val,
            features,
        )
    )

    v1_real_metrics = (
        binary_metrics(
            real_val[
                "target_fall"
            ].to_numpy(),
            v1_real_prob,
            v1_threshold,
        )
    )

    (
        v1_real_event_summary,
        v1_real_events,
    ) = real_event_metrics(
        real_val,
        v1_real_prob,
        v1_threshold,
    )

    # ========================================================
    # TRAIN v2
    # ========================================================

    combined_train = pd.concat(
        [
            up_train.assign(
                train_source="upfall"
            ),
            real_train.assign(
                train_source="real"
            ),
        ],
        ignore_index=True,
    )

    X_train = (
        combined_train[
            features
        ].copy()
    )

    y_train = (
        combined_train[
            "target_fall"
        ]
        .astype(int)
        .to_numpy()
    )

    # Igualamos aproximadamente la masa total de ambos dominios:
    # UP-Fall = N * 1
    # REAL    = M * real_source_weight ~= N
    real_source_weight = float(
        len(up_train)
        / len(real_train)
    )

    sample_weight = np.where(
        combined_train[
            "train_source"
        ].to_numpy()
        == "real",
        real_source_weight,
        1.0,
    ).astype(float)

    print()
    print(
        "Ponderación por dominio:"
    )

    print(
        "  UP-Fall sample_weight = 1.000"
    )

    print(
        f"  REAL sample_weight    = "
        f"{real_source_weight:.3f}"
    )

    model = (
        RandomForestClassifier(
            n_estimators=500,
            min_samples_leaf=2,
            max_features="sqrt",
            class_weight=(
                "balanced_subsample"
            ),
            random_state=(
                RANDOM_STATE
            ),
            n_jobs=-1,
        )
    )

    print()
    print(
        "Entrenando Random Forest v2..."
    )

    model.fit(
        X_train,
        y_train,
        sample_weight=(
            sample_weight
        ),
    )

    # ========================================================
    # VALIDATION DE AMBOS DOMINIOS
    # ========================================================

    up_prob = predict_prob(
        model,
        up_val,
        features,
    )

    real_prob = predict_prob(
        model,
        real_val,
        features,
    )

    (
        selected_threshold,
        threshold_df,
    ) = threshold_search(
        up_val[
            "target_fall"
        ].to_numpy(),
        up_prob,
        real_val[
            "target_fall"
        ].to_numpy(),
        real_prob,
    )

    up_metrics = binary_metrics(
        up_val[
            "target_fall"
        ].to_numpy(),
        up_prob,
        selected_threshold,
    )

    real_metrics = (
        binary_metrics(
            real_val[
                "target_fall"
            ].to_numpy(),
            real_prob,
            selected_threshold,
        )
    )

    (
        real_event_summary,
        real_events,
    ) = real_event_metrics(
        real_val,
        real_prob,
        selected_threshold,
    )

    # ========================================================
    # GUARDADO
    # ========================================================

    stamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    output_dir = (
        MODEL_ROOT
        / f"rf_v2_{stamp}"
    )

    output_dir.mkdir(
        parents=True,
        exist_ok=False,
    )

    model_path = (
        output_dir
        / "modelo_random_forest_v2.joblib"
    )

    metrics_path = (
        output_dir
        / "metricas_validacion_v2.json"
    )

    threshold_path = (
        output_dir
        / "threshold_search_v2.csv"
    )

    up_pred_path = (
        output_dir
        / "predicciones_upfall_validation_v2.csv"
    )

    real_pred_path = (
        output_dir
        / "predicciones_real_validation_v2.csv"
    )

    real_events_path = (
        output_dir
        / "eventos_real_validation_v2.csv"
    )

    v1_real_events_path = (
        output_dir
        / "eventos_real_validation_v1.csv"
    )

    feature_importance_path = (
        output_dir
        / "feature_importance_v2.csv"
    )

    bundle = {
        "model": model,
        "feature_columns": (
            features
        ),
        "threshold": float(
            selected_threshold
        ),
        "random_state": (
            RANDOM_STATE
        ),
        "version": "v2",
        "training_sources": {
            "upfall": str(
                up_path
            ),
            "real": str(
                real_path
            ),
        },
        "real_source_weight": (
            real_source_weight
        ),
        "note": (
            "Threshold seleccionado sólo "
            "contra UP-Fall VALIDATION + "
            "REAL VALIDATION. TEST no usado."
        ),
    }

    joblib.dump(
        bundle,
        model_path,
    )

    threshold_df.to_csv(
        threshold_path,
        index=False,
    )

    up_pred = (
        up_val.copy()
    )

    up_pred[
        "prob_fall_v2"
    ] = up_prob

    up_pred[
        "pred_fall_v2"
    ] = (
        up_prob
        >= selected_threshold
    ).astype(int)

    up_pred.to_csv(
        up_pred_path,
        index=False,
    )

    real_pred = (
        real_val.copy()
    )

    real_pred[
        "prob_fall_v2"
    ] = real_prob

    real_pred[
        "pred_fall_v2"
    ] = (
        real_prob
        >= selected_threshold
    ).astype(int)

    real_pred[
        "prob_fall_v1"
    ] = v1_real_prob

    real_pred[
        "pred_fall_v1"
    ] = (
        v1_real_prob
        >= v1_threshold
    ).astype(int)

    real_pred.to_csv(
        real_pred_path,
        index=False,
    )

    real_events.to_csv(
        real_events_path,
        index=False,
    )

    v1_real_events.to_csv(
        v1_real_events_path,
        index=False,
    )

    importance_df = pd.DataFrame({
        "feature": features,
        "importance": (
            model.feature_importances_
        ),
    }).sort_values(
        "importance",
        ascending=False,
    )

    importance_df.to_csv(
        feature_importance_path,
        index=False,
    )

    top20 = (
        importance_df
        .head(20)
        .to_dict(
            orient="records"
        )
    )

    payload = {
        "created_at": (
            datetime.now()
            .isoformat()
        ),
        "model_version": "v2",
        "model": (
            "RandomForestClassifier"
        ),
        "parameters": {
            "n_estimators": 500,
            "min_samples_leaf": 2,
            "max_features": "sqrt",
            "class_weight": (
                "balanced_subsample"
            ),
            "random_state": (
                RANDOM_STATE
            ),
            "features": int(
                len(features)
            ),
        },
        "training": {
            "upfall_windows": int(
                len(up_train)
            ),
            "real_windows": int(
                len(real_train)
            ),
            "combined_windows": int(
                len(combined_train)
            ),
            "real_source_weight": (
                real_source_weight
            ),
        },
        "validation": {
            "upfall_windows": int(
                len(up_val)
            ),
            "real_windows": int(
                len(real_val)
            ),
            "threshold_selected": float(
                selected_threshold
            ),
            "selection_rule": (
                "Maximiza media de F1 entre "
                "UP-Fall validation y real validation; "
                "desempata por min_domain_f1, recall "
                "y precision."
            ),
        },
        "v1_baseline_on_real_validation": {
            "threshold": (
                v1_threshold
            ),
            "window_metrics": (
                v1_real_metrics
            ),
            "event_metrics": (
                v1_real_event_summary
            ),
        },
        "v2_upfall_validation": (
            up_metrics
        ),
        "v2_real_validation": (
            real_metrics
        ),
        "v2_real_event_validation": (
            real_event_summary
        ),
        "top_20_features": (
            top20
        ),
        "test_status": {
            "upfall_test_evaluated_in_v2": False,
            "upfall_test_rows_reserved": (
                up_test_rows
            ),
            "real_final_test_exists": False,
        },
        "outputs": {
            "model": str(
                model_path
            ),
            "threshold_search": str(
                threshold_path
            ),
            "upfall_validation_predictions": str(
                up_pred_path
            ),
            "real_validation_predictions": str(
                real_pred_path
            ),
            "real_validation_events_v2": str(
                real_events_path
            ),
            "real_validation_events_v1": str(
                v1_real_events_path
            ),
            "feature_importance": str(
                feature_importance_path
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

    # ========================================================
    # CONSOLA
    # ========================================================

    print()
    print("=" * 78)
    print(
        "ENTRENAMIENTO v2 FINALIZADO"
    )
    print("=" * 78)

    print()
    print(
        "BASELINE v1 SOBRE REAL VALIDATION"
    )

    print(
        f"Threshold: "
        f"{v1_threshold:.2f}"
    )

    print(
        f"Precision: "
        f"{v1_real_metrics['precision']:.4f}"
    )

    print(
        f"Recall   : "
        f"{v1_real_metrics['recall']:.4f}"
    )

    print(
        f"F1       : "
        f"{v1_real_metrics['f1']:.4f}"
    )

    print(
        "Eventos caída: "
        f"{v1_real_event_summary['fall_takes_detected']}/"
        f"{v1_real_event_summary['fall_takes']}"
    )

    print(
        "Tomas normales con falsa alarma: "
        f"{v1_real_event_summary['normal_takes_with_false_alarm']}/"
        f"{v1_real_event_summary['normal_takes']}"
    )

    print()
    print(
        f"THRESHOLD v2 SELECCIONADO: "
        f"{selected_threshold:.2f}"
    )

    print()
    print(
        "v2 - UP-FALL VALIDATION"
    )

    print(
        f"Precision: "
        f"{up_metrics['precision']:.4f}"
    )

    print(
        f"Recall   : "
        f"{up_metrics['recall']:.4f}"
    )

    print(
        f"F1       : "
        f"{up_metrics['f1']:.4f}"
    )

    print(
        f"FP={up_metrics['fp']} "
        f"FN={up_metrics['fn']}"
    )

    print()
    print(
        "v2 - REAL VALIDATION"
    )

    print(
        f"Precision: "
        f"{real_metrics['precision']:.4f}"
    )

    print(
        f"Recall   : "
        f"{real_metrics['recall']:.4f}"
    )

    print(
        f"F1       : "
        f"{real_metrics['f1']:.4f}"
    )

    print(
        f"FP={real_metrics['fp']} "
        f"FN={real_metrics['fn']}"
    )

    print()
    print(
        "v2 - REAL POR EVENTO"
    )

    print(
        "Caídas detectadas: "
        f"{real_event_summary['fall_takes_detected']}/"
        f"{real_event_summary['fall_takes']}"
    )

    print(
        "Tomas normales con falsa alarma: "
        f"{real_event_summary['normal_takes_with_false_alarm']}/"
        f"{real_event_summary['normal_takes']}"
    )

    print()
    print(
        "UP-Fall TEST NO fue evaluado."
    )

    print(
        "Todavía NO existe TEST REAL final."
    )

    print()
    print(
        f"Modelo:   {model_path}"
    )

    print(
        f"Métricas: {metrics_path}"
    )

    print(
        f"Pred real:{real_pred_path}"
    )

    print(
        f"Eventos:  {real_events_path}"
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
