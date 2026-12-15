"""Bounded, flat, owned operational files. Never sweep experimental log folders."""
import csv
import io
import logging
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import database as db

OWNED = re.compile(r'^(technical|inferences|events|performance)_[a-f0-9]{32}_\d{6}\.(log|csv)$')
EVENTS = {'startup', 'shutdown', 'capture_start', 'capture_stop', 'capture_retry',
          'runtime_error', 'event_store_error', 'mail_error', 'mail_camera_error',
          'credential_cleanup_pending', 'diagnostic_write_error', 'database_migration',
          'capture_connected', 'capture_reconnecting', 'retention_cleanup', 'retention_error', 'smtp_cleanup_pending'}


def checked(path, root):
    root = Path(root).absolute()
    path = Path(path).absolute()
    if root.resolve() != root or path.resolve() != path or not path.is_relative_to(root):
        raise ValueError('Ruta operativa inválida')
    cursor = path
    while cursor != root.parent:
        if cursor.is_symlink() or (hasattr(cursor, 'is_junction') and cursor.is_junction()):
            raise ValueError('Enlace no permitido en directorio operativo')
        cursor = cursor.parent
    return path


def diagnostic_enabled():
    mode = os.getenv('VISIONWARDEN_LOG_MODE', 'normal').lower()
    if mode not in {'normal', 'diagnostic'}:
        raise ValueError('VISIONWARDEN_LOG_MODE debe ser normal o diagnostic')
    return mode == 'diagnostic'


