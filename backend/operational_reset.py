"""Confirmed logical reset, retryable categories and fail-closed admission."""
import re
import sqlite3

from . import database as db, camera_credentials as credentials, camera_service, notifications
from . import operational_logs as logs
from .operation_gate import gate
from .runtime import runtime
from .capture import capture_service
from . import smtp_settings
from . import gmail_oauth,mail_sender

CONFIRMATION = 'RESET_OPERATIONAL_DATA'


def _set_pending(value):
    with db.connection() as con:
        con.execute("INSERT OR REPLACE INTO operational_state VALUES ('reset_pending',?)", (str(int(value)),))


def _database_clear(refs, smtp_refs=(), gmail_refs=()):
    with db.connection() as con:
        con.execute('PRAGMA secure_delete=ON')
        con.execute('BEGIN EXCLUSIVE')
        for ref in refs:
            con.execute('INSERT OR IGNORE INTO credential_cleanup VALUES (?)', (ref,))
        for ref in smtp_refs:
            con.execute('INSERT OR IGNORE INTO smtp_credential_cleanup VALUES (?)', (ref,))
        for ref in gmail_refs:
            con.execute('INSERT OR IGNORE INTO gmail_credential_cleanup VALUES (?)', (ref,))
        con.execute("UPDATE smtp_settings SET mode='DISABLED',host='',port=587,username='',sender_email='',credential_ref=NULL WHERE id=1")
        con.execute("UPDATE gmail_oauth_settings SET email='',google_sub='',credential_ref=NULL,status='NOT_CONFIGURED',connected_at=NULL,updated_at='',last_error_code=NULL WHERE id=1")
        con.execute('DELETE FROM fall_events')
        con.execute('DELETE FROM operational_state WHERE key=?', (smtp_settings.SETUP_KEY,))
        con.execute('DELETE FROM operational_state WHERE key=?', (mail_sender.SETUP_KEY,))
        con.execute('DELETE FROM cameras')
        con.execute("DELETE FROM sqlite_sequence WHERE name IN ('cameras','fall_events')")
        con.execute("UPDATE app_settings SET sensitivity='HIGH',notification_email=NULL WHERE id=1")
        con.execute('UPDATE interface_preferences SET only_alerts=0,last_cleared_event_id=0,show_keypoints=1 WHERE id=1')


def _compact_database():
    # Gates/resources prevent our connections from reopening during checkpoint.
    con = sqlite3.connect(str(db.DB_FILE), timeout=1)
    try:
        result = con.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        if result and result[0] != 0:
            raise OSError('SQLite aún en uso')
        if con.execute('PRAGMA journal_mode=DELETE').fetchone()[0].lower() != 'delete':
            raise OSError('No se pudieron cerrar auxiliares SQLite')
        con.execute('PRAGMA secure_delete=ON')
        con.execute('VACUUM')
        result = con.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
        if result and result[0] != 0:
            raise OSError('SQLite aún en uso')
    finally:
        con.close()


