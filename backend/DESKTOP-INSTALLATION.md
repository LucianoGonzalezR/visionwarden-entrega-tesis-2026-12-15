# VisionWarden 0.9.0 para Windows: instalación y uso

**Entrega generada y verificada en alcance aislado al 12/12/2026.** Descargar
[VisionWarden-Setup-0.9.0-x64.exe](../dist/installer/VisionWarden-Setup-0.9.0-x64.exe)
(147.807.489 bytes). La validación del ejecutable y la instalación de QA se
detalla en [DESKTOP-0.9.0-VALIDATION.md](DESKTOP-0.9.0-VALIDATION.md) y en el
[reporte medido](../dist/desktop-validation-0.9.0.json). La instalación habitual
del usuario, el correo real desde el nuevo exe y una segunda PC limpia todavía
requieren comprobarse. El historial de 0.8.2 está en
[DESKTOP-0.8.2-VALIDATION.md](DESKTOP-0.8.2-VALIDATION.md).

La distribución es para Windows x64 e incluye React compilado, FastAPI, Python,
sus dependencias y los modelos de producto. El usuario instala y abre la app
desde un acceso directo, sin instalar Python o Node, abrir Vite ni iniciar una
API mediante comandos.

## Instalar o actualizar

1. Cerrar VisionWarden si está abierta.
2. Ejecutar `VisionWarden-Setup-0.9.0-x64.exe` y completar el asistente.
3. Abrir VisionWarden desde el acceso directo.

Se instala para el usuario actual en `%LOCALAPPDATA%\Programs\VisionWarden`.
Si falta Microsoft Edge WebView2 Runtime, el instalador prepara ese componente
oficial y necesita Internet para hacerlo. Si ya está disponible, lo utiliza.
El prototipo no tiene firma Authenticode propia; Windows puede mostrar un aviso
de editor desconocido. La prueba en esta PC no sustituye la validación en otro
equipo y sus políticas de Windows o antivirus.

Para actualizar se ejecuta el instalador nuevo sobre la instalación existente,
con el mismo usuario y carpeta. No hace falta desinstalar: se reemplazan los
archivos del programa y se conservan cámaras, historial, preferencias,
destinatario y credenciales del perfil Windows. No hay descarga automática de
actualizaciones. Una instalación nueva independiente comienza sin cámaras ni
historial y con IA apagada; los datos del proyecto no se incluyen en el paquete.

## Primera configuración y correo Gmail

En el primer inicio aparece el asistente de la cuenta remitente con la opción
**Conectar cuenta de Google**. Se abre el navegador del sistema para elegir una
cuenta Gmail o Google Workspace compatible y autorizar el envío mediante Gmail
API. VisionWarden no pide ni almacena la contraseña de Google. La app confirma
la dirección autorizada y el usuario elige continuar.

La cuenta conectada es la **remitente**, desde la que se envían las alertas.
El **destinatario** se configura por separado en Detection Settings y puede ser
de cualquier proveedor. Conectar o cambiar el remitente no cambia ese destino
ni envía automáticamente una prueba; el correo de prueba requiere una acción
explícita y un destinatario guardado. Cada instalación utiliza la cuenta que se
autorice allí: el instalador no distribuye una cuenta personal conectada.

También se puede elegir **Continuar sin correo**. Esa elección explícita elimina
la configuración local de remitentes Gmail/SMTP; la detección, el historial y
las alertas visuales permanecen disponibles. Cancelar una autorización o cerrar
una revisión del correo conserva la cuenta previamente guardada.

Al actualizar desde SMTP, el asistente ofrece la migración a Google OAuth2.
La configuración SMTP anterior se conserva si se cancela o falla la nueva
autorización. Sólo se retira después de guardar correctamente la conexión
Google, o si el usuario elige explícitamente continuar sin correo. Una vez
configurado Gmail, una falla de éste no provoca un envío alternativo por SMTP.
Los detalles están en [GMAIL-OAUTH2-CONTRACT.md](GMAIL-OAUTH2-CONTRACT.md).

OAuth del proyecto ya figura **En producción** en Google Cloud. La verificación
de marca y la revisión del permiso sensible `gmail.send` todavía están pendientes;
Google pidió esperar 24 horas desde la verificación de propiedad en Search
Console antes de reintentar la marca. Publicar en producción no equivale a
superar esas revisiones, ni garantiza una autorización permanente. La cuenta
podrá requerir reconexión si Google invalida o revoca el permiso.

## Recuperación y mantenimiento del correo

No hay una entrada permanente para la cuenta remitente en Menu o Settings.
Tras completar la configuración, la interfaz consulta cada 15 segundos el
estado público local del correo. Esa consulta no contacta con Google, no
recupera credenciales Windows, no renueva permisos ni envía mensajes.
Los problemas de autorización se detectan al intentar un envío o renovación.

Si hace falta reconectar, aparece un aviso contextual con la acción
**Reconectar**. Otros problemas muestran **Revisar correo**: un error temporal
de Internet no se considera por sí solo una revocación. La revisión se abre
sobre el dashboard, conserva las cámaras y el monitoreo, y cede prioridad a una
alerta urgente de caída. Al cerrar esa alerta puede retomarse la autorización
que estaba en curso. Una falla del correo no detiene el detector ni SQLite.

Para abrir el asistente por mantenimiento, incluso si se había omitido el
correo, cerrar la app y ejecutar el programa instalado con:

```powershell
& "$env:LOCALAPPDATA\Programs\VisionWarden\VisionWarden.exe" --configure-mail
```

