"""Synthetic live-launcher checks: no physical camera, browser, vault or mail."""
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from investigacion import validar_modelo_en_vivo as live
REFERENCE='camera/'+'a'*32+'/'+'b'*32
PROFILE='c'*32


def source_database(path):
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE cameras(id INTEGER PRIMARY KEY,name TEXT,location TEXT,source_url TEXT,enabled INTEGER,position INTEGER,connection_json TEXT,credential_ref TEXT)')
        con.execute('INSERT INTO cameras VALUES (7,?,?,?,?,?,?,?)',
            ('Synthetic camera','Test room','env:VISIONWARDEN_RTSP_URL',1,1,
             json.dumps({'url':'rtsp://synthetic.invalid:554/live','username':'synthetic-user'}),REFERENCE))
        con.execute('INSERT INTO cameras VALUES (11,?,?,?,?,?,?,?)',
            ('Disabled synthetic camera','','env:VISIONWARDEN_RTSP_URL',0,2,None,None))
        con.execute('CREATE TABLE fall_events(id INTEGER PRIMARY KEY,description TEXT)')
        con.execute("INSERT INTO fall_events VALUES (99,'historical-event-not-to-copy')")
        con.execute('CREATE TABLE app_settings(id INTEGER PRIMARY KEY,notification_email TEXT)')
        con.execute("INSERT INTO app_settings VALUES (1,'recipient@example.invalid')")
        con.execute('CREATE TABLE smtp_settings(id INTEGER PRIMARY KEY,credential_ref TEXT)')
        con.execute("INSERT INTO smtp_settings VALUES (1,'smtp/source-credential-not-to-copy')")
    return path


@pytest.fixture
def prepared(tmp_path,monkeypatch):
    from investigacion import entrenar_modelo_visionwarden_v3 as training
    source=source_database(tmp_path/'installed.sqlite3')
    source_digest=hashlib.sha256(source.read_bytes()).hexdigest()
    frontend=tmp_path/'compiled'
    (frontend/'assets').mkdir(parents=True)
    (frontend/'index.html').write_text('<html><body>Compiled synthetic UI</body></html>',encoding='utf-8')
    (frontend/'assets/app.js').write_text('/* synthetic asset */',encoding='utf-8')
    model=tmp_path/'synthetic-v3.joblib'
    model.write_bytes(b'synthetic-bundle-bytes')
    monkeypatch.setattr(live,'MODELS',{'v2':model,'v3':model})
    monkeypatch.setattr(training,'load_bundle',lambda path:{'threshold':.38})
    summary,cameras=live.prepare_profile(model='v3',source=source,frontend=frontend,
        output_root=tmp_path/'profiles')
    assert hashlib.sha256(source.read_bytes()).hexdigest()==source_digest
    return summary,cameras,source,frontend


def test_prepare_preserves_source_database_and_copies_only_safe_camera_configuration(prepared):
    summary,cameras,source,frontend=prepared
    before=source.read_bytes()
    repeated=live.read_camera_config(source)
    assert source.read_bytes()==before
    assert [row['id'] for row in cameras]==[7,11]
    assert cameras==repeated
    assert cameras[0]['credential_ref']==REFERENCE
    assert cameras[0]['source_url']=='configured:rtsp'
    assert cameras[1]['source_url']=='' and cameras[1]['credential_ref'] is None
    assert 'historical-event-not-to-copy' not in json.dumps(summary)
    assert 'recipient@example.invalid' not in json.dumps(summary)
    assert 'credential_ref' not in json.dumps(summary)
    assert summary['source_database_read_only'] is True
    assert summary['email_blocked'] is True and summary['installed_app_changed'] is False
    assert summary['model']=='v3' and summary['threshold']==.38
    assert summary['model_sha256']==hashlib.sha256(Path(summary['model_path']).read_bytes()).hexdigest()
    assert Path(summary['resources'],'frontend/assets/app.js').is_file()
    html=Path(summary['resources'],'frontend/index.html').read_text(encoding='utf-8')
    assert 'PRUEBA V3' in html and 'CORREO DESACTIVADO' in html
    assert 'PRUEBA' not in (frontend/'index.html').read_text(encoding='utf-8')


