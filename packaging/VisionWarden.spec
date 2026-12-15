# PyInstaller onedir: one graphical entry and one hidden, bounded RTSP probe.
from pathlib import Path
from PyInstaller.utils.hooks import collect_all,collect_submodules,copy_metadata

root=Path(SPECPATH).parent
stage=root/'packaging/.build/stage'
datas=[];binaries=[];hidden=['main_fallguard_v2_multipersona_visual','keyring.backends.Windows',
    'google_auth_oauthlib.flow','google.auth.transport.requests','google.oauth2.credentials']
for package in ('mediapipe','webview','clr_loader'):
    d,b,h=collect_all(package,filter_submodules=lambda name:'.tests' not in name and '.test_' not in name)
    datas+=d;binaries+=b;hidden+=h
hidden+=collect_submodules('sklearn',filter=lambda name:'.tests' not in name)
for distribution in ('mediapipe','scikit-learn','pywebview','pythonnet','keyring',
                     'google-auth','google-auth-oauthlib','requests-oauthlib','oauthlib','requests'):
    datas+=copy_metadata(distribution)
for relative in ('frontend','models','modelos_fallguard','backend/assets','THIRD-PARTY-LICENSES'):
    datas.append((str(stage/relative),relative))
for name in ('build-versions.json','release-inputs.json'):datas.append((str(stage/name),'.'))
if (stage/'codex-rejected-cas.pem').is_file():
    datas.append((str(stage/'codex-rejected-cas.pem'),'.'))
excluded=['torch','tensorflow','IPython','pytest','PyQt5','PyQt6','PySide2','PySide6','tkinter','notebook','jupyter']
app=Analysis([str(stage/'desktop.py')],pathex=[str(stage)],binaries=binaries,datas=datas,
             hiddenimports=hidden,excludes=excluded,noarchive=False)
# Vendor test fixtures have no place in the installable product.
app.datas=[entry for entry in app.datas if not any(part in {'tests','test_data','testdata','testing'} for part in Path(entry[0]).parts)
           and Path(entry[0]).suffix.lower() not in {'.csv','.xlsx','.db'}]
pyz=PYZ(app.pure)
exe=EXE(pyz,app.scripts,[],exclude_binaries=True,name='VisionWarden',console=False,
        debug=False,upx=False,icon=str(stage/'backend/assets/visionwarden-logo.png'))
probe=Analysis([str(stage/'probe_entry.py')],pathex=[str(stage)],hiddenimports=['backend.rtsp_probe'],excludes=excluded)
probe_pyz=PYZ(probe.pure)
probe_exe=EXE(probe_pyz,probe.scripts,[],exclude_binaries=True,name='VisionWardenProbe',console=True,debug=False,upx=False)
coll=COLLECT(exe,probe_exe,app.binaries,app.datas,probe.binaries,probe.datas,strip=False,upx=False,name='VisionWarden')
