"""Gmail OAuth2 notifications, with the existing SMTP transport kept for migration.

Compatible con send_email(*, destination, subject, body) y
notify_event_async(event). No carga .env: conserva el cargador del backend.
La cuenta remitente de Google y el destinatario siguen siendo independientes.
"""
from __future__ import annotations

import math
import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from html import escape
from pathlib import Path
from threading import Thread, Lock, current_thread
import time

from . import database as db
from .operational_logs import technical
from .operation_gate import gate

_workers = set()
_workers_lock = Lock()


def wait_for_notifications(timeout=10):
    deadline = time.monotonic() + timeout
    with _workers_lock:
        workers = list(_workers)
    for thread in workers:
        thread.join(max(0, deadline-time.monotonic()))
    with _workers_lock:
        return not _workers


def _html(*, title, intro, rows=(), note="", logo_cid=None, badge="Notificación"):
    """Tablas y estilos inline para clientes de correo; datos escapados."""
    logo = (
        '<td width="84" style="vertical-align:middle;padding-right:16px">'
        '<table role="presentation" width="68" cellpadding="0" cellspacing="0">'
        '<tr><td align="center" bgcolor="#FFFFFF" '
        'style="background-color:#FFFFFF;padding:8px;border-radius:12px">'
        f'<img src="cid:{escape(logo_cid, quote=True)}" '
        'width="52" height="52" alt="Símbolo de VisionWarden" '
        'style="display:block;border:0"></td></tr></table></td>'
        if logo_cid else ""
    )
    details = "".join(
        '<tr><td style="padding:10px 14px;color:#52647A;width:38%">'
        f'{escape(str(label))}</td><td style="padding:10px 14px;color:#101E32;'
        f'font-weight:bold;word-break:break-word">{escape(str(value))}</td></tr>'
        for label, value in rows
    )
    card = (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="background:#EDF3F8;border-radius:12px;font-size:14px">{details}</table>'
        if details else ""
    )
    intro_html = escape(str(intro)).replace("\n", "<br>")
    note_html = escape(str(note)).replace("\n", "<br>")
    return f'''<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(str(title))}</title></head>
<body style="margin:0;padding:0;background:#EDF3F8;color:#101E32;font-family:Arial,Helvetica,sans-serif">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#EDF3F8">
<tr><td align="center" style="padding:24px 12px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#FFFFFF;border-radius:16px">
<tr><td style="padding:24px;background:#101E32;border-bottom:4px solid #35D0BD">
<table role="presentation" cellpadding="0" cellspacing="0"><tr>{logo}<td>
<div style="color:#FFFFFF;font-size:26px;font-weight:bold">VisionWarden</div>
<div style="color:#35D0BD;font-size:13px;padding-top:5px">Detección de caídas mediante visión por computadora</div>
</td></tr></table></td></tr>
<tr><td style="padding:28px 24px">
<div style="color:#2855E8;font-size:12px;font-weight:bold;letter-spacing:1px">{escape(str(badge))}</div>
<h1 style="margin:14px 0;font-size:26px;line-height:1.25;color:#101E32">{escape(str(title))}</h1>
<p style="font-size:16px;line-height:1.6;color:#425466;margin:0 0 22px">{intro_html}</p>
{card}
<p style="font-size:15px;line-height:1.6;color:#425466;margin:22px 0 0">{note_html}</p>
</td></tr>
<tr><td style="padding:20px 24px;border-top:1px solid #EDF3F8;color:#52647A;font-size:12px;line-height:1.6">
Notificación automática generada por VisionWarden.</td></tr>
</table></td></tr></table></body></html>'''


def _logo():
    """Logo opcional. Si falta o es inválido, el correo conserva la marca textual."""
    configured = os.getenv("VISIONWARDEN_EMAIL_LOGO_PATH", "").strip()
    path = Path(configured) if configured else Path("assets/visionwarden-logo.png")
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        subtype = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        subtype = "jpeg"
    else:
        return None
    return data, subtype, path.name


def _message(*,sender,destination,subject,body,html_body=None,_template=None):
    """The same MIME content is sent by either transport; only the logo is inline."""
    if "\r" in sender or "\n" in sender:
        raise ValueError("Remitente inválido")
    _, address = parseaddr(sender)
    if not address or "@" not in address:
        raise ValueError("Remitente inválido")

    message = EmailMessage()
    message["From"] = formataddr(("VisionWarden Alertas", address))
    message["To"] = destination
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid()
    message.set_content(str(body), charset="utf-8")

    # El HTML personalizado controla sus propias imágenes; el generado usa CID.
    logo = _logo() if html_body is None else None
    cid = make_msgid(domain="visionwarden.local") if logo else None
    if html_body is None:
        template = _template or {
            "title": subject, "intro": body, "badge": "Notificación"
        }
        html_body = _html(**template, logo_cid=cid[1:-1] if cid else None)
    message.add_alternative(html_body, subtype="html", charset="utf-8")
    if logo:
        data, subtype, filename = logo
        message.get_payload()[-1].add_related(
            data, maintype="image", subtype=subtype, cid=cid,
            filename=filename, disposition="inline"
        )
    return message


def _google_sender():
    # Lazy import: OAuth configuration belongs to the backend, not mail templates.
    from . import gmail_oauth
    return gmail_oauth,gmail_oauth.public()


