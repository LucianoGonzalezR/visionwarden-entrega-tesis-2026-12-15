# VisionWarden: remitente Gmail mediante OAuth2

Estado actualizado al 12/12/2026. El instalador 0.9.0 está generado e incorpora
el asistente Gmail OAuth2 y la recuperación contextual de este contrato. Su
ejecutable y el ciclo de instalación se verificaron en perfiles/AppId de QA
aislados, sin correo real desde el exe ni actualización de la instalación
habitual. El usuario confirmó el conjunto real de dos cámaras, IA, historial,
correo y reconexión desde la fuente actualizada. La captura de Público confirmó
OAuth «En producción»; la marca y el permiso sensible de envío todavía requieren
verificación. El instalador histórico 0.8.2 conserva SMTP.

El 09/12/2026 se sustituyó el cliente de escritorio de la configuración fuente
por el descargado del proyecto `project-67f728e4-d91a-49e0-a3d` (My First Project),
que el usuario seleccionó desde la cuenta de VisionWarden. Se validó el tipo
Desktop y se importaron únicamente los campos de identidad de la aplicación.
Se conservó una copia de la configuración anterior en
`backups/oauth-client-switch-e3c39924`. Importar este cliente no conecta todavía
una cuenta remitente ni verifica Gmail API, audiencia o permisos en Google Cloud.

## Flujo del usuario y separación de cuentas

El asistente inicial ofrece **Conectar cuenta de Google**. El backend abre el
navegador del sistema; Google permite elegir la cuenta y autorizar a VisionWarden
a enviar correo. VisionWarden no pide ni guarda su contraseña de Google. La
interfaz confirma la dirección autorizada y el usuario elige continuar.

La cuenta conectada es la **remitente**. El **destinatario** permanece en
`app_settings.notification_email`, se edita en Detection Settings y puede ser de
cualquier proveedor. No se modifica al conectar, cambiar o quitar el remitente.
Guardar o autorizar una cuenta no envía correo. El correo de prueba requiere
una acción explícita y un destinatario guardado.

El asistente no tiene una entrada permanente en Menu ni en Settings. En modo
escritorio se presenta en la configuración inicial o la migración desde SMTP.
Si la configuración ya se completó y aparece `RECONNECT_REQUIRED`, la interfaz
mantiene el dashboard y muestra un aviso contextual con la acción **Reconectar**.
Se puede continuar sin correo desde el asistente: esa elección explícita quita
la configuración local de remitentes Gmail/SMTP y mantiene detección, eventos
y avisos visuales. Cancelar una autorización o cerrar una revisión de correo no
equivale a esa elección y conserva la cuenta guardada.

Para volver a abrir el asistente por mantenimiento, incluso después de omitir
el correo, puede usarse `python .\abrir_visionwarden.py --configure-mail` o
`VisionWarden.exe --configure-mail` en la versión 0.9.0. La solicitud dura
sólo en memoria durante ese proceso, con motivo `MAIL_SETUP_REQUESTED`; no borra
cámaras, historial, destinatario ni credenciales y no inicia por sí sola una
autorización o un envío. Se retira al completar correctamente el asistente o
restablecer los datos operativos. No requiere un reset para reconectar.

## Recuperación del correo durante el uso

Tras la configuración inicial, la interfaz consulta `GET /api/mail/sender`
de forma serial, con un intervalo de 15 segundos entre consultas completadas.
Pausa la consulta cuando no hay conexión con el backend o hay mantenimiento;
cancela las solicitudes anteriores al desmontar o cambiar la sesión/reset.
Sólo lee metadatos públicos locales: no consulta Google, no lee WinVault, no
renueva tokens, no abre el navegador y no envía correos automáticamente.

