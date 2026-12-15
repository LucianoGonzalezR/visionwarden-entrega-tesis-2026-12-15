"""Explicit application inputs and repeatable release audit (no directory sweep)."""
import hashlib
import json
import math
import re
from pathlib import Path
import shutil

ROOT=Path(__file__).resolve().parents[1]
STAGE=ROOT/'packaging/.build/stage'
BACKEND=('__init__.py','api.py','app_paths.py','database.py','camera_connections.py',
         'camera_credentials.py','camera_service.py','capture.py','notifications.py',
         'operation_gate.py','operational_logs.py','operational_reset.py','event_retention.py',
         'rtsp_probe.py','runtime.py','runtime_logging.py','session_security.py','smtp_settings.py',
         'gmail_oauth.py','mail_sender.py','compatibilidad_datos.py')
MODELS=('models/pose_landmarker_full.task','models/random_forest_v3.joblib')
FORBIDDEN={'.env','credentials.json','client_secrets.json','visionwarden.sqlite3','node_modules','backups',
           'dataset_visionwarden_ml','dataset_visionwarden_raw','dataset_real_visionwarden','logs_visionwarden_realtime',
           'data_visionwarden','tests','evaluaciones_visionwarden','resultados_upfall','dataset_real_visionwarden_v3'}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export_runtime_model(source,destination):
    """Retain the tested classifier/threshold without research provenance paths."""
    import joblib
    bundle=joblib.load(source)
    required={'model','feature_columns','threshold'}
    if not isinstance(bundle,dict) or not required.issubset(bundle):
        raise RuntimeError('El modelo no tiene un bundle de runtime válido')
    if len(bundle['feature_columns'])!=170:
        raise RuntimeError('El modelo de distribución debe tener 170 features')
    threshold=float(bundle['threshold'])
    if not math.isfinite(threshold) or not 0 < threshold < 1:
        raise RuntimeError('Umbral de distribución inválido')
    if not callable(getattr(bundle['model'],'predict_proba',None)):
        raise RuntimeError('Clasificador de distribución inválido')
    fields=('model','feature_columns','threshold','version','random_state','window_ms','stride_ms')
    runtime_bundle={name:bundle[name] for name in fields if name in bundle}
    joblib.dump(runtime_bundle,destination)


def check_google_desktop_client(path):
    """A Desktop OAuth client is public app identity, never a user authorization."""
    config=json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(config,dict):raise RuntimeError('Recurso de cliente Google Desktop inválido')
    fields={'client_id','client_secret','project_id','auth_uri','token_uri','redirect_uris'}
    installed=config.get('installed') if isinstance(config,dict) else None
    if (set(config)!={'installed'} or not isinstance(installed,dict) or set(installed)-fields or
        not re.fullmatch(r'[A-Za-z0-9._-]+\.apps\.googleusercontent\.com',installed.get('client_id','')) or
        not isinstance(installed.get('client_secret'),str) or not installed['client_secret'] or
        installed.get('auth_uri') not in {'https://accounts.google.com/o/oauth2/auth','https://accounts.google.com/o/oauth2/v2/auth'} or
        installed.get('token_uri')!='https://oauth2.googleapis.com/token' or
        not set(installed.get('redirect_uris',[])).issubset({'http://localhost','http://127.0.0.1'})):
        raise RuntimeError('Recurso de cliente Google Desktop inválido o con campos privados')


def audit(directory):
    directory=Path(directory).resolve()
    files=[]
    for path in directory.rglob('*'):
        if path.is_symlink() or (hasattr(path,'is_junction') and path.is_junction()):
            raise RuntimeError('Enlace inesperado en el paquete')
        if not path.is_file():continue
        relative=path.relative_to(directory)
        if (any(part in FORBIDDEN for part in relative.parts) or
            path.suffix.lower() in {'.csv','.sqlite3','.sqlite','.db','.xlsx'} or
            '.backup_' in path.name):
            raise RuntimeError('Archivo excluido detectado en el paquete: '+str(relative))
        if path.suffix.lower() in {'.joblib','.task'} and relative.as_posix().removeprefix('_internal/') not in MODELS:
            raise RuntimeError('Modelo fuera de la lista de distribución: '+str(relative))
        if relative.as_posix().removeprefix('_internal/')=='backend/assets/google-desktop-client.json':
            check_google_desktop_client(path)
        files.append({'path':relative.as_posix(),'bytes':path.stat().st_size,'sha256':digest(path)})
    return files


