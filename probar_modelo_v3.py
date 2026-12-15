"""Run the full local backend and compiled React UI with an isolated test profile.

    python probar_modelo_v3.py
    python probar_modelo_v3.py --diagnostic
    python probar_modelo_v3.py --model v2

The installed database is read only. Cameras retain their IDs. Only RTSP reads
can consult existing Windows credentials; all credential mutations use a fresh
validation namespace. Email is blocked in this process. No installer is changed.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import threading
import time
from urllib.parse import parse_qsl, urlsplit
import uuid
import webbrowser

ROOT=Path(__file__).resolve().parent
MODELS={
    'v2':ROOT/'modelos_fallguard/rf_v2_20261006_115336/modelo_random_forest_v2.joblib',
    'v3':ROOT/'modelos_fallguard/rf_v3_20261206_001/modelo_random_forest_v3.joblib',
}
CAMERA_COLUMNS=('id','name','location','source_url','enabled','position','connection_json','credential_ref')
REFERENCE=re.compile(r'camera/[a-f0-9]{32}/[a-f0-9]{32}')
PROFILE=re.compile(r'[a-f0-9]{32}')
CONNECTION_FIELDS={'type','mode','host','port','path','url','username'}
SECRET_QUERY_KEYS={'password','passwd','pwd','token','access_token','secret','authorization','auth','credential'}


def installed_database():
    local=os.getenv('LOCALAPPDATA')
    if not local:raise ValueError('No se encontró la carpeta de datos de Windows.')
    return Path(local)/'VisionWarden/fallguard.sqlite3'


def read_camera_config(source):
    source=Path(source).resolve()
    if not source.is_file():
        raise ValueError('Configurá las cámaras en VisionWarden antes de iniciar esta prueba.')
    with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True,timeout=3) as con:
        con.row_factory=sqlite3.Row
        con.execute('PRAGMA query_only=ON')
        cameras=[dict(row) for row in con.execute('SELECT '+','.join(CAMERA_COLUMNS)+' FROM cameras ORDER BY position')]
    for camera in cameras:
        # Only structured, credential-free URLs are copied; no .env camera
        # fallback, historic events, recipient or SMTP settings are imported.
        if not camera['connection_json']:
            if camera['enabled']:
                raise ValueError('Una cámara habilitada necesita una conexión estructurada en Camera Settings.')
            camera['source_url']=''
            camera['credential_ref']=None
            continue
        config=json.loads(camera['connection_json'])
        if not isinstance(config,dict) or set(config)-CONNECTION_FIELDS:
            raise ValueError('La conexión guardada contiene campos no admitidos para la prueba.')
        parsed=urlsplit(config['url'])
        if parsed.scheme not in {'rtsp','rtsps'} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError('La conexión de una cámara no admite la prueba aislada.')
        if any(key.lower() in SECRET_QUERY_KEYS for key,_ in parse_qsl(parsed.query)):
            raise ValueError('La conexión RTSP contiene credenciales en la URL.')
        if camera['credential_ref'] and not REFERENCE.fullmatch(camera['credential_ref']):
            raise ValueError('Referencia RTSP inválida.')
        camera['source_url']='configured:rtsp'
    if not any(camera['enabled'] for camera in cameras):
        raise ValueError('No hay cámaras habilitadas para probar.')
    return cameras


def compiled_frontend():
    for folder in (ROOT/'dist/windows/VisionWarden/_internal/frontend',
                   ROOT/'packaging/.build/stage/frontend'):
        if (folder/'index.html').is_file() and (folder/'assets').is_dir():return folder
    raise ValueError('No se encontró la interfaz compilada de VisionWarden.')


def prepare_profile(*,model='v3',source=None,output_root=None,frontend=None,camera_ids=None):
    if model not in MODELS:raise ValueError('Elegí v2 o v3.')
    import entrenar_modelo_fallguard_v3 as training
    model_path=MODELS[model].resolve()
    bundle=training.load_bundle(model_path)
    source=Path(source or installed_database()).resolve()
    cameras=read_camera_config(source)
    if camera_ids:
        selected=set(camera_ids)
        enabled={camera['id'] for camera in cameras if camera['enabled']}
        if not selected.issubset(enabled):raise ValueError('Elegí IDs de cámaras existentes y habilitadas.')
        for camera in cameras:camera['enabled']=int(bool(camera['enabled']) and camera['id'] in selected)
    frontend=Path(frontend or compiled_frontend()).resolve()
    profile=uuid.uuid4().hex
    folder=Path(output_root or ROOT/'evaluaciones_fallguard/pruebas_motor_v3')/(datetime.now().strftime('sesion_%Y%m%d_%H%M%S_')+profile[:8])
    folder=folder.resolve()
    folder.mkdir(parents=True,exist_ok=False)
    resources=folder/'resources'
    shutil.copytree(frontend,resources/'frontend')
    index=resources/'frontend/index.html'
    html=index.read_text(encoding='utf-8')
    banner=('<div style="position:fixed;bottom:28px;left:50%;transform:translateX(-50%);'
        'z-index:100000;background:#173f50;color:white;border:1px solid #42c9bd;'
        'padding:7px 16px;border-radius:6px;font:13px sans-serif;pointer-events:none">'
        f'PRUEBA {model.upper()} · CORREO DESACTIVADO</div>')
    index.write_text(html.replace('</body>',banner+'</body>'),encoding='utf-8')
    summary=dict(model=model,threshold=float(bundle['threshold']),profile=profile,
        folder=str(folder),database=str(folder/'fallguard.sqlite3'),resources=str(resources),
        model_path=str(model_path),model_sha256=training.file_digest(model_path),
        source_database=str(source),source_database_read_only=True,
        cameras=[{name:camera[name] for name in ('id','name','enabled','position')} for camera in cameras],
        email_blocked=True,installed_app_changed=False)
    (folder/'perfil_prueba.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    return summary,cameras


def configure_environment(summary,*,origin,diagnostic=False):
    if not PROFILE.fullmatch(summary['profile']):raise ValueError('Perfil de prueba inválido.')
    os.environ.update(VISIONWARDEN_DESKTOP='1',VISIONWARDEN_DATA_DIR=summary['folder'],
        VISIONWARDEN_VALIDATION_PROFILE=summary['profile'],VISIONWARDEN_UI_ORIGIN=origin,
        VISIONWARDEN_LOG_MODE='diagnostic' if diagnostic else 'normal',
        FALLGUARD_PROCESS_WIDTH='960')


def seed_database(db,summary,cameras):
    expected=Path(summary['database']).resolve()
    if Path(db.DB_FILE).resolve()!=expected or expected==Path(summary['source_database']).resolve():
        raise ValueError('La prueba debe usar su propia base SQLite.')
    if expected.exists():raise ValueError('La base de prueba debe ser nueva.')
    db.init_db()
    with db.connection() as con:
        con.executemany('INSERT INTO cameras ('+','.join(CAMERA_COLUMNS)+') VALUES ('+
            ','.join('?' for _ in CAMERA_COLUMNS)+')',
            [tuple(camera[name] for name in CAMERA_COLUMNS) for camera in cameras])
        con.execute('UPDATE app_settings SET notification_email=NULL WHERE id=1')
        con.execute("UPDATE smtp_settings SET mode='DISABLED',host='',username='',sender_email='',credential_ref=NULL WHERE id=1")
        con.execute("INSERT OR REPLACE INTO operational_state(key,value) VALUES ('initial_setup_completed','1')")
        con.execute("INSERT OR REPLACE INTO operational_state(key,value) VALUES ('gmail_setup_completed','1')")


def install_camera_bridge(credentials,profile,references):
    """Read original RTSP secrets on demand, without sharing write/delete scope."""
    expected='VisionWarden.RTSP.Desktop.'+profile
    if not PROFILE.fullmatch(profile) or credentials.SERVICE!=expected:
        raise ValueError('Las credenciales de prueba requieren un perfil aislado.')
    allowed=frozenset(reference for reference in references if reference)
    local_get=credentials.get_password
    def read(reference):
        if credentials.SERVICE!=expected:raise ValueError('El perfil RTSP cambió durante la prueba.')
        value=local_get(reference)
        if value is not None or reference not in allowed:return value
        try:
            return credentials._backend().get_password('VisionWarden.RTSP.Desktop/'+reference,'rtsp')
        except Exception:
            raise credentials.CredentialError() from None
    credentials.get_password=read


def block_email(notifications):
    def disabled(*args,**kwargs):
        raise RuntimeError('El correo está desactivado en esta prueba del modelo.')
    notifications.notify_event_async=lambda event:False
    notifications.send_email=disabled
    notifications.send_test_email=disabled


def configure_backend(summary,cameras):
    # Imports happen only after environment/origin/profile are fixed. No API
    # lifespan (and therefore no camera capture) is started by preparation.
    from entrenar_modelo_fallguard_v3 import file_digest
    if file_digest(summary['model_path'])!=summary['model_sha256']:
        raise ValueError('El modelo cambió después de preparar el perfil de prueba.')
    from backend import app_paths,database as db
    app_paths.RESOURCE_ROOT=Path(summary['resources'])
    seed_database(db,summary,cameras)
    from backend import camera_credentials as credentials,notifications
    install_camera_bridge(credentials,summary['profile'],[camera['credential_ref'] for camera in cameras])
    block_email(notifications)
    import importlib
    engine=importlib.import_module('main_fallguard_v2_multipersona_visual')
    engine.CLASSIFIER_PATH=Path(summary['model_path'])
    engine.RTSP_URL=''
    from backend.runtime import runtime
    engine,classifier,features,threshold=runtime.model()
    if len(features)!=170 or threshold!=summary['threshold']:
        raise ValueError('El motor no cargó el modelo seleccionado para la prueba.')
    from backend.api import app
    return app


def serve(summary,cameras,*,diagnostic=False):
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
    sock.bind(('127.0.0.1',0));sock.listen(128);sock.setblocking(False)
    origin=f'http://127.0.0.1:{sock.getsockname()[1]}'
    configure_environment(summary,origin=origin,diagnostic=diagnostic)
    server=None
    thread=None
    try:
        app=configure_backend(summary,cameras)
        import uvicorn
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=sock.getsockname()[1],log_config=None,
            access_log=False,loop='asyncio',timeout_graceful_shutdown=10))
        thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
        thread.start()
        deadline=time.monotonic()+40
        while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.05)
        if not server.started:raise RuntimeError('No se pudo iniciar la interfaz de prueba.')
        print(f"PRUEBA {summary['model'].upper()} | umbral {summary['threshold']:.2f} | correo desactivado",flush=True)
        print(f'Interfaz: {origin}',flush=True)
        print('Hacé clic en Start Monitoring para encender la IA. Ctrl+C en esta terminal termina la prueba.',flush=True)
        print('Historial y registros: '+summary['folder'],flush=True)
        webbrowser.open(origin)
        while thread.is_alive():thread.join(.3)
    except KeyboardInterrupt:
        print('\nCerrando la prueba y las conexiones de cámara...',flush=True)
    finally:
        if server:server.should_exit=True
        if thread:thread.join(timeout=40)
        sock.close()
    if thread and thread.is_alive():raise RuntimeError('El cierre de la prueba sigue pendiente.')


def parse_args(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model',choices=tuple(MODELS),default='v3')
    parser.add_argument('--diagnostic',action='store_true',help='CSV de diagnóstico explícitos, sólo en el perfil de prueba.')
    parser.add_argument('--camera-id',action='append',type=int,help='Probar sólo este ID; repetir para varios. Sin esta opción, usa todas las habilitadas.')
    parser.add_argument('--prepare-only',action='store_true',help='Preparar archivos sin abrir interfaz, leer contraseñas ni conectar cámaras.')
    parser.add_argument('--output-root',type=Path,help='Carpeta para sesiones nuevas de prueba.')
    return parser.parse_args(argv)


def main(argv=None):
    args=parse_args(argv)
    summary,cameras=prepare_profile(model=args.model,output_root=args.output_root,camera_ids=args.camera_id)
    if args.prepare_only:
        # A subprocess ensures all backend constants use this fresh profile.
        configure_environment(summary,origin='http://127.0.0.1:18080',diagnostic=args.diagnostic)
        from backend import database as db
        seed_database(db,summary,cameras)
        print(json.dumps(summary,ensure_ascii=False,indent=2))
    else:serve(summary,cameras,diagnostic=args.diagnostic)
    return summary


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,RuntimeError,sqlite3.Error,KeyError) as exc:
        raise SystemExit('No se pudo preparar la prueba: '+str(exc)) from None
