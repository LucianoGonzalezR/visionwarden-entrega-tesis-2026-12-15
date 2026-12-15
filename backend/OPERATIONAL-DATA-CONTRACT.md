# VisionWarden · datos operativos, logs y restablecimiento

Implementado el 12 de octubre de 2026; actualizado para multicámara, sesiones y retención el 13 de octubre. API 0.7.0. React no fue modificado. Complemento vigente: SECURITY-RETENTION-CONTRACT.md.

Desde API 0.8.0 hay remitente SMTP configurable y dos tablas auxiliares de correo;
su configuración/credenciales también entran al reset. El escritorio utiliza
carpeta por usuario y namespace distinto del desarrollo. Ver SMTP-SENDER-CONTRACT.md
y DESKTOP-INSTALLATION.md; la referencia anterior de seis tablas corresponde a 0.7.

## Logs normales y diagnóstico

`VISIONWARDEN_LOG_MODE=normal` es el valor predeterminado. Conserva códigos
técnicos de arranque, cierre, migración, conexión/reconexión y errores, con ID de cámara cuando corresponde. No crea CSV
de inferencias, eventos del motor o rendimiento. El historial funcional sigue en
SQLite: OPEN/CLOSE, pérdida/recuperación, prioridad manual, correo y snapshots no
dependen de los CSV. Las sesiones tienen UUID aun sin diagnóstico.

El adaptador funcional no hereda del logger CSV. Se reutilizan únicamente el
formato de inferencias y los cálculos de rendimiento del motor. No se modificaron
Random Forest v2, threshold 0,43, 170 features ni reglas de detección.

Los mensajes técnicos no aceptan textos libres, excepciones completas,
destinatarios, URLs, contraseñas o tokens. Se suprimen prints experimentales por
persona dentro del backend. Uvicorn usa mensajes genéricos sin queries; el
lanzador también desactiva access logs.

Activar diagnóstico antes de iniciar el backend:

```powershell
$env:VISIONWARDEN_LOG_MODE = 'diagnostic'
python -m uvicorn backend.api:app --host 127.0.0.1 --port 8000
```

Desactivar: detener backend, ejecutar `$env:VISIONWARDEN_LOG_MODE = 'normal'` y
reiniciar. Es independiente de `FALLGUARD_VIDEO_MODE` y de `show_keypoints`.

Salida: `<carpeta de SQLite>/operational_logs/`, por defecto
`data_fallguard/operational_logs/`. Archivos planos por UUID de sesión y segmento:

- `technical_<uuid>_<segmento>.log`: códigos técnicos.
- `inferences_<uuid>_<segmento>.csv`: columnas detalladas existentes de inferencias.
- `events_<uuid>_<segmento>.csv`: acciones del motor y medidas del evento.
- `performance_<uuid>_<segmento>.csv`: métricas existentes de rendimiento.

Los CSV agregan `camera_id`, `session_id` y `sqlite_event_id`. `event_id` sigue
siendo el ID del motor. Se persiste OPEN antes de registrar la correlación y se
registra CLOSE antes de retirar su vínculo de memoria. Cuando no hay evento
individual asociado, `sqlite_event_id` está vacío.

El diagnóstico contiene tracking y medidas derivadas de pose; no debe describirse
como anónimo. No guarda nombres, ubicaciones, emails, URLs, credenciales, imágenes,
video, keypoints completos ni el vector de 170 features. Sólo admite números,
timestamps y etiquetas técnicas conocidas. Los errores de escritura diagnóstica
no desactivan la persistencia funcional ni las notificaciones.

## Conservación y límites

| Variable | Valor predeterminado |
| --- | --- |
| `VISIONWARDEN_LOG_SEGMENT_MB` | 2 MiB por segmento |
| `VISIONWARDEN_LOG_TOTAL_MB` | 64 MiB globales de logs administrados, incluidos los activos |
| `VISIONWARDEN_LOG_RETENTION_DAYS` | 7 días; configurable entre 1 y 7 |

Los tamaños son enteros positivos. El tope global debe admitir al menos cuatro
segmentos: técnico y tres CSV. En multicámara hay tres CSV activos por cámara y
un archivo técnico global: para cuatro cámaras se recomienda presupuesto de al
menos trece segmentos (26 MiB con segmentos de 2 MiB). El valor por defecto de
64 MiB permite ese conjunto. Si se configura menos espacio, se pueden omitir
escrituras diagnósticas para respetar el límite. 64 MiB es un límite
inicial moderado para diagnóstico local sin crecimiento indefinido; puede
aumentarse según las necesidades del equipo.

