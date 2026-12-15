"""Annotate only FALL_SIMULATED clips from one explicit v3 capture session.

    python -m investigacion.anotar_caidas_v3 --session "dataset_real_visionwarden_v3/train/session_..."
    python -m investigacion.anotar_caidas_v3 --session "..." --resume
    python -m investigacion.anotar_caidas_v3 --session "..." --overwrite

No latest-session lookup is performed. An existing CSV requires an explicit
--resume or --overwrite choice. Overwrite creates a backup first. Normal takes,
including BED_LIE_DOWN_NORMAL, need no annotation and never open a video here.

Controls: Space play/pause; A start; D end; Enter confirm; arrows one frame;
J/L +/-0.5 s; R restart paused; S skip; Q save/quit. Letters accept both cases.
Each video opens paused. Confirmed annotations remain saved until replaced
with Enter, including when R clears the current edit.
A/D delimit the inclusive positive frame interval; D is not recovery. Q saves
confirmed/skipped rows, not unconfirmed A/D markers on the current clip.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from types import FunctionType, SimpleNamespace

from investigacion import anotacion_base as legacy
SPLITS = {'train', 'validation', 'test'}
LABEL_TARGETS = {'FALL_SIMULATED': 1, 'BED_LIE_DOWN_NORMAL': 0,
                 'LIE_DOWN_SLOW': 0, 'SIT': 0, 'CROUCH': 0, 'STAND_UP': 0}
ANNOTATION_COLUMNS = ('take_id', 'fall_start_frame', 'fall_end_frame',
                      'fall_start_s', 'fall_end_s', 'status')
PROVENANCE_COLUMNS = ('session', 'session_uid', 'take_uid', 'video_sha256')
OUTPUT_FIELDS = tuple(legacy.OUTPUT_FIELDS)+PROVENANCE_COLUMNS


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


def positive_int(value, field):
    try:
        number = int(value)
        if float(value) != number or number < 1:
            raise ValueError()
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'{field} debe ser un entero positivo') from None
    return number


def load_session(session):
    session = Path(session).resolve()
    split = session.parent.name
    if split not in SPLITS:
        raise ValueError('Indicar la sesión exacta dentro de train, validation o test')
    config_path = session/'session_config.json'
    if not config_path.is_file():
        raise ValueError('La sesión v3 debe contener session_config.json')
    config = json.loads(config_path.read_text(encoding='utf-8-sig'))
    if config.get('dataset_version') != 'v3' or config.get('mode') != split:
        raise ValueError('La versión o el modo de captura contradicen la sesión v3 indicada')
    with (session/'manifest.csv').open(encoding='utf-8-sig',newline='') as stream:
        reader = csv.DictReader(stream)
        required = {'take_id','class_take','label','target_fall','status','video_path'}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError('Manifest incompleto')
        seen, takes = set(), []
        for row in reader:
            if not str(row['status']).startswith('recorded'):
                continue
            take_id = positive_int(row['take_id'],'take_id')
            if take_id in seen:
                raise ValueError('take_id grabado duplicado en manifest')
            seen.add(take_id)
            label = row['label']
            try:
                target = float(row['target_fall'])
            except (TypeError,ValueError):
                raise ValueError('target_fall inválido') from None
            if label not in LABEL_TARGETS or target != LABEL_TARGETS[label]:
                raise ValueError('La etiqueta y target_fall del manifest no coinciden')
            if label != 'FALL_SIMULATED':
                continue
            video_rel = row['video_path'].strip()
            video = (session/video_rel).resolve()
            if not video_rel or not video.is_relative_to(session) or not video.is_file():
                raise ValueError('Video de caída inexistente o fuera de la sesión')
            uid = session_identity(session)
            takes.append(dict(take_id=take_id, class_take=positive_int(row['class_take'],'class_take'),
                label=label, video_path=video, video_relative_path=video_rel,
                session=session.name, session_uid=uid,
                take_uid=f'{uid}:take_{take_id:06d}', video_sha256=file_digest(video)))
    return session, split, sorted(takes,key=lambda value:value['take_id'])


def _number(value, field):
    try:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError()
    except (TypeError,ValueError):
        raise ValueError(f'{field} debe ser numérico y finito') from None
    return number


def validate_annotation(row, take, *, provenance_required):
    if positive_int(row.get('take_id'),'take_id') != take['take_id']:
        raise ValueError('La anotación pertenece a otra toma')
    if row.get('label') != 'FALL_SIMULATED' or row.get('video_path') != take['video_relative_path']:
        raise ValueError('La anotación no coincide con el video del manifest')
    if positive_int(row.get('class_take'),'class_take') != take['class_take']:
        raise ValueError('class_take no coincide con el manifest')
    if provenance_required:
        for field in PROVENANCE_COLUMNS:
            if str(row.get(field,'')) != str(take[field]):
                raise ValueError('No se puede verificar la sesión/video de las anotaciones existentes')
    status = row.get('status')
    if status not in {'annotated','skipped'}:
        raise ValueError('Estado de anotación inválido')
    fps = _number(row.get('fps'),'fps')
    total_frames = positive_int(row.get('total_frames'),'total_frames')
    if fps <= 0:
        raise ValueError('FPS inválidos')
    if status == 'annotated':
        start = _number(row.get('fall_start_frame'),'fall_start_frame')
        end = _number(row.get('fall_end_frame'),'fall_end_frame')
        if int(start) != start or int(end) != end or not (0 <= start < end < total_frames):
            raise ValueError('Intervalo de frames inválido')
        start_s = _number(row.get('fall_start_s'),'fall_start_s')
        end_s = _number(row.get('fall_end_s'),'fall_end_s')
        if not (0 <= start_s < end_s) or abs(start_s-start/fps)>1e-4 or abs(end_s-end/fps)>1e-4:
            raise ValueError('Los tiempos de anotación no coinciden con los frames/FPS')
    return {field:row.get(field,'') for field in legacy.OUTPUT_FIELDS} | {field:take[field] for field in PROVENANCE_COLUMNS}


def read_existing(path, takes):
    by_id = {take['take_id']:take for take in takes}
    result = {}
    with Path(path).open(encoding='utf-8-sig',newline='') as stream:
        reader = csv.DictReader(stream)
        if not (set(ANNOTATION_COLUMNS)|set(PROVENANCE_COLUMNS)).issubset(reader.fieldnames or ()):
            raise ValueError('CSV existente sin procedencia v3 verificable; no se modifica')
        for row in reader:
            take_id = positive_int(row.get('take_id'),'take_id')
            if take_id not in by_id or take_id in result:
                raise ValueError('Anotaciones duplicadas o ajenas a las caídas grabadas')
            result[take_id] = validate_annotation(row,by_id[take_id],provenance_required=True)
    return result


class AnnotationWriter:
    """Validate provenance and atomically replace only this session's CSV."""
    def __init__(self,path,takes):
        self.path = Path(path).resolve()
        self.takes = {take['take_id']:take for take in takes}
        self.expected_digest = file_digest(self.path) if self.path.is_file() else None

    def save(self, annotations):
        rows = []
        for take_id,row in annotations.items():
            if take_id not in self.takes:
                raise ValueError('Intento de guardar una toma ajena a la sesión')
            rows.append(validate_annotation(row,self.takes[take_id],provenance_required=False))
        rows.sort(key=lambda row:int(row['take_id']))
        content = io.StringIO(newline='')
        writer = csv.DictWriter(content,fieldnames=OUTPUT_FIELDS)
        writer.writeheader();writer.writerows(rows)
        data = content.getvalue().encode('utf-8')
        if self.path.is_file():
            if self.expected_digest is None or file_digest(self.path) != self.expected_digest:
                raise ValueError('Las anotaciones cambiaron desde otra instancia; no se sobrescriben')
            if self.path.read_bytes() == data:
                return
        elif self.expected_digest is not None:
            raise ValueError('El archivo de anotaciones fue retirado desde otra instancia')
        temporary = self.path.with_name(f'.{self.path.name}.{uuid.uuid4().hex}.tmp')
        try:
            with temporary.open('xb') as stream:
                stream.write(data);stream.flush();os.fsync(stream.fileno())
            os.replace(temporary,self.path)
            self.expected_digest = file_digest(self.path)
        finally:
            temporary.unlink(missing_ok=True)