def test_seed_copies_cameras_to_fresh_sqlite_without_history_sender_or_recipient(prepared,monkeypatch):
    from backend import database as db
    summary,cameras,source,_=prepared
    before=source.read_bytes()
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    monkeypatch.setattr(db,'DB_FILE',Path(summary['database']))
    live.seed_database(db,summary,cameras)
    with sqlite3.connect(summary['database']) as con:
        assert con.execute('SELECT id,credential_ref FROM cameras ORDER BY id').fetchall()==[(7,REFERENCE),(11,None)]
        assert con.execute('SELECT COUNT(*) FROM fall_events').fetchone()[0]==0
        assert con.execute('SELECT notification_email FROM app_settings').fetchone()[0] is None
        assert con.execute('SELECT mode,credential_ref,host,username,sender_email FROM smtp_settings').fetchone()==('DISABLED',None,'','','')
        assert con.execute("SELECT value FROM operational_state WHERE key='initial_setup_completed'").fetchone()[0]=='1'
        assert con.execute('SELECT COUNT(*) FROM credential_cleanup').fetchone()[0]==0
        assert con.execute('SELECT COUNT(*) FROM smtp_credential_cleanup').fetchone()[0]==0
    assert source.read_bytes()==before
    with pytest.raises(ValueError,match='nueva'):
        live.seed_database(db,summary,cameras)


def test_seed_refuses_the_installed_database(prepared,monkeypatch):
    from backend import database as db
    summary,cameras,source,_=prepared
    before=source.read_bytes()
    monkeypatch.setattr(db,'DB_FILE',source)
    with pytest.raises(ValueError,match='propia base'):
        live.seed_database(db,summary,cameras)
    assert source.read_bytes()==before


def test_enabled_legacy_or_authenticated_urls_are_rejected(tmp_path):
    source=source_database(tmp_path/'installed.sqlite3')
    with sqlite3.connect(source) as con:
        con.execute('UPDATE cameras SET connection_json=NULL WHERE id=7')
    with pytest.raises(ValueError,match='estructurada'):
        live.read_camera_config(source)
    with sqlite3.connect(source) as con:
        con.execute('UPDATE cameras SET connection_json=? WHERE id=7',
            (json.dumps({'url':'rtsp://synthetic-user:synthetic-password@synthetic.invalid/live'}),))
    with pytest.raises(ValueError,match='prueba aislada'):
        live.read_camera_config(source)


def test_environment_uses_isolated_profile_and_explicit_origin(prepared,monkeypatch):
    summary,_,_,_=prepared
    names=('VISIONWARDEN_DESKTOP','VISIONWARDEN_DATA_DIR','VISIONWARDEN_VALIDATION_PROFILE',
        'VISIONWARDEN_UI_ORIGIN','VISIONWARDEN_LOG_MODE','VISIONWARDEN_PROCESS_WIDTH')
    # Track originally absent variables too: configure_environment writes them
    # directly, so deleting a missing key would not register teardown cleanup.
    for name in names:monkeypatch.setenv(name,live.os.environ.get(name,''))
    live.configure_environment(summary,origin='http://127.0.0.1:45678',diagnostic=True)
    assert live.os.environ['VISIONWARDEN_DESKTOP']=='1'
    assert live.os.environ['VISIONWARDEN_DATA_DIR']==summary['folder']
    assert live.os.environ['VISIONWARDEN_VALIDATION_PROFILE']==summary['profile']
    assert live.os.environ['VISIONWARDEN_UI_ORIGIN']=='http://127.0.0.1:45678'
    assert live.os.environ['VISIONWARDEN_LOG_MODE']=='diagnostic'
    assert live.os.environ['VISIONWARDEN_PROCESS_WIDTH']=='960'
    with pytest.raises(ValueError,match='Perfil'):
        live.configure_environment(dict(summary,profile='invalid'),origin='http://127.0.0.1:45678')


