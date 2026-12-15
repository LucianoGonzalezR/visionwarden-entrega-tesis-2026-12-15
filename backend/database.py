
"""Persistencia SQLite de VisionWarden.

Tablas de producto y mantenimiento, sin usuarios ni biometría.
Estados: FALL_DETECTED, RECOVERED, ASSISTED, UNKNOWN.
Las decisiones manuales tienen prioridad sobre el detector.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime
from pathlib import Path
from .app_paths import data_root, desktop_mode
from .compatibilidad_datos import database_path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_FILE = database_path(data_root()) if desktop_mode() else Path(os.getenv(
    "VISIONWARDEN_DB_PATH",
    str(PROJECT_ROOT / "data_visionwarden" / "visionwarden.sqlite3"),
))

EVENT_STATUSES = (
    "FALL_DETECTED",
    "RECOVERED",
    "ASSISTED",
    "UNKNOWN",
)

EVENT_COLUMNS = """
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER REFERENCES cameras(id) ON DELETE SET NULL,
    detected_at TEXT NOT NULL,
    confidence REAL,
    status TEXT NOT NULL CHECK(
        status IN ('FALL_DETECTED','RECOVERED','ASSISTED','UNKNOWN')
    ),
    status_updated_at TEXT NOT NULL,
    status_source TEXT NOT NULL DEFAULT 'AUTO'
        CHECK(status_source IN ('AUTO','MANUAL')),
    duration_seconds REAL,
    resolved_at TEXT,
    acknowledged_at TEXT
