"""
FallGuard - Entrenamiento baseline del clasificador de caídas

Lee el ventanas.csv más reciente dentro de:
    dataset_fallguard_ml/prep_*/ventanas.csv

Protocolo:
- TRAIN: subjects 1..5
- VALIDATION: subjects 6..7
- TEST: subjects 8..9 (NO se evalúa en este script)
- Features: columnas cuyo nombre empieza con "f_"
- Modelo: RandomForestClassifier con class_weight="balanced_subsample"
- Selección de umbral: máximo F1 sobre VALIDATION
- Guarda modelo, métricas, importancias y predicciones de validación.

Instalar:
    python -m pip install scikit-learn

Ejecutar:
    python entrenar_modelo_fallguard.py

IMPORTANTE:
El conjunto TEST se mantiene intacto para una evaluación final posterior.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent
ML_ROOT = BASE / "dataset_fallguard_ml"
MODEL_ROOT = BASE / "modelos_fallguard"

RANDOM_STATE = 42


def find_latest_windows() -> Path:
    candidates = list(
        ML_ROOT.glob("prep_*/ventanas.csv")
    )

    if not candidates:
        raise FileNotFoundError(
            f"No encontré ventanas.csv dentro de {ML_ROOT}"
        )

    candidates.sort(
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    return candidates[0]


def metric_dict(y_true, y_pred):
    from sklearn.metrics import (
        accuracy_score,
        precision_score,
        recall_score,
        f1_score,
        confusion_matrix,
    )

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

    return {
        "accuracy": float(
            accuracy_score(y_true, y_pred)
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
        "specificity": float(specificity),
        "tn": int(tn),
        "fp": int(fp),
        "fn": int(fn),
        "tp": int(tp),
    }


def choose_threshold(y_true, probabilities):
    from sklearn.metrics import f1_score

    candidates = np.arange(
        0.05,
        0.951,
        0.01,
    )

    rows = []

    for threshold in candidates:
        pred = (
            probabilities >= threshold
        ).astype(int)

        metrics = metric_dict(
            y_true,
            pred,
        )

        rows.append({
            "threshold": float(threshold),
            **metrics,
        })

    # Máximo F1.
    # En empate: mayor recall, luego mayor precision.
    best = max(
        rows,
        key=lambda r: (
            r["f1"],
            r["recall"],
            r["precision"],
        ),
    )

    return best, pd.DataFrame(rows)


def main():
    from joblib import dump
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.metrics import (
        average_precision_score,
        roc_auc_score,
    )

    print()
    print("=" * 78)
    print("FALLGUARD - ENTRENAMIENTO BASELINE")
    print("=" * 78)

    windows_path = find_latest_windows()

    print(f"Dataset: {windows_path}")

    df = pd.read_csv(
        windows_path,
        low_memory=False,
    )

    feature_cols = [
        c
        for c in df.columns
        if c.startswith("f_")
    ]

    if not feature_cols:
        raise RuntimeError(
            "No encontré columnas de features f_*."
        )

    required = {
        "split",
        "subject",
        "activity",
        "target_fall",
        "window_id",
    }

    missing_required = (
        required - set(df.columns)
    )

    if missing_required:
        raise RuntimeError(
            f"Faltan columnas requeridas: "
            f"{sorted(missing_required)}"
        )

    # Seguridad contra leakage.
    subjects = {
        split: set(
            df.loc[
                df["split"] == split,
                "subject",
            ].astype(int)
        )
        for split in [
            "train",
            "validation",
            "test",
        ]
    }

    if (
        subjects["train"] & subjects["validation"]
        or subjects["train"] & subjects["test"]
        or subjects["validation"] & subjects["test"]
    ):
        raise RuntimeError(
            "Hay subjects compartidos entre splits."
        )

    # Features puramente numéricas y finitas.
    X_all = (
        df[feature_cols]
        .apply(
            pd.to_numeric,
            errors="coerce",
        )
    )

    if X_all.isna().any().any():
        bad = (
            X_all.isna()
            .sum()
            .sort_values(
                ascending=False
            )
        )
        bad = bad[
            bad > 0
        ]

        raise RuntimeError(
            "Hay NaN en las features:\n"
            + bad.head(20).to_string()
        )

    values = X_all.to_numpy(
        dtype=float
    )

    if not np.isfinite(values).all():
        raise RuntimeError(
            "Hay valores infinitos/no finitos en features."
        )

    train_mask = (
        df["split"] == "train"
    )

    val_mask = (
        df["split"] == "validation"
    )

    test_mask = (
        df["split"] == "test"
    )

    X_train = X_all.loc[
        train_mask
    ]

    y_train = (
        df.loc[
            train_mask,
            "target_fall",
        ]
        .astype(int)
    )

    X_val = X_all.loc[
        val_mask
    ]

    y_val = (
        df.loc[
            val_mask,
            "target_fall",
        ]
        .astype(int)
    )

    print()
    print(
        f"Features: {len(feature_cols)}"
    )

    print(
        f"TRAIN: {len(X_train)} "
        f"| fall={int(y_train.sum())} "
        f"| no_fall={int((y_train == 0).sum())}"
    )

    print(
        f"VALIDATION: {len(X_val)} "
        f"| fall={int(y_val.sum())} "
        f"| no_fall={int((y_val == 0).sum())}"
    )

    print(
        f"TEST reservado: {int(test_mask.sum())} "
        "(no se evalúa ahora)"
    )

    model = RandomForestClassifier(
        n_estimators=500,
        min_samples_leaf=2,
        max_features="sqrt",
        class_weight="balanced_subsample",
        random_state=RANDOM_STATE,
        n_jobs=-1,
    )

    print()
    print("Entrenando Random Forest...")

    model.fit(
        X_train,
        y_train,
    )

    val_prob = model.predict_proba(
        X_val
    )[:, 1]

    default_pred = (
        val_prob >= 0.50
    ).astype(int)

    default_metrics = metric_dict(
        y_val,
        default_pred,
    )

    best_threshold, threshold_table = (
        choose_threshold(
            y_val.to_numpy(),
            val_prob,
        )
    )

    selected_threshold = (
        best_threshold["threshold"]
    )

    selected_pred = (
        val_prob >= selected_threshold
    ).astype(int)

    selected_metrics = metric_dict(
        y_val,
        selected_pred,
    )

    pr_auc = float(
        average_precision_score(
            y_val,
            val_prob,
        )
    )

    try:
        roc_auc = float(
            roc_auc_score(
                y_val,
                val_prob,
            )
        )
    except ValueError:
        roc_auc = None

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    output = (
        MODEL_ROOT
        / f"rf_{timestamp}"
    )

    output.mkdir(
        parents=True,
        exist_ok=False,
    )

    model_path = (
        output
        / "modelo_random_forest.joblib"
    )

    dump(
        {
            "model": model,
            "feature_columns": feature_cols,
            "threshold": selected_threshold,
            "random_state": RANDOM_STATE,
        },
        model_path,
    )

    importance = pd.DataFrame({
        "feature": feature_cols,
        "importance": (
            model.feature_importances_
        ),
    }).sort_values(
        "importance",
        ascending=False,
    )

    importance_path = (
        output
        / "feature_importance.csv"
    )

    importance.to_csv(
        importance_path,
        index=False,
    )

    threshold_path = (
        output
        / "threshold_search.csv"
    )

    threshold_table.to_csv(
        threshold_path,
        index=False,
    )

    val_meta_cols = [
        "window_id",
        "subject",
        "activity",
        "trial",
        "camera",
        "start_ms",
        "end_ms",
        "fall_ratio",
        "end_label",
        "target_fall",
    ]

    val_pred = (
        df.loc[
            val_mask,
            val_meta_cols,
        ]
        .copy()
        .reset_index(drop=True)
    )

    val_pred[
        "prob_fall"
    ] = val_prob

    val_pred[
        "pred_0_50"
    ] = default_pred

    val_pred[
        "pred_selected_threshold"
    ] = selected_pred

    predictions_path = (
        output
        / "predicciones_validacion.csv"
    )

    val_pred.to_csv(
        predictions_path,
        index=False,
    )

    activity_rows = []

    for activity, group in (
        val_pred.groupby("activity")
    ):
        y_true = (
            group["target_fall"]
            .astype(int)
            .to_numpy()
        )

        y_pred = (
            group[
                "pred_selected_threshold"
            ]
            .astype(int)
            .to_numpy()
        )

        metrics = metric_dict(
            y_true,
            y_pred,
        )

        activity_rows.append({
            "activity": int(activity),
            "windows": int(len(group)),
            "fall_real": int(
                y_true.sum()
            ),
            **metrics,
        })

    per_activity_path = (
        output
        / "metricas_por_actividad_validacion.csv"
    )

    pd.DataFrame(
        activity_rows
    ).to_csv(
        per_activity_path,
        index=False,
    )

    metrics_payload = {
        "created_at": (
            datetime.now().isoformat()
        ),
        "dataset": str(
            windows_path
        ),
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
        },
        "features": int(
            len(feature_cols)
        ),
        "subjects": {
            key: sorted(
                int(x)
                for x in value
            )
            for key, value
            in subjects.items()
        },
        "counts": {
            "train": int(
                train_mask.sum()
            ),
            "validation": int(
                val_mask.sum()
            ),
            "test_reserved": int(
                test_mask.sum()
            ),
            "train_fall": int(
                y_train.sum()
            ),
            "validation_fall": int(
                y_val.sum()
            ),
        },
        "validation_default_threshold_0_50": (
            default_metrics
        ),
        "selected_threshold": float(
            selected_threshold
        ),
        "validation_selected_threshold": (
            selected_metrics
        ),
        "validation_average_precision": (
            pr_auc
        ),
        "validation_roc_auc": (
            roc_auc
        ),
        "top_20_features": (
            importance
            .head(20)
            .to_dict(
                orient="records"
            )
        ),
        "test_evaluated": False,
        "note": (
            "TEST se mantiene intacto. "
            "No usar métricas de TEST para ajustar este modelo."
        ),
    }

    metrics_path = (
        output
        / "metricas_validacion.json"
    )

    metrics_path.write_text(
        json.dumps(
            metrics_payload,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print()
    print("=" * 78)
    print("ENTRENAMIENTO FINALIZADO")
    print("=" * 78)

    print()
    print("VALIDATION @ threshold 0.50")
    print(
        f"Accuracy : "
        f"{default_metrics['accuracy']:.4f}"
    )
    print(
        f"Precision: "
        f"{default_metrics['precision']:.4f}"
    )
    print(
        f"Recall   : "
        f"{default_metrics['recall']:.4f}"
    )
    print(
        f"F1       : "
        f"{default_metrics['f1']:.4f}"
    )
    print(
        f"FP={default_metrics['fp']} "
        f"FN={default_metrics['fn']}"
    )

    print()
    print(
        f"Umbral seleccionado por "
        f"F1 en VALIDATION: "
        f"{selected_threshold:.2f}"
    )

    print(
        f"Accuracy : "
        f"{selected_metrics['accuracy']:.4f}"
    )
    print(
        f"Precision: "
        f"{selected_metrics['precision']:.4f}"
    )
    print(
        f"Recall   : "
        f"{selected_metrics['recall']:.4f}"
    )
    print(
        f"F1       : "
        f"{selected_metrics['f1']:.4f}"
    )
    print(
        f"Specific.: "
        f"{selected_metrics['specificity']:.4f}"
    )
    print(
        f"TP={selected_metrics['tp']} "
        f"FP={selected_metrics['fp']} "
        f"FN={selected_metrics['fn']} "
        f"TN={selected_metrics['tn']}"
    )

    print()
    print(
        f"Average Precision: "
        f"{pr_auc:.4f}"
    )

    if roc_auc is not None:
        print(
            f"ROC-AUC: "
            f"{roc_auc:.4f}"
        )

    print()
    print("Top 10 features:")

    for _, row in (
        importance
        .head(10)
        .iterrows()
    ):
        print(
            f"  {row['feature']:<55} "
            f"{row['importance']:.5f}"
        )

    print()
    print(
        "TEST sigue reservado: NO fue evaluado."
    )

    print()
    print(f"Modelo:   {model_path}")
    print(f"Métricas: {metrics_path}")
    print(
        f"Pred. val: {predictions_path}"
    )
    print(
        f"Features:  {importance_path}"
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
