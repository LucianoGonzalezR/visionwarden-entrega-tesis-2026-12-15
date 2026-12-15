"""
VisionWarden - Anotador temporal de caídas reales

Lee automáticamente la sesión TRAIN más reciente dentro de:
    dataset_real_visionwarden/train/session_*/manifest.csv

También podés indicar un manifest manualmente:
    python anotacion_base.py --manifest "ruta\\manifest.csv"

Solo muestra las tomas FALL_SIMULATED y guarda:
    anotaciones_caidas.csv

Controles:
    SPACE       reproducir / pausar
    A           marcar INICIO de caída
    D           marcar FIN de caída
    ENTER       confirmar toma y pasar a la siguiente
    R           reiniciar video
    <- / ->     retroceder / avanzar 1 frame
    J / L       retroceder / avanzar 0.5 s
    S           saltear esta toma
    Q           salir guardando progreso

La anotación se guarda también cada vez que confirmás una toma.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

import cv2


# ============================================================
# CONFIGURACIÓN
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[1]

DATASET_ROOT = (
    BASE_DIR
    / "dataset_real_visionwarden"
    / "train"
)

OUTPUT_FILENAME = "anotaciones_caidas.csv"

WINDOW_NAME = "VisionWarden - Anotacion de Caidas"

DISPLAY_WIDTH = 1200
DISPLAY_HEIGHT = 720


# ============================================================
# ARGUMENTOS
# ============================================================

def parse_args():
    parser = argparse.ArgumentParser(
        description=(
            "Anota inicio y fin de caída en "
            "las tomas FALL_SIMULATED."
        )
    )

    parser.add_argument(
        "--manifest",
        type=str,
        default="",
        help=(
            "Ruta opcional al manifest.csv. "
            "Si se omite, usa la sesión TRAIN más reciente."
        ),
    )

    return parser.parse_args()


# ============================================================
# RUTAS
# ============================================================

def find_latest_manifest():
    candidates = list(
        DATASET_ROOT.glob(
            "session_*/manifest.csv"
        )
    )

    if not candidates:
        raise FileNotFoundError(
            "No encontré ningún manifest.csv en:\n"
            f"{DATASET_ROOT}"
        )

    candidates.sort(
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )

    return candidates[0]


def resolve_manifest_path(arg_value):
    if arg_value:
        path = Path(arg_value)

        if not path.is_absolute():
            path = (
                BASE_DIR
                / path
            )

        path = path.resolve()

        if not path.is_file():
            raise FileNotFoundError(
                f"No existe el manifest:\n{path}"
            )

        return path

    return find_latest_manifest()


# ============================================================
# MANIFEST
# ============================================================

def load_fall_takes(manifest_path):
    rows = []

    with manifest_path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as f:
        reader = csv.DictReader(f)

        required = {
            "take_id",
            "label",
            "status",
            "video_path",
        }

        missing = required - set(
            reader.fieldnames or []
        )

        if missing:
            raise RuntimeError(
                "Al manifest le faltan columnas: "
                f"{sorted(missing)}"
            )

        for row in reader:
            if (
                row["label"]
                != "FALL_SIMULATED"
            ):
                continue

            if not row[
                "status"
            ].startswith(
                "recorded"
            ):
                continue

            video_rel = (
                row["video_path"]
                .strip()
            )

            if not video_rel:
                continue

            video_path = (
                manifest_path.parent
                / video_rel
            ).resolve()

            if not video_path.is_file():
                raise FileNotFoundError(
                    "No encontré el video de la toma "
                    f"{row['take_id']}:\n"
                    f"{video_path}"
                )

            rows.append({
                "take_id": int(
                    row["take_id"]
                ),
                "class_take": int(
                    row.get(
                        "class_take",
                        "0",
                    )
                    or 0
                ),
                "label": row["label"],
                "video_path": video_path,
                "video_relative_path": video_rel,
            })

    rows.sort(
        key=lambda r: r["take_id"]
    )

    if not rows:
        raise RuntimeError(
            "No encontré tomas FALL_SIMULATED "
            "grabadas en el manifest."
        )

    return rows


# ============================================================
# PROGRESO / CSV
# ============================================================

OUTPUT_FIELDS = [
    "take_id",
    "class_take",
    "label",
    "video_path",
    "fps",
    "total_frames",
    "duration_s",
    "fall_start_frame",
    "fall_end_frame",
    "fall_start_s",
    "fall_end_s",
    "fall_duration_s",
    "status",
]


def load_existing_annotations(path):
    annotations = {}

    if not path.is_file():
        return annotations

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline="",
    ) as f:
        reader = csv.DictReader(f)

        for row in reader:
            try:
                take_id = int(
                    row["take_id"]
                )
            except (
                KeyError,
                TypeError,
                ValueError,
            ):
                continue

            annotations[
                take_id
            ] = row

    return annotations


def save_annotations(
    output_path,
    takes,
    annotations,
):
    with output_path.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as f:
        writer = csv.DictWriter(
            f,
            fieldnames=OUTPUT_FIELDS,
        )

        writer.writeheader()

        for take in takes:
            row = annotations.get(
                take["take_id"]
            )

            if row is None:
                continue

            writer.writerow(row)


# ============================================================
# VIDEO
# ============================================================

class VideoState:
    def __init__(self, take):
        self.take = take

        self.cap = cv2.VideoCapture(
            str(take["video_path"])
        )

        if not self.cap.isOpened():
            raise RuntimeError(
                "No pude abrir el video:\n"
                f"{take['video_path']}"
            )

        self.fps = float(
            self.cap.get(
                cv2.CAP_PROP_FPS
            )
        )

        if self.fps <= 0:
            self.fps = 15.0

        self.total_frames = int(
            self.cap.get(
                cv2.CAP_PROP_FRAME_COUNT
            )
        )

        if self.total_frames <= 0:
            raise RuntimeError(
                "El video no reporta frames válidos:\n"
                f"{take['video_path']}"
            )

        self.duration_s = (
            self.total_frames
            / self.fps
        )

        self.frame_index = 0
        self.playing = True

        self.fall_start_frame = None
        self.fall_end_frame = None

        self.frame = None

        self.seek(0)

    def close(self):
        self.cap.release()

    def time_for_frame(
        self,
        frame_index,
    ):
        return (
            float(frame_index)
            / self.fps
        )

    def seek(self, frame_index):
        frame_index = int(
            max(
                0,
                min(
                    frame_index,
                    self.total_frames - 1,
                ),
            )
        )

        self.cap.set(
            cv2.CAP_PROP_POS_FRAMES,
            frame_index,
        )

        ok, frame = self.cap.read()

        if not ok:
            return False

        self.frame_index = (
            frame_index
        )

        self.frame = frame

        return True

    def advance_one(self):
        next_index = (
            self.frame_index + 1
        )

        if (
            next_index
            >= self.total_frames
        ):
            self.playing = False
            return False

        return self.seek(
            next_index
        )

    def rewind(self):
        self.playing = True
        self.seek(0)


# ============================================================
# DIBUJO
# ============================================================

def put_text(
    frame,
    text,
    x,
    y,
    scale=0.7,
    color=(255, 255, 255),
    thickness=2,
):
    cv2.putText(
        frame,
        text,
        (x, y),
        cv2.FONT_HERSHEY_SIMPLEX,
        scale,
        color,
        thickness,
        cv2.LINE_AA,
    )


def draw_overlay(
    frame,
    state,
    current_index,
    total_takes,
    saved_status,
):
    overlay = frame.copy()

    cv2.rectangle(
        overlay,
        (0, 0),
        (
            overlay.shape[1],
            160,
        ),
        (0, 0, 0),
        -1,
    )

    cv2.rectangle(
        overlay,
        (
            0,
            overlay.shape[0] - 85,
        ),
        (
            overlay.shape[1],
            overlay.shape[0],
        ),
        (0, 0, 0),
        -1,
    )

    now_s = state.time_for_frame(
        state.frame_index
    )

    put_text(
        overlay,
        (
            f"CAIDA {current_index + 1}/{total_takes} "
            f"| take_id={state.take['take_id']} "
            f"| {now_s:.2f}s / {state.duration_s:.2f}s"
        ),
        20,
        35,
        scale=0.72,
        color=(255, 255, 255),
        thickness=2,
    )

    mode_text = (
        "REPRODUCIENDO"
        if state.playing
        else "PAUSA"
    )

    mode_color = (
        (0, 255, 0)
        if state.playing
        else (0, 255, 255)
    )

    put_text(
        overlay,
        mode_text,
        20,
        70,
        scale=0.65,
        color=mode_color,
        thickness=2,
    )

    start_text = (
        "--"
        if state.fall_start_frame
        is None
        else (
            f"{state.time_for_frame(state.fall_start_frame):.2f}s "
            f"(frame {state.fall_start_frame})"
        )
    )

    end_text = (
        "--"
        if state.fall_end_frame
        is None
        else (
            f"{state.time_for_frame(state.fall_end_frame):.2f}s "
            f"(frame {state.fall_end_frame})"
        )
    )

    put_text(
        overlay,
        f"A = INICIO: {start_text}",
        20,
        105,
        scale=0.58,
        color=(255, 255, 0),
        thickness=2,
    )

    put_text(
        overlay,
        f"D = FIN: {end_text}",
        20,
        135,
        scale=0.58,
        color=(255, 255, 0),
        thickness=2,
    )

    if saved_status:
        put_text(
            overlay,
            saved_status,
            650,
            70,
            scale=0.58,
            color=(0, 255, 0),
            thickness=2,
        )

    help_text = (
        "SPACE play/pausa | A inicio | D fin | ENTER confirmar | "
        "<- -> frame | J/L 0.5s | R reiniciar | S saltar | Q guardar/salir"
    )

    put_text(
        overlay,
        help_text,
        18,
        overlay.shape[0] - 28,
        scale=0.44,
        color=(255, 255, 255),
        thickness=1,
    )

    return overlay


# ============================================================
# ANOTACIÓN
# ============================================================

def annotation_row(
    state,
    status,
):
    start_frame = (
        state.fall_start_frame
    )

    end_frame = (
        state.fall_end_frame
    )

    if (
        start_frame is not None
        and end_frame is not None
    ):
        start_s = (
            state.time_for_frame(
                start_frame
            )
        )

        end_s = (
            state.time_for_frame(
                end_frame
            )
        )

        fall_duration_s = (
            end_s - start_s
        )
    else:
        start_s = ""
        end_s = ""
        fall_duration_s = ""

    return {
        "take_id": (
            state.take["take_id"]
        ),
        "class_take": (
            state.take["class_take"]
        ),
        "label": (
            state.take["label"]
        ),
        "video_path": (
            state.take[
                "video_relative_path"
            ]
        ),
        "fps": round(
            state.fps,
            6,
        ),
        "total_frames": (
            state.total_frames
        ),
        "duration_s": round(
            state.duration_s,
            6,
        ),
        "fall_start_frame": (
            ""
            if start_frame is None
            else start_frame
        ),
        "fall_end_frame": (
            ""
            if end_frame is None
            else end_frame
        ),
        "fall_start_s": (
            ""
            if start_s == ""
            else round(
                start_s,
                6,
            )
        ),
        "fall_end_s": (
            ""
            if end_s == ""
            else round(
                end_s,
                6,
            )
        ),
        "fall_duration_s": (
            ""
            if fall_duration_s == ""
            else round(
                fall_duration_s,
                6,
            )
        ),
        "status": status,
    }


def main():
    args = parse_args()

    manifest_path = (
        resolve_manifest_path(
            args.manifest
        )
    )

    takes = load_fall_takes(
        manifest_path
    )

    output_path = (
        manifest_path.parent
        / OUTPUT_FILENAME
    )

    annotations = (
        load_existing_annotations(
            output_path
        )
    )

    print()
    print("=" * 72)
    print(
        "VISIONWARDEN - ANOTACION "
        "TEMPORAL DE CAIDAS"
    )
    print("=" * 72)

    print(
        f"Manifest: {manifest_path}"
    )

    print(
        f"Caidas encontradas: "
        f"{len(takes)}"
    )

    print(
        f"Salida: {output_path}"
    )

    if annotations:
        completed = sum(
            1
            for row in annotations.values()
            if row.get("status")
            == "annotated"
        )

        print(
            f"Progreso previo: "
            f"{completed}/{len(takes)}"
        )

    print()
    print(
        "SPACE play/pausa | "
        "A inicio | D fin | "
        "ENTER confirmar | "
        "R reiniciar | "
        "S saltar | Q salir"
    )

    cv2.namedWindow(
        WINDOW_NAME,
        cv2.WINDOW_NORMAL,
    )

    cv2.resizeWindow(
        WINDOW_NAME,
        DISPLAY_WIDTH,
        DISPLAY_HEIGHT,
    )

    # Arrancar en la primera toma
    # que todavía no esté anotada.
    current_index = 0

    for i, take in enumerate(
        takes
    ):
        existing = annotations.get(
            take["take_id"]
        )

        if (
            existing is None
            or existing.get(
                "status"
            )
            != "annotated"
        ):
            current_index = i
            break
    else:
        current_index = 0

    state = None
    saved_status = ""

    def open_current():
        nonlocal state
        nonlocal saved_status

        if state is not None:
            state.close()

        take = takes[
            current_index
        ]

        state = VideoState(
            take
        )

        existing = annotations.get(
            take["take_id"]
        )

        if (
            existing is not None
            and existing.get(
                "status"
            )
            == "annotated"
        ):
            try:
                state.fall_start_frame = int(
                    existing[
                        "fall_start_frame"
                    ]
                )

                state.fall_end_frame = int(
                    existing[
                        "fall_end_frame"
                    ]
                )

                saved_status = (
                    "YA ANOTADA - podes revisar"
                )
            except (
                TypeError,
                ValueError,
                KeyError,
            ):
                saved_status = ""
        else:
            saved_status = ""

    open_current()

    last_tick = cv2.getTickCount()

    try:
        while True:
            if state is None:
                break

            now_tick = cv2.getTickCount()

            elapsed_s = (
                now_tick
                - last_tick
            ) / cv2.getTickFrequency()

            frame_interval = (
                1.0
                / state.fps
            )

            if (
                state.playing
                and elapsed_s
                >= frame_interval
            ):
                state.advance_one()
                last_tick = now_tick

            display = (
                state.frame.copy()
            )

            display = draw_overlay(
                display,
                state,
                current_index,
                len(takes),
                saved_status,
            )

            cv2.imshow(
                WINDOW_NAME,
                display,
            )

            key = (
                cv2.waitKey(10)
                & 0xFF
            )

            if key == 255:
                continue

            # ----------------------------------------------------
            # SALIR
            # ----------------------------------------------------
            if key == ord("q"):
                save_annotations(
                    output_path,
                    takes,
                    annotations,
                )

                print(
                    "\nProgreso guardado."
                )

                break

            # ----------------------------------------------------
            # PLAY / PAUSA
            # ----------------------------------------------------
            if key == ord(" "):
                state.playing = (
                    not state.playing
                )

                last_tick = (
                    cv2.getTickCount()
                )

                continue

            # ----------------------------------------------------
            # INICIO
            # ----------------------------------------------------
            if key == ord("a"):
                state.fall_start_frame = (
                    state.frame_index
                )

                saved_status = (
                    "INICIO MARCADO"
                )

                continue

            # ----------------------------------------------------
            # FIN
            # ----------------------------------------------------
            if key == ord("d"):
                state.fall_end_frame = (
                    state.frame_index
                )

                saved_status = (
                    "FIN MARCADO"
                )

                continue

            # ----------------------------------------------------
            # REINICIAR VIDEO
            # ----------------------------------------------------
            if key == ord("r"):
                state.rewind()
                state.fall_start_frame = None
                state.fall_end_frame = None
                saved_status = ""

                last_tick = (
                    cv2.getTickCount()
                )

                continue

            # ----------------------------------------------------
            # SALTAR TOMA
            # ----------------------------------------------------
            if key == ord("s"):
                annotations[
                    state.take["take_id"]
                ] = annotation_row(
                    state,
                    status="skipped",
                )

                save_annotations(
                    output_path,
                    takes,
                    annotations,
                )

                current_index += 1

                if (
                    current_index
                    >= len(takes)
                ):
                    print(
                        "\nLlegaste a la última toma."
                    )
                    break

                open_current()
                last_tick = (
                    cv2.getTickCount()
                )

                continue

            # ----------------------------------------------------
            # RETROCEDER / AVANZAR FRAME
            #
            # Windows/OpenCV:
            #   izquierda = 81
            #   derecha   = 83
            # En algunos entornos también llegan 2424832/2555904,
            # pero cv2.waitKey & 0xFF deja 81/83.
            # ----------------------------------------------------
            if key == 81:
                state.playing = False
                state.seek(
                    state.frame_index - 1
                )
                continue

            if key == 83:
                state.playing = False
                state.seek(
                    state.frame_index + 1
                )
                continue

            # 0.5 segundos atrás.
            if key == ord("j"):
                state.playing = False

                frames = int(
                    round(
                        state.fps
                        * 0.5
                    )
                )

                state.seek(
                    state.frame_index
                    - frames
                )

                continue

            # 0.5 segundos adelante.
            if key == ord("l"):
                state.playing = False

                frames = int(
                    round(
                        state.fps
                        * 0.5
                    )
                )

                state.seek(
                    state.frame_index
                    + frames
                )

                continue

            # ----------------------------------------------------
            # ENTER = CONFIRMAR
            # ----------------------------------------------------
            if key in {
                10,
                13,
            }:
                if (
                    state.fall_start_frame
                    is None
                ):
                    saved_status = (
                        "FALTA MARCAR INICIO (A)"
                    )
                    continue

                if (
                    state.fall_end_frame
                    is None
                ):
                    saved_status = (
                        "FALTA MARCAR FIN (D)"
                    )
                    continue

                if (
                    state.fall_end_frame
                    <= state.fall_start_frame
                ):
                    saved_status = (
                        "EL FIN DEBE SER POSTERIOR "
                        "AL INICIO"
                    )
                    continue

                annotations[
                    state.take["take_id"]
                ] = annotation_row(
                    state,
                    status="annotated",
                )

                save_annotations(
                    output_path,
                    takes,
                    annotations,
                )

                start_s = state.time_for_frame(
                    state.fall_start_frame
                )

                end_s = state.time_for_frame(
                    state.fall_end_frame
                )

                print(
                    f"OK take "
                    f"{state.take['take_id']}: "
                    f"{start_s:.2f}s -> "
                    f"{end_s:.2f}s"
                )

                current_index += 1

                if (
                    current_index
                    >= len(takes)
                ):
                    print()
                    print("=" * 72)
                    print(
                        "ANOTACION FINALIZADA"
                    )
                    print("=" * 72)

                    save_annotations(
                        output_path,
                        takes,
                        annotations,
                    )

                    print(
                        f"Archivo: {output_path}"
                    )

                    break

                open_current()
                last_tick = (
                    cv2.getTickCount()
                )

                continue

    finally:
        if state is not None:
            state.close()

        save_annotations(
            output_path,
            takes,
            annotations,
        )

        cv2.destroyAllWindows()

    print()
    print(
        f"Anotaciones guardadas en:\n"
        f"{output_path}"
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
