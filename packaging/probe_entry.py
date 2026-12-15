"""Hidden console subprocess preserves bounded probes in a frozen Windows app."""
import json
import sys
from backend.rtsp_probe import probe
from backend.capture import open_rtsp

if __name__=='__main__':
    if '--credential-selftest' in sys.argv:
        import secrets
        import uuid
        from backend.camera_credentials import _backend
        target='VisionWarden.Validation/'+uuid.uuid4().hex
        vault=_backend();password=secrets.token_urlsafe(24)
        try:
            vault.set_password(target,'validation',password)
            assert vault.get_password(target,'validation')==password
            print(json.dumps({'credential_vault_roundtrip':True}))
        finally:
            vault.delete_password(target,'validation')
    else:
        url=json.loads(sys.stdin.read())
        print(json.dumps(probe(url,lambda value:open_rtsp(value,bounded=True))))
