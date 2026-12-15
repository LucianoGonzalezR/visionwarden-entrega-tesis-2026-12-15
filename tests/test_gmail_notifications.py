"""Mail transport tests with fake Google/SMTP senders; never external delivery."""
from types import SimpleNamespace

import pytest

from backend import notifications


@pytest.fixture
def google(monkeypatch):
    state=dict(provider='GMAIL_OAUTH2',status='CONNECTED',configured=True,
        email='authorized-sender@gmail.com',client_configured=True,
        authorization={'in_progress':False,'status':'IDLE'})
    messages=[]
    transport=SimpleNamespace(send_message=lambda message:messages.append(message) or
        {'accepted':True,'provider':'GMAIL_OAUTH2'})
    monkeypatch.setattr(notifications,'_google_sender',lambda:(transport,state))
    monkeypatch.setattr(notifications,'_logo',lambda:None)
    monkeypatch.setattr(notifications.smtplib,'SMTP',lambda *args,**kwargs:pytest.fail('Gmail must not use SMTP'))
    return SimpleNamespace(state=state,transport=transport,messages=messages)


def event():
    return dict(id=23,camera_id=1,camera_name='Cámara principal',camera_location='Habitación',
        detected_at='2026-12-08T22:10:15-03:00',confidence=.81,status='FALL_DETECTED')


def test_gmail_uses_authorized_sender_and_independent_recipient(google):
    result=notifications.send_email(destination='recipient@another-provider.example',
        subject='VisionWarden | Prueba',body='Notificación de prueba sin caída.')
    assert result=={'accepted':True,'provider':'GMAIL_OAUTH2'}
    assert len(google.messages)==1
    message=google.messages[0]
    assert message['From']=='VisionWarden Alertas <authorized-sender@gmail.com>'
    assert message['To']=='recipient@another-provider.example'
    assert message['Date'] and message['Message-ID']
    assert message.get_body(preferencelist=('plain',)).get_content().strip()=='Notificación de prueba sin caída.'
    html=message.get_body(preferencelist=('html',)).get_content()
    assert 'VisionWarden' in html and 'Notificación de prueba sin caída.' in html
    assert list(message.iter_attachments())==[]


def test_gmail_keeps_static_inline_logo_without_camera_attachments(google,monkeypatch):
    logo=b'\x89PNG\r\n\x1a\nsynthetic-static-logo'
    monkeypatch.setattr(notifications,'_logo',lambda:(logo,'png','visionwarden-logo.png'))
    notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Cuerpo')
    message=google.messages[0]
    images=[part for part in message.walk() if part.get_content_maintype()=='image']
    assert len(images)==1 and images[0].get_content()==logo
    assert images[0].get_filename()=='visionwarden-logo.png'
    assert images[0].get_content_disposition()=='inline'
    html=message.get_body(preferencelist=('html',)).get_content()
    assert 'cid:'+images[0]['Content-ID'][1:-1] in html
    assert not any(part.get_content_type().startswith('video/') for part in message.walk())


def test_trusted_custom_html_is_preserved_without_automatic_logo(google,monkeypatch):
    monkeypatch.setattr(notifications,'_logo',lambda:pytest.fail('Custom HTML owns its images'))
    notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Texto',
        html_body='<p>HTML de confianza</p>')
    message=google.messages[0]
    assert message.get_body(preferencelist=('html',)).get_content().strip()=='<p>HTML de confianza</p>'
    assert not any(part.get_content_maintype()=='image' for part in message.walk())


@pytest.mark.parametrize('status,configured,email',[
    ('RECONNECT_REQUIRED',False,'authorized-sender@gmail.com'),
    ('CONNECTED',False,'authorized-sender@gmail.com'),
    ('CONNECTED',True,None),
])
def test_saved_google_account_never_falls_back_to_smtp(google,status,configured,email):
    google.state.update(status=status,configured=configured,email=email)
    with pytest.raises(RuntimeError,match='conectar'):
        notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Texto')
    assert google.messages==[]


