# Datos persistentes de VisionWarden 0.9.1

Esquema obtenido de una base nueva y vacía creada por la implementación actual. No contiene datos del usuario.

Las contraseñas RTSP y autorizaciones Gmail se guardan en Windows; SQLite conserva referencias y configuración. Los eventos cerrados tienen retención de 60 días desde su detección; los pendientes se conservan hasta cerrarlos.

## app_settings

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| id | INTEGER | 1 |  |  |
| sensitivity | TEXT |  | Sí | 'HIGH' |
| notification_email | TEXT |  |  |  |

## cameras

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| id | INTEGER | 1 |  |  |
| name | TEXT |  | Sí |  |
| location | TEXT |  | Sí | '' |
| source_url | TEXT |  | Sí | 'env:VISIONWARDEN_RTSP_URL' |
| enabled | INTEGER |  | Sí | 1 |
| position | INTEGER |  | Sí |  |
| connection_json | TEXT |  |  |  |
| credential_ref | TEXT |  |  |  |

## credential_cleanup

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| reference | TEXT | 1 |  |  |

## fall_events

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| id | INTEGER | 1 |  |  |
| camera_id | INTEGER |  |  |  |
| detected_at | TEXT |  | Sí |  |
| confidence | REAL |  |  |  |
| status | TEXT |  | Sí |  |
| status_updated_at | TEXT |  | Sí |  |
| status_source | TEXT |  | Sí | 'AUTO' |
| duration_seconds | REAL |  |  |  |
| resolved_at | TEXT |  |  |  |
| acknowledged_at | TEXT |  |  |  |

FK: `camera_id` → `cameras.id`; ON DELETE SET NULL.

## gmail_credential_cleanup

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| reference | TEXT | 1 |  |  |

## gmail_oauth_settings

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| id | INTEGER | 1 |  |  |
| email | TEXT |  | Sí | '' |
| google_sub | TEXT |  | Sí | '' |
| credential_ref | TEXT |  |  |  |
| status | TEXT |  | Sí | 'NOT_CONFIGURED' |
| connected_at | TEXT |  |  |  |
| updated_at | TEXT |  | Sí | '' |
| last_error_code | TEXT |  |  |  |

## interface_preferences

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| id | INTEGER | 1 |  |  |
| only_alerts | INTEGER |  | Sí | 0 |
| last_cleared_event_id | INTEGER |  | Sí | 0 |
| show_keypoints | INTEGER |  | Sí | 1 |

## operational_state

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| key | TEXT | 1 |  |  |
| value | TEXT |  | Sí |  |

## smtp_credential_cleanup

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| reference | TEXT | 1 |  |  |

## smtp_settings

| Campo | Tipo SQLite | PK | NOT NULL | Valor predeterminado |
| --- | --- | --- | --- | --- |
| id | INTEGER | 1 |  |  |
| mode | TEXT |  | Sí |  |
| host | TEXT |  | Sí | '' |
| port | INTEGER |  | Sí | 587 |
| username | TEXT |  | Sí | '' |
| sender_email | TEXT |  | Sí | '' |
| credential_ref | TEXT |  |  |  |

