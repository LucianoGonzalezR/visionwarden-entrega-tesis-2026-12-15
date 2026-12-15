# SQLite de VisionWarden: esquema fuente vigente

Actualizado el 09/12/2026 con Gmail OAuth2. Diez tablas de aplicación: las seis
originales, dos de compatibilidad SMTP y dos de Gmail. El exe/instalador 0.8.2
anterior conserva el esquema de ocho tablas hasta que se actualice y migre.

En `operational_state`, `initial_setup_completed='1'` y
`gmail_setup_completed='1'` indican que se completó u omitió el asistente.
Estos indicadores no contienen tokens ni credenciales.

```mermaid
erDiagram
    cameras o|--o{ fall_events : "camera_id; SET NULL"
    cameras {
        INTEGER id PK
        TEXT name
        TEXT location
        TEXT source_url
        INTEGER enabled
        INTEGER position UK
        TEXT connection_json "nullable; sin contraseña"
        TEXT credential_ref "nullable; WinVault RTSP"
    }
    fall_events {
        INTEGER id PK
        INTEGER camera_id FK "nullable"
        TEXT detected_at
        REAL confidence "nullable"
        TEXT status
        TEXT status_updated_at
        TEXT status_source
        REAL duration_seconds "nullable"
        TEXT resolved_at "nullable"
        TEXT acknowledged_at "nullable"
    }
    app_settings {
        INTEGER id PK "única fila 1"
        TEXT sensitivity
        TEXT notification_email "nullable; destinatario"
    }
    interface_preferences {
        INTEGER id PK "única fila 1"
        INTEGER only_alerts
        INTEGER last_cleared_event_id "sin FK"
        INTEGER show_keypoints
    }
    credential_cleanup {
        TEXT reference PK "limpieza RTSP pendiente"
    }
    operational_state {
        TEXT key PK
        TEXT value
    }
    smtp_settings {
        INTEGER id PK "única fila 1"
        TEXT mode "LEGACY, SMTP, DISABLED"
        TEXT host
        INTEGER port "1..65535; default 587"
        TEXT username
        TEXT sender_email "remitente"
        TEXT credential_ref "nullable; WinVault SMTP"
    }
    smtp_credential_cleanup {
        TEXT reference PK "limpieza SMTP pendiente"
    }
    gmail_oauth_settings {
        INTEGER id PK "única fila 1"
        TEXT email "remitente Google; default vacío"
        TEXT google_sub "identificador Google; default vacío"
        TEXT credential_ref "nullable; WinVault GmailOAuth2"
        TEXT status "NOT_CONFIGURED, CONNECTED, RECONNECT_REQUIRED"
        TEXT connected_at "nullable; ISO con offset horario"
        TEXT updated_at "obligatorio; default vacío"
        TEXT last_error_code "nullable; código sanitizado"
    }
    gmail_credential_cleanup {
        TEXT reference PK "limpieza OAuth pendiente"
    }
```

La única FK declarada sigue siendo `fall_events.camera_id → cameras.id`,
nullable y con `ON DELETE SET NULL`. Las cuatro tablas de correo no agregan FK.
Las referencias `credential_ref` apuntan a Windows Credential Manager, no a
otra tabla SQLite. Las colas de limpieza usan la referencia como PK para evitar
tareas duplicadas. `sqlite_sequence` es una tabla interna de SQLite para los
contadores autoincrementales y no se cuenta entre las diez de aplicación.

En `gmail_oauth_settings`, todos los campos salvo `credential_ref`,
`connected_at` y `last_error_code` son NOT NULL; `id` está restringido a 1.
`email` y `google_sub` comienzan vacíos. `status` tiene CHECK sobre los tres
valores indicados y default `NOT_CONFIGURED`. No se declara UNIQUE para email
o google_sub: existe una sola cuenta remitente por instalación.

No hay columnas de contraseña, refresh token o access token. La separación
remitente/destinatario es explícita: `gmail_oauth_settings.email` envía cuando
Gmail está conectado; `smtp_settings.sender_email` es compatibilidad previa;
`app_settings.notification_email` recibe. `google_sub` es un identificador de
cuenta persistido y debe considerarse un metadato personal.

La migración añade las tablas Gmail y su fila inicial sin eliminar cámaras,
eventos o ajustes; antes de migrar una base existente se crea el backup
consistente previsto por el backend. El refresh token queda en WinVault;
access token, código OAuth, state y PKCE quedan en memoria.

SQLite no está cifrada; metadatos no secretos pueden leerse con acceso al archivo.
Token de sesión, video, pose, features y trayectorias no se agregan a SQLite.
El detalle OAuth y sus límites están en [GMAIL-OAUTH2-CONTRACT.md](GMAIL-OAUTH2-CONTRACT.md).