Una revocación o un permiso inválido se detecta al intentar un envío o renovar
la autorización, no por esa consulta periódica de metadatos. Cuando el backend
marca `RECONNECT_REQUIRED`, aparece el aviso persistente **Correo requiere
reconexión**. Otros errores de envío, conectividad o configuración muestran un
aviso de revisión; un fallo temporal no se convierte por sí solo en revocación.
Si falla la lectura de la credencial Windows, se conserva `TOKEN_UNAVAILABLE`
como código de error sin forzar la reautorización de Google. Un fallo al consultar
el estado se presenta como estado sin confirmar, no como una cuenta desconectada.

La acción contextual abre un diálogo de revisión que reutiliza la conexión
Google y permite un correo de prueba sólo mediante una acción explícita. No
desmonta el dashboard ni sus cámaras, ni llama a Start/Stop del monitoreo. El
diálogo cede prioridad a una alerta urgente de caída; la revisión y cualquier
autorización ya iniciada permanecen montadas para poder retomarlas. Se ofrece
cancelación del flujo pendiente y el cierre cuando no hay una acción en curso.
El aviso permanece mientras el estado local indique el problema y no agrega
un menú permanente para la cuenta remitente.

## Autorización y envío

La integración usa `google-auth-oauthlib` y `google-auth`, con un cliente Google
de tipo aplicación de escritorio. Solicita únicamente estos scopes:

- `openid`: identificación de la cuenta.
- `https://www.googleapis.com/auth/userinfo.email`: dirección verificada.
- `https://www.googleapis.com/auth/gmail.send`: envío de correo mediante Gmail API.

No solicita lectura de la bandeja ni acceso a las cámaras desde Google.
El mensaje de alerta contiene cámara, ubicación si está disponible, fecha/hora,
confianza válida del modelo, ID de evento y la indicación de verificar la
situación. Conserva versiones texto/HTML y el logo de VisionWarden; no adjunta
frames de cámara, videos, keypoints o trayectorias.

La autorización emplea PKCE S256, un `state` aleatorio y un receptor temporal en
`127.0.0.1` con puerto dinámico. Se verifican origen loopback, Host, ruta y state.
Una respuesta inválida no completa la autorización. El plazo del flujo es de
180 segundos y el usuario puede cancelarlo. El backend no entrega la URL de
autorización ni el código a React.

El backend verifica la dirección y el identificador de cuenta mediante el
endpoint de identidad de Google. Después envía los mensajes MIME por HTTPS a
`gmail/v1/users/me/messages/send`. El access token se renueva cuando hace falta.
La cuenta elegida se vuelve a comprobar antes del envío para evitar mezclar
remitentes durante un cambio de cuenta.

Una aceptación de Gmail API no acredita llegada a la bandeja del destinatario.
No existe cola durable de reenvíos ni reintento automático ante un envío de
resultado incierto: así se evitan duplicados tras un timeout. Los errores de
cuota, API deshabilitada, permiso insuficiente, renovación o conectividad se
expresan mediante códigos y mensajes sanitizados. La falla de correo no detiene
el detector ni el historial SQLite.

## Persistencia y privacidad

| Elemento | Ubicación y alcance |
| --- | --- |
| Refresh token | Windows Credential Manager; namespace `VisionWarden.GmailOAuth2.Desktop` en escritorio y `VisionWarden.GmailOAuth2` en desarrollo. Los perfiles de validación agregan su identificador. |
| Access token, código de autorización, state y verificador PKCE | Memoria del proceso; no se escriben en archivos de tokens ni en SQLite. |
| Cuenta, estado y referencia de credencial | `gmail_oauth_settings`; campos completos en el diagrama SQLite. |
| Eliminaciones de credenciales pendientes | `gmail_credential_cleanup`; permite reintentar fallos de Windows sin sustituir el secreto activo. |
| Estado del asistente | `operational_state`: `gmail_setup_completed='1'`; se conserva también el indicador anterior `initial_setup_completed='1'`. |
| Destinatario | `app_settings.notification_email`; independiente del remitente. |
| Configuración del cliente de escritorio de Google | Recurso aprobado `backend/assets/google-desktop-client.json`; identifica la aplicación, no una cuenta autorizada. |

