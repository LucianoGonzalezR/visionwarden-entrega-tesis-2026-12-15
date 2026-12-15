"""Process-local session capability; no disk, URL, or diagnostic persistence."""
import secrets
import threading
from http.cookies import SimpleCookie, CookieError
from urllib.parse import urlsplit
from .app_paths import desktop_mode
import os

def allowed_origins():
    if not desktop_mode():
        return frozenset({'http://localhost:5173', 'http://127.0.0.1:5173'})
    value = os.getenv('VISIONWARDEN_UI_ORIGIN', '')
    parsed = urlsplit(value)
    if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or
        not parsed.port or parsed.path or parsed.query or parsed.fragment or parsed.username):
        raise RuntimeError('Origen de escritorio inválido')
    return frozenset({value})


ORIGINS = allowed_origins()
COOKIE = 'visionwarden_session'
HEADER = 'x-visionwarden-session'


def local_request(scope, headers):
    client = scope.get('client')
    peer = client[0] if client else ''
    allowed_hosts = {'localhost', '127.0.0.1', '[::1]'}
    if peer == 'testclient':
        allowed_hosts.add('testserver')
    elif peer not in {'127.0.0.1', '::1'}:
        return False
    authority = headers.get('host', '')
    host = authority.split(']', 1)[0]+']' if authority.startswith('[') else authority.split(':', 1)[0]
    if host not in allowed_hosts:
        return False
    origin = headers.get('origin')
    if origin is not None:
        return origin in ORIGINS
    # Images can omit Origin. A browser Referer must still be trusted.
    referer = headers.get('referer')
    if referer:
        try:
            parsed = urlsplit(referer)
        except ValueError:
            return False
        ref_origin = f'{parsed.scheme}://{parsed.netloc}'
        return ref_origin in ORIGINS or ref_origin == f'http://{authority}'
    return True


class LocalSession:
    def __init__(self):
        self.lock = threading.Lock()
        self.token = None

    def start(self):
        with self.lock:
            self.token = secrets.token_urlsafe(32)

    def close(self):
        with self.lock:
            self.token = None

    def authorized(self, headers, *, cookie_allowed=False):
        candidate = headers.get(HEADER)
        if candidate is None and cookie_allowed:
            try:
                cookies = SimpleCookie()
                cookies.load(headers.get('cookie', ''))
                candidate = cookies[COOKIE].value if COOKIE in cookies else None
            except CookieError:
                return False
        with self.lock:
            return bool(self.token and candidate and
                        secrets.compare_digest(self.token.encode(), candidate.encode()))


session = LocalSession()
