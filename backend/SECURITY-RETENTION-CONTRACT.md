# VisionWarden: seguridad y conservación de casos

API 0.7.0, 13/10/2026. Cambios de backend; frontend requiere integración.

## Sesión local

El lanzador continúa escuchando exclusivamente en 127.0.0.1. La API verifica
peer, Host y Origin; el WebSocket verifica los mismos límites. Orígenes de
desarrollo autorizados: http://localhost:5173 y http://127.0.0.1:5173. Referers
de medios deben corresponder al frontend autorizado o al mismo origen de API.

Al arrancar se genera una capacidad aleatoria de 256 bits, mantenida sólo en RAM
y compartida por las ventanas de esta instancia. No hay cuentas ni roles.
Al cerrar/reiniciar la API se invalida; no se reutiliza de disco. Es protección
contra requests ajenos al flujo local autorizado, no contra otro programa que
ya se ejecute con acceso al usuario Windows: ese programa puede abrir una sesión
por el protocolo local. WinVault tiene el mismo límite del usuario de Windows.

Inicio: `POST /api/session` con header `X-VisionWarden-Bootstrap: 1`, sin cuerpo.
Responde `{"session_token":"valor-aleatorio"}` y establece cookie
`visionwarden_session`, HttpOnly, SameSite=Strict, Path=/, sin persistencia
explícita. No es Secure porque el servicio actual es HTTP en loopback.
El header de bootstrap obliga a preflight en requests desde otros orígenes;
formularios o imágenes no abren sesiones. No rotar el token por cada bootstrap:
las ventanas y streams de la misma instancia deben seguir funcionando.

Consultas JSON y operaciones usan `X-VisionWarden-Session: <token>`.
Cookie sola no autoriza modificar datos ni leer los endpoints JSON generales.
Snapshot y MJPEG GET admiten cookie, para permitir `<img>`; OpenAPI/docs también
la admiten. Cookie con token explícito incorrecto no subsana ese token.
No hay autenticación por query string; `view` puede seguir siendo sólo cache busting.

WebSocket de navegador requiere Origin autorizado y cookie de sesión. Un cliente
local programático puede usar el header de sesión. Sin autorización, HTTP 401;
peer/Host/Origin inválido, 403; WS rechaza con 1008. CORS permite credentials y
los headers nuevos exclusivamente para los orígenes configurados.

El frontend debe iniciar sesión antes de sus consultas/medios/WS, guardar el token
sólo en memoria, usar credentials:include en fetch, y reabrir sesión tras 401 o
reinicio confirmado. No reintentar mutaciones ante timeout o pérdida de red:
su resultado puede haberse aplicado. Un 401 de esta barrera sí ocurre antes de
la operación y permite como máximo un reintento tras renovar sesión.
No colocar token en URLs, storage persistente, consola, logs o reportes.
Si hay URL absoluta, usar el mismo hostname para frontend y API: localhost y
127.0.0.1 no son intercambiables para cookies SameSite. El proxy Vite existente
permite URLs relativas y conserva la cookie bajo el origen del frontend.

## Retención acordada

Se eliminan casos con **60 días cumplidos desde detected_at y resolved_at válido
no nulo**. Los pendientes permanecen hasta su cierre explícito. Si se cierra un
caso de más de 60 días, queda elegible para la próxima limpieza; no comienza otro
período de 60 días desde el cierre. Edad se compara con timestamps UTC, incluyendo
offsets, no con comparación alfabética de fechas. Fechas inválidas se preservan.

Reconocer (`acknowledged_at`), cambiar el estado manual o detectar recuperación
no cierra el caso para esta política. El cierre es el endpoint existente
`POST /api/events/{id}/resolve`, que completa resolved_at sin cambiar status.
El frontend actual normaliza resolved_at, pero no se encontró una acción que
llame a ese endpoint: hay que incorporarla. No reinterpretar eventos previos.

Mantenimiento al iniciar y cada hora con el backend activo. Si estuvo apagado,
se ejecuta en el próximo inicio. Lotes de máximo 500 eventos para limitar bloqueo;
si queda un lote completo o hay un fallo, reintenta al minuto. No reinicia IDs,
no borra cámaras/ajustes ni convierte limpieza de vista rápida en borrado físico.
Se usa secure_delete en la conexión de borrado; no se promete borrado forense ni
control de copias externas. Los pendientes pueden conservarse indefinidamente:
no afirmar que todo dato de eventos desaparece a los 60 días.

Backups SQLite administrados de migración: máximo siete días. Cuando hay casos
elegibles se eliminan todos esos snapshots redundantes antes de borrar filas,
para que una copia previa no conserve los casos purgados. También se detectan
snapshots con casos vencidos aunque la base activa ya no los tenga. Sólo se
consideran nombres `<base>.backup_AAAAMMDD_HHMMSS[_microsegundos]` en la carpeta
de SQLite; se rechazan rutas enlazadas. No se toca backups de código ni archivos
ajenos. Si un snapshot no puede retirarse, se conserva la fila y se reintenta:
no reportar eliminación completa mientras haya ese impedimento.

Esta ventana corta de backups limita recuperación de migraciones; los pendientes
siguen en la base activa. Es una política de minimización de datos elegida para
el prototipo y el informe, no un plazo legal universal ni un resultado de ensayo.

`GET /api/maintenance/retention`, autorizado, informa política, último intento,
conteos de la última limpieza y `RETENTION_CLEANUP_PENDING` si hay un impedimento.
No expone IDs purgados, rutas ni credenciales. SQLite y logs siguen sujetos al
reset confirmado; los logs conservan su política distinta de siete días/64 MiB.

## Robustez y evidencia

Mantenimiento y reset comparten barrera y lock: no compiten durante el borrado.
Si falta espacio/permisos o falla SQLite, el fallo se sanitiza y se reintenta sin
abortar el backend. La indisponibilidad de SQLite puede impedir guardar eventos;
no se incorporó una cola durable alternativa ni se promete persistencia sin disco.

Cada worker cierra sus recursos aunque otro cierre falle. Un error al marcar
pérdida de observación se registra sin impedir detener otros recursos. La captura
limpia continúa tras Stop o error aislado de pose. Error fatal de pose requiere
Stop/Start global; reconexión RTSP sigue siendo automática.

El usuario confirmó una prueba física: cortar alimentación de una cámara mostró
desconexión en React y, al volver la alimentación, se reconectó automáticamente.
Esto es evidencia aportada por el usuario; no se atribuye al agente esa maniobra.
La validación adicional aislada está en SECURITY-POINT2-REPORT.md.

Respaldo de código previo: backups/security_point2_20261013_190706/.