El recurso de cliente de escritorio contiene la identidad pública de la app
(`client_id` y el campo `client_secret` del cliente nativo). No es una credencial
de usuario ni puede tratarse como un secreto confidencial dentro de un exe.
El empaquetado valida su estructura y excluye los archivos originales
`client_secrets.json`, `credentials.json`, `.env` y los datos personales.
Ningún token de una cuenta debe incorporarse al instalador.

El refresh token se guarda como una revisión nueva en WinVault antes de activar
su referencia SQLite; la revisión anterior se retira después. Se aplica el
mismo procedimiento si Google rota el token. Los logs propios registran códigos
técnicos y se desactiva el logging de las bibliotecas OAuth que podría incluir
tokens. La API pública no devuelve tokens, referencias WinVault, contraseñas,
códigos de autorización ni respuestas privadas del proveedor.

SQLite continúa sin cifrado. La dirección, el identificador Google de cuenta y
los demás metadatos pueden leerse con acceso al archivo. WinVault opera bajo el
usuario Windows de la app; no protege contra software con sus mismos permisos.

## Contrato HTTP local

Todas estas rutas están protegidas por la sesión local y los controles
peer/Host/Origin ya existentes; el callback temporal de Google es un receptor
separado con sus propias validaciones de state/loopback.

| Ruta | Función |
| --- | --- |
| `GET /api/setup/status` | Indica si el escritorio requiere configuración, si ya se completó, proveedor y motivo: `INITIAL_SETUP`, `SMTP_UPGRADE_REQUIRED`, `RECONNECT_REQUIRED` o `MAIL_SETUP_REQUESTED`. Tras setup completo, la interfaz resuelve `RECONNECT_REQUIRED` con aviso/diálogo contextual. |
| `POST /api/setup/complete` | `{"skip_email":false}` exige Gmail conectado; `{"skip_email":true}` cancela la autorización y elimina los remitentes locales. |
| `GET /api/mail/sender` | Estado efectivo para la interfaz; también informa el SMTP anterior mientras no hay Gmail configurado. |
| `GET /api/mail/google/status` | Estado público exclusivamente Gmail y del flujo de autorización en curso. |
| `POST /api/mail/google/connect` | Inicia un flujo y abre el navegador del sistema. Responde `AUTHORIZING`, `operation_id` y `expires_in`; no entrega secretos ni URL. |
| `POST /api/mail/google/cancel` | Cancela el flujo pendiente; conserva una cuenta previamente conectada. |
| `DELETE /api/mail/google` | Quita el remitente local e intenta revocar la autorización en Google. Informa si la revocación fue confirmada. |
| `POST /api/notifications/test-email` | Envía una prueba explícita al destinatario guardado. Sin destino devuelve 409; una falla de envío devuelve 503. |

El estado durable Gmail es `NOT_CONFIGURED`, `CONNECTED` o
`RECONNECT_REQUIRED`. `configured` exige estado conectado, dirección,
referencia y configuración válida del cliente; no prueba por sí solo que
Windows pueda recuperar el token o que el próximo correo llegue.

El subobjeto `authorization` informa el flujo en memoria: `IDLE`, `WAITING`,
`EXCHANGING`, `COMPLETE`, `CANCELLED` o `ERROR`, además de `in_progress`, código
sanitizado y un identificador de operación cuando existe. El error de un envío
se informa separadamente como `last_error_code`.

## Migración desde SMTP, desconexión y reset

El asistente OAuth usa un indicador nuevo, por lo que una instalación que ya
había completado SMTP vuelve a ofrecer la migración una vez. Cancelar o fallar
la autorización conserva el remitente SMTP anterior. La configuración y su
credencial SMTP se retiran sólo después de persistir la conexión Google con
éxito, o si el usuario elige continuar sin correo.

Cuando Gmail está configurado, sus errores no recurren automáticamente a SMTP.
Si Google revoca o invalida la autorización se marca `RECONNECT_REQUIRED` y se
requiere volver a autorizar mediante la recuperación contextual. SMTP conserva sus tablas y endpoints técnicos
para compatibilidad; el asistente nuevo no solicita contraseñas SMTP.