def synthetic_credentials():
    calls=[]
    original_service='VisionWarden.RTSP.Desktop'
    service=original_service+'.'+PROFILE
    other='camera/'+'d'*32+'/'+'e'*32
    secrets={original_service+'/'+REFERENCE:'synthetic-original-secret',
             original_service+'/'+other:'synthetic-unrelated-secret'}
    class Vault:
        def get_password(self,target,username):
            calls.append(('get',target))
            return secrets.get(target)
    credentials=SimpleNamespace(SERVICE=service,CredentialError=RuntimeError)
    credentials._backend=lambda:Vault()
    credentials.get_password=lambda reference:credentials._backend().get_password(credentials.SERVICE+'/'+str(reference),'rtsp')
    def set_password(reference,password):
        calls.append(('set',credentials.SERVICE+'/'+reference))
        secrets[credentials.SERVICE+'/'+reference]=password
    def delete_password(reference):
        calls.append(('delete',credentials.SERVICE+'/'+reference))
        secrets.pop(credentials.SERVICE+'/'+reference,None)
    credentials.set_password=set_password
    credentials.delete_password=delete_password
    credentials.list_references=lambda:[]
    return credentials,secrets,calls,other


def test_rtsp_bridge_reads_allowed_original_reference_but_never_mutates_original_scope():
    credentials,secrets,calls,other=synthetic_credentials()
    source_target='VisionWarden.RTSP.Desktop/'+REFERENCE
    original=secrets[source_target]
    setters=credentials.set_password,credentials.delete_password,credentials.list_references
    live.install_camera_bridge(credentials,PROFILE,[REFERENCE])
    assert credentials.get_password(REFERENCE)==original
    assert credentials.get_password(other) is None
    assert ('get','VisionWarden.RTSP.Desktop/'+other) not in calls
    credentials.set_password(REFERENCE,'synthetic-local-secret')
    assert credentials.get_password(REFERENCE)=='synthetic-local-secret'
    credentials.delete_password(REFERENCE)
    assert secrets[source_target]==original
    assert all('.Desktop.'+PROFILE+'/' in target for action,target in calls if action!='get')
    assert (credentials.set_password,credentials.delete_password,credentials.list_references)==setters


def test_rtsp_bridge_requires_a_distinct_valid_namespace():
    credentials,_,_,_=synthetic_credentials()
    credentials.SERVICE='VisionWarden.RTSP.Desktop'
    with pytest.raises(ValueError,match='perfil aislado'):
        live.install_camera_bridge(credentials,PROFILE,[REFERENCE])


def test_rtsp_bridge_stops_before_any_read_if_namespace_changes():
    credentials,_,calls,_=synthetic_credentials()
    live.install_camera_bridge(credentials,PROFILE,[REFERENCE])
    credentials.SERVICE='VisionWarden.RTSP.Desktop'
    with pytest.raises(ValueError,match='perfil RTSP'):
        credentials.get_password(REFERENCE)
    assert calls==[]


def test_selected_camera_ids_only_change_the_test_copy(prepared,tmp_path):
    summary,_,source,frontend=prepared
    before=source.read_bytes()
    with sqlite3.connect(source) as con:
        con.execute('UPDATE cameras SET enabled=1 WHERE id=11')
        con.execute('UPDATE cameras SET connection_json=? WHERE id=11',
            (json.dumps({'url':'rtsp://second.invalid/live','username':''}),))
    before=source.read_bytes()
    selected,cameras=live.prepare_profile(source=source,frontend=frontend,
        output_root=tmp_path/'selected',camera_ids=[7])
    assert {row['id']:row['enabled'] for row in cameras}=={7:1,11:0}
    assert source.read_bytes()==before
    with pytest.raises(ValueError,match='IDs'):
        live.prepare_profile(source=source,frontend=frontend,output_root=tmp_path/'invalid',camera_ids=[999])


@pytest.mark.parametrize('config',[
    {'url':'rtsp://synthetic.invalid/live?token=synthetic-secret'},
    {'url':'rtsp://synthetic.invalid/live','password':'synthetic-secret'},
])
def test_secrets_cannot_be_copied_from_connection_json(tmp_path,config):
    source=source_database(tmp_path/'installed.sqlite3')
    with sqlite3.connect(source) as con:
        con.execute('UPDATE cameras SET connection_json=? WHERE id=7',(json.dumps(config),))
    with pytest.raises(ValueError):live.read_camera_config(source)


def test_model_changed_after_preparation_is_rejected_before_configuring_backend(prepared):
    summary,cameras,_,_=prepared
    Path(summary['model_path']).write_bytes(b'changed-model')
    with pytest.raises(ValueError,match='modelo cambió'):
        live.configure_backend(summary,cameras)


