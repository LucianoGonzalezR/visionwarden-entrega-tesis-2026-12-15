import csv
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path


# ---------------------------------------------------------
# CONFIGURACION
# ---------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent

DATASET_ROOT = Path(str(__import__('pathlib').Path(__file__).resolve().parent / 'UPFALL'))

TEST_SCRIPT = PROJECT_ROOT / "test_upfall.py"

RESULTS_ROOT = PROJECT_ROOT / "resultados_upfall"

OUTPUT_CSV = PROJECT_ROOT / "resumen_lote_upfall.csv"


# Muestra exploratoria elegida para Dias 1-2
SEQUENCES = [
    (1, 1, 1),
    (1, 6, 1),
    (1, 8, 1),
    (1, 9, 1),

    (2, 2, 1),
    (2, 3, 1),
    (2, 7, 1),
    (2, 11, 1),

    (3, 4, 1),
    (3, 5, 1),
    (3, 10, 1),

    (3, 1, 2),
]


# ---------------------------------------------------------
# FUNCIONES AUXILIARES
# ---------------------------------------------------------

def find_new_result(before):
    """
    Busca qué carpeta nueva generó test_upfall.py.
    """
    after = {
        p.resolve()
        for p in RESULTS_ROOT.iterdir()
        if p.is_dir()
    }

    new_folders = after - before

    if len(new_folders) != 1:
        raise RuntimeError(
            f"Se esperaba exactamente 1 carpeta nueva de resultados, "
            f"pero aparecieron {len(new_folders)}."
        )

    return next(iter(new_folders))


def read_pose_statistics(frames_csv):
    """
    Lee frames.csv generado por test_upfall.py y calcula
    estadísticas simples de cantidad de poses por frame.
    """

    pose_counts = []

    with frames_csv.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)

        for row in reader:
            if row["status"] != "ok":
                continue

            try:
                poses = int(row["poses"])
            except (ValueError, TypeError):
                continue

            pose_counts.append(poses)

    if not pose_counts:
        return {
            "min_poses": None,
            "mean_poses": None,
            "max_poses": None,
            "pose_distribution": "",
        }

    distribution = Counter(pose_counts)

    distribution_text = "; ".join(
        f"{poses} pose(s): {frames}"
        for poses, frames in sorted(distribution.items())
    )

    return {
        "min_poses": min(pose_counts),
        "mean_poses": round(sum(pose_counts) / len(pose_counts), 3),
        "max_poses": max(pose_counts),
        "pose_distribution": distribution_text,
    }