Desconectar intenta revocar en Google con un plazo limitado y limpia la copia
local aunque la revocación remota no pueda confirmarse. Omitir correo y el reset
operativo eliminan sólo la autorización local; no ejecutan revocación remota.
El usuario puede retirar además el permiso desde su cuenta de Google.

El reset cancela/espera la autorización, coordina envíos y recursos, vacía el
cache en memoria, limpia las tablas Gmail y programa eliminación de sus
credenciales WinVault. Si Windows falla, las referencias pendientes permiten
reintentar. También elimina los indicadores del asistente y la solicitud de
reapertura que pudiera existir en memoria.

## Verificación y pendientes de cierre

El 10/12/2026 se verificó, mediante consulta de sólo lectura a la base instalada,
que `visionwarden.uade@gmail.com` tiene estado `CONNECTED`, referencia de
credencial presente e indicadores del asistente completados. No se leyeron
tokens ni contraseñas. El remitente SMTP anterior quedó en `DISABLED`, sin
referencia de credencial. El usuario confirmó que el correo de prueba llegó al
destinatario. Esta observación valida ese envío, no garantiza futuros envíos ni
acredita todavía renovación tras reinicio o publicación/verificación de Google.

La suite local cubre autorización simulada, PKCE/state/loopback, cancelación,
rotación y limpieza de credenciales, refresh, errores de envío, ausencia de
fallback a SMTP después de Gmail, separación remitente/destinatario y reset.
Las pruebas usan bases temporales y sustitutos de Google/WinVault; no acreditan
una cuenta real conectada ni entrega de correo.

Ejecución del 09/12/2026: suite de backend con 291 pruebas aprobadas y una
omitida. Tras agregar controles del recurso público de Google para el
empaquetado, la ejecución específica de OAuth y distribución aprobó 53 pruebas.
Frontend: 93 pruebas aprobadas y compilación Vite correcta. La prueba de
escritorio con un perfil temporal vacío verificó asistente de 760 px,
persistencia tras recarga, ausencia del remitente en el menú/Settings,
pantalla completa nativa y carga del modelo v3 (170 features, umbral 0,38,
ancho de procesamiento 960). No conectó cámaras ni envió correos.
Reporte local: `packaging/.build/oauth-ui-8b193342/report.json`.

El 12/12/2026 se incorporaron el aviso y diálogo de recuperación, la consulta
periódica de metadatos y `--configure-mail`. La ejecución de frontend aprobó
105 pruebas y la compilación Vite. La suite completa de backend, anterior a
numerar la entrega 0.9.0, aprobó 304 pruebas y omitió una; conserva la advertencia
previa de Starlette/httpx.
La prueba visual en un perfil temporal verificó dashboard y aviso de reconexión,
cierre/reapertura sin cambios, prioridad de una caída sobre el diálogo de correo,
continuación de la autorización pendiente y retirada del aviso tras completarla.
Un error temporal mantuvo la cuenta conectada y ofreció revisión, sin exigir
reauthorización. No hubo llamadas a iniciar/detener monitoreo ni reset; se
conservaron cámara, evento y destinatario sintéticos y no hubo errores de consola.
Reporte: `.validation_reports/mail-reconnection-ui-20261212.json`.
Las pruebas de recuperación usan sustitutos de Google/WinVault y no acreditan
una nueva autorización real, revocación real o entrega posterior al reinicio.

