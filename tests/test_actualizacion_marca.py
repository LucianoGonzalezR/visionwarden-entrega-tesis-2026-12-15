"""Una actualización de marca debe conservar la base y las referencias del usuario."""
import sqlite3

from backend.compatibilidad_datos import database_path, environment_value


def test_existing_installation_keeps_its_database_and_credential_references(tmp_path):
    previous=tmp_path/'fallguard.sqlite3'
    with sqlite3.connect(previous) as con:
        con.execute('CREATE TABLE cameras(id INTEGER PRIMARY KEY, credential_ref TEXT)')
        con.execute('INSERT INTO cameras VALUES(7, ?)',('camera/'+'a'*32+'/'+'b'*32,))
    before=previous.read_bytes()
    selected=database_path(tmp_path)
    assert selected==previous and previous.read_bytes()==before
    with sqlite3.connect(selected) as con:
        assert con.execute('SELECT id,credential_ref FROM cameras').fetchone()==(7,'camera/'+'a'*32+'/'+'b'*32)
    assert not (tmp_path/'visionwarden.sqlite3').exists()


def test_new_installation_uses_visionwarden_filename(tmp_path):
    assert database_path(tmp_path)==tmp_path/'visionwarden.sqlite3'


def test_current_database_has_priority_without_overwriting_either_file(tmp_path):
    previous=tmp_path/'fallguard.sqlite3';previous.write_bytes(b'previous')
    current=tmp_path/'visionwarden.sqlite3';current.write_bytes(b'current')
    assert database_path(tmp_path)==current
    assert previous.read_bytes()==b'previous' and current.read_bytes()==b'current'


def test_legacy_environment_reference_reads_current_configuration(monkeypatch):
    monkeypatch.setenv('FALLGUARD_RTSP_URL','rtsp://old.invalid/live')
    monkeypatch.setenv('VISIONWARDEN_RTSP_URL','rtsp://new.invalid/live')
    assert environment_value('FALLGUARD_RTSP_URL')=='rtsp://new.invalid/live'
    monkeypatch.delenv('VISIONWARDEN_RTSP_URL')
    assert environment_value('VISIONWARDEN_RTSP_URL')=='rtsp://old.invalid/live'