def reset():
    if not gate.reset_lock.acquire(blocking=False):
        return {'complete': False, 'retry_required': True, 'categories': {'resources': {'ok': False, 'error_code': 'RESET_BUSY'}}}
    result = {'complete': False, 'retry_required': True, 'categories': {}}
    categories = result['categories']
    try:
        gate.block()
        gmail_oauth.cancel_authorization()
        if not gate.wait():
            categories['resources'] = {'ok': False, 'error_code': 'REQUESTS_BUSY'}
            return result
        runtime.stop()
        capture_service.stop()
        if (runtime.has_live_threads() or
            capture_service.has_live_threads() or
            not notifications.wait_for_notifications()):
            categories['resources'] = {'ok': False, 'error_code': 'RESOURCES_BUSY'}
            return result
        if not gmail_oauth.wait_authorization():
            categories['resources'] = {'ok': False, 'error_code': 'OAUTH_AUTHORIZATION_BUSY'}
            return result
        gmail_oauth.clear_cache()
        categories['resources'] = {'ok': True, 'error_code': None}
        logs.close()
        # Validate every deletion boundary BEFORE deleting any operational data.
        root = db.DB_FILE.parent.absolute()
        try:
            logs.checked(db.DB_FILE, root)
            store = logs.get_store()
            logs.checked(store.root, root)
            log_files = store.owned_files()
            backup_pattern = re.compile(re.escape(db.DB_FILE.name)+r'\.backup_\d{8}_\d{6}(?:_\d{6})?')
            backup_files = [logs.checked(p, root) for p in root.iterdir() if backup_pattern.fullmatch(p.name)]
            auxiliary = [logs.checked(db.DB_FILE.with_name(db.DB_FILE.name+suffix), root)
                         for suffix in ('-wal', '-shm', '-journal')]
        except (ValueError, OSError):
            categories['paths'] = {'ok': False, 'error_code': 'UNSAFE_OPERATIONAL_PATH'}
            return result
        categories['paths'] = {'ok': True, 'error_code': None}
        with camera_service.LOCK:
            try:
                _set_pending(True)
                with db.connection() as con:
                    refs = {row[0] for row in con.execute('SELECT credential_ref FROM cameras WHERE credential_ref IS NOT NULL')}
                    refs |= {row[0] for row in con.execute('SELECT reference FROM credential_cleanup')}
                    smtp_refs = {row[0] for row in con.execute('SELECT credential_ref FROM smtp_settings WHERE credential_ref IS NOT NULL')}
                    smtp_refs |= {row[0] for row in con.execute('SELECT reference FROM smtp_credential_cleanup')}
                    gmail_refs = {row[0] for row in con.execute('SELECT credential_ref FROM gmail_oauth_settings WHERE credential_ref IS NOT NULL')}
                    gmail_refs |= {row[0] for row in con.execute('SELECT reference FROM gmail_credential_cleanup')}
                enumerated = True
                try:
                    refs |= credentials.list_references()
                except credentials.CredentialError:
                    enumerated = False
                try:
                    smtp_refs |= smtp_settings.list_references()
                except credentials.CredentialError:
                    enumerated = False
                try:
                    gmail_refs |= gmail_oauth.list_references()
                except credentials.CredentialError:
                    enumerated = False
                _database_clear(refs, smtp_refs, gmail_refs)
                mail_sender.clear_setup_request()
            except (sqlite3.Error, OSError):
                categories['database'] = {'ok': False, 'error_code': 'DATABASE_RESET_FAILED'}
                return result
            categories['database'] = {'ok': True, 'error_code': None}
            failed_refs = set()
            for ref in refs:
                if not credentials.REFERENCE.fullmatch(ref):
                    failed_refs.add(ref)
                    continue
                try:
                    credentials.delete_password(ref)
                    with db.connection() as con:
                        con.execute('DELETE FROM credential_cleanup WHERE reference=?', (ref,))
                except (credentials.CredentialError, sqlite3.Error):
                    failed_refs.add(ref)
            for ref in smtp_refs:
                try:
                    smtp_settings.delete_secret(ref)
                    with db.connection() as con:
                        con.execute('DELETE FROM smtp_credential_cleanup WHERE reference=?',(ref,))
                except (credentials.CredentialError,sqlite3.Error):
                    failed_refs.add(ref)
            for ref in gmail_refs:
                try:
                    gmail_oauth.delete_secret(ref)
                    with db.connection() as con:
                        con.execute('DELETE FROM gmail_credential_cleanup WHERE reference=?',(ref,))
                except (credentials.CredentialError,sqlite3.Error):
                    failed_refs.add(ref)
            categories['credentials'] = {'ok': enumerated and not failed_refs,
                'pending_count': len(failed_refs),
                'error_code': None if enumerated and not failed_refs else 'CREDENTIAL_CLEANUP_PENDING'}
            for category, paths in (('logs', log_files), ('backups', backup_files)):
                failures = 0
                for path in paths:
                    try:
                        logs.checked(path, store.root if category == 'logs' else root).unlink(missing_ok=True)
                    except (OSError, ValueError):
                        failures += 1
                categories[category] = {'ok': not failures, 'pending_count': failures,
                    'error_code': 'FILE_CLEANUP_PENDING' if failures else None}
            try:
                _compact_database()
                for path in auxiliary:
                    logs.checked(path, root).unlink(missing_ok=True)
                categories['database_files'] = {'ok': True, 'error_code': None}
            except (OSError, sqlite3.Error, ValueError):
                categories['database_files'] = {'ok': False, 'error_code': 'DATABASE_FILES_PENDING'}
            runtime.clear()
            capture_service.clear()
            if all(category['ok'] for category in categories.values()):
                try:
                    _set_pending(False)
                    _compact_database()
                    for path in auxiliary:
                        logs.checked(path, root).unlink(missing_ok=True)
                except (OSError, sqlite3.Error):
                    _set_pending(True)
                    categories['database_files'] = {'ok': False, 'error_code': 'DATABASE_FILES_PENDING'}
                else:
                    gate.reopen()
                    store.start_housekeeping()
                    result.update(complete=True, retry_required=False)
        return result
    finally:
        gate.reset_lock.release()
