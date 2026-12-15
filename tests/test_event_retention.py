from datetime import datetime, timedelta, timezone
import os
import sqlite3
from contextlib import closing
import pytest
from backend import database as db
from backend.event_retention import sweep, EventRetention
from backend.operation_gate import gate

NOW = datetime(2026,10,13,12,tzinfo=timezone.utc)


@pytest.fixture
def database():
    db.init_db()
    gate.reopen()
    return db.DB_FILE


def event(age, *, resolved=False, acknowledged=False, status='RECOVERED'):
    e = db.start_event(1, .8)
    stamp = (NOW-timedelta(days=age)).isoformat()
    with db.connection() as con:
        con.execute('UPDATE fall_events SET detected_at=?,status=?,resolved_at=?,acknowledged_at=? WHERE id=?',
            (stamp,status,stamp if resolved else None,stamp if acknowledged else None,e['id']))
    return e['id']


def backup():
    path = db.DB_FILE.with_name(db.DB_FILE.name+'.backup_20261013_120000')
    with db.connection() as source, closing(sqlite3.connect(path)) as destination:
        source.backup(destination)
    os.utime(path,(NOW.timestamp(),NOW.timestamp()))
    return path


def test_closed_cases_expire_pending_acknowledged_and_recovered_survive(database):
    expired = event(60,resolved=True)
    recent = event(59,resolved=True)
    pending = event(300,status='UNKNOWN')
    acknowledged = event(300,acknowledged=True)
    recovered = event(300)
    result = sweep(NOW)
    assert result['deleted_events'] == 1
    assert db.get_event(expired) is None
    assert all(db.get_event(i) for i in (recent,pending,acknowledged,recovered))
    assert db.get_camera(1) and db.get_preferences()['last_cleared_event_id'] == 0
    assert db.start_event(1)['id'] > recovered


def test_resolving_an_old_case_makes_it_eligible_without_waiting_60_more_days(database):
    pending = event(90,status='UNKNOWN')
    assert sweep(NOW)['deleted_events'] == 0
    db.resolve_event(pending)
    assert sweep(NOW)['deleted_events'] == 1
    assert db.get_event(pending) is None


def test_owned_backups_removed_before_purge_foreign_files_untouched(database):
    expired = event(90,resolved=True)
    owned = backup()
    foreign = db.DB_FILE.parent/'customer.backup'
    foreign.write_text('keep')
    result = sweep(NOW)
    assert result == {'deleted_events':1,'deleted_backups':1}
    assert not owned.exists() and foreign.read_text() == 'keep'
    assert db.get_event(expired) is None
    assert sweep(NOW) == {'deleted_events':0,'deleted_backups':0}


def test_seven_day_backup_limit_does_not_delete_pending_live_cases(database):
    pending = event(100,status='UNKNOWN')
    owned = backup()
    age = (NOW-timedelta(days=7)).timestamp()
    os.utime(owned,(age,age))
    assert sweep(NOW)['deleted_backups'] == 1
    assert db.get_event(pending)


def test_failed_backup_removal_keeps_live_rows_for_retry(database,monkeypatch):
    expired = event(90,resolved=True)
    owned = backup()
    from pathlib import Path
    original = Path.unlink
    def fail(path,*args,**kwargs):
        if path == owned: raise PermissionError('locked')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'unlink',fail)
    with pytest.raises(PermissionError):sweep(NOW)
    assert db.get_event(expired)
    monkeypatch.setattr(Path,'unlink',original)
    assert sweep(NOW)['deleted_events'] == 1


def test_invalid_dates_preserved_and_timezone_boundary(database):
    invalid = event(100,resolved=True)
    boundary = event(60,resolved=True)
    with db.connection() as con:
        con.execute("UPDATE fall_events SET detected_at='invalid' WHERE id=?",(invalid,))
        con.execute('UPDATE fall_events SET detected_at=? WHERE id=?',
            ((NOW-timedelta(days=60)).astimezone(timezone(timedelta(hours=-3))).isoformat(),boundary))
    assert sweep(NOW)['deleted_events'] == 1
    assert db.get_event(invalid) and db.get_event(boundary) is None


def test_retention_obeys_reset_barrier_and_reports_retry(database,monkeypatch):
    service = EventRetention()
    gate.block()
    assert not service.run()
    gate.reopen()
    def fail():raise OSError('sensitive-path')
    monkeypatch.setattr('backend.event_retention.sweep',fail)
    assert not service.run()
    assert service.status()['error_code'] == 'RETENTION_CLEANUP_PENDING'
    assert 'sensitive' not in str(service.status())


def test_backup_with_expired_history_is_removed_even_without_live_expired_rows(database):
    expired = event(90,resolved=True)
    owned = backup()
    with db.connection() as con:con.execute('DELETE FROM fall_events WHERE id=?',(expired,))
    assert sweep(NOW) == {'deleted_events':0,'deleted_backups':1}
    assert not owned.exists()


def test_large_cleanup_is_batched_and_does_not_reuse_ids(database):
    stamp = (NOW-timedelta(days=90)).isoformat()
    with db.connection() as con:
        con.executemany("INSERT INTO fall_events (camera_id,detected_at,status,status_updated_at,resolved_at) VALUES (1,?,'RECOVERED',?,?)",
                        [(stamp,stamp,stamp)]*501)
    assert sweep(NOW)['deleted_events'] == 500
    assert sweep(NOW)['deleted_events'] == 1
    assert db.start_event(1)['id'] == 502
