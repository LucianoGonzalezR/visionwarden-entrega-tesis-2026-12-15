import csv
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path


# =========================================================
# CONFIGURACION
# =========================================================

DATASET_ROOT = Path(str(__import__('pathlib').Path(__file__).resolve().parent / 'UPFALL'))

OUTPUT_CSV = Path(__file__).resolve().parent / "validacion_upfall.csv"
OUTPUT_JSON = Path(__file__).resolve().parent / "validacion_upfall.json"

SUBJECTS = range(1, 10)
ACTIVITIES = [1, 2, 3, 4, 5, 6, 8, 9, 10, 11]
TRIALS = [1]

SEQUENCES = [
    (subject, activity, trial)
    for subject in SUBJECTS
    for activity in ACTIVITIES
    for trial in TRIALS
]

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}

# Solo para generar advertencias.
# El valor real igualmente queda guardado en los informes.
MAX_EDGE_DIFFERENCE_MS = 150
MAX_NEAREST_DIFFERENCE_MS = 100


# =========================================================
# TIMESTAMPS
# =========================================================

IMAGE_TIMESTAMP_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2})T"
    r"(\d{2})[_:](\d{2})[_:](\d{2})"
    r"(\.\d{1,6})?"
)


def parse_datetime_text(value):
    """
    Intenta interpretar un timestamp ISO.
    Ejemplo:
    2018-07-04T12:04:17.738369
    """
    value = value.strip()

    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def image_timestamp(path):
    """
    Extrae timestamp del nombre de una imagen UP-Fall.

    Ejemplo:
    2018-07-04T12_04_17.738369.png
    """
    match = IMAGE_TIMESTAMP_RE.fullmatch(path.stem)

    if not match:
        return None

    date, hour, minute, second, fraction = match.groups()

    return datetime.fromisoformat(
        f"{date}T{hour}:{minute}:{second}{fraction or ''}"
    )


# =========================================================
# CSV ORIGINAL UP-FALL
# =========================================================

