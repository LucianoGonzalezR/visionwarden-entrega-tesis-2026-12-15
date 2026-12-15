"""Resolved cases only; bounded periodic cleanup and owned SQLite backups."""
import re
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone

from . import database as db
from .operation_gate import gate
from .operational_logs import checked, technical

DAYS = 60
BACKUP_DAYS = 7
INTERVAL_SECONDS = 3600
EXPIRED = "resolved_at IS NOT NULL AND julianday(resolved_at) IS NOT NULL AND julianday(detected_at) <= julianday(?)"


def sweep(now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = (now-timedelta(days=DAYS)).isoformat()
    root = db.DB_FILE.parent.absolute()
    checked(db.DB_FILE, root)
    pattern = re.compile(re.escape(db.DB_FILE.name)+r'\.backup_\d{8}_\d{6}(?:_\d{6})?')
    backups = [checked(p, root) for p in root.iterdir() if pattern.fullmatch(p.name)]
    # Delete redundant snapshots before deleting live rows. If deletion fails,
    # retain rows and retry rather than claiming the data was removed everywhere.
    removed_backups = 0
    with db.connection() as con:
        con.execute('PRAGMA secure_delete=ON')
        con.execute('BEGIN IMMEDIATE')
        expired = con.execute(f'SELECT 1 FROM fall_events WHERE {EXPIRED} LIMIT 1', (cutoff,)).fetchone()
        for path in backups:
            if not path.is_file():
                raise OSError('Backup operativo inválido')
            remove = bool(expired) or now.timestamp()-path.stat().st_mtime >= BACKUP_DAYS*86400
            if not remove:
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=1)) as snapshot:
                    # An old schema is redundant; never migrate backup files.
                    columns = {row[1] for row in snapshot.execute('PRAGMA table_info(fall_events)')}
                    remove = not {'resolved_at', 'detected_at'} <= columns
                    if not remove:
                        remove = bool(snapshot.execute(f'SELECT 1 FROM fall_events WHERE {EXPIRED} LIMIT 1', (cutoff,)).fetchone())
            if remove:
                checked(path, root).unlink()
                removed_backups += 1
        # A single transaction rechecks the predicate and keeps pending cases,
        # camera/configuration rows, counters, and other records intact.
        deleted = con.execute(f'DELETE FROM fall_events WHERE id IN (SELECT id FROM fall_events WHERE {EXPIRED} LIMIT 500)', (cutoff,)).rowcount
    return {'deleted_events': deleted, 'deleted_backups': removed_backups}


class EventRetention:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.last_run = None
        self.last_result = None
        self.error_code = None

    def run(self):
        # Same ordering as reset; never wait for the reset lock after admission.
        if not gate.reset_lock.acquire(blocking=False):
            return False
        admitted = False
        try:
            admitted = gate.enter()
            if not admitted:
                return False
            try:
                result = sweep()
            except (OSError, ValueError, sqlite3.Error):
                with self.lock:
                    self.error_code = 'RETENTION_CLEANUP_PENDING'
                    self.last_run = datetime.now(timezone.utc).isoformat()
                technical('retention_error')
                return False
            with self.lock:
                self.last_run = datetime.now(timezone.utc).isoformat()
                self.last_result = result
                self.error_code = None
            if result['deleted_events'] or result['deleted_backups']:
                technical('retention_cleanup')
            return True
        finally:
            if admitted:
                gate.leave()
            gate.reset_lock.release()

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        with self.lock:
            self.last_run = self.last_result = self.error_code = None
        self.run()
        def maintain():
            delay = 60 if self.error_code or (self.last_result or {}).get('deleted_events') == 500 else INTERVAL_SECONDS
            while not self.stop_event.wait(delay):
                self.run()
                delay = 60 if self.error_code or (self.last_result or {}).get('deleted_events') == 500 else INTERVAL_SECONDS
        self.thread = threading.Thread(target=maintain, name='VisionWarden-event-retention', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=20)

    def status(self):
        with self.lock:
            return dict(event_retention_days=DAYS, event_age_from='detected_at',
                        preserve_unresolved=True, resolution_field='resolved_at',
                        backup_retention_days=BACKUP_DAYS, interval_seconds=INTERVAL_SECONDS,
                        last_run_at=self.last_run, last_result=self.last_result,
                        error_code=self.error_code)


retention = EventRetention()
