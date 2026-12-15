"""Capture simulated falls and normal bed movements for RF v3 research.

The installed SQLite database is read-only. Passwords stay in Windows Vault/RAM.
No capture starts on import, --help, or --list-cameras.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
LABEL = 'BED_LIE_DOWN_NORMAL'
FALL_LABEL = 'FALL_SIMULATED'
REFERENCE = re.compile(r'camera/[a-f0-9]{32}/[a-f0-9]{32}')


class CaptureSetupError(RuntimeError):
    pass


def database_path(override=None):
    if override:
        return Path(override).expanduser().absolute()
    local = os.getenv('LOCALAPPDATA')
    if not local:
        raise CaptureSetupError('No se encontró el directorio de datos de Windows.')
    from backend.compatibilidad_datos import database_path
    return database_path(Path(local)/'VisionWarden')


def read_cameras(path, camera_id=None):
    """Read only public labels for listing; connection data only for selection."""
    if not path.is_file():
        raise CaptureSetupError('No se encontró la base de la app instalada. Configurá primero la cámara en VisionWarden.')
    try:
        with sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=3) as con:
            con.row_factory = sqlite3.Row
            con.execute('PRAGMA query_only=ON')
            if camera_id is None:
                return [dict(row) for row in con.execute('SELECT id,name,enabled FROM cameras ORDER BY id')]
            row = con.execute('SELECT id,name,enabled,connection_json,credential_ref FROM cameras WHERE id=?', (camera_id,)).fetchone()
            return dict(row) if row else None
    except sqlite3.Error:
        raise CaptureSetupError('No se pudo leer la configuración de cámaras de la app instalada.') from None


def read_windows_password(reference):
    try:
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring().get_password('VisionWarden.RTSP.Desktop/'+reference, 'rtsp')
    except Exception:
        raise CaptureSetupError('Windows no pudo leer la contraseña de esta cámara. Usá el mismo usuario Windows que configuró VisionWarden.') from None


def camera_url(camera, password_reader=read_windows_password):
    if camera is None or not camera['enabled']:
        raise CaptureSetupError('Elegí el ID de una cámara existente y habilitada.')
    try:
        config = json.loads(camera['connection_json'] or '')
        parsed = urlsplit(config['url'])
        if parsed.scheme not in {'rtsp', 'rtsps'} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        username = config.get('username', '')
        if not isinstance(username, str):
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise CaptureSetupError('La cámara necesita una conexión RTSP estructurada guardada desde Camera Settings.') from None
    reference = camera.get('credential_ref')
    if reference and not REFERENCE.fullmatch(reference):
        raise CaptureSetupError('La referencia de contraseña de esta cámara no es válida.')
    password = password_reader(reference) if reference else None
    if reference and password is None:
        raise CaptureSetupError('No se encontró la contraseña guardada de esta cámara.')
    auth = quote(username, safe='')
    if password is not None:
        auth += ':'+quote(password, safe='')
    if auth:
        auth += '@'
    return urlunsplit((parsed.scheme, auth+parsed.netloc, parsed.path, parsed.query, ''))


def positive_int(value):
    number = int(value)
    if not 1 <= number <= 500:
        raise argparse.ArgumentTypeError('Usá una cantidad entre 1 y 500.')
    return number


def take_count(value):
    number = int(value)
    if not 0 <= number <= 500:
        raise argparse.ArgumentTypeError('Usá una cantidad entre 0 y 500.')
    return number


def camera_identity(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('El ID de cámara debe ser positivo.')
    return number


def seconds(value):
    number = float(value)
    if not math.isfinite(number) or not 1 <= number <= 120:
        raise argparse.ArgumentTypeError('Usá una duración entre 1 y 120 segundos.')
    return number


def pseudonym(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', value):
        raise argparse.ArgumentTypeError('Usá un identificador sin nombre real, espacios ni correo, por ejemplo p01.')
    return value


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Dataset v3: caídas simuladas y formas normales de acostarse en cama.')
    parser.add_argument('--list-cameras', action='store_true', help='Listar IDs sin conectar cámaras ni leer contraseñas.')
    parser.add_argument('--camera-id', type=camera_identity)
    parser.add_argument('--camera-db', type=Path, help='Base de configuración a leer, opcional; nunca se modifica.')
    parser.add_argument('--mode', choices=('train','validation','test'), default='train')
    parser.add_argument('--participant', type=pseudonym, default='p01')
    parser.add_argument('--variant', type=pseudonym, default='acostarse_cama')
    parser.add_argument('--takes', '--bed', dest='takes', type=take_count, default=12, help='Cantidad de tomas de acostarse normalmente.')
    parser.add_argument('--fall', type=take_count, default=0, help='Cantidad de caídas simuladas; se anotan después.')
    parser.add_argument('--record', type=seconds, default=12.0)
    parser.add_argument('--prep', type=seconds, default=7.0)
    parser.add_argument('--countdown', type=seconds, default=3.0)
    parser.add_argument('--rest', type=seconds, default=5.0)
    parser.add_argument('--output-root', type=Path, default=ROOT/'dataset_real_visionwarden_v3')
    args = parser.parse_args(argv)
    if not args.list_cameras and args.takes+args.fall == 0:
        parser.error('Indicá al menos una toma normal o de caída simulada.')
    return args


def build_schedule(args):
    rows = []
    for label, count in ((FALL_LABEL,args.fall),(LABEL,args.takes)):
        for index in range(1,count+1):
            rows.append(dict(take_id=len(rows)+1,label=label,class_take=index,class_total=count))
    return rows


def run_capture(args, url, engine=None):
    # Native video libraries can otherwise print authenticated URLs on errors.
    os.environ['OPENCV_FFMPEG_LOGLEVEL'] = '-8'
    os.environ['OPENCV_LOG_LEVEL'] = 'SILENT'
    if engine is None:
        from investigacion import captura_base as engine
    set_level = getattr(engine.cv2, 'setLogLevel', None)
    if callable(set_level):
        set_level(0)
    old = {name:getattr(engine,name) for name in ('RTSP_URL','OUTPUT_ROOT','WINDOW_NAME','LABELS','parse_args','build_schedule','SessionWriter')}
    original_writer = engine.SessionWriter

    class V3SessionWriter(original_writer):
        def __init__(self, **values):
            self._attempts = {}
            self._records = {}
            super().__init__(**values)
            try:
                config_path = self.folder/'session_config.json'
                config = json.loads(config_path.read_text(encoding='utf-8'))
                config.update(dataset_version='v3', participant_id=args.participant, variant=args.variant,
                              camera_id=args.camera_id,
                              purpose='falls_and_voluntary_bed_movements' if args.fall else 'voluntary_bed_movement')
                config_path.write_text(json.dumps(config,indent=2,ensure_ascii=False),encoding='utf-8')
            except Exception:
                self.close()
                raise

        def video_path_for(self, take):
            path = super().video_path_for(take)
            ident = take['take_id']
            attempt = self._attempts.get(ident,0)+1
            candidate = path.with_name(path.stem+f'_attempt_{attempt:03d}'+path.suffix)
            while candidate.exists():
                attempt += 1
                candidate = path.with_name(path.stem+f'_attempt_{attempt:03d}'+path.suffix)
            self._attempts[ident] = attempt
            return candidate

        def append_manifest(self, **values):
            # R/N can revisit an already finished take. Keep only its last status
            # in the learning manifest, without overwriting previous video attempts.
            writer = self.writer
            owner = self
            class LatestTake:
                def writerow(self, row):
                    owner._records[row['take_id']] = row
                    owner.manifest_file.seek(0)
                    writer.writeheader()
                    writer.writerows(owner._records[key] for key in sorted(owner._records))
                    owner.manifest_file.truncate()
            self.writer = LatestTake()
            try:super().append_manifest(**values)
            finally:self.writer = writer

    try:
        engine.RTSP_URL = url
        engine.OUTPUT_ROOT = args.output_root.absolute()
        engine.WINDOW_NAME = 'VisionWarden - Dataset v3 - Captura guiada'
        engine.LABELS = {LABEL:dict(display='ACOSTARSE EN CAMA - NO CAIDA', target_fall=0,
                                  instruction='Repeti naturalmente el movimiento que dispara la falsa alarma; queda acostado unos segundos.'),
                         FALL_LABEL:dict(display='CAIDA SIMULADA',target_fall=1,
                                  instruction='Realiza solo una simulacion ya preparada y segura; no improvises una caida real.')}
        engine.parse_args = lambda:args
        engine.build_schedule = build_schedule
        engine.SessionWriter = V3SessionWriter
        engine.main()
    finally:
        for name,value in old.items():
            setattr(engine,name,value)


def main(argv=None):
    args = parse_args(argv)
    path = database_path(args.camera_db)
    if args.list_cameras or args.camera_id is None:
        cameras = read_cameras(path)
        for camera in cameras:
            print(f"ID {camera['id']} | {'habilitada' if camera['enabled'] else 'deshabilitada'} | {camera['name']}")
        if args.list_cameras:
            return 0
        if not any(camera['enabled'] for camera in cameras):
            raise CaptureSetupError('No hay cámaras habilitadas para grabar.')
        try:args.camera_id = camera_identity(input('ID de la cámara que querés usar: ').strip())
        except EOFError:
            raise CaptureSetupError('Indicá --camera-id para ejecutar sin selección interactiva.') from None
        except (ValueError, argparse.ArgumentTypeError):
            raise CaptureSetupError('El ID de cámara debe ser un entero positivo.') from None
    camera = read_cameras(path,args.camera_id)
    url = camera_url(camera)
    print('Captura de investigación: guarda videos en dataset_real_visionwarden_v3, fuera de los datos operativos.')
    print('Cerrá VisionWarden antes de grabar para evitar alertas automáticas durante estas tomas.')
    run_capture(args,url)
    return 0


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except CaptureSetupError as exc:
        raise SystemExit(str(exc)) from None
    except KeyboardInterrupt:
        raise SystemExit('Captura cancelada.') from None
    except Exception:
        raise SystemExit('No se pudo completar la captura. Revisá dependencias, cámara y espacio de salida; no compartas credenciales.') from None