"""


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


@contextmanager
def connection():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_FILE), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=15000")
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _has_table(con, name):
    return con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _columns(con, table):
    return {
        row["name"]
        for row in con.execute(f"PRAGMA table_info({table})")
    }


def _create_tables(con):
    con.execute("""
        CREATE TABLE IF NOT EXISTS cameras (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT 'env:VISIONWARDEN_RTSP_URL',
            enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
            position INTEGER NOT NULL UNIQUE CHECK(position BETWEEN 1 AND 4)
        )
    """)

    con.execute(
        f"CREATE TABLE IF NOT EXISTS fall_events ({EVENT_COLUMNS})"
    )

    con.execute("""
        CREATE TABLE IF NOT EXISTS app_settings (
            id INTEGER PRIMARY KEY CHECK(id=1),
            sensitivity TEXT NOT NULL DEFAULT 'HIGH'
                CHECK(sensitivity IN ('MEDIUM','HIGH','VERY_HIGH')),
            notification_email TEXT
        )
    """)

    con.execute("""
        CREATE TABLE IF NOT EXISTS interface_preferences (
            id INTEGER PRIMARY KEY CHECK(id=1),
            only_alerts INTEGER NOT NULL DEFAULT 0
                CHECK(only_alerts IN (0,1)),
            last_cleared_event_id INTEGER NOT NULL DEFAULT 0,
            show_keypoints INTEGER NOT NULL DEFAULT 1
                CHECK(show_keypoints IN (0,1))
        )
    """)


def _backup_database(con):
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    backup = DB_FILE.with_name(DB_FILE.name + ".backup_" + stamp)
    with closing(sqlite3.connect(str(backup))) as destination:
        con.backup(destination)
    return backup


def _migrate_camera_connections(con):
    for column in ("connection_json", "credential_ref"):
        if column not in _columns(con, "cameras"):
            con.execute(f"ALTER TABLE cameras ADD COLUMN {column} TEXT")
    con.execute("""
        CREATE TABLE IF NOT EXISTS credential_cleanup (
            reference TEXT PRIMARY KEY
        )
    """)


def reset_pending():
    with connection() as con:
        if not _has_table(con, 'operational_state'):
            return False
        row = con.execute("SELECT value FROM operational_state WHERE key='reset_pending'").fetchone()
        return bool(row and row[0] == '1')


def _migrate_event_statuses(con):
    """Recrear CHECK de status sin perder registros ni IDs."""
    con.execute(
        f"CREATE TABLE fall_events_v2 ({EVENT_COLUMNS})"
    )

    con.execute("""
        INSERT INTO fall_events_v2 (
            id, camera_id, detected_at, confidence, status,
            status_updated_at, status_source, duration_seconds,
            resolved_at, acknowledged_at
        )
        SELECT
            id,
            camera_id,
            detected_at,
            confidence,
            CASE status
                WHEN 'ON_GROUND' THEN 'FALL_DETECTED'
                WHEN 'ACTIVE' THEN 'FALL_DETECTED'
                WHEN 'FALL_DETECTED' THEN 'FALL_DETECTED'
                WHEN 'RECOVERED' THEN 'RECOVERED'
                WHEN 'ASSISTED' THEN 'ASSISTED'
                ELSE 'UNKNOWN'
            END,
            status_updated_at,
            CASE
                WHEN status_source='MANUAL' THEN 'MANUAL'
                ELSE 'AUTO'
            END,
            duration_seconds,
            resolved_at,
            acknowledged_at
        FROM fall_events
    """)

    con.execute("DROP TABLE fall_events")
    con.execute(
        "ALTER TABLE fall_events_v2 RENAME TO fall_events"
    )


def _migrate_legacy_database(con):
    """Compatibilidad con el esquema anterior que tenía cameras.zone."""
    for table in ("fall_events", "cameras", "app_settings"):
        if _has_table(con, table):
            con.execute(
                f"ALTER TABLE {table} RENAME TO _legacy_{table}"
            )

    _create_tables(con)

    con.execute("""
        INSERT INTO cameras (
            id, name, location, source_url, enabled, position
        )
        SELECT
            id, name, zone, 'env:VISIONWARDEN_RTSP_URL', enabled,
            CASE WHEN id BETWEEN 1 AND 4 THEN id ELSE 1 END
        FROM _legacy_cameras
    """)

    if _has_table(con, "_legacy_fall_events"):
        con.execute("""
            INSERT INTO fall_events (
                id, camera_id, detected_at, confidence, status,
                status_updated_at, status_source, duration_seconds,
                resolved_at, acknowledged_at
            )
            SELECT
                id,
                camera_id,
                detected_at,
                initial_probability,
                CASE status
                    WHEN 'ACTIVE' THEN 'FALL_DETECTED'
                    WHEN 'ON_GROUND' THEN 'FALL_DETECTED'
                    WHEN 'RECOVERED' THEN 'RECOVERED'
                    WHEN 'ASSISTED' THEN 'ASSISTED'
                    ELSE 'UNKNOWN'
                END,
                updated_at,
                CASE
                    WHEN status='RESOLVED_MANUALLY' THEN 'MANUAL'
                    ELSE 'AUTO'
                END,
                event_elapsed_s,
                CASE WHEN status='RECOVERED' THEN NULL ELSE resolved_at END,
                CASE WHEN status='RESOLVED_MANUALLY'
                     THEN resolved_at ELSE NULL END
            FROM _legacy_fall_events
        """)

    for table in (
        "_legacy_fall_events",
        "_legacy_cameras",
        "_legacy_app_settings",
    ):
        if _has_table(con, table):
            con.execute(f"DROP TABLE {table}")


def init_db():
    """Inicialización y migraciones idempotentes con respaldo previo."""
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(str(DB_FILE), timeout=15) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=15000")

        fresh = not _has_table(con, "cameras")

        legacy = (
            not fresh
            and "zone" in _columns(con, "cameras")
        )

        events_need_migration = False
        if not legacy and _has_table(con, "fall_events"):
            schema = con.execute("""
                SELECT sql FROM sqlite_master
                WHERE type='table' AND name='fall_events'
            """).fetchone()

            events_need_migration = (
                schema is not None
                and "FALL_DETECTED" not in (schema["sql"] or "")
            )

        preferences_need_migration = (
            _has_table(con, "interface_preferences")
            and "show_keypoints"
            not in _columns(con, "interface_preferences")
        )

        connections_need_migration = (
            not fresh and ("connection_json" not in _columns(con, "cameras")
                           or "credential_ref" not in _columns(con, "cameras")
                           or not _has_table(con, "credential_cleanup"))
        )
        operations_need_migration = not fresh and not _has_table(con, 'operational_state')
        smtp_need_migration = not fresh and not _has_table(con,'smtp_settings')
        gmail_need_migration = not fresh and (not _has_table(con,'gmail_oauth_settings')
                                            or not _has_table(con,'gmail_credential_cleanup'))

        if (
            legacy
            or events_need_migration
            or preferences_need_migration
            or connections_need_migration
            or operations_need_migration
            or smtp_need_migration
            or gmail_need_migration
        ):
            backup = _backup_database(con)
            from .operational_logs import technical
            technical('database_migration')

        con.execute("PRAGMA foreign_keys=OFF")
        con.execute("BEGIN IMMEDIATE")

        try:
            if legacy:
                _migrate_legacy_database(con)
            else:
                _create_tables(con)

                if events_need_migration:
                    _migrate_event_statuses(con)

            if (
                "show_keypoints"
                not in _columns(con, "interface_preferences")
            ):
                con.execute("""
                    ALTER TABLE interface_preferences
                    ADD COLUMN show_keypoints INTEGER NOT NULL DEFAULT 1
                    CHECK(show_keypoints IN (0,1))
                """)

            _migrate_camera_connections(con)
            con.execute('CREATE TABLE IF NOT EXISTS operational_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            con.execute("""CREATE TABLE IF NOT EXISTS smtp_settings (
                id INTEGER PRIMARY KEY CHECK(id=1),
                mode TEXT NOT NULL CHECK(mode IN ('LEGACY','SMTP','DISABLED')),
                host TEXT NOT NULL DEFAULT '', port INTEGER NOT NULL DEFAULT 587 CHECK(port BETWEEN 1 AND 65535),
                username TEXT NOT NULL DEFAULT '', sender_email TEXT NOT NULL DEFAULT '', credential_ref TEXT
            )""")
            con.execute('CREATE TABLE IF NOT EXISTS smtp_credential_cleanup (reference TEXT PRIMARY KEY)')
            con.execute('INSERT OR IGNORE INTO smtp_settings (id,mode) VALUES (1,?)',
                        ('DISABLED' if desktop_mode() else 'LEGACY',))
            con.execute("""CREATE TABLE IF NOT EXISTS gmail_oauth_settings (
                id INTEGER PRIMARY KEY CHECK(id=1),
                email TEXT NOT NULL DEFAULT '',
                google_sub TEXT NOT NULL DEFAULT '',
                credential_ref TEXT,
                status TEXT NOT NULL DEFAULT 'NOT_CONFIGURED'
                    CHECK(status IN ('NOT_CONFIGURED','CONNECTED','RECONNECT_REQUIRED')),
                connected_at TEXT,
                updated_at TEXT NOT NULL DEFAULT '',
                last_error_code TEXT
            )""")
            con.execute('CREATE TABLE IF NOT EXISTS gmail_credential_cleanup (reference TEXT PRIMARY KEY)')
            con.execute('INSERT OR IGNORE INTO gmail_oauth_settings(id) VALUES (1)')

            con.execute("""
                CREATE INDEX IF NOT EXISTS idx_fall_events_date
                ON fall_events(detected_at DESC)
            """)

            if (fresh or legacy) and not desktop_mode():
                con.execute("""
                    INSERT OR IGNORE INTO cameras (
                        id, name, location, source_url, enabled, position
                    ) VALUES (
                        1, 'EZVIZ H8c', 'Zona principal',
                        'env:VISIONWARDEN_RTSP_URL', 1, 1
                    )
                """)

            con.execute("""
                INSERT OR IGNORE INTO app_settings (
                    id, sensitivity, notification_email
                ) VALUES (1,'HIGH',NULL)
            """)

            con.execute("""
                INSERT OR IGNORE INTO interface_preferences (
                    id, only_alerts, last_cleared_event_id, show_keypoints
                ) VALUES (1,0,0,1)
            """)

            # Tras reiniciar no afirmar que una caída automática
            # sigue activa. Jamás modificar decisiones manuales.
            con.execute("""
                UPDATE fall_events
                SET status='UNKNOWN', status_updated_at=?
                WHERE status='FALL_DETECTED'
                  AND status_source='AUTO'
                  AND resolved_at IS NULL
            """, (now_iso(),))

            errors = con.execute("PRAGMA foreign_key_check").fetchall()
            if errors:
                raise RuntimeError(
                    "La migración dejó referencias SQLite inválidas."
                )

            con.commit()

        except Exception:
            con.rollback()
            raise
        finally:
            con.execute("PRAGMA foreign_keys=ON")


def _row(row):
    return dict(row) if row is not None else None


# ============================================================
# CÁMARAS
# ============================================================

def list_cameras():
    with connection() as con:
        return [
            dict(row)
            for row in con.execute(
                "SELECT * FROM cameras ORDER BY position"
            )
        ]


def get_camera(camera_id):
    with connection() as con:
        return _row(con.execute(
            "SELECT * FROM cameras WHERE id=?",
            (camera_id,),
        ).fetchone())


def selected_camera():
    """Single-camera processing: earliest created enabled camera, independent of position."""
    with connection() as con:
        return _row(con.execute(
            "SELECT * FROM cameras WHERE enabled=1 ORDER BY id LIMIT 1"
        ).fetchone())


def selected_camera_id():
    camera = selected_camera()
    return camera["id"] if camera else None


def create_camera(
    *, name, location="", source_url="", enabled=True, position
):
    with connection() as con:
        con.execute("""
            INSERT INTO cameras (
                name, location, source_url, enabled, position
            ) VALUES (?,?,?,?,?)
        """, (name, location, source_url, int(enabled), position))
        new_id = con.execute(
            "SELECT last_insert_rowid()"
        ).fetchone()[0]

    return get_camera(new_id)


def update_camera(camera_id, **fields):
    allowed = {
        "name", "location", "source_url", "enabled", "position"
    }
    fields = {
        k: v for k, v in fields.items()
        if k in allowed and v is not None
    }

    if not fields:
        return get_camera(camera_id)

    with connection() as con:
        setters = ",".join(f"{key}=?" for key in fields)
        values = [
            int(value) if key == "enabled" else value
            for key, value in fields.items()
        ]
        con.execute(
            f"UPDATE cameras SET {setters} WHERE id=?",
            (*values, camera_id),
        )

    return get_camera(camera_id)


def delete_camera(camera_id):
    with connection() as con:
        cursor = con.execute(
            "DELETE FROM cameras WHERE id=?",
            (camera_id,),
        )
        return cursor.rowcount > 0


# ============================================================
# CONFIGURACIÓN
# ============================================================

def get_settings():
    with connection() as con:
        return _row(con.execute("""
            SELECT sensitivity, notification_email
            FROM app_settings WHERE id=1
        """).fetchone())


def update_settings(**values):
    fields = {
        k: v for k, v in values.items()
        if k in ("sensitivity", "notification_email")
    }

    if fields:
        with connection() as con:
            setters = ",".join(f"{key}=?" for key in fields)
            con.execute(
                f"UPDATE app_settings SET {setters} WHERE id=1",
                tuple(fields.values()),
            )

    return get_settings()


# ============================================================
# PREFERENCIAS DE INTERFAZ
# ============================================================

def get_preferences():
    with connection() as con:
        row = _row(con.execute("""
            SELECT only_alerts, last_cleared_event_id, show_keypoints
            FROM interface_preferences WHERE id=1
        """).fetchone())

    if row is None:
        return None

    row["only_alerts"] = bool(row["only_alerts"])
    row["show_keypoints"] = bool(row["show_keypoints"])
    return row


def update_preferences(**values):
    allowed = {
        "only_alerts",
        "last_cleared_event_id",
        "show_keypoints",
    }

    fields = {
        k: v for k, v in values.items()
        if k in allowed and v is not None
    }

    if fields:
        with connection() as con:
            setters = ",".join(f"{key}=?" for key in fields)
            data = [
                int(v) if k in ("only_alerts", "show_keypoints")
                else v
                for k, v in fields.items()
            ]
            con.execute(
                f"UPDATE interface_preferences SET {setters} WHERE id=1",
                tuple(data),
            )

    return get_preferences()


# ============================================================
# EVENTOS
# ============================================================

def list_events(limit=100, status=None):
    sql = "SELECT * FROM fall_events"
    params = []

    if status is not None:
        if status not in EVENT_STATUSES:
            raise ValueError(f"Estado inválido: {status}")
        sql += " WHERE status=?"
        params.append(status)

    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)

    with connection() as con:
        return [
            dict(row)
            for row in con.execute(sql, params)
        ]


def get_event(event_id):
    with connection() as con:
        return _row(con.execute(
            "SELECT * FROM fall_events WHERE id=?",
            (event_id,),
        ).fetchone())


def start_event(camera_id, confidence=None):
    stamp = now_iso()

    with connection() as con:
        con.execute("""
            INSERT INTO fall_events (
                camera_id, detected_at, confidence,
                status, status_updated_at, status_source
            ) VALUES (?, ?, ?, 'FALL_DETECTED', ?, 'AUTO')
        """, (camera_id, stamp, confidence, stamp))

        event_id = con.execute(
            "SELECT last_insert_rowid()"
        ).fetchone()[0]

    return get_event(event_id)


def update_engine_event(event_id, action, duration_s=None):
    """Nunca sobrescribe un estado establecido manualmente."""
    mapping = {
        "TRACK_LOST": "UNKNOWN",
        "TRACK_REACQUIRED": "FALL_DETECTED",
        "CLOSE": "RECOVERED",
    }

    if action not in mapping:
        raise ValueError(action)

    status = mapping[action]
    stamp = now_iso()

    with connection() as con:
        con.execute("""
            UPDATE fall_events
            SET status=?,
                status_updated_at=?,
                status_source='AUTO',
                duration_seconds=
                    CASE WHEN ?='CLOSE'
                        THEN ? ELSE duration_seconds END
            WHERE id=?
              AND status_source='AUTO'
              AND status NOT IN ('RECOVERED','ASSISTED')
        """, (
            status,
            stamp,
            action,
            duration_s,
            event_id,
        ))

    return get_event(event_id)


def set_event_status(event_id, status):
    """Cambio manual autoritativo del estado de un evento."""
    if status not in EVENT_STATUSES:
        raise ValueError(f"Estado inválido: {status}")

    stamp = now_iso()

    with connection() as con:
        current = con.execute(
            "SELECT id FROM fall_events WHERE id=?",
            (event_id,),
        ).fetchone()

        if current is None:
            return None

        con.execute("""
            UPDATE fall_events
            SET status=?,
                status_source='MANUAL',
                status_updated_at=?
            WHERE id=?
        """, (status, stamp, event_id))

    return get_event(event_id)


def acknowledge_event(event_id):
    with connection() as con:
        con.execute("""
            UPDATE fall_events
            SET acknowledged_at=COALESCE(acknowledged_at,?)
            WHERE id=?
        """, (now_iso(), event_id))

    return get_event(event_id)


def resolve_event(event_id):
    """Compatibilidad con API anterior; no altera status."""
    with connection() as con:
        con.execute("""
            UPDATE fall_events
            SET resolved_at=COALESCE(resolved_at,?)
            WHERE id=?
        """, (now_iso(), event_id))

    return get_event(event_id)


def clear_quick_view():
    with connection() as con:
        max_id = con.execute("""
            SELECT COALESCE(MAX(id),0) FROM fall_events
        """).fetchone()[0]

        con.execute("""
            UPDATE interface_preferences
            SET last_cleared_event_id=?
            WHERE id=1
        """, (max_id,))

    return get_preferences()


def summary():
    with connection() as con:
        row = con.execute("""
            SELECT
                COUNT(*) AS total_events,
                COUNT(*) FILTER (
                    WHERE status='FALL_DETECTED'
                ) AS fall_detected,
                COUNT(*) FILTER (
                    WHERE status='FALL_DETECTED'
                ) AS on_ground,
                COUNT(*) FILTER (
                    WHERE status='UNKNOWN'
                ) AS unknown,
                COUNT(*) FILTER (
                    WHERE status='RECOVERED'
                ) AS recovered,
                COUNT(*) FILTER (
                    WHERE status='ASSISTED'
                ) AS assisted,
                COUNT(*) FILTER (
                    WHERE acknowledged_at IS NULL
                ) AS unacknowledged
            FROM fall_events
        """).fetchone()

        return {
            key: int(row[key] or 0)
            for key in row.keys()
        }
