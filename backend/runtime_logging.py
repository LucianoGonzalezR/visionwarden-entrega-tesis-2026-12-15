"""Functional events independent of CSV. Reuses engine calculations unchanged."""
from collections import deque
from datetime import datetime
import math
import uuid
import re

from . import database as db, notifications
from . import operational_logs as logs

INFERENCE_FIELDS = ['timestamp', 'elapsed_ms', 'detected_people', 'track_id', 'track_visible',
    'missing_frames', 'prob_fall', 'threshold', 'raw_fall', 'event_active', 'event_id',
    'event_elapsed_s', 'torso_angle_deg', 'bbox_width', 'bbox_height',
    'bbox_aspect_ratio_width_height', 'window_frames', 'window_valid_frames', 'window_valid_ratio',
    'window_status', 'pose_quality_ok', 'pose_quality_reason', 'pose_quality_stable_streak',
    'pose_quality_lower_visible_points', 'pose_quality_keypoints_in_frame',
    'pose_quality_center_jump', 'pose_quality_median_keypoint_jump', 'pose_quality_torso_angle_jump']
EVENT_FIELDS = ['timestamp', 'action', 'track_id', 'event_id', 'prob_fall', 'torso_angle_deg', 'event_elapsed_s']
PERFORMANCE_FIELDS = ['timestamp', 'processed_fps', 'rtsp_read_fps', 'pose_ms', 'tracking_ms',
    'process_ms', 'decoded_frame_age_ms', 'skipped_decoded_frames', 'rtsp_status',
    'rtsp_reconnects', 'width', 'height', 'people']
CORRELATION = ['camera_id', 'session_id', 'sqlite_event_id']
TAGS = {'OPEN', 'CLOSE', 'TRACK_LOST', 'TRACK_REACQUIRED', 'CONNECTED', 'CONNECTING',
        'RECONNECTING', 'STOPPED', 'STOPPING', 'ERROR', 'OK', 'accepted', 'ok',
        'short', 'invalid', 'ready', 'insufficient_frames', 'insufficient_valid_frames',
        'low_valid_ratio', 'MISSING', 'INSUFFICIENT', 'UNSTABLE'}
TAGS |= {'SIN POSE', 'TORSO POCO VISIBLE', 'CUERPO INCOMPLETO', 'POSE FUERA DE CUADRO',
         'POSE DEMASIADO PARCIAL', 'CENTRO INESTABLE', 'KEYPOINTS INESTABLES',
         'TORSO INESTABLE', 'ESCALA INESTABLE', 'CALIBRANDO', 'ESTABILIZANDO',
         'VENTANA CORTA', 'MUESTREO INSUFICIENTE', 'POSE INSUFICIENTE'}


def safe_row(row):
    safe = {}
    for key, value in row.items():
        if key == 'session_id':
            safe[key] = value if isinstance(value, str) and re.fullmatch('[a-f0-9]{32}', value) else ''
        elif key == 'timestamp':
            try:
                safe[key] = datetime.fromisoformat(value).isoformat()
            except (ValueError, TypeError):
                safe[key] = ''
        elif isinstance(value, (int, float)) and math.isfinite(value):
            safe[key] = value
        elif isinstance(value, str) and value in TAGS:
            safe[key] = value
        else:
            safe[key] = ''
    return safe


class NullWriter:
    def writerow(self, row): pass
    def flush(self): pass
    def close(self): pass


class DiagnosticWriter:
    def __init__(self, writer, camera_id, session_id, event_ids):
        self.writer, self.camera_id, self.session_id, self.event_ids = writer, camera_id, session_id, event_ids

    def writerow(self, row):
        row = dict(row, camera_id=self.camera_id, session_id=self.session_id,
                   sqlite_event_id=self.event_ids.get((row.get('track_id'), row.get('event_id')), ''))
        try:
            self.writer.writerow(safe_row(row))
        except (OSError, ValueError):
            logs.technical('diagnostic_write_error')

    def flush(self): pass
    def close(self): self.writer.close()


class RuntimeEventLogger:
    def __init__(self, engine, camera_id, event_ids):
        self.engine, self.camera_id, self.event_ids = engine, camera_id, event_ids
        self.session_id = uuid.uuid4().hex
        self.diagnostic = logs.diagnostic_enabled()
        self.inference_writer = self.event_writer = NullWriter()
        if self.diagnostic:
            store = logs.get_store()
            self.inference_writer = DiagnosticWriter(store.writer('inferences', self.session_id, INFERENCE_FIELDS+CORRELATION),
                                                     camera_id, self.session_id, event_ids)
            self.event_writer = DiagnosticWriter(store.writer('events', self.session_id, EVENT_FIELDS+CORRELATION),
                                                 camera_id, self.session_id, event_ids)
        self.inference_file = self.inference_writer

    def log_inference(self, **values):
        if self.diagnostic:
            # Only formatting is reused; no original constructor or folder creation.
            self.engine.RealtimeLogger.log_inference(self, **values)

    def log_event(self, *, action, track, event_id, prob_fall, torso_angle, event_elapsed):
        from .operation_gate import gate
        if gate.blocked:
            return
        key = (track.track_id, event_id)
        try:
            if action == 'OPEN':
                record = db.start_event(self.camera_id, prob_fall)
                self.event_ids[key] = record['id']
                notifications.notify_event_async(record)
            elif key in self.event_ids:
                db.update_engine_event(self.event_ids[key], action, event_elapsed)
        except Exception:
            logs.technical('event_store_error')
        # Functional effects happen first and never depend on diagnostic I/O.
        self.event_writer.writerow(dict(timestamp=datetime.now().isoformat(), action=action,
            track_id=track.track_id, event_id=event_id, prob_fall=prob_fall,
            torso_angle_deg=torso_angle, event_elapsed_s=event_elapsed))
        if action == 'CLOSE':
            self.event_ids.pop(key, None)

    def close(self):
        self.inference_writer.close()
        self.event_writer.close()


class RuntimePerformanceMonitor:
    def __init__(self, engine, logger):
        self.engine = engine
        self.times, self.last_seq, self.skipped, self.latest = deque(), 0, 0, {}
        self.next_log_at = 0.0
        self.writer = NullWriter()
        if logger.diagnostic:
            self.writer = DiagnosticWriter(logs.get_store().writer('performance', logger.session_id,
                PERFORMANCE_FIELDS+CORRELATION), logger.camera_id, logger.session_id, logger.event_ids)
        self.file = self.writer

    def update(self, **values):
        return self.engine.PerformanceMonitor.update(self, **values)

    def close(self):
        self.writer.close()