def test_all_email_entry_points_are_blocked_before_delivery():
    sent=[]
    notifications=SimpleNamespace(notify_event_async=lambda *a:sent.append(a),
        send_email=lambda *a,**k:sent.append(a),send_test_email=lambda *a,**k:sent.append(a))
    live.block_email(notifications)
    assert notifications.notify_event_async({'id':1}) is False
    with pytest.raises(RuntimeError,match='desactivado'):
        notifications.send_email(destination='synthetic@example.invalid',subject='test',body='test')
    with pytest.raises(RuntimeError,match='desactivado'):
        notifications.send_test_email()
    assert sent==[]


def test_prepare_only_never_configures_api_camera_or_browser(prepared,monkeypatch,tmp_path):
    summary,cameras,_,_=prepared
    seeded=[]
    monkeypatch.setattr(live,'prepare_profile',lambda **kwargs:(summary,cameras))
    monkeypatch.setattr(live,'seed_database',lambda *args:seeded.append(args))
    monkeypatch.setattr(live,'configure_backend',lambda *a:pytest.fail('No API/camera configuration in prepare-only'))
    monkeypatch.setattr(live,'serve',lambda *a,**k:pytest.fail('No listening server in prepare-only'))
    monkeypatch.setattr(live.webbrowser,'open',lambda *a:pytest.fail('No browser in prepare-only'))
    # Track environment mutations for cleanup after the isolated preparation.
    for name in ('VISIONWARDEN_DESKTOP','VISIONWARDEN_DATA_DIR','VISIONWARDEN_VALIDATION_PROFILE',
                 'VISIONWARDEN_UI_ORIGIN','VISIONWARDEN_LOG_MODE','VISIONWARDEN_PROCESS_WIDTH'):
        monkeypatch.setenv(name,live.os.environ.get(name,''))
    result=live.main(['--prepare-only'])
    assert result==summary and len(seeded)==1


def test_server_binds_only_dynamic_loopback_and_shuts_down_cleanly(prepared,monkeypatch):
    summary,cameras,_,_=prepared
    operations=[]
    opened=[]
    class Socket:
        def setsockopt(self,*args):pass
        def bind(self,address):operations.append(('bind',address))
        def listen(self,size):operations.append(('listen',size))
        def setblocking(self,value):pass
        def getsockname(self):return ('127.0.0.1',45678)
        def close(self):operations.append(('close',))
    sock=Socket()
    monkeypatch.setattr(live.socket,'socket',lambda *args:sock)
    configured=[]
    monkeypatch.setattr(live,'configure_environment',lambda value,**kwargs:configured.append(kwargs))
    app=object()
    monkeypatch.setattr(live,'configure_backend',lambda *args:app)
    class Server:
        started=False
        should_exit=False
        def run(self,**kwargs):
            assert kwargs['sockets']==[sock]
            self.started=True
    server=Server()
    configs=[]
    def config(*args,**kwargs):
        configs.append((args,kwargs))
        return object()
    monkeypatch.setitem(sys.modules,'uvicorn',SimpleNamespace(Config=config,Server=lambda value:server))
    class Thread:
        def __init__(self,target,kwargs,daemon):self.target,self.kwargs=target,kwargs
        def start(self):self.target(**self.kwargs)
        def is_alive(self):return False
        def join(self,timeout=None):pass
    monkeypatch.setattr(live.threading,'Thread',Thread)
    monkeypatch.setattr(live.webbrowser,'open',opened.append)
    live.serve(summary,cameras,diagnostic=True)
    assert operations[0]==('bind',('127.0.0.1',0))
    assert configured==[dict(origin='http://127.0.0.1:45678',diagnostic=True)]
    assert configs[0][0]==(app,) and configs[0][1]['host']=='127.0.0.1'
    assert opened==['http://127.0.0.1:45678']
    assert server.should_exit is True and operations[-1]==('close',)


def test_frontend_selection_requires_local_compiled_assets(tmp_path,monkeypatch):
    monkeypatch.setattr(live,'ROOT',tmp_path)
    with pytest.raises(ValueError,match='interfaz compilada'):
        live.compiled_frontend()
    frontend=tmp_path/'packaging/.build/stage/frontend'
    (frontend/'assets').mkdir(parents=True)
    (frontend/'index.html').write_text('<body></body>')
    assert live.compiled_frontend()==frontend
