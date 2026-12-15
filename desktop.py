"""Single-user desktop entry point. No Vite, external Python, or fixed API port."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time

WINDOW_TEXTS = {
    'global.quitConfirmation':'¿Querés cerrar VisionWarden?',
    'global.ok':'Aceptar',
    'global.quit':'Cerrar',
    'global.cancel':'Cancelar',
    'global.saveFile':'Guardar archivo',
    'windows.fileFilter.allFiles':'Todos los archivos',
    'windows.fileFilter.otherFiles':'Otros tipos de archivo',
}


def message(text):
    ctypes.windll.user32.MessageBoxW(None,text,'VisionWarden',0x10)


class DesktopWindow:
    """Only window controls are exposed to the local WebView, never data/secrets."""

    def __init__(self):
        self._window = None
        self._lock = threading.Lock()

    def get_window_state(self):
        native = self._window.native if self._window else None
        return {'fullscreen': bool(native and native.is_fullscreen)}

    def set_fullscreen(self, enabled):
        if type(enabled) is not bool:
            raise ValueError('Estado de ventana inválido')
        with self._lock:
            if self.get_window_state()['fullscreen'] != enabled:
                self._window.toggle_fullscreen()
            return self.get_window_state()


def run():
    parser=argparse.ArgumentParser()
    parser.add_argument('--smoke-test',action='store_true')
    parser.add_argument('--configure-mail',action='store_true',help='Abrir el asistente de correo sin restablecer los datos operativos.')
    parser.add_argument('--validation-root')
    parser.add_argument('--validation-profile')
    parser.add_argument('--report')
    args=parser.parse_args()
    if args.validation_profile:
        import re
        if not re.fullmatch('[a-f0-9]{32}',args.validation_profile):
            raise RuntimeError('Perfil de validación inválido')
    os.environ['VISIONWARDEN_DESKTOP']='1'
    os.environ.pop('VISIONWARDEN_FRONTEND_DIR',None)
    os.environ['VISIONWARDEN_PROCESS_WIDTH']='960'
    if args.validation_root:
        os.environ['VISIONWARDEN_DATA_DIR']=str(Path(args.validation_root).absolute())
    else:
        os.environ.pop('VISIONWARDEN_DATA_DIR',None)
    if args.validation_profile:
        os.environ['VISIONWARDEN_VALIDATION_PROFILE']=args.validation_profile
    else:
        os.environ.pop('VISIONWARDEN_VALIDATION_PROFILE',None)
    if not args.smoke_test:
        # OS mutex prevents two windows from opening the same operational DB.
        kernel=ctypes.windll.kernel32
        kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p]
        kernel.CreateMutexW.restype=ctypes.c_void_p
        handle=kernel.CreateMutexW(None,False,'Local\\VisionWardenDesktop')
        if kernel.GetLastError()==183:
            window=ctypes.windll.user32.FindWindowW(None,'VisionWarden')
            if window:
                ctypes.windll.user32.ShowWindow(window,9)
                ctypes.windll.user32.SetForegroundWindow(window)
            kernel.CloseHandle(ctypes.c_void_p(handle))
            return 0
    else:
        handle=None
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
    sock.bind(('127.0.0.1',0));sock.listen(128);sock.setblocking(False)
    port=sock.getsockname()[1]
    origin=f'http://127.0.0.1:{port}'
    os.environ['VISIONWARDEN_UI_ORIGIN']=origin
    # Import after paths/origin are established; resources remain read-only.
    import uvicorn
    from backend.api import app
    if args.configure_mail:
        from backend import mail_sender
        mail_sender.request_setup()
    from backend.app_paths import data_root
    root=data_root();root.mkdir(parents=True,exist_ok=True)
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_config=None,access_log=False,loop='asyncio',timeout_graceful_shutdown=10))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},name='VisionWarden-LocalAPI',daemon=True)
    thread.start()
    deadline=time.monotonic()+40
    while not server.started and thread.is_alive() and time.monotonic()<deadline:time.sleep(.05)
    if not server.started:
        server.should_exit=True;sock.close()
        if not args.smoke_test:message('No se pudo iniciar VisionWarden. Revisá los permisos de la carpeta de datos y volvé a intentar.')
        return 1
    import webview
    webview.settings['ALLOW_FILE_URLS']=False
    webview.settings['ALLOW_DOWNLOADS']=False
    window_api=DesktopWindow()
    window=webview.create_window('VisionWarden',origin,width=1440,height=900,min_size=(1024,700),
                                hidden=args.smoke_test,confirm_close=not args.smoke_test,js_api=window_api,localization=WINDOW_TEXTS)
    window_api._window=window
    report={'ui_loaded':False,'version':app.version}
    def validate():
        try:
            from urllib.request import Request,urlopen
            with urlopen(Request(origin+'/api/session',method='POST',headers={'X-VisionWarden-Bootstrap':'1'})) as response:
                token=json.load(response)['session_token']
            def get(path):
                with urlopen(Request(origin+path,headers={'X-VisionWarden-Session':token})) as response:return json.load(response)
            def wait_js(expression):
                deadline=time.monotonic()+25
                while time.monotonic()<deadline:
                    if window.evaluate_js(expression):return
                    time.sleep(.1)
                raise RuntimeError('No se completó la validación de interfaz')
            initial=get('/api/setup/status')
            report['phase']='oauth_dependencies'
            google=get('/api/mail/google/status')
            assert google['client_configured'] and google['status']=='NOT_CONFIGURED'
            from backend import gmail_oauth
            import secrets
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2.credentials import Credentials
            oauth_state=secrets.token_urlsafe(32)
            redirect_uri='http://127.0.0.1:49152/'
            flow=gmail_oauth._flow(oauth_state,redirect_uri)
            gmail_oauth._authorization_url(flow,oauth_state,redirect_uri)
            # Construct locally only: no Google request, browser or user token.
            with AuthorizedSession(Credentials(None)):
                pass
            report.update(google_client_configured=True,oauth_pkce_flow_constructed=True,
                          oauth_transport_imported=True,oauth_network_used=False)
            del flow,oauth_state
            report['phase']='initial_setup'
            report['initial_setup_required']=initial['required']
            if initial['required']:
                wait_js("document.body.innerText.includes('Conectá el correo de las alertas') && document.querySelector('.mail-sender-section')!==null")
                width=window.evaluate_js("document.querySelector('.setup-content').getBoundingClientRect().width")
                report['setup_width']=width
                assert width<=761
                window.evaluate_js("Array.from(document.querySelectorAll('button')).find(b=>b.textContent==='Continuar sin correo').click()")
            wait_js("document.body.innerText.includes('Servicio local conectado')")
            report.update(ui_loaded=True,title=window.evaluate_js('document.title'),live_backend=True,
                          setup_completed=get('/api/setup/status')['completed'])
            assert window.evaluate_js("document.documentElement.lang")=='es-AR'
            assert window.evaluate_js("document.body.innerText.toLocaleLowerCase('es-AR').includes('resumen del sistema') && document.body.innerText.includes('Iniciar monitoreo')")
            report['ui_language']='es-AR'
            report['localized_screens']=['initial_setup','dashboard']
            assert report['setup_completed']
            # Reload the actual React document: the one-time setup must stay closed.
            report['phase']='reload'
            window.evaluate_js("window.__validationBeforeReload=true;location.reload()")
            wait_js("!window.__validationBeforeReload && document.body.innerText.includes('Servicio local conectado') && document.querySelector('.fullscreen-button')!==null")
            assert not window.evaluate_js("Boolean(document.querySelector('.initial-setup'))")
            report['setup_persisted_after_reload']=True
            report['phase']='fullscreen'
            before=str(window.native.FormBorderStyle)
            window.evaluate_js("document.querySelector('.fullscreen-button').click()")
            wait_js("document.querySelector('.fullscreen-button').getAttribute('aria-pressed')==='true'")
            assert window_api.get_window_state()['fullscreen']
            assert str(window.native.FormBorderStyle)=='None'
            report['native_fullscreen_borderless']=True
            window.evaluate_js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
            wait_js("document.querySelector('.fullscreen-button').getAttribute('aria-pressed')==='false'")
            assert not window_api.get_window_state()['fullscreen']
            assert str(window.native.FormBorderStyle)==before
            report['escape_restores_native_border']=True
            report['phase']='maintenance'
            # Sender recovery is contextual; there is no permanent menu entry.
            window.evaluate_js("location.hash='detection-settings'")
            wait_js("Boolean(document.querySelector('.detection-settings-page'))")
            assert not window.evaluate_js("Boolean(document.querySelector('.mail-sender-section'))")
            report['settings_sender_card_removed']=True
            window.evaluate_js("document.querySelector('[aria-controls=\"main-menu\"]').click()")
            wait_js("Boolean(document.querySelector('#main-menu'))")
            assert window.evaluate_js("document.querySelectorAll('#main-menu a').length")==4
            assert not window.evaluate_js("document.querySelector('#main-menu').innerText.includes('Cuenta de correo remitente')")
            assert not window.evaluate_js("Boolean(document.querySelector('#main-menu .menu-item'))")
            window.evaluate_js("document.querySelector('#main-menu [aria-label=\"Cerrar menú\"]').click()")
            report['sender_menu_entry_absent']=True
            assert window.evaluate_js("document.body.innerText.includes('Configuración de detección') && document.body.innerText.includes('Correo electrónico destinatario')")
            report['localized_screens'].append('detection_settings')
            window.evaluate_js("location.hash='camera-settings'")
            wait_js("document.body.innerText.includes('Configuración de cámaras') && document.body.innerText.includes('Tus cámaras')")
            report['localized_screens'].append('camera_settings')
            window.evaluate_js("location.hash='alert-history'")
            wait_js("document.body.innerText.includes('Historial de alertas') && document.body.innerText.toLocaleLowerCase('es-AR').includes('estado físico')")
            report['localized_screens'].append('alert_history')
            assert window.localization['global.quitConfirmation']==WINDOW_TEXTS['global.quitConfirmation']
            report['native_dialogs_spanish']=True
            assert window.evaluate_js('document.documentElement.scrollWidth<=window.innerWidth+1')
            report['layout_without_horizontal_overflow']=True
            report.update(cameras=get('/api/cameras'),monitoring=get('/api/monitor/status')['status'],
                          smtp=get('/api/smtp/settings'),db_exists=(root/'visionwarden.sqlite3').is_file())
            assert report['ui_loaded'] and report['cameras']==[] and report['monitoring']=='STOPPED'
            from backend.runtime import runtime
            report['phase']='models'
            engine,classifier,features,threshold=runtime.model()
            import joblib
            bundle=joblib.load(engine.CLASSIFIER_PATH)
            assert bundle['version']=='v3' and len(features)==170
            assert classifier.n_estimators==500 and abs(threshold-.38)<1e-12
            report.update(model_version=bundle['version'],model_trees=classifier.n_estimators,
                          window_ms=engine.WINDOW_MS,stride_ms=engine.INFERENCE_STRIDE_MS)
            del bundle
            landmarker=engine.create_landmarker()
            try:
                import numpy as np
                image=engine.mp.Image(image_format=engine.mp.ImageFormat.SRGB,data=np.zeros((240,320,3),dtype=np.uint8))
                landmarker.detect_for_video(image,1)
                report.update(model_loaded=True,feature_count=len(features),threshold=threshold,
                              process_width=engine.PROCESS_WIDTH,pose_initialized=True)
                assert engine.PROCESS_WIDTH==960
            finally:landmarker.close()
            report['phase']='complete'
        except Exception as exc:
            report['error']='DESKTOP_VALIDATION_FAILED'
            report['error_type']=type(exc).__name__
        finally:
            if args.report:Path(args.report).write_text(json.dumps(report,indent=2),encoding='utf-8')
            window.destroy()
    if args.smoke_test:
        validation_started=threading.Event()
        def on_loaded():
            if not validation_started.is_set():
                validation_started.set()
                threading.Thread(target=validate,daemon=True).start()
        window.events.loaded += on_loaded
    try:
        webview.start(gui='edgechromium',debug=False,private_mode=True,storage_path=str(root/'webview_cache'))
    except Exception as exc:
        if not args.smoke_test:message('No se pudo abrir la ventana. Instalá Microsoft Edge WebView2 Runtime y volvé a abrir VisionWarden.')
        return 1
    finally:
        server.should_exit=True
        thread.join(timeout=35)
        sock.close()
        if handle:ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))
    return 1 if args.smoke_test and report.get('error') else 0


if __name__=='__main__':
    for name in ('stdin','stdout','stderr'):
        if getattr(sys,name) is None:setattr(sys,name,open(os.devnull,'r' if name=='stdin' else 'w'))
    try:
        result=run()
    except Exception as exc:
        result=1
        if '--smoke-test' in sys.argv:
            if '--report' in sys.argv:
                target=Path(sys.argv[sys.argv.index('--report')+1])
                target.write_text(json.dumps({'error':'DESKTOP_STARTUP_FAILED','error_type':type(exc).__name__}),encoding='utf-8')
        else:
            message('No se pudo iniciar VisionWarden. Revisá los permisos de la carpeta de datos o contactá al soporte.')
    sys.exit(result)