def annotation_key(key):
    """Decode extended arrow codes before normalizing ASCII letter case."""
    if key in {0x250000, 65361, 16777234}:
        return 81  # The legacy loop's left-arrow code.
    if key in {0x270000, 65363, 16777236}:
        return 83  # Right arrow; distinct from uppercase S before decoding.
    if ord('A') <= key <= ord('Z'):
        return key+ord('a')-ord('A')
    return key if 0 <= key <= 255 else -1


class AnnotationCV2:
    """Keep full native key codes; cv2.waitKey loses Windows arrow codes."""
    def __init__(self, cv2):
        self.cv2 = cv2

    def __getattr__(self, name):
        return getattr(self.cv2,name)

    def waitKey(self, delay):
        return annotation_key(self.cv2.waitKeyEx(delay))


def paused_video_state(base):
    class PausedVideoState(base):
        def __init__(self, take):
            super().__init__(take)
            self.playing = False

        def rewind(self):
            self.playing = False
            if not self.seek(0):
                raise RuntimeError('No se pudo volver al inicio del video.')
    return PausedVideoState


def launch_legacy_ui(*,session,takes,annotations,save):
    """Reuse the UI with local globals; leave the legacy module/file unchanged."""
    manifest = session/'manifest.csv'
    output = session/legacy.OUTPUT_FILENAME
    def bound_manifest(value):
        if Path(value).resolve() != manifest:
            raise ValueError('Manifest de otra sesión')
        return manifest
    def bound_takes(value):
        bound_manifest(value)
        return takes
    def bound_load(value):
        if Path(value).resolve() != output:
            raise ValueError('Anotaciones de otra sesión')
        return dict(annotations)
    def bound_save(path,ui_takes,values):
        if Path(path).resolve() != output or [take['take_uid'] for take in ui_takes] != [take['take_uid'] for take in takes]:
            raise ValueError('Intento de guardar en otra sesión')
        save(values)
    namespace = dict(legacy.main.__globals__,
        parse_args=lambda:SimpleNamespace(manifest=str(manifest)),
        resolve_manifest_path=bound_manifest,load_fall_takes=bound_takes,
        load_existing_annotations=bound_load,save_annotations=bound_save,
        cv2=AnnotationCV2(legacy.cv2),VideoState=paused_video_state(legacy.VideoState),
        WINDOW_NAME='VisionWarden v3 - Anotación de caídas')
    original = legacy.main
    print('Cada video empieza en pausa. Espacio reproduce; R vuelve al inicio en pausa.')
    print('Letras en mayúscula o minúscula. Hacé clic en la ventana de video para usar las teclas.')
    print('Enter confirma los cambios; Q sale conservando las anotaciones confirmadas.')
    FunctionType(original.__code__,namespace,original.__name__,original.__defaults__,original.__closure__)()