Esta opción de 0.9.0 solicita el asistente sólo en memoria durante ese proceso:
no borra datos, no cambia el destinatario ni inicia una autorización o un envío.
No requiere un reset. Cerrar el proceso descarta la solicitud; completar el
asistente también la retira. El instalador 0.8.2 anterior no incluye esta opción.

## Cámaras, IA y ventana

En Camera Settings se guardan las cámaras. La captura entrega video limpio;
**Start Monitoring** activa IA global para todas las habilitadas y **Stop**
conserva el video limpio. Cada cámara mantiene captura, pose, seguimiento y
ventanas propias; un problema de conexión se informa para esa cámara.

La entrega selecciona el Random Forest **v3**, con **500 árboles**, **170
features** y umbral **0,38**. El ancho de procesamiento de IA es **960 px** y
se conserva la proporción de la imagen. El paquete contiene los modelos
compatibles del producto, sin datasets ni herramientas de entrenamiento.

El botón **Full screen** controla la ventana nativa y oculta la barra de título
de Windows. **Exit full screen** o Esc restaura la ventana. Cerrar la app detiene
monitoreo y capturas: no queda un servicio en segundo plano. Al volver a abrir,
recupera la configuración y el video con IA apagada. Sólo se admite una instancia
de escritorio operativa por sesión Windows.

## Datos y privacidad

SQLite y logs operativos se guardan en `%LOCALAPPDATA%\VisionWarden`, fuera de
la carpeta del programa. Las contraseñas RTSP y el refresh token de Google se
protegen en Windows Credential Manager bajo el usuario Windows que ejecuta la
app. Los access tokens OAuth permanecen en memoria. Los datos y credenciales
de desarrollo usan un perfil separado. El cache de la ventana es privado.

La API se inicia en `127.0.0.1`, en un puerto libre propio, con sesión local y
validaciones de acceso. No ocupa el puerto 8000 del backend de desarrollo.
El correo necesita Internet; el procesamiento y las alertas visuales son locales,
con acceso de red a las cámaras que se hayan configurado.

La retención conserva eventos pendientes hasta su cierre explícito y elimina
los casos cerrados a los 60 días desde su detección. Los logs tienen por defecto
un máximo de siete días y 64 MiB. Los backups SQLite de migración se conservan
como máximo siete días y se retiran antes de purgar eventos que pudieran contener.

Actualizar o desinstalar conserva los datos y credenciales del usuario. Para
quitarlos se utiliza el reset confirmado dentro de la app antes de desinstalar.
Ese reset es una eliminación de datos operativos; no es necesario para reparar
el correo, no garantiza borrado forense y no elimina mensajes recibidos o copias
externas.

## Construcción y estado de validación

El proceso está en `packaging/build_windows.ps1`, con entradas permitidas y
modelos por ruta exacta y hash. La auditoría del paquete excluye bases del usuario,
`.env`, credenciales personales, CSV/datasets, herramientas de entrenamiento,
backups y evidencia experimental. Se incluyen los recursos públicos del cliente
OAuth de escritorio y los avisos de licencia de las dependencias; no se incluye
ningún token de usuario. No hay activación de licencias ni actualizador automático.

El 12/12/2026 el usuario confirmó que, ejecutando la fuente actualizada, probó en
conjunto ambas cámaras, IA, historial, correo y desconexión/reconexión de una
cámara, y que funcionó. Es una confirmación de uso del código fuente, sin
telemetría independiente por paso; no valida todavía el nuevo instalador.
Registro: `.validation_reports/user-integration-confirmation-20261212.json`.

La QA de interfaz con un perfil temporal y sin conexiones reales confirmó el
aviso contextual, cierre/reapertura sin pérdida de datos, prioridad de la alerta
de caída, reanudación de OAuth pendiente, retirada del aviso al completar y error
temporal sin forzar reconexión. No hubo llamadas a monitoreo/reset ni errores de
consola. Registro: `.validation_reports/mail-reconnection-ui-20261212.json`.

Tras actualizar la versión se aprobaron 81 comprobaciones específicas. El
ejecutable 0.9.0 completó las pruebas de primer inicio, reinicio y
`--configure-mail` en perfiles temporales. Se verificaron v3, 500 árboles,
170 features, umbral 0,38, ancho 960, inicialización de pose, construcción del
flujo OAuth con PKCE y transporte importable sin red, asistente de 760 px y
pantalla completa nativa. No se conectó Google ni se enviaron correos reales
desde el ejecutable durante estas pruebas.

El instalador oficial quedó generado. Un clon de QA con AppId separado,
el mismo código de instalación y los 1.802 archivos del paquete verificados
por hash completó instalación, reinstalación, reinicio, mantenimiento de correo
y desinstalación. Se conservaron SQLite y destinatario del perfil de prueba,
incluso tras desinstalar; el registro y los accesos directos de la instalación
habitual permanecieron intactos. La prueba retiró Python y Node del entorno del
proceso hijo. No se actualizó la instalación habitual ni se probó otra PC limpia.
Reportes: `packaging/.build/frozen-validation-090-ba2e6c14/` y
`packaging/.build/install-validation-090-ef15dcc2/report.json`.

La distribución anterior se conservó en `backups/desktop-pre-090-c84ce6ec`.
Los resultados de esta entrega y sus límites están reunidos en
[DESKTOP-0.9.0-VALIDATION.md](DESKTOP-0.9.0-VALIDATION.md) y en el
[reporte medido](../dist/desktop-validation-0.9.0.json).
