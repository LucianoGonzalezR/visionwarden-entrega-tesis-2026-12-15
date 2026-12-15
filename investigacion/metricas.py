"""Métricas binarias compartidas por el entrenamiento y la evaluación v3."""
import numpy as np
from sklearn.metrics import accuracy_score, average_precision_score, confusion_matrix, f1_score, precision_score, recall_score, roc_auc_score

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
