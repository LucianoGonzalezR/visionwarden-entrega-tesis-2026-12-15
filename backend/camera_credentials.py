"""Windows Credential Manager only; never fall back to a plaintext keyring."""
import sys
import re
from .app_paths import credential_service

SERVICE = credential_service('RTSP')
REFERENCE = re.compile(r'camera/[a-f0-9]{32}/[a-f0-9]{32}')


def list_references():
    """Enumerate only our camera targets, not unrelated user credentials."""
    try:
        _backend()
        from keyring.backends.Windows import win32cred
        try:
            rows = win32cred.CredEnumerate(Filter=f'{SERVICE}/camera/*')
        except Exception as exc:
            if getattr(exc, 'winerror', None) == 1168:
                return set()
            raise
        return {row['TargetName'][len(SERVICE)+1:] for row in rows
                if row['TargetName'].startswith(SERVICE+'/') and
                REFERENCE.fullmatch(row['TargetName'][len(SERVICE)+1:])}
    except Exception:
        raise CredentialError() from None


class CredentialError(RuntimeError):
    def __init__(self):
        super().__init__("Windows Credential Manager no está disponible")


def _backend():
    try:
        if sys.platform != "win32":
            raise CredentialError()
        from keyring.backends.Windows import WinVaultKeyring
        backend = WinVaultKeyring()
        backend.persist = "local machine"
        return backend
    except Exception:
        raise CredentialError() from None


def get_password(reference):
    if not reference:
        return None
    try:
        return _backend().get_password(f"{SERVICE}/{reference}", "rtsp")
    except Exception:
        raise CredentialError() from None


def set_password(reference, password):
    try:
        _backend().set_password(f"{SERVICE}/{reference}", "rtsp", password)
    except Exception:
        raise CredentialError() from None


def delete_password(reference):
    if not reference:
        return
    try:
        backend = _backend()
        if backend.get_password(f"{SERVICE}/{reference}", "rtsp") is not None:
            backend.delete_password(f"{SERVICE}/{reference}", "rtsp")
    except Exception:
        raise CredentialError() from None