def run_camera(subject, activity, trial, camera):
    """
    Ejecuta test_upfall.py para una cámara de una secuencia.
    """

    sequence_name = f"{subject}.{activity}.{trial}"

    sequence_folder = DATASET_ROOT / sequence_name

    camera_folder = sequence_folder / f"test {camera}"

    original_csv = sequence_folder / (
        f"Subject{subject}Activity{activity}Trial{trial}.csv"
    )

    if not sequence_folder.is_dir():
        raise FileNotFoundError(
            f"No existe la secuencia: {sequence_folder}"
        )

    if not camera_folder.is_dir():
        raise FileNotFoundError(
            f"No existe Camera{camera}: {camera_folder}"
        )

    if not original_csv.is_file():
        raise FileNotFoundError(
            f"No existe el CSV original: {original_csv}"
        )

    image_count = len([
        p for p in camera_folder.iterdir()
        if p.suffix.lower() in {".png", ".jpg", ".jpeg"}
    ])

    RESULTS_ROOT.mkdir(parents=True, exist_ok=True)

    before = {
        p.resolve()
        for p in RESULTS_ROOT.iterdir()
        if p.is_dir()
    }

    print()
    print("=" * 70)
    print(
        f"Procesando S{subject:02d} "
        f"A{activity:02d} "
        f"T{trial:02d} "
        f"Camera{camera}"
    )
    print(f"Imagenes encontradas: {image_count}")
    print("=" * 70)

    command = [
        sys.executable,
        str(TEST_SCRIPT),
        "--images",
        str(camera_folder),
        "--no-display",
    ]

    process = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        text=True,
        capture_output=True,
    )

    if process.returncode != 0:
        print(process.stdout)
        print(process.stderr)

        raise RuntimeError(
            f"Falló S{subject} A{activity} T{trial} Camera{camera}"
        )

    new_result = find_new_result(before)

    summary_file = new_result / "resumen.json"
    frames_file = new_result / "frames.csv"

    with summary_file.open("r", encoding="utf-8") as f:
        summary = json.load(f)

    pose_stats = read_pose_statistics(frames_file)

    print(
        f"OK | "
        f"frames={summary['processed_frames']} | "
        f"coverage={summary['pose_coverage_percent']}% | "
        f"inference={summary['mean_inference_ms']} ms | "
        f"poses={pose_stats['pose_distribution']}"
    )

    return {
        "subject": subject,
        "activity": activity,
        "trial": trial,
        "camera": camera,

        "sequence": sequence_name,

        "original_csv": str(original_csv),
        "camera_folder": str(camera_folder),

        "images_found": summary["images_found"],
        "processed_frames": summary["processed_frames"],
        "unreadable_frames": summary["unreadable_frames"],

        "frames_with_pose": summary["frames_with_pose"],
        "frames_without_pose": summary["frames_without_pose"],
        "pose_coverage_percent": summary["pose_coverage_percent"],

        "mean_inference_ms": summary["mean_inference_ms"],

        "min_poses": pose_stats["min_poses"],
        "mean_poses": pose_stats["mean_poses"],
        "max_poses": pose_stats["max_poses"],
        "pose_distribution": pose_stats["pose_distribution"],

        "result_folder": str(new_result),
    }


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():

    if not DATASET_ROOT.is_dir():
        raise FileNotFoundError(
            f"No existe DATASET_ROOT:\n{DATASET_ROOT}"
        )

    if not TEST_SCRIPT.is_file():
        raise FileNotFoundError(
            f"No existe test_upfall.py:\n{TEST_SCRIPT}"
        )

    rows = []

    total_runs = len(SEQUENCES) * 2
    current = 0

    print()
    print("FallGuard - Procesamiento batch UP-Fall")
    print(f"Secuencias: {len(SEQUENCES)}")
    print(f"Camaras por secuencia: 2")
    print(f"Ejecuciones totales: {total_runs}")
    print()

    for subject, activity, trial in SEQUENCES:

        for camera in (1, 2):

            current += 1

            print(
                f"\n[{current}/{total_runs}] "
                f"S{subject:02d}_A{activity:02d}_T{trial:02d}_C{camera}"
            )

            try:

                row = run_camera(
                    subject,
                    activity,
                    trial,
                    camera,
                )

                row["status"] = "OK"

            except Exception as exc:

                print(f"ERROR: {exc}")

                row = {
                    "subject": subject,
                    "activity": activity,
                    "trial": trial,
                    "camera": camera,
                    "sequence": f"{subject}.{activity}.{trial}",
                    "status": "ERROR",
                    "error": str(exc),
                }

            rows.append(row)

    fieldnames = [
        "subject",
        "activity",
        "trial",
        "camera",
        "sequence",
        "status",
        "original_csv",
        "camera_folder",

        "images_found",
        "processed_frames",
        "unreadable_frames",

        "frames_with_pose",
        "frames_without_pose",
        "pose_coverage_percent",

        "mean_inference_ms",

        "min_poses",
        "mean_poses",
        "max_poses",
        "pose_distribution",

        "result_folder",
        "error",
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

        for row in rows:
            writer.writerow(row)

    ok = sum(1 for r in rows if r.get("status") == "OK")
    errors = len(rows) - ok

    print()
    print("=" * 70)
    print("PROCESAMIENTO FINALIZADO")
    print("=" * 70)
    print(f"Ejecuciones OK: {ok}/{len(rows)}")
    print(f"Errores: {errors}")
    print()
    print(f"Resumen general:")
    print(OUTPUT_CSV)


if __name__ == "__main__":
    main()