Se cambia de segmento por tamaño o antigüedad. Se eliminan cerrados vencidos y
después los cerrados más antiguos necesarios para respetar el tope. No se borra un
archivo abierto: los activos vencidos se cierran antes de limpiarlos. Hay limpieza
al iniciar/escribir y mantenimiento cada 60 segundos mientras el backend está
activo. El tamaño puede eliminar datos antes de siete días.

Si un archivo no puede eliminarse, no se promete el cumplimiento de su vencimiento
hasta corregir permisos. Si no puede liberarse presupuesto, se omiten nuevas
escrituras antes de superar el tope; la detección sigue funcionando.

La limpieza sólo considera nombres administrados en el directorio operativo,
sin purga recursiva ni borrado de archivos ajenos. `logs_fallguard_realtime/`
permanece como evidencia experimental. Siete días y 64 MiB aplican a logs, no al
historial SQLite: los casos cerrados vencen a los 60 días desde detección;
los pendientes permanecen hasta cierre explícito. Los backups de migración tienen
máximo siete días y se retiran antes de purgar casos que pudieran conservar.
Detalle de esa política en SECURITY-RETENTION-CONTRACT.md.

## Contrato del endpoint para React

`POST /api/maintenance/reset`, Content-Type `application/json`:

```json
{"confirmation":"RESET_OPERATIONAL_DATA"}
```

La señal literal es obligatoria. Omitirla, enviar false u otro texto devuelve 422
sin iniciar el reset. No es autenticación de usuarios ni contraseña: continúan
las restricciones locales de peer, Host y Origin y se exige el header de sesión
X-VisionWarden-Session. CORS no identifica al operador; la señal literal de reset
no reemplaza ese token.

El botón React debe mostrar el alcance y pedir confirmación visible. Cancelar el
diálogo no envía requests. Al confirmar, bloquear acciones mientras espera y usar
un timeout específico de 120 segundos: el helper actual de 8 segundos requiere
adaptación en el frontend. Sólo mostrar éxito con HTTP 200 y `complete === true`.
Después, limpiar caches/estado React y recargar cámaras, eventos, preferencias,
settings y monitor. Si falla, mostrar categorías pendientes y permitir repetir
el mismo endpoint con nueva confirmación.

Ejemplo independiente del helper actual:

```js
const response = await fetch(`${apiBase}/api/maintenance/reset`, {
  method: 'POST',
  headers: {'Content-Type': 'application/json', 'X-VisionWarden-Session': sessionToken},
  credentials: 'include',
  body: JSON.stringify({confirmation: 'RESET_OPERATIONAL_DATA'}),
  signal: AbortSignal.timeout(120000),
});
const result = await response.json();
const success = response.ok && result.complete === true;
```

Un timeout o desconexión del cliente no revierte una eliminación ya iniciada. No
hay cancelación a mitad del reset ni restauración posterior. Una llamada
simultánea recibe 409 con `RESET_BUSY`.

Respuesta completa, HTTP 200:

```json
{
  "complete": true,
  "retry_required": false,
  "categories": {
    "resources": {"ok":true,"error_code":null},
    "paths": {"ok":true,"error_code":null},
    "database": {"ok":true,"error_code":null},
    "credentials": {"ok":true,"pending_count":0,"error_code":null},
    "logs": {"ok":true,"pending_count":0,"error_code":null},
    "backups": {"ok":true,"pending_count":0,"error_code":null},
    "database_files": {"ok":true,"error_code":null}
  }
}
```

Puede incluir `pending_count: null` donde no se usa contador. Un resultado parcial
devuelve HTTP 503, `complete: false`, `retry_required: true`, categorías evaluadas y
errores seguros. Las categorías no alcanzadas pueden omitirse; no implican éxito.

Códigos: `RESET_BUSY`, `REQUESTS_BUSY`, `RESOURCES_BUSY`, `UNSAFE_OPERATIONAL_PATH`,
`DATABASE_RESET_FAILED`, `CREDENTIAL_CLEANUP_PENDING`, `FILE_CLEANUP_PENDING`,
`DATABASE_FILES_PENDING`. No devuelve secretos, rutas, referencias ni excepciones.

## Alcance del reset

1. Bloquea operaciones nuevas y espera solicitudes admitidas y background tasks.
   Detiene IA/captura, espera correos ya iniciados y cierra recursos, streams y
   WebSockets. Si siguen vivos recursos, no inicia el borrado.