def prepare(frontend):
    frontend=Path(frontend).resolve()
    assert (frontend/'index.html').is_file()
    if STAGE.exists():
        target=STAGE.resolve()
        if not target.is_relative_to((ROOT/'packaging/.build').resolve()) or target==ROOT:
            raise RuntimeError('Ruta de staging inválida')
        shutil.rmtree(target)
    STAGE.mkdir(parents=True)
    # This Python distribution loads a public TLS policy file from ssl.py.
    # Preserve its certificate policy in frozen builds; this is not a user secret.
    import ssl
    ssl.create_default_context()
    tls_policy = Path(ssl.__file__).parent/'codex-rejected-cas.pem'
    if tls_policy.is_file():
        contents = tls_policy.read_bytes()
        if b'PRIVATE KEY' in contents or b'CERTIFICATE' not in contents:
            raise RuntimeError('Recurso público de TLS inválido')
        shutil.copy2(tls_policy, STAGE/tls_policy.name)
    check_google_desktop_client(ROOT/'backend/assets/google-desktop-client.json')
    sources=['desktop.py',*[f'backend/{name}' for name in BACKEND],*MODELS,
             'backend/assets/visionwarden-logo.png','backend/assets/google-desktop-client.json']
    for relative in sources:
        source=ROOT/relative
        if not source.is_file() or source.is_symlink():raise RuntimeError('Recurso requerido ausente: '+relative)
        dest=STAGE/relative;dest.parent.mkdir(parents=True,exist_ok=True)
        if source.suffix.lower()=='.joblib':export_runtime_model(source,dest)
        else:shutil.copy2(source,dest)
    # Preserve every detector rule while removing the experimental .env loader
    # from the release copy only. The research source remains unchanged.
    source=ROOT/'motor_visionwarden.py'
    text=source.read_text(encoding='utf-8')
    assert 'load_dotenv(BASE_DIR / ".env")' in text
    text=text.replace('load_dotenv(BASE_DIR / ".env")','# Release: credentials are configured in the app, not .env.')
    (STAGE/source.name).write_text(text,encoding='utf-8')
    shutil.copystat(source,STAGE/source.name)
    shutil.copy2(ROOT/'packaging/probe_entry.py',STAGE/'probe_entry.py')
    for source in frontend.rglob('*'):
        if source.is_file():
            dest=STAGE/'frontend'/source.relative_to(frontend)
            dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,dest)
    # Put third-party license metadata next to the product; not runtime secrets.
    license_root=STAGE/'THIRD-PARTY-LICENSES';license_root.mkdir()
    from importlib import metadata
    names=('pywebview','pythonnet','PyInstaller','fastapi','uvicorn','keyring','mediapipe',
           'opencv-python','numpy','pandas','scikit-learn','joblib','python-dotenv',
           'google-auth','google-auth-oauthlib','requests-oauthlib','oauthlib','requests')
    versions={}
    for name in names:
        dist=metadata.distribution(name);versions[name]=dist.version
        for file in dist.files or []:
            if 'license' in file.name.lower() or file.name.lower().startswith('copying'):
                path=dist.locate_file(file)
                if path.is_file():
                    dest=license_root/name/file.name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,dest)
    (STAGE/'build-versions.json').write_text(json.dumps(versions,indent=2),encoding='utf-8')
    (STAGE/'release-inputs.json').write_text(json.dumps(audit(STAGE),indent=2),encoding='utf-8')
    return STAGE


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--frontend');parser.add_argument('--audit');args=parser.parse_args()
    if args.frontend:print(prepare(args.frontend))
    if args.audit:
        directory=Path(args.audit)
        files=audit(directory)
        (directory.parent/'release-audit.json').write_text(json.dumps({'files':files,'forbidden_files':0},indent=2),encoding='utf-8')
        print(f'Auditoría aprobada: {len(files)} archivos; ningún archivo excluido.')
