import importlib.util
import json
from pathlib import Path
import pytest
from backend import database as db
from backend.app_paths import data_root,credential_service

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('release_helpers',ROOT/'packaging/release_helpers.py')
helpers=importlib.util.module_from_spec(spec);spec.loader.exec_module(helpers)


def desktop_client():
    return {'installed':{'client_id':'synthetic.apps.googleusercontent.com',
        'client_secret':'synthetic-public-desktop-identity','project_id':'synthetic-project',
        'auth_uri':'https://accounts.google.com/o/oauth2/v2/auth',
        'token_uri':'https://oauth2.googleapis.com/token',
        'redirect_uris':['http://localhost']}}


def test_release_allows_public_desktop_client_but_never_user_authorization(tmp_path):
    client=tmp_path/'backend/assets/google-desktop-client.json'
    client.parent.mkdir(parents=True)
    config=desktop_client()
    client.write_text(json.dumps(config),encoding='utf-8')
    assert helpers.audit(tmp_path)[0]['path']=='backend/assets/google-desktop-client.json'
    for field in ('refresh_token','access_token','token','account','password'):
        for location in (config,config['installed']):
            location[field]='synthetic-private-data'
            client.write_text(json.dumps(config),encoding='utf-8')
            with pytest.raises(RuntimeError):helpers.audit(tmp_path)
            del location[field]


@pytest.mark.parametrize('field,value',[
    ('auth_uri','https://other.example.org/oauth'),
    ('token_uri','https://other.example.org/token'),
    ('redirect_uris',['https://other.example.org/callback']),
    ('client_id','unrecognized-client'),
])
def test_release_rejects_untrusted_desktop_client_endpoints(tmp_path,field,value):
    client=tmp_path/'google-desktop-client.json'
    config=desktop_client();config['installed'][field]=value
    client.write_text(json.dumps(config),encoding='utf-8')
    with pytest.raises(RuntimeError):helpers.check_google_desktop_client(client)


def test_release_rejects_private_and_research_files(tmp_path):
    for name in ('.env','fallguard.sqlite3','credentials.json','client_secrets.json','events.csv'):
        file=tmp_path/name;file.write_text('synthetic')
        with pytest.raises(RuntimeError):helpers.audit(tmp_path)
        file.unlink()
    (tmp_path/'dataset_fallguard_ml').mkdir()
    (tmp_path/'dataset_fallguard_ml/data.json').write_text('{}')
    with pytest.raises(RuntimeError):helpers.audit(tmp_path)


def test_release_audit_hashes_inputs_and_rejects_extra_models(tmp_path):
    (tmp_path/'index.html').write_text('app')
    output=helpers.audit(tmp_path)
    assert len(output)==1 and len(output[0]['sha256'])==64
    (tmp_path/'unreviewed.joblib').write_bytes(b'model')
    with pytest.raises(RuntimeError):helpers.audit(tmp_path)


def test_runtime_default_and_release_model_are_the_same_selected_v3(tmp_path):
    import importlib
    import joblib
    engine=importlib.import_module('main_fallguard_v2_multipersona_visual')
    relative=engine.CLASSIFIER_PATH.relative_to(ROOT).as_posix()
    assert relative in helpers.MODELS
    bundle=joblib.load(engine.CLASSIFIER_PATH)
    classifier,features,threshold=engine.load_classifier()
    assert bundle['version']=='v3'
    assert features==bundle['feature_columns'] and len(features)==170
    assert threshold==bundle['threshold'] and classifier.n_estimators==500
    selected=tmp_path/relative
    selected.parent.mkdir(parents=True)
    selected.write_bytes(b'synthetic-model-content')
    assert helpers.audit(tmp_path)[0]['path']==relative
    previous=tmp_path/'modelos_fallguard/rf_v2_20261006_115336/modelo_random_forest_v2.joblib'
    previous.parent.mkdir(parents=True)
    previous.write_bytes(b'synthetic-old-model-content')
    with pytest.raises(RuntimeError,match='lista de distribución'):
        helpers.audit(tmp_path)


def test_release_model_removes_research_metadata_and_keeps_predictions(tmp_path):
    import importlib
    import joblib
    import numpy as np
    import pandas as pd
    engine=importlib.import_module('main_fallguard_v2_multipersona_visual')
    source=engine.CLASSIFIER_PATH
    before=helpers.digest(source)
    original=joblib.load(source)
    output=tmp_path/'runtime.joblib'
    helpers.export_runtime_model(source,output)
    runtime=joblib.load(output)
    assert set(runtime)=={'model','feature_columns','threshold','version','random_state','window_ms','stride_ms'}
    assert not {'training_sources','training_manifest','note'}.intersection(runtime)
    assert runtime['feature_columns']==original['feature_columns']
    assert runtime['threshold']==original['threshold']
    examples=pd.DataFrame([np.zeros(170),np.ones(170),np.linspace(-1,1,170)],columns=runtime['feature_columns'])
    np.testing.assert_allclose(original['model'].predict_proba(examples),runtime['model'].predict_proba(examples),rtol=1e-12,atol=1e-12)
    assert helpers.digest(source)==before


def test_desktop_first_launch_is_empty_and_has_its_own_sender_mode(monkeypatch):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1')
    db.init_db()
    assert db.list_cameras()==[]
    with db.connection() as con:
        assert con.execute('SELECT mode FROM smtp_settings').fetchone()[0]=='DISABLED'
    assert credential_service('RTSP')=='VisionWarden.RTSP.Desktop'
    assert credential_service('SMTP')=='VisionWarden.SMTP.Desktop'


def test_desktop_data_root_is_per_user_and_not_installation(monkeypatch,tmp_path):
    monkeypatch.setenv('VISIONWARDEN_DESKTOP','1');monkeypatch.setenv('LOCALAPPDATA',str(tmp_path))
    monkeypatch.delenv('VISIONWARDEN_DATA_DIR',raising=False)
    assert data_root()==tmp_path/'VisionWarden'
    assert not data_root().is_relative_to(ROOT/'dist')


def test_native_window_bridge_is_idempotent_and_exposes_only_window_controls():
    from desktop import DesktopWindow
    from types import SimpleNamespace
    bridge=DesktopWindow()
    calls=[]
    native=SimpleNamespace(is_fullscreen=False)
    def toggle():
        calls.append(True)
        native.is_fullscreen=not native.is_fullscreen
    bridge._window=SimpleNamespace(native=native,toggle_fullscreen=toggle)
    assert bridge.set_fullscreen(True)=={'fullscreen':True}
    assert bridge.set_fullscreen(True)=={'fullscreen':True}
    assert len(calls)==1
    assert bridge.set_fullscreen(False)=={'fullscreen':False}
    with pytest.raises(ValueError):bridge.set_fullscreen('true')
    assert len(calls)==2
    assert {name for name in dir(bridge) if not name.startswith('_')}=={'get_window_state','set_fullscreen'}