def send_email(*, destination, subject, body, html_body=None,
               _template=None):
    """Synchronous send through the selected sender account.

    html_body is trusted HTML created by the backend; _template is internal.
    A saved Google account keeps ownership of delivery even if its permission
    needs renewal. An OAuth error never falls back to a different SMTP account.
    """
    if gate.blocked:
        raise RuntimeError('Envíos pausados durante el restablecimiento')
    try:
        google,config=_google_sender()
    except Exception:
        raise RuntimeError('No se pudo consultar la cuenta remitente de Google.') from None
    if config.get('status')!='NOT_CONFIGURED':
        if (config.get('status')!='CONNECTED' or not config.get('configured') or
                not config.get('email')):
            raise RuntimeError('Volvé a conectar la cuenta remitente de Google para habilitar el correo.')
        message=_message(sender=config['email'],destination=destination,subject=subject,
                         body=body,html_body=html_body,_template=_template)
        try:
            return google.send_message(message)
        except Exception:
            # Provider errors may carry response bodies/tokens in their context.
            # State/error_code remain available from the OAuth public status.
            raise RuntimeError('No se pudo enviar el correo con Google. Revisá la conexión y el permiso de la cuenta remitente.') from None

    from .smtp_settings import sending_config
    host,port,user,password,sender = sending_config()
    if not (host and user and password and sender):
        raise RuntimeError('Configurá una cuenta remitente para habilitar el correo')
    message=_message(sender=sender,destination=destination,subject=subject,
                     body=body,html_body=html_body,_template=_template)

    # Conserva SMTP + STARTTLS del backend original, con certificado verificado.
    with smtplib.SMTP(host, port, timeout=8) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(user, password)
        smtp.send_message(message)


def _confidence(value):
    """Por defecto, confidence es una probabilidad entre 0 y 1."""
    try:
        if isinstance(value, bool):
            return None
        number = float(value)
        scale = float(os.getenv("VISIONWARDEN_EMAIL_CONFIDENCE_SCALE", "1"))
        if scale not in (1, 100) or not math.isfinite(number) or not 0 <= number <= scale:
            return None
        return f"{number / scale * 100:.2f}%"
    except (TypeError, ValueError):
        return None


def _camera_details(event):
    """Completa datos faltantes con la API SQLite del backend.

    get_camera devuelve dict o None, con name y location. La consulta se
    realiza dentro del hilo de correo; no comparte conexiones entre hilos.
    Los datos explícitos del evento tienen prioridad.
    """
    name = event.get("camera_name")
    location = event.get("camera_location")
    camera_id = event.get("camera_id")
    if camera_id is not None and (not name or not location):
        try:
            camera = db.get_camera(camera_id)
            if camera is not None:
                camera = dict(camera)
                name = name or camera.get("name")
                location = location or camera.get("location")
        except Exception as exc:
            # Un fallo al enriquecer los datos no debe impedir la alerta.
            technical('mail_camera_error')
    return name or (f"#{camera_id}" if camera_id is not None else "No disponible"), location


def _event_rows(event):
    name, location = _camera_details(event)
    rows = [("Cámara", name)]
    if location:
        rows.append(("Ubicación", location))
    # No inventa zona horaria ni transforma la hora almacenada por el backend.
    timestamp = str(event["detected_at"])
    try:
        date = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        rows.extend([("Fecha", date.strftime("%d/%m/%Y")),
                     ("Hora", date.strftime("%H:%M:%S"))])
    except ValueError:
        rows.append(("Fecha y hora", timestamp))
    confidence = _confidence(event.get("confidence"))
    if confidence is not None:
        rows.append(("Confianza del modelo", confidence))
    rows.append(("Evento", f'#{event["id"]}'))
    # Es una indicación de acción, no un estado de base de datos inventado.
    rows.append(("Acción requerida", "Verificar la situación"))
    return rows


def notify_event_async(event):
    """True indica hilo iniciado; no confirma entrega. False: sin destinatario."""
    if gate.blocked:
        return False
    destination = (db.get_settings().get("notification_email") or "").strip()
    if not destination:
        return False
    # Acepta dict y sqlite3.Row; captura datos antes de iniciar el hilo.
    event = dict(event)

    def worker():
        try:
            rows = _event_rows(event)
            intro = "VisionWarden identificó un evento que requiere atención."
            note = "Verificá la situación desde VisionWarden."
            body = "Posible caída detectada\n\n" + intro + "\n\n"
            body += "\n".join(f"{label}: {value}" for label, value in rows)
            body += f"\n\n{note}\n\nNotificación automática generada por VisionWarden."
            send_email(
                destination=destination,
                subject="VisionWarden | Posible caída detectada", body=body,
                _template=dict(title="Posible caída detectada", intro=intro,
                               rows=rows, note=note, badge="Alerta automática")
            )
        except Exception as exc:
            # No imprime mensajes de servidores que pudieran contener datos sensibles.
            technical('mail_error')
        finally:
            with _workers_lock:
                _workers.discard(current_thread())

    with _workers_lock:
        if gate.blocked:
            return False
        thread = Thread(target=worker, name="VisionWarden-Email", daemon=True)
        _workers.add(thread)
        thread.start()
    return True


def send_test_email(*, destination=None):
    """Helper opcional para el endpoint de prueba; propaga errores al llamador."""
    if destination is None:
        destination = (db.get_settings().get("notification_email") or "").strip()
    if not destination or not destination.strip():
        raise ValueError("Configurá notification_email antes de enviar el correo de prueba")
    intro = "Este es un correo de prueba de VisionWarden."
    note = "Si recibiste este mensaje, el envío de correo funcionó para esta prueba."
    send_email(
        destination=destination.strip(), subject="VisionWarden | Correo de prueba",
        body=f"Correo de prueba\n\n{intro}\n\n{note}\nNo corresponde a una caída detectada.",
        _template=dict(title="Correo de prueba", intro=intro,
                       note=note + "\nNo corresponde a una caída detectada.",
                       badge="Prueba de notificaciones")
    )
