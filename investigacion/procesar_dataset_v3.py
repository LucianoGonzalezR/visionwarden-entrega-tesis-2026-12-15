"""Prepare an explicit, multi-session offline dataset without training a model.

Examples::

    python -m investigacion.procesar_dataset_v3 --session dataset_real_visionwarden_v3/train/session_...
        --session dataset_real_visionwarden_v3/validation/session_... --output dataset_real_visionwarden_v3/prepared/run_...

    python -m investigacion.procesar_dataset_v3 --processed-csv PATH/ventanas_real.csv
        --session dataset_real_visionwarden_v3/train/session_... --output PATH/NEW_OUTPUT

Session splits come from their immediate train/validation/test directory or an
explicit --split/--mode. Existing CSV splits are preserved, never reassigned.
The image resize matches runtime's maximum width of 960 px. Pose selection,
quality checks and temporal extraction remain the v2 offline implementation;
this does not establish equivalence with the full multiperson runtime.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from types import FunctionType

import numpy as np
import pandas as pd

from investigacion import procesamiento_base as legacy
SPLITS = {'train', 'validation', 'test'}
LABEL_TARGETS = {'FALL_SIMULATED': 1, 'LIE_DOWN_SLOW': 0,
                 'BED_LIE_DOWN_NORMAL': 0, 'SIT': 0, 'CROUCH': 0, 'STAND_UP': 0}
FEATURE_COLUMNS = tuple(legacy.FEATURE_COLUMNS)
PROCESS_WIDTH = 960
PROFILE = 'offline_v3_max960_legacy_pose_and_features'
PSEUDONYM = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
ANNOTATION_COLUMNS = ('take_id', 'fall_start_frame', 'fall_end_frame',
                      'fall_start_s', 'fall_end_s', 'status')


def file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def session_identity(path):
    path = Path(path).resolve()
    suffix = hashlib.sha256(str(path).casefold().encode('utf-8')).hexdigest()[:16]
    return f'{path.name}__{suffix}'


def session_split(path, explicit=None):
    inferred = Path(path).resolve().parent.name
    inferred = inferred if inferred in SPLITS else None
    if explicit is not None and explicit not in SPLITS:
        raise ValueError('Split inválido; usar train, validation o test')
    if explicit and inferred and explicit != inferred:
        raise ValueError('El split explícito contradice la carpeta de la sesión')
    if not (explicit or inferred):
        raise ValueError('No se puede inferir el split: indicar --split o usar carpeta train/validation/test')
    return explicit or inferred


def session_metadata(path):
    config_path = Path(path)/'session_config.json'
    config = json.loads(config_path.read_text(encoding='utf-8-sig')) if config_path.is_file() else {}
    participant = config.get('participant_id') or ''
    if not isinstance(participant, str) or (participant and not PSEUDONYM.fullmatch(participant)):
        raise ValueError('participant_id debe ser un pseudónimo alfanumérico, sin nombre ni correo')
    variant = config.get('variant') or ''
    if not isinstance(variant, str) or len(variant) > 200 or any(ord(c) < 32 for c in variant):
        raise ValueError('variant inválida')
    recorded_mode = config.get('mode')
    if recorded_mode is not None and recorded_mode not in SPLITS:
        raise ValueError('mode inválido en session_config.json')
    return {'participant_id': participant, 'variant': variant, 'recorded_mode': recorded_mode,
            'dataset_version': config.get('dataset_version')}


def integer_column(frame, name, minimum=0):
    numbers = pd.to_numeric(frame[name], errors='raise')
    if not np.isfinite(numbers.to_numpy(dtype=float)).all() or not (numbers == numbers.astype(int)).all() or (numbers < minimum).any():
        raise ValueError(f'{name} debe contener enteros >= {minimum}')
    return numbers.astype(int)


def load_annotations(session_dir, fall_ids):
    """Negative-only sessions require no annotation file; positives match exactly."""
    path = Path(session_dir)/legacy.ANNOTATIONS_FILENAME
    if not path.is_file():
        if fall_ids:
            raise ValueError('Faltan anotaciones de las caídas grabadas')
        return pd.DataFrame(columns=ANNOTATION_COLUMNS).set_index('take_id', drop=False)
    frame = pd.read_csv(path, encoding='utf-8-sig')
    missing = set(ANNOTATION_COLUMNS)-set(frame.columns)
    if missing:
        raise ValueError(f'Faltan columnas de anotación: {sorted(missing)}')
    frame['take_id'] = integer_column(frame, 'take_id', 1)
    if frame['take_id'].duplicated().any() or set(frame['take_id']) != set(fall_ids):
        raise ValueError('Las anotaciones deben coincidir exactamente con las caídas grabadas')
    if not frame['status'].eq('annotated').all():
        raise ValueError('Hay caídas sin anotación confirmada')
    for field in ('fall_start_frame', 'fall_end_frame'):
        frame[field] = integer_column(frame, field)
    for field in ('fall_start_s', 'fall_end_s'):
        frame[field] = pd.to_numeric(frame[field], errors='raise')
        if not np.isfinite(frame[field].to_numpy(dtype=float)).all() or (frame[field] < 0).any():
            raise ValueError('Tiempos de anotación inválidos')
    if not (frame['fall_start_frame'] < frame['fall_end_frame']).all() or not (frame['fall_start_s'] < frame['fall_end_s']).all():
        raise ValueError('El inicio de una caída debe ser anterior a su fin')
    return frame.set_index('take_id', drop=False)


def scaled_size(width, height):
    if width <= 0 or height <= 0:
        raise ValueError('Resolución de video inválida')
    return (PROCESS_WIDTH, max(1, round(height*PROCESS_WIDTH/width))) if width > PROCESS_WIDTH else (width, height)


class _ResizedCapture:
    def __init__(self, capture, cv):
        self._capture, self._cv = capture, cv
        self._size = None
        if capture.isOpened():
            try:
                self._size = scaled_size(int(capture.get(cv.CAP_PROP_FRAME_WIDTH)),
                                         int(capture.get(cv.CAP_PROP_FRAME_HEIGHT)))
            except Exception:
                capture.release()
                raise

    def isOpened(self):
        return self._capture.isOpened()

    def get(self, key):
        if self._size and key == self._cv.CAP_PROP_FRAME_WIDTH:
            return self._size[0]
        if self._size and key == self._cv.CAP_PROP_FRAME_HEIGHT:
            return self._size[1]
        return self._capture.get(key)

    def read(self):
        ok, frame = self._capture.read()
        if ok and frame.shape[1] > PROCESS_WIDTH:
            size = scaled_size(frame.shape[1], frame.shape[0])
            frame = self._cv.resize(frame, size, interpolation=self._cv.INTER_AREA)
        return ok, frame

    def release(self):
        self._capture.release()


class _CVAdapter:
    def __init__(self, cv):
        self._cv = cv

    def __getattr__(self, name):
        return getattr(self._cv, name)

    def VideoCapture(self, *args, **kwargs):
        return _ResizedCapture(self._cv.VideoCapture(*args, **kwargs), self._cv)


def process_video_960(**kwargs):
    # Reuse the exact offline function with local globals. Never monkeypatch the
    # legacy module or the cv2 module used by other callers/threads.
    original = legacy.process_video
    namespace = dict(original.__globals__, cv2=_CVAdapter(legacy.cv2))
    adapted = FunctionType(original.__code__, namespace, original.__name__,
                           original.__defaults__, original.__closure__)
    return adapted(**kwargs)


def checked_video_path(session_dir, relative):
    path = (Path(session_dir)/str(relative)).resolve()
    if not path.is_relative_to(Path(session_dir).resolve()) or not path.is_file():
        raise ValueError('Video inexistente o fuera de la sesión indicada')
    return path


def manifest_for_session(path):
    frame = pd.read_csv(Path(path)/legacy.MANIFEST_FILENAME, encoding='utf-8-sig')
    required = {'take_id', 'class_take', 'class_total', 'label', 'target_fall', 'status', 'video_path'}
    if not required.issubset(frame.columns):
        raise ValueError('Manifest incompleto')
    frame = frame.loc[frame['status'].astype(str).str.startswith('recorded')].copy()
    if frame.empty:
        raise ValueError('El manifest no contiene tomas grabadas')
    for name in ('take_id', 'class_take', 'class_total'):
        frame[name] = integer_column(frame, name, 1)
    if frame['take_id'].duplicated().any():
        raise ValueError('take_id duplicado en manifest')
    if not frame['label'].isin(LABEL_TARGETS).all():
        raise ValueError('El manifest contiene etiquetas no admitidas')
    targets = pd.to_numeric(frame['target_fall'], errors='raise')
    if not targets.eq(frame['label'].map(LABEL_TARGETS)).all():
        raise ValueError('target_fall del manifest contradice la etiqueta de la toma')
    return frame


def _add_identity(frame, *, session_dir, split, take_id, metadata, fingerprint):
    frame = frame.copy()
    uid = session_identity(session_dir)
    frame['session'] = Path(session_dir).name
    frame['session_uid'] = uid
    frame['take_uid'] = f'{uid}:take_{int(take_id):06d}'
    frame['take_id'] = int(take_id)
    frame['split'] = split
    frame['video_sha256'] = fingerprint
    frame['participant_id'] = metadata['participant_id']
    frame['variant'] = metadata['variant']
    frame['preprocessing_profile'] = PROFILE
    frame['input_kind'] = 'video'
    return frame


def process_session(path, explicit_split=None, processor=None, window_builder=None):
    path = Path(path).resolve()
    split = session_split(path, explicit_split)
    metadata = session_metadata(path)
    if metadata['recorded_mode'] and metadata['recorded_mode'] != split:
        raise ValueError('El split contradice el modo guardado al capturar la sesión')
    manifest = manifest_for_session(path)
    annotations = load_annotations(path, set(manifest.loc[manifest['label'].eq('FALL_SIMULATED'), 'take_id']))
    if metadata['dataset_version'] == 'v3' and not annotations.empty:
        # Confirm the annotator's session/video fingerprints before extracting
        # frames. Matching take IDs alone cannot detect a copied/stale CSV.
        from investigacion import anotar_caidas_v3 as annotator
        _, _, annotated_takes = annotator.load_session(path)
        annotator.read_existing(path/legacy.ANNOTATIONS_FILENAME, annotated_takes)
    processor = processor or process_video_960
    window_builder = window_builder or legacy.build_windows_for_video
    windows, frames, summaries = [], [], []
    for row in manifest.sort_values('take_id').to_dict('records'):
        take_id, label = int(row['take_id']), row['label']
        print(f'[v3] {split} | {path.name} | toma {take_id} | {label}', flush=True)
        video = checked_video_path(path, row['video_path'])
        fingerprint = file_digest(video)
        clean, fps, width, height = processor(video_path=video, take_id=take_id,
            label=label, split=split,
            annotation=annotations.loc[take_id] if label == 'FALL_SIMULATED' else None)
        if clean.empty or not math.isfinite(float(fps)) or float(fps) <= 0:
            raise ValueError('Video sin frames procesables o FPS inválidos')
        if label == 'FALL_SIMULATED':
            annotation = annotations.loc[take_id]
            if annotation['fall_end_frame'] >= len(clean) or annotation['fall_end_s'] > len(clean)/float(fps):
                raise ValueError('La anotación de caída excede el video procesado')
        rows, dropped = window_builder(clean_df=clean, session_name=path.name,
            take_id=take_id, class_take=int(row['class_take']), label=label, split=split)
        identity = dict(session_dir=path, split=split, take_id=take_id,
                        metadata=metadata, fingerprint=fingerprint)
        if rows:
            take_windows = _add_identity(pd.DataFrame(rows), **identity)
            take_windows['window_id'] = [f'{take_windows.iloc[0]["take_uid"]}:window_{index:06d}' for index in range(len(take_windows))]
            windows.append(take_windows)
        frames.append(_add_identity(clean, **identity))
        summary = _add_identity(pd.DataFrame([dict(label=label, class_take=int(row['class_take']),
            width=int(width), height=int(height), fps=float(fps), frames=len(clean),
            windows=len(rows), **dropped)]), **identity)
        summaries.append(summary)
    return windows, frames, summaries


def _csv_session_dir(csv_path, session_name):
    # V2 CSVs contain session names but no globally unique provenance. Only
    # import them when the original session directory is still identifiable.
    for parent in Path(csv_path).resolve().parents:
        if parent.name == str(session_name) and (parent/'manifest.csv').is_file():
            return parent
    raise ValueError('CSV antiguo sin procedencia inequívoca: conservarlo dentro de su carpeta de sesión original')


def import_processed_csv(path):
    path = Path(path).resolve()
    frame = pd.read_csv(path, encoding='utf-8-sig', low_memory=False)
    required = set(FEATURE_COLUMNS) | {'session', 'take_id', 'split', 'label', 'target_fall', 'start_ms', 'end_ms'}
    missing = required-set(frame.columns)
    if missing:
        raise ValueError(f'CSV procesado incompleto: {sorted(missing)}')
    if frame.empty:
        raise ValueError('CSV procesado vacío')
    if frame['session'].isna().any() or frame['session'].astype(str).str.strip().eq('').any():
        raise ValueError('CSV sin identidad de sesión')
    frame['take_id'] = integer_column(frame, 'take_id', 1)
    frame = frame.copy()  # Consolidate CSV numeric blocks before adding provenance.
    frame['input_kind'] = 'processed_csv'
    if 'session_uid' not in frame:
        groups = []
        for session_name, group in frame.groupby('session', sort=False):
            session_dir = _csv_session_dir(path, session_name)
            manifest = manifest_for_session(session_dir).set_index('take_id')
            metadata = session_metadata(session_dir)
            group = group.copy()
            group['session_uid'] = session_identity(session_dir)
            for take_id in group['take_id'].unique():
                if take_id not in manifest.index:
                    raise ValueError('La toma del CSV no existe en su manifest original')
                source = manifest.loc[take_id]
                if not group.loc[group['take_id'].eq(take_id), 'label'].eq(source['label']).all():
                    raise ValueError('La etiqueta del CSV contradice su manifest original')
                group.loc[group['take_id'].eq(take_id), 'video_sha256'] = file_digest(checked_video_path(session_dir, source['video_path']))
            group['participant_id'], group['variant'] = metadata['participant_id'], metadata['variant']
            group['preprocessing_profile'] = 'legacy_csv_preprocessing_not_verified'
            groups.append(group)
        frame = pd.concat(groups, ignore_index=True)
    for field in ('session_uid', 'video_sha256', 'preprocessing_profile'):
        if field not in frame or frame[field].isna().any() or frame[field].astype(str).str.strip().eq('').any():
            raise ValueError(f'CSV sin procedencia completa: {field}')
    for field in ('participant_id', 'variant'):
        if field not in frame:
            frame[field] = ''
        frame[field] = frame[field].fillna('')
    frame['take_uid'] = frame['session_uid'].astype(str)+':take_'+frame['take_id'].map(lambda value: f'{value:06d}')
    return frame


def validate_windows(frame):
    if frame.empty:
        raise ValueError('Ninguna ventana válida; revisar duración, anotaciones y calidad de pose')
    for name in FEATURE_COLUMNS:
        frame[name] = pd.to_numeric(frame[name], errors='raise')
    if not np.isfinite(frame[list(FEATURE_COLUMNS)].to_numpy(dtype=float)).all():
        raise ValueError('Hay características NaN o infinitas')
    if not frame['split'].isin(SPLITS).all() or not frame['label'].isin(LABEL_TARGETS).all():
        raise ValueError('Split o etiqueta inválidos en ventanas')
    if not frame['participant_id'].map(lambda value: not value or bool(PSEUDONYM.fullmatch(str(value)))).all():
        raise ValueError('participant_id del CSV debe ser un pseudónimo')
    frame['target_fall'] = integer_column(frame, 'target_fall')
    if not frame['target_fall'].isin((0, 1)).all():
        raise ValueError('target_fall debe ser binario')
    if frame.loc[frame['label'].ne('FALL_SIMULATED'), 'target_fall'].ne(0).any():
        raise ValueError('Una actividad normal no puede tener ventanas positivas')
    for name in ('start_ms', 'end_ms'):
        frame[name] = integer_column(frame, name)
    if not frame['start_ms'].lt(frame['end_ms']).all():
        raise ValueError('Ventana temporal inválida')
    if frame.groupby('take_uid')['split'].nunique().gt(1).any():
        raise ValueError('Fuga de datos: ventanas de una toma en varios splits')
    if frame.groupby('take_uid')['label'].nunique().gt(1).any():
        raise ValueError('Una toma tiene etiquetas contradictorias')
    if frame.duplicated(['take_uid', 'start_ms', 'end_ms']).any():
        raise ValueError('Ventanas repetidas: se incluyó una toma/procesamiento más de una vez')
    hashes = frame['video_sha256'].astype(str)
    if not hashes.str.fullmatch(r'[a-f0-9]{64}').all():
        raise ValueError('Hash de video inválido')
    if frame.groupby('video_sha256')['split'].nunique().gt(1).any():
        raise ValueError('Fuga de datos: el mismo video aparece en varios splits')
    if frame.groupby('video_sha256')['take_uid'].nunique().gt(1).any():
        raise ValueError('Video duplicado con distintos identificadores de toma')
    return frame


def prepare_dataset(*, sessions=(), processed_csvs=(), output, split=None,
                    processor=None, window_builder=None):
    if not sessions and not processed_csvs:
        raise ValueError('Indicar al menos una --session o --processed-csv explícita')
    output = Path(output).resolve()
    if output.exists():
        raise ValueError('La carpeta de salida debe ser nueva; no se sobrescriben resultados')
    windows, frames, takes = [], [], []
    input_paths = []
    for session in sessions:
        resolved = Path(session).resolve()
        if resolved in input_paths:
            raise ValueError('Sesión repetida')
        input_paths.append(resolved)
        parts = process_session(resolved, split, processor, window_builder)
        windows.extend(parts[0]); frames.extend(parts[1]); takes.extend(parts[2])
    for source in processed_csvs:
        resolved = Path(source).resolve()
        if resolved in input_paths:
            raise ValueError('CSV repetido')
        input_paths.append(resolved)
        windows.append(import_processed_csv(resolved))
    combined = validate_windows(pd.concat(windows, ignore_index=True) if windows else pd.DataFrame())
    split_summary = {name: {'windows': int(len(part)), 'takes': int(part['take_uid'].nunique()),
                           'positive_windows': int(part['target_fall'].sum())}
                     for name, part in combined.groupby('split', sort=True)}
    participant_splits = combined.loc[combined['participant_id'].astype(str).ne('')].groupby('participant_id')['split'].unique()
    overlaps = {str(key): sorted(value.tolist()) for key, value in participant_splits.items() if len(value)>1}
    summary = dict(version='offline_preparation_v3', training_executed=False,
        inputs=[str(path) for path in input_paths], feature_columns=list(FEATURE_COLUMNS), feature_count=len(FEATURE_COLUMNS),
        max_process_width=PROCESS_WIDTH, window_ms=legacy.WINDOW_MS, stride_ms=legacy.STRIDE_MS,
        splits=split_summary, participant_overlap_between_splits=overlaps,
        legacy_csv_windows=int(combined['preprocessing_profile'].eq('legacy_csv_preprocessing_not_verified').sum()),
        limitations=['Offline v2 pose selection/quality and temporal rules reused; full runtime equivalence is not verified.',
                     'Image resize alone matches the runtime max-width policy.',
                     'Content hashes detect exact duplicate files, not visually equivalent re-encodings.',
                     'Same-person sessions across splits do not establish generalization to unseen people.',
                     'No automatic latest-session selection and no model training are performed.'])
    output.mkdir(parents=True, exist_ok=False)
    combined.to_csv(output/'ventanas_real_v3.csv', index=False)
    if frames:
        pd.concat(frames, ignore_index=True).to_csv(output/'frames_real_v3.csv', index=False)
    take_records = {row['take_uid']: row for part in takes for row in part.to_dict('records')}
    for uid, part in combined.groupby('take_uid', sort=False):
        if uid not in take_records:
            first = part.iloc[0]
            take_records[uid] = {key: first[key] for key in ('session','session_uid','take_uid','take_id',
                'split','label','participant_id','variant','preprocessing_profile','video_sha256','input_kind')}
            take_records[uid]['windows'] = len(part)
    pd.DataFrame(list(take_records.values())).to_csv(output/'resumen_tomas_v3.csv', index=False)
    (output/'resumen_procesamiento_v3.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return summary


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--session', action='append', default=[], type=Path,
        help='Sesión explícita con manifest.csv; repetir para varias sesiones. Nunca selecciona la más reciente.')
    parser.add_argument('--processed-csv', action='append', default=[], type=Path,
        help='CSV v3 con procedencia o CSV v2 conservado dentro de su sesión original. Preserva sus splits.')
    parser.add_argument('--split', '--mode', dest='split', choices=sorted(SPLITS),
        help='Split de las sesiones nuevas; si se omite, inferir de carpeta. Rechaza contradicciones. No reasigna CSV.')
    parser.add_argument('--output', required=True, type=Path, help='Directorio nuevo para los resultados offline.')
    args = parser.parse_args(argv)
    if not args.session and not args.processed_csv:
        parser.error('indicar al menos una --session o --processed-csv')
    return args


def main(argv=None):
    args = parse_args(argv)
    summary = prepare_dataset(sessions=args.session, processed_csvs=args.processed_csv,
                              output=args.output, split=args.split)
    print(json.dumps({'output': str(args.output.resolve()), 'splits': summary['splits'],
                      'feature_count': summary['feature_count'], 'training_executed': False}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
