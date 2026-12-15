"""
FallGuard - Evaluación UP-Fall TEST del modelo v2

Evalúa el modelo Random Forest v2 ya entrenado sobre el split TEST
(Subjects 8 y 9) sin reentrenar, sin ajustar features y sin cambiar
el threshold aprendido en VALIDATION.

Busca automáticamente:
- el ventanas.csv más reciente en dataset_fallguard_ml/prep_*/
- el modelo_random_forest_v2.joblib más reciente en modelos_fallguard/rf_v2_*/

Genera:
- metricas_test.json
- predicciones_test.csv
- metricas_por_actividad_test.csv
- metricas_por_sujeto_test.csv
- eventos_test.csv

Además calcula dos niveles de evaluación:
1) Por ventana.
2) Por trial/evento:
   - Actividades 1..5: una caída se considera detectada si al menos una
     ventana positiva real del trial fue predicha como FALL.
   - Actividades 6,8,9,10,11: se considera falsa alarma de trial si
     aparece al menos una predicción FALL en todo el trial.

IMPORTANTE:
Este script NO modifica el modelo ni el threshold.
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
EVAL_ROOT = BASE / "evaluaciones_fallguard"

FALL_ACTIVITIES = {1, 2, 3, 4, 5}
NORMAL_ACTIVITIES = {6, 8, 9, 10, 11}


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


def find_latest_model() -> Path:
    candidates = list(
        MODEL_ROOT.glob(
            "rf_v2_*/modelo_random_forest_v2.joblib"
        )
    )

    if not candidates:
        raise FileNotFoundError(
            f"No encontré modelo_random_forest_v2.joblib "
            f"dentro de {MODEL_ROOT}"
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

    npv = (
        tn / (tn + fn)
        if (tn + fn) > 0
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
        "npv": float(npv),
        "tn": int(tn),
        "fp": int(fp),
        "fn": int(fn),
        "tp": int(tp),
    }


def main():
    from joblib import load
    from sklearn.metrics import (
        average_precision_score,
        roc_auc_score,
    )

    print()
    print("=" * 78)
    print("FALLGUARD - EVALUACION UP-FALL TEST - MODELO v2")
    print("=" * 78)

    windows_path = find_latest_windows()
    model_path = find_latest_model()

    print(f"Dataset: {windows_path}")
    print(f"Modelo:  {model_path}")

    bundle = load(model_path)

    if not isinstance(bundle, dict):
        raise RuntimeError(
            "El archivo del modelo no tiene el formato esperado."
        )

    required_bundle_keys = {
        "model",
        "feature_columns",
        "threshold",
    }

    missing_bundle_keys = (
        required_bundle_keys
        - set(bundle.keys())
    )

    if missing_bundle_keys:
        raise RuntimeError(
            "Faltan claves en el bundle del modelo: "
            f"{sorted(missing_bundle_keys)}"
        )

    model = bundle["model"]
    feature_cols = list(
        bundle["feature_columns"]
    )
    threshold = float(
        bundle["threshold"]
    )

    df = pd.read_csv(
        windows_path,
        low_memory=False,
    )

    required_df_cols = {
        "window_id",
        "split",
        "subject",
        "activity",
        "trial",
        "camera",
        "start_ms",
        "end_ms",
        "fall_ratio",
        "end_label",
        "target_fall",
    }

    missing_df_cols = (
        required_df_cols
        - set(df.columns)
    )

    if missing_df_cols:
        raise RuntimeError(
            "Faltan columnas en ventanas.csv: "
            f"{sorted(missing_df_cols)}"
        )

    missing_features = [
        c
        for c in feature_cols
        if c not in df.columns
    ]

    if missing_features:
        raise RuntimeError(
            "El dataset no contiene todas las features "
            "del modelo. Faltan, por ejemplo: "
            f"{missing_features[:10]}"
        )

    test = (
        df[
            df["split"] == "test"
        ]
        .copy()
        .reset_index(drop=True)
    )

    if test.empty:
        raise RuntimeError(
            "No encontré filas con split='test'."
        )

    test_subjects = sorted(
        test["subject"]
        .astype(int)
        .unique()
        .tolist()
    )

    # Seguridad: este protocolo espera Subjects 8 y 9.
    if test_subjects != [8, 9]:
        raise RuntimeError(
            f"Subjects TEST inesperados: {test_subjects}. "
            "Esperaba [8, 9]."
        )

    X_test = (
        test[feature_cols]
        .apply(
            pd.to_numeric,
            errors="coerce",
        )
    )

    if X_test.isna().any().any():
        bad = (
            X_test.isna()
            .sum()
            .sort_values(
                ascending=False
            )
        )

        bad = bad[
            bad > 0
        ]

        raise RuntimeError(
            "Hay NaN en features de TEST:\n"
            + bad.head(20).to_string()
        )

    values = X_test.to_numpy(
        dtype=float
    )

    if not np.isfinite(values).all():
        raise RuntimeError(
            "Hay valores no finitos en features de TEST."
        )

    y_true = (
        test["target_fall"]
        .astype(int)
        .to_numpy()
    )

    probabilities = model.predict_proba(
        X_test
    )[:, 1]

    y_pred = (
        probabilities >= threshold
    ).astype(int)

    metrics = metric_dict(
        y_true,
        y_pred,
    )

    average_precision = float(
        average_precision_score(
            y_true,
            probabilities,
        )
    )

    try:
        roc_auc = float(
            roc_auc_score(
                y_true,
                probabilities,
            )
        )
    except ValueError:
        roc_auc = None

    test["prob_fall"] = probabilities
    test["pred_fall"] = y_pred
    test["is_error"] = (
        test["pred_fall"]
        != test["target_fall"]
    )

    test["error_type"] = ""

    test.loc[
        (
            (test["target_fall"] == 0)
            &
            (test["pred_fall"] == 1)
        ),
        "error_type",
    ] = "FP"

    test.loc[
        (
            (test["target_fall"] == 1)
            &
            (test["pred_fall"] == 0)
        ),
        "error_type",
    ] = "FN"

    # ---------------------------------------------------------------
    # Métricas por actividad
    # ---------------------------------------------------------------

    activity_rows = []

    for activity, group in (
        test.groupby(
            "activity",
            sort=True,
        )
    ):

        yt = (
            group["target_fall"]
            .astype(int)
            .to_numpy()
        )

        yp = (
            group["pred_fall"]
            .astype(int)
            .to_numpy()
        )

        m = metric_dict(
            yt,
            yp,
        )

        activity_rows.append({
            "activity": int(activity),
            "windows": int(len(group)),
            "fall_real": int(
                yt.sum()
            ),
            "predicted_fall": int(
                yp.sum()
            ),
            **m,
        })

    activity_df = pd.DataFrame(
        activity_rows
    )

    # ---------------------------------------------------------------
    # Métricas por sujeto
    # ---------------------------------------------------------------

    subject_rows = []

    for subject, group in (
        test.groupby(
            "subject",
            sort=True,
        )
    ):

        yt = (
            group["target_fall"]
            .astype(int)
            .to_numpy()
        )

        yp = (
            group["pred_fall"]
            .astype(int)
            .to_numpy()
        )

        m = metric_dict(
            yt,
            yp,
        )

        subject_rows.append({
            "subject": int(subject),
            "windows": int(len(group)),
            "fall_real": int(
                yt.sum()
            ),
            "predicted_fall": int(
                yp.sum()
            ),
            **m,
        })

    subject_df = pd.DataFrame(
        subject_rows
    )

    # ---------------------------------------------------------------
    # Evaluación por trial/evento
    # ---------------------------------------------------------------

    event_rows = []

    for (
        subject,
        activity,
        trial,
        camera,
    ), group in test.groupby(
        [
            "subject",
            "activity",
            "trial",
            "camera",
        ],
        sort=True,
    ):

        subject = int(subject)
        activity = int(activity)
        trial = int(trial)
        camera = int(camera)

        group = group.sort_values(
            "start_ms"
        )

        positive_truth = (
            group[
                "target_fall"
            ]
            .astype(int)
            == 1
        )

        predicted_positive = (
            group[
                "pred_fall"
            ]
            .astype(int)
            == 1
        )

        if activity in FALL_ACTIVITIES:

            true_positive_windows = (
                group[
                    positive_truth
                ]
            )

            evaluable_event = (
                len(
                    true_positive_windows
                ) > 0
            )

            if evaluable_event:
                event_detected = bool(
                    (
                        true_positive_windows[
                            "pred_fall"
                        ].astype(int)
                        == 1
                    ).any()
                )
            else:
                event_detected = False

            predicted_fall_windows = int(
                predicted_positive.sum()
            )

            post_or_outside_positive_windows = int(
                (
                    predicted_positive
                    &
                    ~positive_truth
                ).sum()
            )

            first_true_positive_start_ms = (
                float(
                    true_positive_windows[
                        "start_ms"
                    ].min()
                )
                if evaluable_event
                else None
            )

            detected_true_windows = (
                true_positive_windows[
                    true_positive_windows[
                        "pred_fall"
                    ].astype(int) == 1
                ]
            )

            first_detected_start_ms = (
                float(
                    detected_true_windows[
                        "start_ms"
                    ].min()
                )
                if len(
                    detected_true_windows
                ) > 0
                else None
            )

            event_rows.append({
                "subject": subject,
                "activity": activity,
                "trial": trial,
                "camera": camera,
                "trial_type": "fall",
                "windows": int(
                    len(group)
                ),
                "true_positive_windows": int(
                    positive_truth.sum()
                ),
                "predicted_fall_windows": (
                    predicted_fall_windows
                ),
                "event_evaluable": bool(
                    evaluable_event
                ),
                "event_detected": bool(
                    event_detected
                ),
                "false_alarm_trial": False,
                "post_or_outside_positive_windows": (
                    post_or_outside_positive_windows
                ),
                "first_true_positive_start_ms": (
                    first_true_positive_start_ms
                ),
                "first_detected_start_ms": (
                    first_detected_start_ms
                ),
            })

        elif activity in NORMAL_ACTIVITIES:

            false_alarm_trial = bool(
                predicted_positive.any()
            )

            event_rows.append({
                "subject": subject,
                "activity": activity,
                "trial": trial,
                "camera": camera,
                "trial_type": "normal",
                "windows": int(
                    len(group)
                ),
                "true_positive_windows": 0,
                "predicted_fall_windows": int(
                    predicted_positive.sum()
                ),
                "event_evaluable": True,
                "event_detected": False,
                "false_alarm_trial": bool(
                    false_alarm_trial
                ),
                "post_or_outside_positive_windows": 0,
                "first_true_positive_start_ms": None,
                "first_detected_start_ms": None,
            })

        else:
            # Por seguridad; no debería ocurrir con este subset.
            event_rows.append({
                "subject": subject,
                "activity": activity,
                "trial": trial,
                "camera": camera,
                "trial_type": "other",
                "windows": int(
                    len(group)
                ),
                "true_positive_windows": int(
                    positive_truth.sum()
                ),
                "predicted_fall_windows": int(
                    predicted_positive.sum()
                ),
                "event_evaluable": False,
                "event_detected": False,
                "false_alarm_trial": False,
                "post_or_outside_positive_windows": 0,
                "first_true_positive_start_ms": None,
                "first_detected_start_ms": None,
            })

    events_df = pd.DataFrame(
        event_rows
    )

    fall_events = events_df[
        (
            events_df[
                "trial_type"
            ] == "fall"
        )
        &
        (
            events_df[
                "event_evaluable"
            ] == True
        )
    ]

    normal_events = events_df[
        events_df[
            "trial_type"
        ] == "normal"
    ]

    fall_events_total = int(
        len(fall_events)
    )

    fall_events_detected = int(
        fall_events[
            "event_detected"
        ].sum()
    )

    fall_event_recall = (
        fall_events_detected
        / fall_events_total
        if fall_events_total > 0
        else None
    )

    normal_trials_total = int(
        len(normal_events)
    )

    false_alarm_trials = int(
        normal_events[
            "false_alarm_trial"
        ].sum()
    )

    normal_trial_false_alarm_rate = (
        false_alarm_trials
        / normal_trials_total
        if normal_trials_total > 0
        else None
    )

    # ---------------------------------------------------------------
    # Guardado
    # ---------------------------------------------------------------

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S"
    )

    output = (
        EVAL_ROOT
        / f"upfall_test_v2_{timestamp}"
    )

    output.mkdir(
        parents=True,
        exist_ok=False,
    )

    predictions_path = (
        output
        / "predicciones_upfall_test_v2.csv"
    )

    activity_path = (
        output
        / "metricas_por_actividad_upfall_test_v2.csv"
    )

    subject_path = (
        output
        / "metricas_por_sujeto_upfall_test_v2.csv"
    )

    events_path = (
        output
        / "eventos_upfall_test_v2.csv"
    )

    metrics_path = (
        output
        / "metricas_upfall_test_v2.json"
    )

    test.to_csv(
        predictions_path,
        index=False,
    )

    activity_df.to_csv(
        activity_path,
        index=False,
    )

    subject_df.to_csv(
        subject_path,
        index=False,
    )

    events_df.to_csv(
        events_path,
        index=False,
    )

    payload = {
        "created_at": (
            datetime.now()
            .isoformat()
        ),
        "model_version": "v2",
        "test_policy": {
            "trained_on_test": False,
            "threshold_tuned_on_test": False,
            "features_changed_for_test": False,
            "note": (
                "Evaluación única de UP-Fall TEST "
                "con modelo v2 y threshold previamente congelados."
            ),
        },
        "dataset": str(
            windows_path
        ),
        "model": str(
            model_path
        ),
        "threshold_fixed_from_validation": (
            threshold
        ),
        "features": int(
            len(feature_cols)
        ),
        "test_subjects": (
            test_subjects
        ),
        "test_windows": int(
            len(test)
        ),
        "test_positive_windows": int(
            y_true.sum()
        ),
        "test_negative_windows": int(
            (y_true == 0).sum()
        ),
        "window_metrics": {
            **metrics,
            "average_precision": (
                average_precision
            ),
            "roc_auc": roc_auc,
        },
        "event_metrics": {
            "fall_trials_evaluable": (
                fall_events_total
            ),
            "fall_trials_detected": (
                fall_events_detected
            ),
            "fall_event_recall": (
                fall_event_recall
            ),
            "normal_trials": (
                normal_trials_total
            ),
            "normal_trials_with_false_alarm": (
                false_alarm_trials
            ),
            "normal_trial_false_alarm_rate": (
                normal_trial_false_alarm_rate
            ),
        },
        "notes": [
            (
                "El threshold se cargó del modelo "
                "y no fue ajustado con TEST."
            ),
            (
                "La métrica por evento de caída cuenta "
                "un trial como detectado si al menos una "
                "ventana verdaderamente positiva del trial "
                "fue predicha como FALL."
            ),
            (
                "La tasa de falsas alarmas por trial normal "
                "cuenta un trial como falso positivo si "
                "aparece al menos una predicción FALL "
                "en actividades normales."
            ),
        ],
        "outputs": {
            "predictions": str(
                predictions_path
            ),
            "per_activity": str(
                activity_path
            ),
            "per_subject": str(
                subject_path
            ),
            "events": str(
                events_path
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

    # ---------------------------------------------------------------
    # Consola
    # ---------------------------------------------------------------

    print()
    print("=" * 78)
    print("EVALUACION UP-FALL TEST v2 FINALIZADA")
    print("=" * 78)

    print()
    print(
        f"Threshold fijo: {threshold:.2f}"
    )

    print(
        f"Subjects TEST: {test_subjects}"
    )

    print(
        f"Ventanas TEST: {len(test)} "
        f"| fall={int(y_true.sum())} "
        f"| no_fall={int((y_true == 0).sum())}"
    )

    print()
    print("METRICAS POR VENTANA")

    print(
        f"Accuracy : "
        f"{metrics['accuracy']:.4f}"
    )

    print(
        f"Precision: "
        f"{metrics['precision']:.4f}"
    )

    print(
        f"Recall   : "
        f"{metrics['recall']:.4f}"
    )

    print(
        f"F1       : "
        f"{metrics['f1']:.4f}"
    )

    print(
        f"Specific.: "
        f"{metrics['specificity']:.4f}"
    )

    print(
        f"TP={metrics['tp']} "
        f"FP={metrics['fp']} "
        f"FN={metrics['fn']} "
        f"TN={metrics['tn']}"
    )

    print(
        f"Average Precision: "
        f"{average_precision:.4f}"
    )

    if roc_auc is not None:
        print(
            f"ROC-AUC: "
            f"{roc_auc:.4f}"
        )

    print()
    print("METRICAS POR EVENTO/TRIAL")

    if fall_event_recall is not None:
        print(
            f"Caídas detectadas: "
            f"{fall_events_detected}/"
            f"{fall_events_total} "
            f"({fall_event_recall * 100:.1f}%)"
        )
    else:
        print(
            "Caídas detectadas: N/A"
        )

    if normal_trial_false_alarm_rate is not None:
        print(
            f"Trials normales con falsa alarma: "
            f"{false_alarm_trials}/"
            f"{normal_trials_total} "
            f"({normal_trial_false_alarm_rate * 100:.1f}%)"
        )
    else:
        print(
            "Falsas alarmas por trial: N/A"
        )

    print()
    print("POR SUJETO")

    for _, row in subject_df.iterrows():
        print(
            f"  S{int(row['subject']):02d} "
            f"| F1={row['f1']:.4f} "
            f"| Precision={row['precision']:.4f} "
            f"| Recall={row['recall']:.4f} "
            f"| FP={int(row['fp'])} "
            f"| FN={int(row['fn'])}"
        )

    print()
    print("POR ACTIVIDAD")

    for _, row in activity_df.iterrows():
        print(
            f"  A{int(row['activity']):02d} "
            f"| windows={int(row['windows'])} "
            f"| F1={row['f1']:.4f} "
            f"| FP={int(row['fp'])} "
            f"| FN={int(row['fn'])}"
        )

    print()
    print(
        "TEST evaluado una sola vez con el "
        "modelo y threshold congelados."
    )

    print()
    print(
        f"Métricas:     {metrics_path}"
    )

    print(
        f"Predicciones: {predictions_path}"
    )

    print(
        f"Por actividad:{activity_path}"
    )

    print(
        f"Por sujeto:   {subject_path}"
    )

    print(
        f"Eventos:      {events_path}"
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