def read_original_csv(csv_path):
    """
    Lee las filas de datos reales del CSV.

    UP-Fall posee encabezados adicionales, así que identificamos
    como fila de datos aquella cuyo primer campo sea un timestamp.

    La última columna de datos se registra como etiqueta.
    """

    rows = []

    with csv_path.open(
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as f:

        reader = csv.reader(f)

        for raw_row in reader:

            if not raw_row:
                continue

            timestamp = parse_datetime_text(raw_row[0])

            if timestamp is None:
                continue

            label = None

            if raw_row[-1].strip():
                try:
                    label = int(float(raw_row[-1]))
                except ValueError:
                    label = raw_row[-1].strip()

            rows.append({
                "timestamp": timestamp,
                "label": label,
                "columns": len(raw_row),
            })

    return rows


# =========================================================
# IMAGENES
# =========================================================

def read_images(folder):

    images = sorted(
        [
            p
            for p in folder.iterdir()
            if p.is_file()
            and p.suffix.lower() in IMAGE_EXTENSIONS
        ],
        key=lambda p: p.name,
    )

    result = []

    invalid_names = []

    for path in images:

        timestamp = image_timestamp(path)

        if timestamp is None:
            invalid_names.append(path.name)
            continue

        result.append({
            "path": path,
            "timestamp": timestamp,
        })

    result.sort(key=lambda x: x["timestamp"])

    return result, invalid_names


# =========================================================
# COMPARACION TEMPORAL
# =========================================================

def ms_difference(a, b):
    return abs((a - b).total_seconds() * 1000)


def nearest_timestamp_difference(target, timestamps):
    """
    Para el tamaño de esta muestra no necesitamos optimizaciones
    complejas. Devuelve la distancia temporal mínima.
    """

    if not timestamps:
        return None

    return min(
        ms_difference(target, candidate)
        for candidate in timestamps
    )


def temporal_comparison(csv_rows, images):

    if not csv_rows or not images:
        return {
            "start_difference_ms": None,
            "end_difference_ms": None,
            "max_nearest_difference_ms": None,
            "mean_nearest_difference_ms": None,
        }

    csv_times = [
        row["timestamp"]
        for row in csv_rows
    ]

    image_times = [
        row["timestamp"]
        for row in images
    ]

    start_difference = ms_difference(
        csv_times[0],
        image_times[0],
    )

    end_difference = ms_difference(
        csv_times[-1],
        image_times[-1],
    )

    nearest_differences = [
        nearest_timestamp_difference(
            image_timestamp_,
            csv_times,
        )
        for image_timestamp_ in image_times
    ]

    return {
        "start_difference_ms": round(
            start_difference, 3
        ),
        "end_difference_ms": round(
            end_difference, 3
        ),
        "max_nearest_difference_ms": round(
            max(nearest_differences), 3
        ),
        "mean_nearest_difference_ms": round(
            sum(nearest_differences)
            / len(nearest_differences),
            3,
        ),
    }


# =========================================================
# CAMBIOS DE ETIQUETA
# =========================================================

def label_changes(csv_rows):

    if not csv_rows:
        return []

    changes = []

    previous_label = csv_rows[0]["label"]
    origin = csv_rows[0]["timestamp"]

    changes.append({
        "row": 0,
        "elapsed_s": 0.0,
        "label": previous_label,
    })

    for index, row in enumerate(
        csv_rows[1:],
        start=1,
    ):

        if row["label"] != previous_label:

            elapsed = (
                row["timestamp"] - origin
            ).total_seconds()

            changes.append({
                "row": index,
                "elapsed_s": round(
                    elapsed,
                    3,
                ),
                "label": row["label"],
            })

            previous_label = row["label"]

    return changes


# =========================================================
# VALIDACION DE UNA SECUENCIA
# =========================================================

def validate_sequence(subject, activity, trial):

    folder_name = f"{subject}.{activity}.{trial}"

    folder = DATASET_ROOT / folder_name

    csv_path = folder / (
        f"Subject{subject}"
        f"Activity{activity}"
        f"Trial{trial}.csv"
    )

    camera1_path = folder / "test 1"
    camera2_path = folder / "test 2"

    errors = []
    warnings = []

    # -----------------------------------------------------
    # Existencia
    # -----------------------------------------------------

    if not folder.is_dir():
        errors.append(
            f"No existe carpeta {folder}"
        )

    if not csv_path.is_file():
        errors.append(
            "Falta CSV original"
        )

    if not camera1_path.is_dir():
        errors.append(
            "Falta carpeta test 1"
        )

    if not camera2_path.is_dir():
        errors.append(
            "Falta carpeta test 2"
        )

    if errors:
        return {
            "subject": subject,
            "activity": activity,
            "trial": trial,
            "sequence": folder_name,
            "status": "ERROR",
            "errors": errors,
            "warnings": warnings,
        }

    # -----------------------------------------------------
    # CSV
    # -----------------------------------------------------

    csv_rows = read_original_csv(csv_path)

    if not csv_rows:
        errors.append(
            "No se encontraron filas de datos "
            "con timestamp en el CSV"
        )

    # -----------------------------------------------------
    # CAMARAS
    # -----------------------------------------------------

    camera1, invalid_c1 = read_images(
        camera1_path
    )

    camera2, invalid_c2 = read_images(
        camera2_path
    )

    if not camera1:
        errors.append(
            "Camera1 no contiene imágenes válidas"
        )

    if not camera2:
        errors.append(
            "Camera2 no contiene imágenes válidas"
        )

    if invalid_c1:
        warnings.append(
            f"{len(invalid_c1)} imágenes C1 "
            f"con nombre sin timestamp"
        )

    if invalid_c2:
        warnings.append(
            f"{len(invalid_c2)} imágenes C2 "
            f"con nombre sin timestamp"
        )

    # -----------------------------------------------------
    # ETIQUETAS
    # -----------------------------------------------------

    labels = Counter(
        row["label"]
        for row in csv_rows
    )

    labels_text = "; ".join(
        f"{label}:{count}"
        for label, count in sorted(
            labels.items(),
            key=lambda x: str(x[0]),
        )
    )

    changes = label_changes(csv_rows)

    changes_text = " -> ".join(
        f"{item['label']}@{item['elapsed_s']}s"
        for item in changes
    )

    # Verificación mínima:
    # la actividad nominal del trial debería aparecer
    # entre las etiquetas.
    if activity not in labels:
        warnings.append(
            f"La etiqueta Activity={activity} "
            f"no aparece en el CSV"
        )

    # -----------------------------------------------------
    # COLUMNAS
    # -----------------------------------------------------

    column_counts = Counter(
        row["columns"]
        for row in csv_rows
    )

    if len(column_counts) > 1:
        warnings.append(
            "Las filas de datos tienen diferente "
            "cantidad de columnas"
        )

    # -----------------------------------------------------
    # TEMPORAL
    # -----------------------------------------------------

    comparison_c1 = temporal_comparison(
        csv_rows,
        camera1,
    )

    comparison_c2 = temporal_comparison(
        csv_rows,
        camera2,
    )

    for camera_name, comparison in [
        ("C1", comparison_c1),
        ("C2", comparison_c2),
    ]:

        if comparison[
            "start_difference_ms"
        ] is not None:

            if (
                comparison["start_difference_ms"]
                > MAX_EDGE_DIFFERENCE_MS
            ):
                warnings.append(
                    f"{camera_name}: inicio difiere "
                    f"{comparison['start_difference_ms']} ms "
                    f"del CSV"
                )

        if comparison[
            "end_difference_ms"
        ] is not None:

            if (
                comparison["end_difference_ms"]
                > MAX_EDGE_DIFFERENCE_MS
            ):
                warnings.append(
                    f"{camera_name}: final difiere "
                    f"{comparison['end_difference_ms']} ms "
                    f"del CSV"
                )

        if comparison[
            "max_nearest_difference_ms"
        ] is not None:

            if (
                comparison[
                    "max_nearest_difference_ms"
                ]
                > MAX_NEAREST_DIFFERENCE_MS
            ):
                warnings.append(
                    f"{camera_name}: diferencia máxima "
                    f"imagen-CSV = "
                    f"{comparison['max_nearest_difference_ms']} ms"
                )

    # -----------------------------------------------------
    # CAMERA1 vs CAMERA2
    # -----------------------------------------------------

    camera1_times = {
        item["timestamp"]
        for item in camera1
    }

    camera2_times = {
        item["timestamp"]
        for item in camera2
    }

    common_camera_times = (
        camera1_times & camera2_times
    )

    only_c1 = (
        camera1_times - camera2_times
    )

    only_c2 = (
        camera2_times - camera1_times
    )

    if only_c1 or only_c2:

        warnings.append(
            f"C1/C2 no tienen exactamente los "
            f"mismos timestamps "
            f"(solo C1={len(only_c1)}, "
            f"solo C2={len(only_c2)})"
        )

    # -----------------------------------------------------
    # DURACIONES
    # -----------------------------------------------------

    csv_duration = None
    camera1_duration = None
    camera2_duration = None

    if len(csv_rows) >= 2:

        csv_duration = round(
            (
                csv_rows[-1]["timestamp"]
                - csv_rows[0]["timestamp"]
            ).total_seconds(),
            3,
        )

    if len(camera1) >= 2:

        camera1_duration = round(
            (
                camera1[-1]["timestamp"]
                - camera1[0]["timestamp"]
            ).total_seconds(),
            3,
        )

    if len(camera2) >= 2:

        camera2_duration = round(
            (
                camera2[-1]["timestamp"]
                - camera2[0]["timestamp"]
            ).total_seconds(),
            3,
        )

    # -----------------------------------------------------
    # ESTADO FINAL
    # -----------------------------------------------------

    if errors:
        status = "ERROR"
    elif warnings:
        status = "WARN"
    else:
        status = "OK"

    return {
        "subject": subject,
        "activity": activity,
        "trial": trial,
        "sequence": folder_name,

        "status": status,

        "csv_rows": len(csv_rows),
        "camera1_images": len(camera1),
        "camera2_images": len(camera2),

        "csv_duration_s": csv_duration,
        "camera1_duration_s": camera1_duration,
        "camera2_duration_s": camera2_duration,

        "labels": labels_text,
        "label_changes": changes_text,

        "csv_data_column_counts": dict(
            column_counts
        ),

        "camera1_start_diff_ms":
            comparison_c1[
                "start_difference_ms"
            ],

        "camera1_end_diff_ms":
            comparison_c1[
                "end_difference_ms"
            ],

        "camera1_max_nearest_ms":
            comparison_c1[
                "max_nearest_difference_ms"
            ],

        "camera1_mean_nearest_ms":
            comparison_c1[
                "mean_nearest_difference_ms"
            ],

        "camera2_start_diff_ms":
            comparison_c2[
                "start_difference_ms"
            ],

        "camera2_end_diff_ms":
            comparison_c2[
                "end_difference_ms"
            ],

        "camera2_max_nearest_ms":
            comparison_c2[
                "max_nearest_difference_ms"
            ],

        "camera2_mean_nearest_ms":
            comparison_c2[
                "mean_nearest_difference_ms"
            ],

        "camera1_camera2_common_timestamps":
            len(common_camera_times),

        "timestamps_only_camera1":
            len(only_c1),

        "timestamps_only_camera2":
            len(only_c2),

        "warnings": warnings,
        "errors": errors,
    }


# =========================================================
# MAIN
# =========================================================

def main():

    print()
    print(
        "FallGuard - Validación estructural "
        "y temporal de UP-Fall"
    )
    print("=" * 70)

    results = []

    for subject, activity, trial in SEQUENCES:

        result = validate_sequence(
            subject,
            activity,
            trial,
        )

        results.append(result)

        print(
            f"{result['sequence']:8} | "
            f"{result['status']:5} | "
            f"CSV={result.get('csv_rows', '-')} | "
            f"C1={result.get('camera1_images', '-')} | "
            f"C2={result.get('camera2_images', '-')} | "
            f"Labels={result.get('labels', '-')}"
        )

        for warning in result.get(
            "warnings",
            []
        ):
            print(
                f"   WARNING: {warning}"
            )

        for error in result.get(
            "errors",
            []
        ):
            print(
                f"   ERROR: {error}"
            )

    # -----------------------------------------------------
    # JSON
    # -----------------------------------------------------

    with OUTPUT_JSON.open(
        "w",
        encoding="utf-8",
    ) as f:

        json.dump(
            results,
            f,
            indent=2,
            ensure_ascii=False,
        )

    # -----------------------------------------------------
    # CSV RESUMIDO
    # -----------------------------------------------------

    fieldnames = [
        "sequence",
        "subject",
        "activity",
        "trial",
        "status",

        "csv_rows",
        "camera1_images",
        "camera2_images",

        "csv_duration_s",
        "camera1_duration_s",
        "camera2_duration_s",

        "labels",
        "label_changes",

        "camera1_start_diff_ms",
        "camera1_end_diff_ms",
        "camera1_max_nearest_ms",
        "camera1_mean_nearest_ms",

        "camera2_start_diff_ms",
        "camera2_end_diff_ms",
        "camera2_max_nearest_ms",
        "camera2_mean_nearest_ms",

        "camera1_camera2_common_timestamps",
        "timestamps_only_camera1",
        "timestamps_only_camera2",

        "warnings",
        "errors",
    ]

    with OUTPUT_CSV.open(
        "w",
        newline="",
        encoding="utf-8-sig",
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=fieldnames,
            extrasaction="ignore",
        )

        writer.writeheader()

        for result in results:

            row = result.copy()

            row["warnings"] = " | ".join(
                result.get(
                    "warnings",
                    []
                )
            )

            row["errors"] = " | ".join(
                result.get(
                    "errors",
                    []
                )
            )

            writer.writerow(row)

    ok = sum(
        1
        for r in results
        if r["status"] == "OK"
    )

    warn = sum(
        1
        for r in results
        if r["status"] == "WARN"
    )

    error = sum(
        1
        for r in results
        if r["status"] == "ERROR"
    )

    print()
    print("=" * 70)
    print("VALIDACION FINALIZADA")
    print("=" * 70)

    print(f"OK:    {ok}/{len(results)}")
    print(f"WARN:  {warn}/{len(results)}")
    print(f"ERROR: {error}/{len(results)}")

    print()
    print(f"CSV:  {OUTPUT_CSV}")
    print(f"JSON: {OUTPUT_JSON}")


if __name__ == "__main__":
    main()