2. Valida rutas absolutas, pertenencia al ámbito y ausencia de enlaces/junctions
   antes de eliminar. No hace eliminación recursiva de directorios.
3. Borra cámaras y eventos. Reinicia sus contadores sólo en este reset explícito;
   borrar/recrear cámaras normalmente sigue usando IDs crecientes.
4. Recupera `sensitivity: HIGH`, `notification_email: null`, `only_alerts: false`,
   `last_cleared_event_id: 0`, `show_keypoints: true`. IA STOPPED, sin sesión,
   tracks ni JPEG; todas las capturas sin frames; `monitoring.camera_id: null`,
   `monitoring.camera_ids: []`, `monitoring.cameras: []`, `monitoring_enabled: false`.
5. Elimina únicamente las credenciales RTSP propias del namespace de cámaras de
   VisionWarden: actuales, pendientes y revisiones huérfanas enumerables de ese
   namespace. No borra otras credenciales del usuario.
6. Borra logs administrados y backups con patrón exacto
   `<nombre SQLite>.backup_AAAAMMDD_HHMMSS[_microsegundos]` en la carpeta de la base.
7. Conserva SQLite vacía con esquema; usa secure_delete, checkpoint, VACUUM y cierre
   de WAL, y limpia auxiliares `-wal`, `-shm`, `-journal` cuando puede liberarlos.
8. Conserva referencias de credenciales pendientes para reintentar. Tras comenzar
   a borrar, `operational_state.reset_pending` mantiene el bloqueo al reiniciar.
   Mientras esté pendiente, la API normal devuelve 503; OpenAPI y el reset quedan
   disponibles. Una repetición confirmada completa lo pendiente.

Si falla antes de borrar, la barrera sigue bloqueada en ese proceso; no se puede
garantizar un indicador durable cuando todavía no pudo escribirse en SQLite.
No puede controlar otros procesos que mantengan la base o archivos abiertos:
esos conflictos deben resolverse antes de reintentar.

Es eliminación lógica y limpieza de archivos, no borrado forense irrecuperable.
No garantiza borrado en bloques del disco/SSD, restauración Windows o copias
externas hechas por terceros.

## Exclusiones y distribución

Se conservan código, ejecutable, modelos, recursos de UI, datasets, evaluaciones,
sesiones experimentales antiguas, backups de código, archivos ajenos y secretos
de desarrollo. No elimina `.env`, credenciales OAuth ni correos ya recibidos o
grabaciones de cámaras/NVR/servicios externos.

La URL Legacy o SMTP que permanezcan en `.env` están fuera del reset. Sin embargo,
las tablas conservadas vacías evitan volver a importar una cámara Legacy al
reiniciar. Las nuevas cámaras deben configurarse voluntariamente.

Datasets, evaluaciones, logs experimentales, `.env`, `credentials.json`,
`client_secrets.json`, backups de desarrollo y herramientas de entrenamiento no
deben incluirse en la distribución. No se creó un instalador/empaquetador que
acredite automáticamente ese filtrado: debe validarse al preparar el paquete.

## Migración y validación

Se agrega `operational_state(key,value)` idempotentemente en el próximo inicio,
con backup previo. No se migró ni reseteó la base real durante las pruebas.

Nuevos: `operational_logs.py`, `runtime_logging.py`, `operation_gate.py`,
`operational_reset.py`, este contrato y `tests/test_operational_privacy.py`.
Modificados: API, database, runtime, capture, notifications, camera_credentials,
camera_service, start_local.ps1, tests/conftest.py y README.

Respaldo previo de código: `backups/operational_privacy_20261012_203007/`.

Validación: normal/diagnóstico con clases reales de formato y métricas, efectos
funcionales y mails simulados, correlación, fallos de CSV, sanitización, rotación,
vencimiento, tope, preservación de activos/ajenos, confirmación/cancelación previa,
reset completo/repetido, fallos parciales y reintentos, bloqueo de recursos/rutas,
reinicio pendiente, reconfiguración sin importar Legacy y bundle 170/0,43.
Todos los borrados se prueban con datos temporales y credenciales simuladas;
no se enviaron correos ni se ejecutó reset contra datos o credenciales reales.

Resultado: 81 tests aprobados; una prueba real de symlink omitida por permisos de
Windows, con cobertura adicional de rutas inseguras mediante simulación. Una
advertencia de deprecación del TestClient.
