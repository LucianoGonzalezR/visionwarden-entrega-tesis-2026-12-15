"""
FallGuard - Descarga selectiva de UP-Fall

Basado en la estructura de Google Drive utilizada por el downloader oficial
del repositorio HAR-UP de Universidad Panamericana.

Por defecto descarga:
- Subjects 1..9
- Activities 1,2,3,4,5,6,8,9,10,11
- Trial 1
- CSV original + Camera1 + Camera2
- Extrae los ZIP en "test 1" y "test 2"
- Borra los ZIP después de extraer para no duplicar espacio

Requisitos:
    python -m pip install pydrive2

También necesitás un client_secrets.json de una credencial OAuth "Desktop app"
de Google Cloud con Google Drive API habilitada. Colocalo junto a este script.

Ejemplo:
    python descargar_upfall.py

Otra ruta:
    python descargar_upfall.py --dest "D:\\Tesis\\UPFALL"

Dataset completo de cámaras+CSV:
    python descargar_upfall.py --all

ADVERTENCIA: --all puede ocupar mucho espacio y tardar bastante.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

try:
    from pydrive2.auth import GoogleAuth
    from pydrive2.drive import GoogleDrive
except ImportError:
    raise SystemExit(
        "Falta PyDrive2.\n"
        "Instalalo en este entorno con:\n"
        "  python -m pip install pydrive2"
    )


# ---------------------------------------------------------------------
# CONFIGURACION FALLGUARD
# ---------------------------------------------------------------------

BASE = Path(__file__).resolve().parent

# Elegimos D: por espacio. Se puede cambiar con --dest.
DEFAULT_DEST = Path(str(__import__('pathlib').Path(__file__).resolve().parent / 'UPFALL'))

# Primera muestra de entrenamiento/desarrollo.
DEFAULT_SUBJECTS = list(range(1, 10))  # 1..9
DEFAULT_ACTIVITIES = [1, 2, 3, 4, 5, 6, 8, 9, 10, 11]
DEFAULT_TRIALS = [1]

# Carpeta raiz del dataset RAW en Google Drive, tomada del downloader oficial.
UPFALL_RAW_ROOT_ID = "1AItqj3Ue-iv7NSdR7Qta1Ez4spRjCo58"

CLIENT_SECRETS = BASE / "client_secrets.json"
CREDENTIALS = BASE / "credentials.json"

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}

# Si quedan menos de esto, solo advierte; no aborta automáticamente.
LOW_SPACE_WARNING_GB = 20.0


# ---------------------------------------------------------------------
# GOOGLE DRIVE
# ---------------------------------------------------------------------

def connect_drive() -> GoogleDrive:
    if not CLIENT_SECRETS.is_file():
        raise FileNotFoundError(
            f"No encontré:\n  {CLIENT_SECRETS}\n\n"
            "Descargá una credencial OAuth de tipo 'Desktop app' desde "
            "Google Cloud, renombrala client_secrets.json y dejala junto "
            "a descargar_upfall.py."
        )

    gauth = GoogleAuth()
    gauth.LoadClientConfigFile(str(CLIENT_SECRETS))

    if CREDENTIALS.is_file():
        try:
            gauth.LoadCredentialsFile(str(CREDENTIALS))
        except Exception:
            pass

    if gauth.credentials is None:
        print("Se abrirá el navegador para autorizar Google Drive...")
        gauth.LocalWebserverAuth()
    elif gauth.access_token_expired:
        try:
            gauth.Refresh()
        except Exception:
            print("La credencial guardada no se pudo refrescar.")
            print("Se abrirá nuevamente el navegador...")
            gauth.LocalWebserverAuth()
    else:
        gauth.Authorize()

    gauth.SaveCredentialsFile(str(CREDENTIALS))
    return GoogleDrive(gauth)


class DriveBrowser:
    def __init__(self, drive: GoogleDrive):
        self.drive = drive
        self.children_cache: dict[str, list] = {}

    def children(self, parent_id: str):
        if parent_id not in self.children_cache:
            query = f"'{parent_id}' in parents and trashed=false"
            self.children_cache[parent_id] = (
                self.drive.ListFile({"q": query}).GetList()
            )
        return self.children_cache[parent_id]

    def find_exact(self, parent_id: str, title: str):
        for item in self.children(parent_id):
            if item.get("title") == title:
                return item
        return None

    def require_exact(self, parent_id: str, title: str):
        item = self.find_exact(parent_id, title)
        if item is None:
            raise FileNotFoundError(
                f'No se encontró "{title}" dentro del folder de Google Drive '
                f"{parent_id}."
            )
        return item


# ---------------------------------------------------------------------
# ARCHIVOS LOCALES
# ---------------------------------------------------------------------

def free_space_gb(path: Path) -> float:
    path.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(path)
    return usage.free / (1024 ** 3)


def has_images(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    return any(
        p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        for p in folder.iterdir()
    )


def count_images(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    return sum(
        1
        for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
    )


def download_drive_file(drive_item, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)

    if destination.is_file() and destination.stat().st_size > 0:
        print(f"      ya existe -> {destination.name}")
        return

    title = drive_item.get("title", destination.name)
    size = drive_item.get("fileSize")
    if size:
        try:
            size_mb = int(size) / (1024 ** 2)
            print(f"      descargando {title} ({size_mb:.1f} MB)...")
        except Exception:
            print(f"      descargando {title}...")
    else:
        print(f"      descargando {title}...")

    drive_item.GetContentFile(str(destination))

    if not destination.is_file() or destination.stat().st_size == 0:
        raise RuntimeError(f"La descarga quedó vacía: {destination}")

    print(f"      OK -> {destination}")


def extract_camera_zip(zip_path: Path, target_folder: Path) -> int:
    """
    Deja los PNG/JPG directamente dentro de test 1 / test 2 aunque
    el ZIP oficial tenga carpetas internas.
    """
    target_folder.mkdir(parents=True, exist_ok=True)

    if has_images(target_folder):
        n = count_images(target_folder)
        print(f"      ya extraído -> {target_folder.name} ({n} imágenes)")
        return n

    print(f"      extrayendo -> {target_folder}")

    count = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue

            source_name = Path(member.filename).name
            if not source_name:
                continue

            suffix = Path(source_name).suffix.lower()
            if suffix not in IMAGE_EXTENSIONS:
                continue

            destination = target_folder / source_name

            # Evita sobrescribir silenciosamente archivos distintos con igual nombre.
            if destination.exists():
                continue

            with zf.open(member, "r") as src, destination.open("wb") as dst:
                shutil.copyfileobj(src, dst)

            count += 1

    total = count_images(target_folder)

    if total == 0:
        raise RuntimeError(
            f"No se encontraron imágenes dentro de {zip_path.name}"
        )

    print(f"      OK -> {total} imágenes")
    return total


# ---------------------------------------------------------------------
# DESCARGA DE UNA COMBINACION
# ---------------------------------------------------------------------

def process_trial(
    browser: DriveBrowser,
    dest_root: Path,
    subject: int,
    activity: int,
    trial: int,
    *,
    extract: bool,
    keep_zips: bool,
):
    subject_name = f"Subject{subject}"
    activity_name = f"Activity{activity}"
    trial_name = f"Trial{trial}"

    prefix = f"{subject_name}{activity_name}{trial_name}"

    # Tu formato actual: 1.8.1, 2.2.1, etc.
    local_trial = dest_root / f"{subject}.{activity}.{trial}"
    local_trial.mkdir(parents=True, exist_ok=True)

    csv_dest = local_trial / f"{prefix}.csv"

    camera_targets = {
        1: local_trial / "test 1",
        2: local_trial / "test 2",
    }

    print()
    print("=" * 78)
    print(f"S{subject:02d} A{activity:02d} T{trial:02d}")
    print(f"Destino: {local_trial}")
    print("=" * 78)

    # Si ya está absolutamente todo, ni consulta los archivos de ese trial.
    complete_local = (
        csv_dest.is_file()
        and has_images(camera_targets[1])
        and has_images(camera_targets[2])
    )

    if complete_local:
        print(
            f"  COMPLETO localmente | "
            f"C1={count_images(camera_targets[1])} | "
            f"C2={count_images(camera_targets[2])}"
        )
        return {
            "status": "SKIP_COMPLETE",
            "subject": subject,
            "activity": activity,
            "trial": trial,
        }

    subject_item = browser.require_exact(
        UPFALL_RAW_ROOT_ID,
        subject_name,
    )

    activity_item = browser.require_exact(
        subject_item["id"],
        activity_name,
    )

    trial_item = browser.require_exact(
        activity_item["id"],
        trial_name,
    )

    # CSV
    if csv_dest.is_file() and csv_dest.stat().st_size > 0:
        print(f"  CSV: ya existe -> {csv_dest.name}")
    else:
        csv_item = browser.require_exact(
            trial_item["id"],
            f"{prefix}.csv",
        )
        print("  CSV:")
        download_drive_file(csv_item, csv_dest)

    # Cameras
    for camera in (1, 2):
        target_folder = camera_targets[camera]

        if extract and has_images(target_folder):
            print(
                f"  Camera{camera}: ya extraída "
                f"({count_images(target_folder)} imágenes)"
            )
            continue

        zip_name = f"{prefix}Camera{camera}.zip"
        zip_dest = local_trial / zip_name

        if not zip_dest.is_file() or zip_dest.stat().st_size == 0:
            camera_item = browser.require_exact(
                trial_item["id"],
                zip_name,
            )
            print(f"  Camera{camera}:")
            download_drive_file(camera_item, zip_dest)
        else:
            print(f"  Camera{camera}: ZIP ya existe -> {zip_name}")

        if extract:
            extract_camera_zip(zip_dest, target_folder)

            if not keep_zips and zip_dest.exists():
                zip_dest.unlink()
                print(f"      ZIP eliminado para ahorrar espacio: {zip_name}")

    return {
        "status": "OK",
        "subject": subject,
        "activity": activity,
        "trial": trial,
    }


# ---------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="Descarga selectiva de UP-Fall para FallGuard."
    )

    parser.add_argument(
        "--dest",
        type=Path,
        default=DEFAULT_DEST,
        help=(
            f"Carpeta destino. Default: {DEFAULT_DEST}"
        ),
    )

    parser.add_argument(
        "--all",
        action="store_true",
        help=(
            "Descarga Subjects 1-17, Activities 1-11 y Trials 1-3. "
            "Puede ocupar mucho espacio."
        ),
    )

    parser.add_argument(
        "--keep-zips",
        action="store_true",
        help="No borra los ZIP después de extraerlos.",
    )

    parser.add_argument(
        "--no-extract",
        action="store_true",
        help="Solo descarga CSV y ZIP; no extrae las cámaras.",
    )

    return parser.parse_args()


def main():
    args = parse_args()

    dest_root = args.dest.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)

    if args.all:
        subjects = list(range(1, 18))
        activities = list(range(1, 12))
        trials = [1, 2, 3]
        mode = "COMPLETO"
    else:
        subjects = DEFAULT_SUBJECTS
        activities = DEFAULT_ACTIVITIES
        trials = DEFAULT_TRIALS
        mode = "FALLGUARD INICIAL"

    total = len(subjects) * len(activities) * len(trials)

    print()
    print("FallGuard - Downloader UP-Fall")
    print("=" * 78)
    print(f"Modo: {mode}")
    print(f"Destino: {dest_root}")
    print(f"Subjects: {subjects}")
    print(f"Activities: {activities}")
    print(f"Trials: {trials}")
    print(f"Combinaciones previstas: {total}")
    print(
        f"Extraer cámaras: {'NO' if args.no_extract else 'SI'} | "
        f"Conservar ZIP: {'SI' if args.keep_zips else 'NO'}"
    )

    free = free_space_gb(dest_root)
    print(f"Espacio libre inicial: {free:.1f} GB")

    if free < LOW_SPACE_WARNING_GB:
        print(
            f"ADVERTENCIA: quedan menos de {LOW_SPACE_WARNING_GB:.0f} GB."
        )

    print()
    print(
        "La primera autorización puede abrir el navegador. "
        "Después se reutiliza credentials.json."
    )

    drive = connect_drive()
    browser = DriveBrowser(drive)

    results = []
    errors = []

    current = 0

    for subject in subjects:
        for activity in activities:
            for trial in trials:
                current += 1

                print(
                    f"\n[{current}/{total}] "
                    f"S{subject:02d}_A{activity:02d}_T{trial:02d}"
                )

                # Datos oficialmente ausentes.
                if (
                    subject == 8
                    and activity == 11
                    and trial in (2, 3)
                ):
                    print("  SKIP: combinación oficialmente ausente en UP-Fall.")
                    results.append({
                        "status": "SKIP_MISSING_OFFICIAL",
                        "subject": subject,
                        "activity": activity,
                        "trial": trial,
                    })
                    continue

                free = free_space_gb(dest_root)

                if free < 2.0:
                    raise RuntimeError(
                        "Quedan menos de 2 GB libres. "
                        "Se detiene para evitar llenar el disco."
                    )

                try:
                    result = process_trial(
                        browser,
                        dest_root,
                        subject,
                        activity,
                        trial,
                        extract=not args.no_extract,
                        keep_zips=args.keep_zips,
                    )
                    results.append(result)

                except Exception as exc:
                    message = (
                        f"S{subject:02d} A{activity:02d} T{trial:02d}: {exc}"
                    )
                    errors.append(message)
                    print(f"  ERROR: {exc}")

                # Pequeña pausa para no bombardear la API.
                time.sleep(0.15)

    report = {
        "destination": str(dest_root),
        "mode": mode,
        "subjects": subjects,
        "activities": activities,
        "trials": trials,
        "results": results,
        "errors": errors,
        "free_space_gb_at_end": round(free_space_gb(dest_root), 2),
    }

    report_path = dest_root / "descarga_upfall_resumen.json"
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print()
    print("=" * 78)
    print("DESCARGA FINALIZADA")
    print("=" * 78)
    print(f"Combinaciones procesadas: {len(results)}")
    print(f"Errores: {len(errors)}")
    print(f"Espacio libre final: {free_space_gb(dest_root):.1f} GB")
    print(f"Resumen: {report_path}")

    if errors:
        print()
        print("ERRORES:")
        for error in errors:
            print(f" - {error}")
        print()
        print(
            "Podés volver a ejecutar el script: "
            "saltea CSV/cámaras ya descargados y continúa."
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDescarga cancelada por el usuario.")
        raise SystemExit(130)
    except Exception as exc:
        raise SystemExit(f"\nError: {exc}")
