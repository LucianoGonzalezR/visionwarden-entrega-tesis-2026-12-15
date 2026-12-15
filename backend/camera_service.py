"""SQLite + WinVault writes with durable compensation and serialized mutations.

Credentials are immutable revisions under a stable camera namespace. Stage a
cleanup reference BEFORE writing WinVault. Commit the camera pointer atomically
with retiring the old revision. After a crash only unreferenced revisions are
deleted; active passwords are never removed. Cleanup failures remain queued.
"""
import json
import logging
import threading
import uuid

from . import database as db
from . import camera_credentials as credentials
from .camera_connections import normalize, draft_password
from .operational_logs import technical

LOCK = threading.RLock()
log = logging.getLogger(__name__)


class CameraLimitError(RuntimeError):
    pass


def cleanup_credentials():
    with LOCK, db.connection() as con:
        refs = con.execute("SELECT reference FROM credential_cleanup").fetchall()
        for row in refs:
            ref = row["reference"]
            if con.execute("SELECT 1 FROM cameras WHERE credential_ref=?", (ref,)).fetchone():
                con.execute("DELETE FROM credential_cleanup WHERE reference=?", (ref,))
                continue
            try:
                credentials.delete_password(ref)
            except credentials.CredentialError:
                technical('credential_cleanup_pending')
                continue
            con.execute("DELETE FROM credential_cleanup WHERE reference=?", (ref,))


def save_camera(camera_id=None, *, connection=None, **fields):
    with LOCK:
        current = db.get_camera(camera_id) if camera_id is not None else None
        if camera_id is not None and current is None:
            raise LookupError("Cámara inexistente")
        if connection is not None and fields.get("source_url") is not None:
            raise ValueError("Enviar connection o source_url, no ambos")
        config = normalize(connection) if connection is not None else None
        new_ref = None
        old_ref = (current or {}).get("credential_ref")
        replaces = config is not None or fields.get("source_url") is not None
        target_ref = old_ref
        if config is not None:
            password = draft_password(connection, current)
            # Retain the revision when the password is unchanged.
            if password is not None and (not old_ref or connection.password is not None):
                namespace = old_ref.rsplit("/", 1)[0] if old_ref else "camera/" + uuid.uuid4().hex
                new_ref = namespace + "/" + uuid.uuid4().hex
                with db.connection() as con:
                    con.execute("INSERT INTO credential_cleanup VALUES (?)", (new_ref,))
                try:
                    credentials.set_password(new_ref, password)
                except Exception:
                    cleanup_credentials()
                    raise
                target_ref = new_ref
            elif password is None:
                target_ref = None
        elif replaces:
            target_ref = None
        try:
            with db.connection() as con:
                if current is None:
                    count = con.execute("SELECT COUNT(*) FROM cameras").fetchone()[0]
                    if count >= 4:
                        raise CameraLimitError("Límite de cuatro cámaras alcanzado")
                    cur = con.execute("""INSERT INTO cameras(name,location,source_url,enabled,position)
                        VALUES (?,?,?,?,?)""", (fields["name"], fields.get("location", ""),
                        fields.get("source_url") or "", int(fields.get("enabled", True)), fields["position"]))
                    camera_id = cur.lastrowid
                else:
                    updates = {k: v for k, v in fields.items() if v is not None and
                               k in {"name", "location", "source_url", "enabled", "position"}}
                    if updates:
                        setters = ",".join(f"{key}=?" for key in updates)
                        con.execute(f"UPDATE cameras SET {setters} WHERE id=?", (*updates.values(), camera_id))
                if replaces:
                    con.execute("UPDATE cameras SET connection_json=?,credential_ref=? WHERE id=?",
                                (json.dumps(config) if config else None, target_ref, camera_id))
                    if config is not None:
                        con.execute("UPDATE cameras SET source_url='' WHERE id=?", (camera_id,))
                    if new_ref:
                        con.execute("DELETE FROM credential_cleanup WHERE reference=?", (new_ref,))
                    if old_ref and old_ref != target_ref:
                        con.execute("INSERT OR IGNORE INTO credential_cleanup VALUES (?)", (old_ref,))
        except Exception:
            cleanup_credentials()
            raise
        cleanup_credentials()
        return db.get_camera(camera_id)


def delete_camera(camera_id):
    with LOCK, db.connection() as con:
        row = con.execute("SELECT credential_ref FROM cameras WHERE id=?", (camera_id,)).fetchone()
        if row is None:
            return False
        # Check vault access before deleting metadata. Cleanup remains durable if
        # vault disappears between this check and the post-commit cleanup.
        if row["credential_ref"]:
            credentials.get_password(row["credential_ref"])
            con.execute("INSERT OR IGNORE INTO credential_cleanup VALUES (?)", (row["credential_ref"],))
        con.execute("DELETE FROM cameras WHERE id=?", (camera_id,))
    cleanup_credentials()
    return True
