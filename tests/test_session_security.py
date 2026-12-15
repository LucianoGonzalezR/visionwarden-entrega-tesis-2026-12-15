import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from backend.api import app
from backend.session_security import session, HEADER, COOKIE, local_request


@pytest.fixture
def client():
    with TestClient(app) as client:
        client.headers.pop(HEADER, None)
        client.cookies.clear()
        yield client


def bootstrap(client, origin=None):
    headers = {'X-VisionWarden-Bootstrap': '1'}
    if origin:
        headers['Origin'] = origin
    return client.post('/api/session', headers=headers)


def test_unauthenticated_requests_and_query_tokens_rejected(client):
    token = bootstrap(client).json()['session_token']
    client.cookies.clear()
    for path in ('/api/events', '/api/cameras', '/api/health', '/openapi.json',
                 '/api/cameras/1/snapshot.jpg'):
        assert client.get(path).status_code == 401
    assert client.get('/api/events?session_token='+token).status_code == 401
    assert client.post('/api/monitor/start').status_code == 401
    assert client.post('/api/maintenance/reset',json={'confirmation':'RESET_OPERATIONAL_DATA'}).status_code == 401
    assert client.get('/api/events',headers={HEADER:'wrong'}).status_code == 401


def test_bootstrap_requires_custom_header_and_trusted_origin(client):
    assert client.post('/api/session').status_code == 403
    assert client.get('/api/session').status_code == 401
    for origin in ('https://evil.invalid', 'null', 'http://localhost:9999'):
        assert bootstrap(client,origin).status_code == 403
    response = bootstrap(client,'http://127.0.0.1:5173')
    assert response.status_code == 200
    assert len(response.json()['session_token']) >= 40
    cookie = response.headers['set-cookie'].lower()
    assert 'httponly' in cookie and 'samesite=strict' in cookie
    assert 'max-age' not in cookie
    assert response.headers['cache-control'] == 'no-store'


def test_header_auth_cookie_for_media_and_no_cookie_mutations(client):
    token = bootstrap(client).json()['session_token']
    assert client.get('/api/events',headers={HEADER:token}).status_code == 200
    assert client.get('/api/events').status_code == 401
    assert client.patch('/api/preferences',json={'only_alerts':True}).status_code == 401
    assert client.get('/api/cameras/1/snapshot.jpg').status_code == 503
    assert client.get('/api/cameras/1/snapshot.jpg',headers={'Referer':'http://localhost:9999/evil'}).status_code == 403
    assert client.get('/api/cameras/1/snapshot.jpg',headers={HEADER:'wrong'}).status_code == 401


def test_preflight_allows_credentials_only_trusted_origin(client):
    headers={'Origin':'http://127.0.0.1:5173','Access-Control-Request-Method':'PATCH',
             'Access-Control-Request-Headers':'x-visionwarden-session,content-type'}
    response = client.options('/api/preferences',headers=headers)
    assert response.status_code == 200
    assert response.headers['access-control-allow-origin'] == headers['Origin']
    assert response.headers['access-control-allow-credentials'] == 'true'
    headers['Origin']='https://evil.invalid'
    assert client.options('/api/preferences',headers=headers).status_code == 403


def test_websocket_cookie_origin_and_token_enforced(client):
    token = bootstrap(client).json()['session_token']
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/ws/live'): pass
    for headers in ({'Origin':'https://evil.invalid'}, {HEADER:'wrong'},
                    {'Origin':'http://localhost:9999',HEADER:token}):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/ws/live',headers=headers): pass
    with client.websocket_connect('/ws/live',headers={'Origin':'http://127.0.0.1:5173'}) as ws:
        assert ws.receive_json()['type'] == 'update'
    client.cookies.clear()
    with client.websocket_connect('/ws/live',headers={HEADER:token}) as ws:
        assert ws.receive_json()['type'] == 'update'


def test_session_rotates_and_is_not_database_state(client):
    old = bootstrap(client).json()['session_token']
    session.start()
    assert not session.authorized({HEADER:old})
    new = bootstrap(client).json()['session_token']
    assert new != old
    from backend import database as db
    with db.connection() as con:
        assert old not in str(list(con.execute('SELECT * FROM operational_state')))
        assert new not in str(list(con.execute('SELECT * FROM operational_state')))


def test_external_peer_host_and_referer_rejected():
    assert not local_request({'client':('192.168.1.10',123)}, {'host':'127.0.0.1:8000'})
    assert not local_request({'client':('127.0.0.1',123)}, {'host':'evil.invalid'})
    assert not local_request({'client':('127.0.0.1',123)}, {'host':'localhost','referer':'https://evil.invalid/a'})
    assert not local_request({'client':('127.0.0.1',123)}, {'host':'localhost','referer':'http://[bad'})
    assert local_request({'client':('127.0.0.1',123)}, {'host':'localhost','referer':'http://localhost:5173/a'})
