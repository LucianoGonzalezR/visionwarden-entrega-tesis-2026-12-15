"""Source launcher checks with fake resources: no UI, socket, Vault or user DB."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import abrir_visionwarden as launcher


def assets(folder):
    (folder/'assets').mkdir(parents=True)
    (folder/'index.html').write_text('<html><body>synthetic UI</body></html>')
    return folder


def test_staging_is_preferred_and_broken_staging_never_uses_old_ui(tmp_path,monkeypatch):
    monkeypatch.setattr(launcher,'ROOT',tmp_path)
    old=assets(tmp_path/'dist/windows/VisionWarden/_internal/frontend')
    assert launcher.frontend_directory()==old
    staged=assets(tmp_path/'packaging/.build/stage/frontend')
    assert launcher.frontend_directory()==staged
    (staged/'index.html').unlink()
    with pytest.raises(ValueError,match='interfaz compilada'):
        launcher.frontend_directory()


def test_explicit_frontend_does_not_change_assets(tmp_path):
    folder=assets(tmp_path/'operator-build')
    before=(folder/'index.html').read_bytes()
    assert launcher.frontend_directory(folder)==folder
    assert (folder/'index.html').read_bytes()==before


def test_check_only_does_not_open_profile_backend_browser_or_mutex(tmp_path,monkeypatch):
    folder=assets(tmp_path/'frontend')
    monkeypatch.setattr(launcher.importlib.util,'find_spec',lambda name:object())
    monkeypatch.setattr(launcher,'serve',lambda *a:pytest.fail('No server in check-only'))
    monkeypatch.setattr(launcher,'load_backend',lambda *a:pytest.fail('No backend import in check-only'))
    monkeypatch.setattr(launcher,'configure_environment',lambda *a:pytest.fail('No environment mutation in check-only'))
    monkeypatch.setattr(launcher.socket,'socket',lambda *a:pytest.fail('No socket in check-only'))
    monkeypatch.setattr(launcher.webbrowser,'open',lambda *a:pytest.fail('No browser in check-only'))
    result=launcher.main(['--frontend-dir',str(folder),'--check-only'])
    assert result==dict(frontend=str(folder),dependencies_available=True,backend_started=False,
        camera_connections_started=False,credentials_read=False)


def test_missing_dependency_fails_before_starting_application(tmp_path,monkeypatch):
    folder=assets(tmp_path/'frontend')
    monkeypatch.setattr(launcher.importlib.util,'find_spec',lambda name:None if name=='google_auth_oauthlib' else object())
    with pytest.raises(RuntimeError,match='google_auth_oauthlib'):
        launcher.check_requirements(folder)


def test_environment_uses_normal_desktop_credentials_and_installed_data(monkeypatch):
    tracked=('VISIONWARDEN_DESKTOP','VISIONWARDEN_DATA_DIR','VISIONWARDEN_VALIDATION_PROFILE',
        'VISIONWARDEN_UI_ORIGIN','VISIONWARDEN_LOG_MODE','VISIONWARDEN_PROCESS_WIDTH')
    for name in tracked:monkeypatch.setenv(name,launcher.os.environ.get(name,''))
    monkeypatch.setenv('VISIONWARDEN_DATA_DIR','synthetic-validation-folder')
    monkeypatch.setenv('VISIONWARDEN_VALIDATION_PROFILE','a'*32)
    monkeypatch.setenv('LOCALAPPDATA','synthetic-installed-data')
    launcher.configure_environment('http://127.0.0.1:45678')
    assert launcher.os.environ['VISIONWARDEN_DESKTOP']=='1'
    assert 'VISIONWARDEN_DATA_DIR' not in launcher.os.environ
    assert 'VISIONWARDEN_VALIDATION_PROFILE' not in launcher.os.environ
    assert launcher.os.environ['LOCALAPPDATA']=='synthetic-installed-data'
    assert launcher.os.environ['VISIONWARDEN_UI_ORIGIN']=='http://127.0.0.1:45678'
    assert launcher.os.environ['VISIONWARDEN_LOG_MODE']=='normal'
    assert launcher.os.environ['VISIONWARDEN_PROCESS_WIDTH']=='960'


def test_loading_backend_only_selects_static_resources_without_seeding_or_cloning(tmp_path,monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_FRONTEND_DIR','previous-ui')
    folder=assets(tmp_path/'frontend')
    original_data=tmp_path/'original.sqlite3'
    original_data.write_bytes(b'synthetic-user-data')
    paths=SimpleNamespace(RESOURCE_ROOT=Path('previous-resources'),data_root=lambda:original_data.parent)
    app=object()
    calls=[]
    def import_module(name):
        calls.append(name)
        if name=='backend.app_paths':return paths
        if name=='backend.api':return SimpleNamespace(app=app)
        pytest.fail('Unexpected backend, camera or credential import')
    monkeypatch.setattr(launcher.importlib,'import_module',import_module)
    assert launcher.load_backend(folder) is app
    assert calls==['backend.app_paths','backend.api']
    assert paths.RESOURCE_ROOT==Path('previous-resources')
    assert launcher.os.environ['VISIONWARDEN_FRONTEND_DIR']==str(folder)
    assert original_data.read_bytes()==b'synthetic-user-data'


def test_local_compiled_frontend_is_selected_without_a_packaging_step(tmp_path,monkeypatch):
    monkeypatch.setattr(launcher,'ROOT',tmp_path)
    current=assets(tmp_path/'frontend/dist')
    assets(tmp_path/'packaging/.build/stage/frontend')
    assert launcher.frontend_directory()==current


class Function:
    def __init__(self,callback):self.callback=callback
    def __call__(self,*args):return self.callback(*args)


def kernel(handle=123,error=0):
    calls=[]
    api=SimpleNamespace(
        CreateMutexW=Function(lambda *args:calls.append(('create',args)) or handle),
        GetLastError=lambda:error,
        CloseHandle=Function(lambda value:calls.append(('close',value.value)) or True))
    return api,calls


def test_mutex_matches_installed_app_and_preserves_64_bit_handle():
    handle=(1<<44)+123
    api,calls=kernel(handle=handle)
    mutex=launcher.DesktopMutex(api)
    mutex.acquire()
    assert calls[0]==('create',(None,False,'Local\\VisionWardenDesktop'))
    assert mutex.handle==handle
    mutex.close();mutex.close()
    assert calls[-1]==('close',handle) and len(calls)==2


def test_mutex_duplicate_closes_only_new_handle_and_does_not_activate_old_exe():
    api,calls=kernel(error=183)
    mutex=launcher.DesktopMutex(api)
    with pytest.raises(RuntimeError,match='ya está abierto'):
        mutex.acquire()
    assert calls[-1]==('close',123) and mutex.handle is None


def test_mutex_creation_failure_is_clear():
    api,calls=kernel(handle=0,error=5)
    with pytest.raises(RuntimeError,match='reservar'):
        launcher.DesktopMutex(api).acquire()
    assert len(calls)==1


def fake_server(monkeypatch,*,started=True,interrupt=False,bind_error=False):
    events=[]
    class Mutex:
        def acquire(self):events.append(('mutex_acquire',))
        def close(self):events.append(('mutex_close',))
    monkeypatch.setattr(launcher,'DesktopMutex',Mutex)
    class Socket:
        def setsockopt(self,*a):pass
        def bind(self,address):
            events.append(('bind',address))
            if bind_error:raise OSError('synthetic bind error')
        def listen(self,size):pass
        def setblocking(self,value):pass
        def getsockname(self):return ('127.0.0.1',45678)
        def close(self):events.append(('socket_close',))
    sock=Socket()
    monkeypatch.setattr(launcher.socket,'socket',lambda *args:sock)
    monkeypatch.setattr(launcher,'configure_environment',lambda origin:events.append(('environment',origin)))
    app=object()
    monkeypatch.setattr(launcher,'load_backend',lambda folder:events.append(('backend',folder)) or app)
    server=SimpleNamespace(started=False,should_exit=False)
    def run(**kwargs):
        assert kwargs['sockets']==[sock]
        server.started=started
        events.append(('server_run',))
    server.run=run
    config=[]
    uvicorn=SimpleNamespace(Config=lambda *a,**k:config.append((a,k)) or object(),Server=lambda value:server)
    mail=SimpleNamespace(request_setup=lambda:events.append(('mail_setup_requested',)))
    monkeypatch.setattr(launcher.importlib,'import_module',lambda name:uvicorn if name=='uvicorn' else mail if name=='backend.mail_sender' else pytest.fail('Unexpected module'))
    class Thread:
        alive=False
        def __init__(self,target,kwargs,name,daemon):self.target,self.kwargs=target,kwargs
        def start(self):
            self.target(**self.kwargs)
            self.alive=interrupt
        def is_alive(self):return self.alive
        def join(self,timeout=None):
            events.append(('join',timeout))
            if interrupt and timeout==.3:
                self.alive=False
                raise KeyboardInterrupt()
    monkeypatch.setattr(launcher.threading,'Thread',Thread)
    def browser(origin):
        assert server.started
        events.append(('browser',origin))
    monkeypatch.setattr(launcher.webbrowser,'open',browser)
    return events,server,config,app


def test_server_uses_dynamic_loopback_and_opens_browser_only_after_ready(tmp_path,monkeypatch):
    events,server,config,app=fake_server(monkeypatch)
    launcher.serve(tmp_path)
    assert events[0]==('mutex_acquire',)
    assert ('bind',('127.0.0.1',0)) in events
    assert ('environment','http://127.0.0.1:45678') in events
    assert config[0][0]==(app,)
    assert config[0][1]['host']=='127.0.0.1' and config[0][1]['port']==45678
    assert events.index(('server_run',))<events.index(('browser','http://127.0.0.1:45678'))
    assert ('mail_setup_requested',) not in events
    assert server.should_exit is True
    assert events[-2:]==[('socket_close',),('mutex_close',)]


def test_requested_mail_assistant_is_in_memory_and_prepared_before_startup(tmp_path,monkeypatch):
    events,server,_,_=fake_server(monkeypatch)
    launcher.serve(tmp_path,configure_mail=True)
    assert events.index(('backend',tmp_path))<events.index(('mail_setup_requested',))
    assert events.index(('mail_setup_requested',))<events.index(('server_run',))
    assert server.should_exit and events[-2:]==[('socket_close',),('mutex_close',)]


def test_configure_mail_flag_reaches_launcher_but_check_only_remains_read_only(tmp_path,monkeypatch):
    folder=assets(tmp_path/'frontend');calls=[]
    monkeypatch.setattr(launcher.importlib.util,'find_spec',lambda name:object())
    monkeypatch.setattr(launcher,'serve',lambda frontend,*,configure_mail=False:calls.append((frontend,configure_mail)))
    launcher.main(['--frontend-dir',str(folder),'--configure-mail','--check-only'])
    assert calls==[]
    launcher.main(['--frontend-dir',str(folder),'--configure-mail'])
    assert calls==[(folder,True)]


def test_ctrl_c_closes_server_socket_and_single_instance_guard(tmp_path,monkeypatch):
    events,server,_,_=fake_server(monkeypatch,interrupt=True)
    launcher.serve(tmp_path)
    assert server.should_exit is True and ('join',40) in events
    assert events[-2:]==[('socket_close',),('mutex_close',)]


def test_server_start_failure_never_opens_browser_and_releases_resources(tmp_path,monkeypatch):
    events,server,_,_=fake_server(monkeypatch,started=False)
    with pytest.raises(RuntimeError,match='servicio local'):
        launcher.serve(tmp_path)
    assert not any(event[0]=='browser' for event in events)
    assert server.should_exit is True
    assert events[-2:]==[('socket_close',),('mutex_close',)]


def test_bind_failure_still_releases_mutex_and_socket(tmp_path,monkeypatch):
    events,_,_,_=fake_server(monkeypatch,bind_error=True)
    with pytest.raises(OSError,match='synthetic bind'):
        launcher.serve(tmp_path)
    assert events[-2:]==[('socket_close',),('mutex_close',)]
    assert not any(event[0]=='backend' for event in events)


def test_duplicate_instance_is_refused_before_any_network_or_backend(monkeypatch,tmp_path):
    class Busy:
        def acquire(self):raise RuntimeError('VisionWarden ya está abierto')
    monkeypatch.setattr(launcher,'DesktopMutex',Busy)
    monkeypatch.setattr(launcher.socket,'socket',lambda *a:pytest.fail('No socket while installed app is open'))
    monkeypatch.setattr(launcher,'load_backend',lambda *a:pytest.fail('No backend while installed app is open'))
    with pytest.raises(RuntimeError,match='ya está abierto'):
        launcher.serve(tmp_path)