El usuario informó haber configurado `openid`, `userinfo.email` y `gmail.send`
y la pantalla de Público mostró audiencia externa con estado `Prueba`. El
cliente Desktop importado pasó la validación local. La recepción del correo de
prueba verifica operativamente el envío por Gmail API en ese momento. Antes del
cierre del producto quedan por completar las revisiones de marca y acceso a
datos de Google, según el estado posterior de producción descrito debajo.
El 11/12/2026, Google mostró expresamente que exige nombre de app, correo de
asistencia, URL de página principal y URL de privacidad válidos para cambiar a
producción externa. En ese momento el nombre y los correos visibles estaban
completos y faltaban las URLs. Se prepararon páginas estáticas auxiliares en
`sites/visionwarden-oauth/dist/`, con presentación del producto y política
basada en el código. El mismo día se publicaron en GitHub Pages y se verificó
HTTP 200 público por HTTPS en `https://lucianogonzalezr.github.io/` y
`https://lucianogonzalezr.github.io/privacidad.html`. El repositorio exclusivo es
`LucianoGonzalezR/lucianogonzalezr.github.io`; sólo se subieron cinco archivos
estáticos. No alojan la app, API, cámaras, historial o credenciales. El asistente
fuente incorpora el enlace de privacidad. Se publicó la etiqueta de Search
Console proporcionada por el usuario y éste confirmó «Propiedad verificada».
Después, la captura de Público confirmó «En producción». El Centro de
verificación mostró marca aún sin verificar/publicar y revisión de acceso a
datos pendiente; exige publicar la marca antes de solicitar la revisión del
permiso sensible. Pasar a producción no certifica ninguna de esas revisiones.
La evaluación de marca informó que Google aún no reconoce la propiedad del
sitio y pidió esperar 24 horas desde la verificación en Search Console antes
de reintentar. El usuario confirmó que usó la cuenta de VisionWarden en ambos
servicios; las URLs y el dominio configurados coinciden con el sitio público.
La marca y el permiso sensible siguen pendientes de aprobación. No se cambió
la app a modo Prueba ni se considera verificada por estar en producción.
Después de indicar la reautorización de la cuenta que se había conectado en
Prueba y la comprobación del envío, el usuario confirmó que probó el conjunto
completo con la fuente actualizada y funcionó. Esto cierra ese paso como
confirmación del usuario, sin telemetría independiente de cada operación.
Registro: `.validation_reports/user-integration-confirmation-20261212.json`.
El modo de publicación afecta a quién puede autorizar y a la duración de las
autorizaciones; no presentar la renovación como permanente sin revisar esa
configuración. La renovación/reconexión real tras reinicio desde el nuevo exe
sigue pendiente de comprobarse.

El lanzador `python .\abrir_visionwarden.py` permite abrir el código fuente con
React compilado y el perfil instalado. Requiere cerrar la app instalada antes;
usa sus datos reales. `--configure-mail` abre el asistente mediante la solicitud
en memoria ya descrita. `--check-only` verifica recursos/dependencias sin abrir
el perfil ni conectar cámaras; combinarlo con `--configure-mail` no inicia el
backend ni solicita la reapertura. El lanzador de investigación `probar_modelo_v3.py`
mantiene su perfil aislado y bloquea el envío de correo.

El instalador [VisionWarden-Setup-0.9.0-x64.exe](../dist/installer/VisionWarden-Setup-0.9.0-x64.exe)
está generado. El ejecutable completó primer inicio, reinicio y reapertura por
`--configure-mail` en perfiles temporales; se construyó el flujo OAuth con PKCE
y se importó el transporte sin acceso a Google. El clon de instalación de QA
usó otro AppId, el mismo código de instalación y los 1.802 archivos del paquete
verificados por hash. Instalación, reinstalación, reinicio, mantenimiento y
desinstalación conservaron los datos esperados sin alterar registro/accesos
directos de la instalación habitual. Estos controles no acreditan correo real
desde el nuevo exe, actualización de la instalación habitual ni una segunda PC
limpia. Esos ensayos y la aprobación de marca/permisos de Google siguen pendientes.
Ver [validación 0.9.0](DESKTOP-0.9.0-VALIDATION.md) y
[reporte medido](../dist/desktop-validation-0.9.0.json).

Documentos relacionados: [esquema SQLite vigente](SQLITE-DATA-DIAGRAM-0.8.md),
[contrato SMTP histórico](SMTP-SENDER-CONTRACT.md),
[datos operativos/reset](OPERATIONAL-DATA-CONTRACT.md) y
[seguridad/retención](SECURITY-RETENTION-CONTRACT.md).