def annotate_session(session, *,resume=False,overwrite=False,ui_runner=None):
    if resume and overwrite:
        raise ValueError('Elegir --resume o --overwrite, no ambos')
    session,split,takes = load_session(session)
    output = session/legacy.OUTPUT_FILENAME
    if not takes:
        if output.exists():
            raise ValueError('Sesión sin caídas con un CSV de anotaciones existente; revisarlo manualmente')
        return dict(session=str(session),split=split,fall_takes=0,annotated=0,skipped=0,
                    annotation_required=False,output=None,backup=None)
    if output.exists() and not (resume or overwrite):
        raise ValueError('Ya existen anotaciones; usar --resume o --overwrite explícitamente')
    if resume and not output.is_file():
        raise ValueError('No hay anotaciones para reanudar; iniciar sin --resume')
    annotations = read_existing(output,takes) if resume else {}
    backup = None
    if overwrite and output.exists():
        backup = output.with_name(f'{output.stem}.backup_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.csv')
        shutil.copy2(output,backup)
    writer = AnnotationWriter(output,takes)
    runner = ui_runner or launch_legacy_ui
    runner(session=session,takes=takes,annotations=annotations,save=writer.save)
    saved = read_existing(output,takes) if output.is_file() else {}
    return dict(session=str(session),split=split,fall_takes=len(takes),
                annotated=sum(row['status']=='annotated' for row in saved.values()),
                skipped=sum(row['status']=='skipped' for row in saved.values()),
                annotation_required=True,output=str(output) if output.is_file() else None,
                backup=str(backup) if backup else None)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--session',required=True,type=Path,help='Carpeta v3 exacta con manifest.csv y session_config.json; nunca selecciona latest.')
    existing = parser.add_mutually_exclusive_group()
    existing.add_argument('--resume',action='store_true',help='Continuar/revisar anotaciones existentes de esta misma sesión y videos.')
    existing.add_argument('--overwrite',action='store_true',help='Empezar anotaciones nuevas, creando primero respaldo del CSV existente.')
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    result = annotate_session(args.session,resume=args.resume,overwrite=args.overwrite)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return result


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit('\nAnotación interrumpida. Para continuar, ejecutá el mismo comando con --resume.') from None
    except (ValueError,OSError,RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
