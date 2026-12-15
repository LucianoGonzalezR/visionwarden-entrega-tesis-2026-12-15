# Correo remitente de VisionWarden

La versión 0.9.1 envía las alertas con Gmail API y OAuth2. El asistente inicial
permite conectar la cuenta que ENVÍA; el destinatario se configura por separado
en Configuración de detección y puede ser de cualquier proveedor.

La autorización ocurre en el navegador del sistema, con PKCE y retorno local.
VisionWarden no pide la contraseña de Google. Las autorizaciones del usuario se
guardan en Windows; la identidad pública del cliente de escritorio no es un token
ni conecta una cuenta por sí sola. SQLite conserva configuración y referencias.

Permisos solicitados: openid, userinfo.email y gmail.send. Se pide enviar correo e
identificar la cuenta remitente; no leer la bandeja. La revisión de marca y permisos
de Google permanece pendiente y es independiente de que el envío haya funcionado.

El asistente no es una opción permanente del menú. Ante problemas del remitente,
un aviso contextual permite revisar o reconectar la cuenta sin borrar las cámaras.
También existe el argumento de mantenimiento --configure-mail del lanzador.

API local protegida por sesión:

- GET /api/setup/status: estado del asistente.
- POST /api/setup/complete: finalizar la configuración inicial.
- GET /api/mail/sender: estado público del remitente.
- GET /api/mail/google/status: progreso y estado de Google.
- POST /api/mail/google/connect: iniciar la autorización.
- POST /api/mail/google/cancel: cancelar la conexión pendiente.
- DELETE /api/mail/google: desconectar la cuenta remitente.
- POST /api/notifications/test-email: enviar una prueba al destinatario guardado.

Las pruebas de empaquetado no envían correo real ni abren una autorización Google.
La prueba física anterior de dos cámaras, IA, historial, correo y reconexión fue
confirmada por el autor; esta revisión de idioma no repite esa sesión física.
