"""
VisionWarden - Captura guiada de dataset real

Flujo automático por toma:
PREPARACION -> CUENTA REGRESIVA -> GRABACION -> DESCANSO -> siguiente toma

Controles:
    SPACE : adelanta la fase actual
    N     : salta/cancela la toma actual y pasa a la siguiente
    R     : reinicia la toma actual desde PREPARACION
    P     : pausa/reanuda la secuencia
    Q     : salir

La grabación guardada es el VIDEO LIMPIO, sin overlays.
La ventana de OpenCV sí muestra instrucciones.

Uso:
    python captura_base.py --mode train

Más adelante, para un test real separado:
    python captura_base.py --mode test
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import time
from datetime import datetime
from pathlib import Path

import cv2
from dotenv import load_dotenv


# ============================================================
# CONFIGURACION GENERAL
# ============================================================

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

RTSP_URL = os.getenv(
    "VISIONWARDEN_RTSP_URL",
    "",
).strip()

OUTPUT_ROOT = BASE_DIR / "dataset_real_visionwarden"
WINDOW_NAME = "VisionWarden - Captura Dataset Real"

PREP_SECONDS = 7.0
COUNTDOWN_SECONDS = 3.0
RECORD_SECONDS = 6.0
REST_SECONDS = 5.0

FALLBACK_FPS = 20.0
VIDEO_FOURCC = "mp4v"


# ============================================================
# ETIQUETAS
# ============================================================

LABELS = {
    "FALL_SIMULATED": {
        "display": "CAIDA SIMULADA",
        "target_fall": 1,
        "instruction": (
            "Dejate caer de forma controlada y queda abajo 2-3 s."
        ),
    },
    "LIE_DOWN_SLOW": {
        "display": "ACOSTARSE LENTO",
        "target_fall": 0,
        "instruction": (
            "Acostate voluntariamente y despacio; queda acostado 2-3 s."
        ),
    },
    "SIT": {
        "display": "SENTARSE",
        "target_fall": 0,
        "instruction": (
            "Sentate normalmente, espera un instante y volve a incorporarte."
        ),
    },
    "CROUCH": {
        "display": "AGACHARSE",
        "target_fall": 0,
        "instruction": (
            "Agachate normalmente, espera un instante y volve a incorporarte."
        ),
    },
    "STAND_UP": {
        "display": "LEVANTARSE",
        "target_fall": 0,
        "instruction": (
            "Empeza acostado/sentado abajo y levantate normalmente."
        ),
    },
}


# ============================================================
# ARGUMENTOS
# ============================================================

def parse_args():
    parser = argparse.ArgumentParser(
        description="Captura guiada de dataset real para VisionWarden."
    )

    parser.add_argument(
        "--mode",
        choices=["train", "validation", "test"],
        default="train",
        help="Para la primera captura usar train.",
    )

    parser.add_argument("--fall", type=int, default=10)
    parser.add_argument("--lie", type=int, default=10)
    parser.add_argument("--sit", type=int, default=5)
    parser.add_argument("--crouch", type=int, default=5)
    parser.add_argument("--standup", type=int, default=5)

    parser.add_argument("--prep", type=float, default=PREP_SECONDS)
    parser.add_argument("--countdown", type=float, default=COUNTDOWN_SECONDS)
    parser.add_argument("--record", type=float, default=RECORD_SECONDS)
    parser.add_argument("--rest", type=float, default=REST_SECONDS)

    return parser.parse_args()


# ============================================================
# PLAN DE TOMAS
# ============================================================

def build_schedule(args):
    counts = [
        ("FALL_SIMULATED", args.fall),
        ("LIE_DOWN_SLOW", args.lie),
        ("SIT", args.sit),
        ("CROUCH", args.crouch),
        ("STAND_UP", args.standup),
    ]

    schedule = []
    take_id = 1

    for label, amount in counts:
        for class_take in range(1, amount + 1):
            schedule.append({
                "take_id": take_id,
                "label": label,
                "class_take": class_take,
                "class_total": amount,
            })
            take_id += 1

    return schedule


# ============================================================
# UTILIDADES
# ============================================================

def safe_fps(cap):
    fps = float(cap.get(cv2.CAP_PROP_FPS))

    if fps <= 1.0 or fps > 60.0:
        return FALLBACK_FPS

    return fps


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


def draw_centered(
    frame,
    text,
    y,
    scale,
    color,
    thickness=2,
):
    size, _ = cv2.getTextSize(
        text,
        cv2.FONT_HERSHEY_SIMPLEX,
        scale,
        thickness,
    )

    x = max(
        10,
        (frame.shape[1] - size[0]) // 2,
    )

    put_text(
        frame,
        text,
        x,
        y,
        scale=scale,
        color=color,
        thickness=thickness,
    )


def phase_remaining(
    phase,
    elapsed,
    args,
):
    durations = {
        "PREP": args.prep,
        "COUNTDOWN": args.countdown,
        "RECORD": args.record,
        "REST": args.rest,
    }

    duration = durations.get(phase)

    if duration is None:
        return None

    return max(0.0, duration - elapsed)


# ============================================================
# SESSION / MANIFEST
# ============================================================

class SessionWriter:
    def __init__(
        self,
        mode,
        schedule,
        args,
        width,
        height,
        fps,
    ):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

        self.folder = (
            OUTPUT_ROOT
            / mode
            / f"session_{stamp}"
        )

        self.folder.mkdir(
            parents=True,
            exist_ok=False,
        )

        for label in LABELS:
            (self.folder / label).mkdir(
                parents=True,
                exist_ok=True,
            )

        self.manifest_path = self.folder / "manifest.csv"

        self.manifest_file = self.manifest_path.open(
            "w",
            newline="",
            encoding="utf-8",
        )

        self.fields = [
            "session",
            "mode",
            "take_id",
            "class_take",
            "class_total",
            "label",
            "target_fall",
            "status",
            "video_path",
            "started_at",
            "finished_at",
            "actual_duration_s",
            "frames_written",
            "width",
            "height",
            "writer_fps",
        ]

        self.writer = csv.DictWriter(
            self.manifest_file,
            fieldnames=self.fields,
        )

        self.writer.writeheader()
        self.manifest_file.flush()

        config = {
            "created_at": datetime.now().isoformat(),
            "mode": mode,
            "width": width,
            "height": height,
            "writer_fps": fps,
            "prep_seconds": args.prep,
            "countdown_seconds": args.countdown,
            "record_seconds": args.record,
            "rest_seconds": args.rest,
            "schedule": schedule,
            "labels": LABELS,
            "rtsp_url_saved": False,
            "note": (
                "La URL RTSP no se guarda por contener credenciales."
            ),
        }

        (self.folder / "session_config.json").write_text(
            json.dumps(
                config,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.session_name = self.folder.name
        self.mode = mode
        self.width = width
        self.height = height
        self.fps = fps

    def video_path_for(self, take):
        label = take["label"]

        return (
            self.folder
            / label
            / (
                f"take_{take['take_id']:03d}_"
                f"{label}.mp4"
            )
        )

    def append_manifest(
        self,
        take,
        status,
        video_path="",
        started_at="",
        finished_at="",
        actual_duration_s="",
        frames_written=0,
    ):
        relative_path = ""

        if video_path:
            relative_path = str(
                Path(video_path).relative_to(self.folder)
            )

        self.writer.writerow({
            "session": self.session_name,
            "mode": self.mode,
            "take_id": take["take_id"],
            "class_take": take["class_take"],
            "class_total": take["class_total"],
            "label": take["label"],
            "target_fall": LABELS[take["label"]]["target_fall"],
            "status": status,
            "video_path": relative_path,
            "started_at": started_at,
            "finished_at": finished_at,
            "actual_duration_s": actual_duration_s,
            "frames_written": frames_written,
            "width": self.width,
            "height": self.height,
            "writer_fps": self.fps,
        })

        self.manifest_file.flush()

    def close(self):
        self.manifest_file.close()


# ============================================================
# MAIN
# ============================================================

def main():
    args = parse_args()

    if not RTSP_URL:
        raise RuntimeError(
            "\nFalta VISIONWARDEN_RTSP_URL.\n"
            "Definila en .env:\n"
            "VISIONWARDEN_RTSP_URL=rtsp://...\n"
        )

    schedule = build_schedule(args)

    if not schedule:
        raise RuntimeError(
            "El plan de captura quedo vacio."
        )

    cap = cv2.VideoCapture(RTSP_URL)

    if not cap.isOpened():
        raise RuntimeError(
            "No se pudo abrir el stream RTSP."
        )

    ok, initial_frame = cap.read()

    if not ok:
        cap.release()
        raise RuntimeError(
            "Se abrio RTSP pero no se pudo leer el primer frame."
        )

    height, width = initial_frame.shape[:2]
    fps = safe_fps(cap)

    session = SessionWriter(
        mode=args.mode,
        schedule=schedule,
        args=args,
        width=width,
        height=height,
        fps=fps,
    )

    print()
    print("=" * 72)
    print("VISIONWARDEN - CAPTURA GUIADA DE DATASET REAL")
    print("=" * 72)
    print(f"Modo: {args.mode}")
    print(f"Tomas planificadas: {len(schedule)}")
    print(f"Resolucion: {width}x{height}")
    print(f"FPS writer: {fps:.2f}")
    print(f"Salida: {session.folder}")
    print()
    print(
        "SPACE=adelantar fase | "
        "N=saltar toma | "
        "R=reiniciar toma | "
        "P=pausa | Q=salir"
    )

    cv2.namedWindow(
        WINDOW_NAME,
        cv2.WINDOW_NORMAL,
    )

    cv2.resizeWindow(
        WINDOW_NAME,
        1100,
        650,
    )

    index = 0
    phase = "WAIT_START"
    phase_start = time.monotonic()

    paused = False
    pause_started = None

    video_writer = None
    current_video_path = None
    record_started_monotonic = None
    record_started_at = None
    frames_written = 0

    finished = False

    def current_take():
        if index < 0 or index >= len(schedule):
            return None

        return schedule[index]

    def close_writer():
        nonlocal video_writer

        if video_writer is not None:
            video_writer.release()
            video_writer = None

    def discard_partial():
        nonlocal current_video_path
        nonlocal frames_written
        nonlocal record_started_monotonic
        nonlocal record_started_at

        close_writer()

        if (
            current_video_path is not None
            and current_video_path.exists()
        ):
            try:
                current_video_path.unlink()
            except OSError:
                pass

        current_video_path = None
        frames_written = 0
        record_started_monotonic = None
        record_started_at = None

    def set_phase(new_phase):
        nonlocal phase
        nonlocal phase_start

        phase = new_phase
        phase_start = time.monotonic()

    def begin_recording():
        nonlocal video_writer
        nonlocal current_video_path
        nonlocal frames_written
        nonlocal record_started_monotonic
        nonlocal record_started_at

        take = current_take()

        if take is None:
            return

        current_video_path = session.video_path_for(take)

        fourcc = cv2.VideoWriter_fourcc(
            *VIDEO_FOURCC
        )

        video_writer = cv2.VideoWriter(
            str(current_video_path),
            fourcc,
            fps,
            (width, height),
        )

        if not video_writer.isOpened():
            video_writer = None

            raise RuntimeError(
                "No se pudo crear el video "
                f"{current_video_path}"
            )

        frames_written = 0
        record_started_monotonic = time.monotonic()
        record_started_at = datetime.now().isoformat()

        set_phase("RECORD")

    def finish_recording(
        status="recorded",
    ):
        nonlocal current_video_path
        nonlocal frames_written
        nonlocal record_started_monotonic
        nonlocal record_started_at

        take = current_take()

        if take is None:
            return

        now = time.monotonic()

        actual_duration = ""

        if record_started_monotonic is not None:
            actual_duration = round(
                now - record_started_monotonic,
                3,
            )

        close_writer()

        session.append_manifest(
            take=take,
            status=status,
            video_path=(
                current_video_path
                if current_video_path
                else ""
            ),
            started_at=record_started_at or "",
            finished_at=datetime.now().isoformat(),
            actual_duration_s=actual_duration,
            frames_written=frames_written,
        )

        current_video_path = None
        frames_written = 0
        record_started_monotonic = None
        record_started_at = None

        set_phase("REST")

    def advance_to_next_take():
        nonlocal index
        nonlocal finished

        index += 1

        if index >= len(schedule):
            finished = True
            set_phase("FINISHED")
        else:
            set_phase("PREP")

    try:
        while True:
            ret, frame = cap.read()

            if not ret:
                print(
                    "No se pudo leer el frame RTSP."
                )
                break

            raw_frame = frame.copy()
            now = time.monotonic()

            # ----------------------------------------------------
            # AVANCE AUTOMATICO
            # ----------------------------------------------------

            if not paused and not finished:
                elapsed = now - phase_start

                if phase == "PREP":
                    if elapsed >= args.prep:
                        set_phase("COUNTDOWN")

                elif phase == "COUNTDOWN":
                    if elapsed >= args.countdown:
                        begin_recording()

                elif phase == "RECORD":
                    if video_writer is not None:
                        video_writer.write(raw_frame)
                        frames_written += 1

                    if elapsed >= args.record:
                        finish_recording(
                            status="recorded"
                        )

                elif phase == "REST":
                    if elapsed >= args.rest:
                        advance_to_next_take()

            # ----------------------------------------------------
            # OVERLAY
            # ----------------------------------------------------

            take = current_take()

            cv2.rectangle(
                frame,
                (0, 0),
                (frame.shape[1], 170),
                (0, 0, 0),
                -1,
            )

            if phase == "WAIT_START":
                draw_centered(
                    frame,
                    "VISIONWARDEN - DATASET REAL",
                    55,
                    1.0,
                    (255, 255, 255),
                    2,
                )

                draw_centered(
                    frame,
                    (
                        "Presiona SPACE una sola vez "
                        "para iniciar la secuencia"
                    ),
                    105,
                    0.65,
                    (0, 255, 255),
                    2,
                )

                draw_centered(
                    frame,
                    (
                        "Despues las tomas avanzan "
                        "automaticamente"
                    ),
                    145,
                    0.55,
                    (255, 255, 255),
                    1,
                )

            elif phase == "FINISHED":
                draw_centered(
                    frame,
                    "CAPTURA FINALIZADA",
                    70,
                    1.1,
                    (0, 255, 0),
                    3,
                )

                draw_centered(
                    frame,
                    "Presiona Q para salir",
                    125,
                    0.7,
                    (255, 255, 255),
                    2,
                )

            elif take is not None:
                label = take["label"]
                info = LABELS[label]

                draw_centered(
                    frame,
                    (
                        f"TOMA {index + 1}/{len(schedule)}"
                        f"  |  {info['display']}"
                        f"  {take['class_take']}/"
                        f"{take['class_total']}"
                    ),
                    42,
                    0.72,
                    (255, 255, 255),
                    2,
                )

                draw_centered(
                    frame,
                    info["instruction"],
                    78,
                    0.52,
                    (255, 255, 255),
                    1,
                )

                if paused:
                    phase_text = "PAUSA"
                    phase_color = (0, 255, 255)

                elif phase == "PREP":
                    remaining = phase_remaining(
                        phase,
                        now - phase_start,
                        args,
                    )

                    phase_text = (
                        f"PREPARATE {remaining:.1f}s"
                    )
                    phase_color = (0, 255, 255)

                elif phase == "COUNTDOWN":
                    remaining = phase_remaining(
                        phase,
                        now - phase_start,
                        args,
                    )

                    number = max(
                        1,
                        int(remaining) + 1,
                    )

                    phase_text = (
                        f"EMPIEZA EN {number}"
                    )
                    phase_color = (0, 255, 255)

                elif phase == "RECORD":
                    remaining = phase_remaining(
                        phase,
                        now - phase_start,
                        args,
                    )

                    phase_text = (
                        f"GRABANDO  {remaining:.1f}s"
                    )
                    phase_color = (0, 0, 255)

                elif phase == "REST":
                    remaining = phase_remaining(
                        phase,
                        now - phase_start,
                        args,
                    )

                    phase_text = (
                        f"DESCANSO  {remaining:.1f}s"
                    )
                    phase_color = (0, 255, 0)

                else:
                    phase_text = phase
                    phase_color = (255, 255, 255)

                draw_centered(
                    frame,
                    phase_text,
                    135,
                    0.95,
                    phase_color,
                    3,
                )

            if phase == "RECORD" and not paused:
                h, w = frame.shape[:2]

                cv2.rectangle(
                    frame,
                    (4, 4),
                    (w - 5, h - 5),
                    (0, 0, 255),
                    5,
                )

            put_text(
                frame,
                (
                    "SPACE adelanta fase | "
                    "N salta toma | "
                    "R reinicia | "
                    "P pausa | Q salir"
                ),
                20,
                frame.shape[0] - 20,
                scale=0.48,
                color=(255, 255, 255),
                thickness=1,
            )

            cv2.imshow(
                WINDOW_NAME,
                frame,
            )

            key = cv2.waitKey(1) & 0xFF

            # ----------------------------------------------------
            # TECLAS
            # ----------------------------------------------------

            if key == ord("q"):
                if phase == "RECORD":
                    take = current_take()

                    actual_duration = ""

                    if record_started_monotonic is not None:
                        actual_duration = round(
                            time.monotonic()
                            - record_started_monotonic,
                            3,
                        )

                    close_writer()

                    session.append_manifest(
                        take=take,
                        status="aborted",
                        video_path=(
                            current_video_path
                            if current_video_path
                            else ""
                        ),
                        started_at=record_started_at or "",
                        finished_at=datetime.now().isoformat(),
                        actual_duration_s=actual_duration,
                        frames_written=frames_written,
                    )

                break

            if key == ord("p"):
                if not paused:
                    paused = True
                    pause_started = time.monotonic()
                else:
                    pause_duration = (
                        time.monotonic()
                        - pause_started
                    )

                    phase_start += pause_duration
                    paused = False
                    pause_started = None

                continue

            if paused:
                continue

            if key == ord(" "):
                if phase == "WAIT_START":
                    set_phase("PREP")

                elif phase == "PREP":
                    set_phase("COUNTDOWN")

                elif phase == "COUNTDOWN":
                    begin_recording()

                elif phase == "RECORD":
                    finish_recording(
                        status="recorded_early"
                    )

                elif phase == "REST":
                    advance_to_next_take()

                continue

            if key == ord("n"):
                take = current_take()

                if take is None:
                    continue

                if phase == "RECORD":
                    discard_partial()

                session.append_manifest(
                    take=take,
                    status="skipped",
                )

                advance_to_next_take()
                continue

            if key == ord("r"):
                if phase in {
                    "PREP",
                    "COUNTDOWN",
                    "RECORD",
                    "REST",
                }:
                    if phase == "RECORD":
                        discard_partial()

                    set_phase("PREP")

                continue

    finally:
        close_writer()
        session.close()
        cap.release()
        cv2.destroyAllWindows()

        print()
        print("=" * 72)
        print("CAPTURA TERMINADA")
        print("=" * 72)
        print(f"Carpeta: {session.folder}")
        print(f"Manifest: {session.manifest_path}")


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
