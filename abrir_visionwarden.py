"""Open the source backend and compiled UI using the installed desktop profile.

    python abrir_visionwarden.py
    python abrir_visionwarden.py --check-only
    python abrir_visionwarden.py --configure-mail

This source entry point uses the normal Windows installation data and credential
namespace. It does not clone cameras, seed a database, start AI, connect Google
or send mail. The user controls these actions from the interface. Close the
installed app first; this launcher shares its single-instance Windows mutex.
The optional --configure-mail reopens the sender assistant for this launch.
It does not remove data or authorize a Google account automatically.
"""
from __future__ import annotations

import argparse
import ctypes
import importlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser

ROOT=Path(__file__).resolve().parent
MUTEX_NAME='Local\\VisionWardenDesktop'
DEPENDENCIES=('fastapi','uvicorn','google_auth_oauthlib','requests')


def frontend_directory(override=None):
    """Prefer the latest staged UI; never silently use old assets if it is broken."""
    if override is not None:
        selected=Path(override).expanduser().resolve()
    else:
        compiled=ROOT/'frontend/dist'
        staged=ROOT/'packaging/.build/stage/frontend'
        selected=compiled if compiled.exists() else staged if staged.exists() else ROOT/'dist/windows/VisionWarden/_internal/frontend'
        selected=selected.resolve()
    if not (selected/'index.html').is_file() or not (selected/'assets').is_dir():
        raise ValueError('No se encontró una interfaz compilada completa de VisionWarden.')
    return selected


def check_requirements(frontend):
    """Inspect local resources/packages without importing the backend or user data."""
    frontend=frontend_directory(frontend)
    missing=[name for name in DEPENDENCIES if importlib.util.find_spec(name) is None]
    if missing:
        raise RuntimeError('Faltan dependencias del proyecto: '+', '.join(missing)+'. Instalá requirements_backend.txt en este entorno.')
    return dict(frontend=str(frontend),dependencies_available=True,
        backend_started=False,camera_connections_started=False,credentials_read=False)


def configure_environment(origin):
    """Return to the real Desktop profile, even after a validation command."""
    os.environ['VISIONWARDEN_DESKTOP']='1'
    os.environ.pop('VISIONWARDEN_DATA_DIR',None)
    os.environ.pop('VISIONWARDEN_VALIDATION_PROFILE',None)
    os.environ['VISIONWARDEN_UI_ORIGIN']=origin
    os.environ['VISIONWARDEN_LOG_MODE']='normal'
    os.environ['VISIONWARDEN_PROCESS_WIDTH']='960'


def load_backend(frontend):
    # Imported only after environment and loopback origin are established. The
    # API lifespan initializes the ordinary installation database without cloning
    # settings or replacing user data; its normal initial state has AI off.
    paths=importlib.import_module('backend.app_paths')
    os.environ['VISIONWARDEN_FRONTEND_DIR']=str(Path(frontend).resolve())
    return importlib.import_module('backend.api').app


class DesktopMutex:
    """Use the exact mutex owned by the installed native desktop application."""
    def __init__(self,kernel=None):
        self.kernel=kernel
        self.handle=None

    def acquire(self):
        if self.handle is not None:
            raise RuntimeError('La instancia de VisionWarden ya está reservada.')
        if self.kernel is None:
            if sys.platform!='win32':
                raise RuntimeError('Este iniciador usa el perfil de escritorio de Windows.')
            self.kernel=ctypes.windll.kernel32
        self.kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
        self.kernel.CreateMutexW.restype=ctypes.c_void_p
        handle=self.kernel.CreateMutexW(None,False,MUTEX_NAME)
        error=self.kernel.GetLastError()
        if not handle:
            raise RuntimeError('No se pudo reservar la instancia de VisionWarden.')
        if error==183:
            self.kernel.CloseHandle(ctypes.c_void_p(handle))
            raise RuntimeError('VisionWarden ya está abierto. Cerrá la app instalada o la otra sesión y volvé a ejecutar este comando.')
        self.handle=handle

    def close(self):
        if self.handle is not None:
            self.kernel.CloseHandle(ctypes.c_void_p(self.handle))
            self.handle=None


def serve(frontend,*,configure_mail=False):
    mutex=DesktopMutex()
    mutex.acquire()
    sock=None
    server=None
    thread=None
    try:
        sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        sock.bind(('127.0.0.1',0))
        sock.listen(128)
        sock.setblocking(False)
        port=sock.getsockname()[1]
        origin=f'http://127.0.0.1:{port}'
        configure_environment(origin)
        app=load_backend(frontend)
        if configure_mail:
            importlib.import_module('backend.mail_sender').request_setup()
        uvicorn=importlib.import_module('uvicorn')
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,
            log_config=None,access_log=False,loop='asyncio',timeout_graceful_shutdown=10))
        thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},
            name='VisionWarden-LocalAPI',daemon=True)
        thread.start()
        deadline=time.monotonic()+40
        while not server.started and thread.is_alive() and time.monotonic()<deadline:
            time.sleep(.05)
        if not server.started:
            raise RuntimeError('No se pudo iniciar el servicio local de VisionWarden.')
        print('VisionWarden · perfil habitual de la instalación',flush=True)
        print('Interfaz: '+origin,flush=True)
        print('Para conectar el remitente, usá el asistente de Google. La IA permanece apagada hasta Start Monitoring.',flush=True)
        if configure_mail:
            print('Asistente de correo abierto por solicitud de mantenimiento. Tus datos se conservan.',flush=True)
        print('Ctrl+C en esta terminal cierra el servicio. Cerrar sólo la pestaña no lo detiene.',flush=True)
        webbrowser.open(origin)
        while thread.is_alive():
            thread.join(.3)
    except KeyboardInterrupt:
        print('\nCerrando VisionWarden y sus recursos...',flush=True)
    finally:
        if server:server.should_exit=True
        if thread:thread.join(timeout=40)
        if sock:sock.close()
        mutex.close()
    if thread and thread.is_alive():
        raise RuntimeError('El cierre del servicio local sigue pendiente.')


def parse_args(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--frontend-dir',type=Path,help='Directorio local con index.html y assets de React compilado.')
    parser.add_argument('--check-only',action='store_true',help='Verificar recursos y dependencias sin abrir la app ni acceder al perfil instalado.')
    parser.add_argument('--configure-mail',action='store_true',help='Abrir el asistente de correo en esta sesión sin borrar cámaras, historial ni la cuenta guardada.')
    return parser.parse_args(argv)


def main(argv=None):
    args=parse_args(argv)
    frontend=frontend_directory(args.frontend_dir)
    result=check_requirements(frontend)
    if args.check_only:
        print(json.dumps(result,ensure_ascii=False,indent=2))
        return result
    serve(frontend,configure_mail=args.configure_mail)
    return result


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,RuntimeError,ImportError) as exc:
        raise SystemExit('No se pudo abrir VisionWarden: '+str(exc)) from None