class LogStore:
    def __init__(self, root, *, segment_bytes=2*1024*1024, total_bytes=64*1024*1024,
                 retention_days=7, clock=time.time):
        self.root = Path(root).absolute()
        checked(self.root, self.root)
        if segment_bytes < 256 or total_bytes < 4*segment_bytes:
            raise ValueError('El tope global debe admitir al menos cuatro segmentos')
        if not 1 <= retention_days <= 7:
            raise ValueError('La conservación debe estar entre uno y siete días')
        self.segment_bytes, self.total_bytes = segment_bytes, total_bytes
        self.retention_seconds = retention_days*86400
        self.clock, self.lock = clock, threading.RLock()
        self.streams = set()
        self.cleanup_failures = 0
        self.stop_event = threading.Event()
        self.thread = None

    def start_housekeeping(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        def maintain():
            while not self.stop_event.wait(60):
                try:
                    self.maintain()
                except (OSError, ValueError):
                    pass
        self.thread = threading.Thread(target=maintain, name='VisionWarden-log-retention', daemon=True)
        self.thread.start()

    def maintain(self):
        with self.lock:
            for stream in self.streams:
                if stream.file and self.clock()-stream.started >= self.retention_seconds:
                    stream._close_segment()
            self.cleanup()

    def owned_files(self):
        if not self.root.exists():
            return []
        checked(self.root, self.root)
        return [checked(p, self.root) for p in self.root.iterdir()
                if OWNED.fullmatch(p.name) and p.is_file()]

    def cleanup(self, extra=0):
        with self.lock:
            active = {s.path for s in self.streams if s.file is not None}
            files = self.owned_files()
            closed = sorted((p for p in files if p not in active), key=lambda p: p.stat().st_mtime)
            total = sum(p.stat().st_size for p in files)
            for path in closed:
                if self.clock()-path.stat().st_mtime >= self.retention_seconds or total+extra > self.total_bytes:
                    size = path.stat().st_size
                    try:
                        path.unlink()
                        total -= size
                    except OSError:
                        self.cleanup_failures += 1
            return total+extra <= self.total_bytes

    def writer(self, role, session_id, fields=None):
        writer = RollingWriter(self, role, session_id, fields)
        with self.lock:
            self.streams.add(writer)
        return writer

    def close(self):
        self.stop_event.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
        with self.lock:
            for stream in list(self.streams):
                stream.close()


class RollingWriter:
    def __init__(self, store, role, session_id, fields):
        if role not in {'technical', 'inferences', 'events', 'performance'} or not re.fullmatch('[a-f0-9]{32}', session_id):
            raise ValueError('Identificador de log inválido')
        self.store, self.role, self.session_id, self.fields = store, role, session_id, fields
        self.file, self.path, self.index, self.started = None, None, 0, None

    def _csv(self, row=None):
        buffer = io.StringIO(newline='')
        writer = csv.DictWriter(buffer, fieldnames=self.fields)
        if row is None:
            writer.writeheader()
        else:
            writer.writerow(row)
        return buffer.getvalue().encode('utf-8')

    def _open(self):
        self.store.root.mkdir(parents=True, exist_ok=True)
        checked(self.store.root, self.store.root)
        extension = 'csv' if self.fields else 'log'
        while True:
            path = checked(self.store.root / f'{self.role}_{self.session_id}_{self.index:06d}.{extension}', self.store.root)
            self.index += 1
            if not path.exists():
                break
        header = self._csv() if self.fields else b''
        if not self.store.cleanup(len(header)):
            raise OSError('Tope de logs alcanzado')
        self.file = path.open('xb')
        self.path, self.started = path, self.store.clock()
        self.file.write(header)
        self.file.flush()

    def writeheader(self):
        # Headers are written lazily, once per segment, with the first data row.
        pass

    def writerow(self, row):
        self.write(self._csv(row))

    def write(self, data):
        if isinstance(data, str):
            data = data.encode('utf-8')
        with self.store.lock:
            header_size = len(self._csv()) if self.fields else 0
            if len(data)+header_size > self.store.segment_bytes:
                raise OSError('Registro mayor al segmento de log')
            if self.file and (self.file.tell()+len(data) > self.store.segment_bytes or
                              self.store.clock()-self.started >= self.store.retention_seconds):
                self._close_segment()
            if not self.file:
                self._open()
            if not self.store.cleanup(len(data)):
                self._close_segment()
                self._open()
                if not self.store.cleanup(len(data)):
                    raise OSError('Tope global de logs alcanzado')
            self.file.write(data)
            self.file.flush()

    def _close_segment(self):
        if self.file:
            self.file.close()
            self.file = None

    def flush(self):
        if self.file:
            self.file.flush()

    def close(self):
        with self.store.lock:
            self._close_segment()
            self.store.streams.discard(self)


_store = None
_technical = None


def get_store():
    global _store, _technical
    root = db.DB_FILE.parent / 'operational_logs'
    if _store is None or _store.root != root.absolute():
        if _store:
            _store.close()
        segment = int(os.getenv('VISIONWARDEN_LOG_SEGMENT_MB', '2'))*1024*1024
        total = int(os.getenv('VISIONWARDEN_LOG_TOTAL_MB', '64'))*1024*1024
        days = int(os.getenv('VISIONWARDEN_LOG_RETENTION_DAYS', '7'))
        _store = LogStore(root, segment_bytes=segment, total_bytes=total, retention_days=days)
        _technical = None
    return _store


def technical(event, camera_id=None):
    global _technical
    if event not in EVENTS:
        raise ValueError('Código técnico no permitido')
    try:
        store = get_store()
        with store.lock:
            if _technical is None or _technical not in store.streams:
                _technical = store.writer('technical', uuid.uuid4().hex)
            # No arbitrary exception strings, camera URLs, addresses or bodies.
            context = f' camera_id={camera_id}' if isinstance(camera_id, int) and camera_id > 0 else ''
            _technical.write(f'{time.strftime("%Y-%m-%dT%H:%M:%S")} {event}{context}\n')
    except (OSError, ValueError):
        # Disk failures must never disable detection or event persistence.
        pass


class SafeServerFilter(logging.Filter):
    def filter(self, record):
        if record.name == 'uvicorn.access':
            # Uvicorn's AccessFormatter always unpacks five positional values.
            # Preserve that shape while discarding client addresses and targets.
            status = 200
            if isinstance(record.args, tuple) and len(record.args) == 5:
                candidate = record.args[4]
                if isinstance(candidate, int) and 100 <= candidate <= 599:
                    status = candidate
            record.msg = '%s - "%s %s HTTP/%s" %s'
            record.args = ('local', 'REQUEST', '/', '1.1', status)
        else:
            record.msg, record.args = 'Local API lifecycle/error', ()
        record.exc_info, record.exc_text = None, None
        return True


def configure():
    diagnostic_enabled()
    store = get_store()
    try:
        store.cleanup()
    except OSError:
        pass
    store.start_housekeeping()
    for name in ('uvicorn.access', 'uvicorn.error'):
        logger = logging.getLogger(name)
        if not any(isinstance(f, SafeServerFilter) for f in logger.filters):
            logger.addFilter(SafeServerFilter())
    technical('startup')


def close():
    if _store:
        _store.close()