def test_google_configuration_failure_is_sanitized_and_does_not_fall_back(google,monkeypatch):
    def fail():raise RuntimeError('response: synthetic-refresh-token')
    monkeypatch.setattr(notifications,'_google_sender',fail)
    with pytest.raises(RuntimeError) as error:
        notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Texto')
    assert 'synthetic-refresh-token' not in str(error.value)
    assert google.messages==[]


def test_google_delivery_failure_is_sanitized_and_does_not_fall_back(google):
    def fail(message):raise RuntimeError('Authorization: Bearer synthetic-access-token')
    google.transport.send_message=fail
    with pytest.raises(RuntimeError) as error:
        notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Texto')
    assert 'synthetic-access-token' not in str(error.value)
    assert 'Google' in str(error.value)
    assert google.messages==[]


def test_existing_smtp_remains_usable_until_google_connection_commits(google,monkeypatch):
    from backend import smtp_settings
    google.state.update(status='NOT_CONFIGURED',configured=False,email=None,
        authorization={'in_progress':True,'status':'WAITING'})
    monkeypatch.setattr(smtp_settings,'sending_config',lambda:
        ('smtp.synthetic.invalid',587,'legacy@example.org','synthetic-password','legacy@example.org'))
    delivered=[]
    class SMTP:
        def __init__(self,host,port,timeout):
            assert (host,port,timeout)==('smtp.synthetic.invalid',587,8)
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def starttls(self,context):assert context.check_hostname
        def login(self,username,password):assert (username,password)==('legacy@example.org','synthetic-password')
        def send_message(self,message):delivered.append(message)
    monkeypatch.setattr(notifications.smtplib,'SMTP',SMTP)
    notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Texto')
    assert len(delivered)==1 and 'legacy@example.org' in delivered[0]['From']
    assert google.messages==[]


def test_test_email_preserves_recipient_and_branding(google,monkeypatch):
    monkeypatch.setattr(notifications.db,'get_settings',lambda:{'notification_email':'recipient@another-provider.example'})
    notifications.send_test_email()
    message=google.messages[0]
    assert message['To']=='recipient@another-provider.example'
    assert 'Prueba de notificaciones' in message.get_body(preferencelist=('html',)).get_content()
    assert 'No corresponde a una caída detectada.' in message.get_body(preferencelist=('plain',)).get_content()


def test_automatic_gmail_event_keeps_only_existing_alert_metadata(google,monkeypatch):
    monkeypatch.setattr(notifications.db,'get_settings',lambda:{'notification_email':'recipient@example.org'})
    payload=event()|{'rtsp_url':'rtsp://synthetic-user:synthetic-camera-password@synthetic.invalid/live',
        'keypoints':[1,2,3],'trajectory':'synthetic-sensitive-trajectory'}
    assert notifications.notify_event_async(payload) is True
    assert notifications.wait_for_notifications(timeout=2)
    message=google.messages[0]
    plain=message.get_body(preferencelist=('plain',)).get_content()
    assert 'Cámara principal' in plain and 'Habitación' in plain and '81.00%' in plain and '#23' in plain
    serialized=message.as_string()
    assert all(value not in serialized for value in ('synthetic-camera-password','synthetic-sensitive-trajectory','keypoints'))


def test_automatic_gmail_failure_logs_only_existing_sanitized_event(google,monkeypatch):
    monkeypatch.setattr(notifications.db,'get_settings',lambda:{'notification_email':'recipient@example.org'})
    logged=[]
    monkeypatch.setattr(notifications,'technical',lambda *args:logged.append(args))
    def fail(message):raise RuntimeError('private provider body synthetic-access-token')
    google.transport.send_message=fail
    assert notifications.notify_event_async(event()) is True
    assert notifications.wait_for_notifications(timeout=2)
    assert logged==[('mail_error',)]


def test_reset_gate_prevents_delivery_before_any_provider_lookup(google,monkeypatch):
    monkeypatch.setattr(notifications,'gate',SimpleNamespace(blocked=True))
    monkeypatch.setattr(notifications,'_google_sender',lambda:pytest.fail('No provider access during reset'))
    with pytest.raises(RuntimeError,match='restablecimiento'):
        notifications.send_email(destination='recipient@example.org',subject='Aviso',body='Texto')
    assert notifications.notify_event_async(event()) is False
    assert google.messages==[]
