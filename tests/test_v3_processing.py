"""Synthetic offline preparation tests: no cameras, pose model or training."""
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from investigacion import procesar_dataset_v3 as prep
def make_session(root, split='train', name='session_example', labels=('BED_LIE_DOWN_NORMAL',), participant='p01'):
    folder = root/split/name
    folder.mkdir(parents=True)
    rows = []
    for number, label in enumerate(labels, 1):
        video = folder/f'take_{number}.mp4'
        video.write_bytes(str(video).encode('utf-8'))  # Unique synthetic content.
        rows.append(dict(take_id=number, class_take=number, class_total=len(labels),
            label=label, target_fall=prep.LABEL_TARGETS[label], status='recorded', video_path=video.name))
    pd.DataFrame(rows).to_csv(folder/'manifest.csv', index=False)
    (folder/'session_config.json').write_text(json.dumps({'participant_id':participant,'variant':'bed_side'}), encoding='utf-8')
    return folder


def annotate(folder, identifiers):
    rows = [dict(take_id=value, fall_start_frame=2, fall_end_frame=8,
                 fall_start_s=.2, fall_end_s=.8, status='annotated') for value in identifiers]
    pd.DataFrame(rows, columns=prep.ANNOTATION_COLUMNS).to_csv(folder/'anotaciones_caidas.csv', index=False)


def fake_processor(**values):
    return pd.DataFrame({'elapsed_ms': np.arange(20)*100, 'pose_source':['detected']*20}), 10., 960, 540


def fake_windows(**values):
    row = dict(session=values['session_name'], split=values['split'], take_id=values['take_id'],
               label=values['label'], target_fall=int(values['label']=='FALL_SIMULATED'),
               start_ms=0, end_ms=1500, window_id='old_id')
    row.update(dict.fromkeys(prep.FEATURE_COLUMNS, .1))
    return [row], {'dropped_short':0,'dropped_invalid':0,'dropped_ambiguous':0}


def prepare(output, sessions=(), csvs=()):
    return prep.prepare_dataset(sessions=sessions, processed_csvs=csvs, output=output,
        processor=fake_processor, window_builder=fake_windows)


def test_negative_only_multisession_preserves_unique_takes_and_splits(tmp_path):
    train = make_session(tmp_path/'inputs', 'train')
    test = make_session(tmp_path/'inputs', 'test')
    output = tmp_path/'prepared'
    summary = prepare(output, [train,test])
    result = pd.read_csv(output/'ventanas_real_v3.csv')
    assert len(result)==2 and result['session'].nunique()==1
    assert result['session_uid'].nunique()==result['take_uid'].nunique()==2
    assert set(result['split'])=={'train','test'} and result['target_fall'].sum()==0
    assert summary['feature_count']==170 and summary['training_executed'] is False
    assert summary['participant_overlap_between_splits']=={'p01':['test','train']}
    assert not (train/'anotaciones_caidas.csv').exists()
    assert (output/'frames_real_v3.csv').is_file()


def test_any_number_of_falls_requires_exact_annotations(tmp_path):
    session = make_session(tmp_path/'inputs', labels=('FALL_SIMULATED','BED_LIE_DOWN_NORMAL'))
    with pytest.raises(ValueError, match='Faltan anotaciones'):
        prepare(tmp_path/'missing', [session])
    annotate(session, [1])
    summary = prepare(tmp_path/'ready', [session])
    assert summary['splits']['train']['positive_windows']==1
    assert summary['splits']['train']['takes']==2


def test_v3_video_provenance_is_checked_before_pose_processing(tmp_path):
    from investigacion import anotar_caidas_v3 as annotator
    session=make_session(tmp_path/'inputs',labels=('FALL_SIMULATED',))
    config=session/'session_config.json'
    config.write_text(json.dumps({'dataset_version':'v3','mode':'train','participant_id':'p01'}),encoding='utf-8')
    _,_,takes=annotator.load_session(session)
    take=takes[0]
    state=SimpleNamespace(take=take,fall_start_frame=2,fall_end_frame=8,fps=10.,
        total_frames=20,duration_s=2.,time_for_frame=lambda number:number/10.)
    annotator.AnnotationWriter(session/'anotaciones_caidas.csv',takes).save(
        {1:annotator.legacy.annotation_row(state,'annotated')})
    (session/'take_1.mp4').write_bytes(b'changed-after-annotation')
    with pytest.raises(ValueError,match='verificar'):
        prep.prepare_dataset(sessions=[session],output=tmp_path/'prepared',
            processor=lambda **_:pytest.fail('Must reject stale annotations before processing video'))
    assert not (tmp_path/'prepared').exists()


def test_negative_session_rejects_stale_fall_annotations(tmp_path):
    session = make_session(tmp_path/'inputs')
    annotate(session, [1])
    with pytest.raises(ValueError, match='exactamente'):
        prepare(tmp_path/'prepared', [session])


def test_annotations_reject_duplicates_and_video_overrun(tmp_path):
    session = make_session(tmp_path/'inputs', labels=('FALL_SIMULATED',))
    annotate(session, [1,1])
    with pytest.raises(ValueError, match='exactamente'):
        prepare(tmp_path/'duplicate', [session])
    annotate(session, [1])
    frame = pd.read_csv(session/'anotaciones_caidas.csv')
    frame['fall_end_frame']=200
    frame.to_csv(session/'anotaciones_caidas.csv',index=False)
    with pytest.raises(ValueError, match='excede'):
        prepare(tmp_path/'overrun', [session])


def test_split_inference_and_explicit_conflicts(tmp_path):
    assert prep.session_split(tmp_path/'train'/'session_1')=='train'
    assert prep.session_split(tmp_path/'unknown'/'session_1','validation')=='validation'
    with pytest.raises(ValueError, match='inferir'):
        prep.session_split(tmp_path/'unknown'/'session_1')
    with pytest.raises(ValueError, match='contradice'):
        prep.session_split(tmp_path/'test'/'session_1','train')


def test_identical_video_cannot_leak_between_splits(tmp_path):
    train = make_session(tmp_path/'inputs', 'train')
    test = make_session(tmp_path/'inputs', 'test')
    (test/'take_1.mp4').write_bytes((train/'take_1.mp4').read_bytes())
    with pytest.raises(ValueError, match='mismo video'):
        prepare(tmp_path/'prepared', [train,test])
    assert not (tmp_path/'prepared').exists()


def test_v3_csv_can_be_reused_but_duplicate_input_is_rejected(tmp_path):
    session = make_session(tmp_path/'inputs')
    prepare(tmp_path/'first', [session])
    csv = tmp_path/'first/ventanas_real_v3.csv'
    summary = prepare(tmp_path/'second', csvs=[csv])
    assert summary['splits']['train']['windows']==1
    with pytest.raises(ValueError, match='Ventanas repetidas'):
        prepare(tmp_path/'duplicated', [session], [csv])


def test_legacy_csv_keeps_per_take_splits_without_silent_latest_selection(tmp_path):
    session = make_session(tmp_path/'inputs', labels=('LIE_DOWN_SLOW','SIT'))
    csv_dir = session/'procesado_ml_old'
    csv_dir.mkdir()
    rows = []
    for number, split, label in ((1,'train','LIE_DOWN_SLOW'),(2,'validation','SIT')):
        rows.extend(fake_windows(session_name=session.name,take_id=number,label=label,split=split)[0])
    csv = csv_dir/'ventanas_real.csv'
    pd.DataFrame(rows).to_csv(csv,index=False)
    summary = prepare(tmp_path/'prepared', csvs=[csv])
    result = pd.read_csv(tmp_path/'prepared/ventanas_real_v3.csv')
    assert set(result['split'])=={'train','validation'}
    assert result['session_uid'].nunique()==1 and result['take_uid'].nunique()==2
    assert summary['legacy_csv_windows']==2


def test_csv_without_provenance_or_with_nonfinite_features_is_rejected(tmp_path):
    session = make_session(tmp_path/'inputs')
    row = fake_windows(session_name=session.name,take_id=1,label='BED_LIE_DOWN_NORMAL',split='train')[0][0]
    csv = tmp_path/'orphan.csv'
    pd.DataFrame([row]).to_csv(csv,index=False)
    with pytest.raises(ValueError, match='procedencia'):
        prepare(tmp_path/'orphan', csvs=[csv])
    prepare(tmp_path/'first', [session])
    processed = pd.read_csv(tmp_path/'first/ventanas_real_v3.csv')
    processed.loc[0,prep.FEATURE_COLUMNS[0]]=np.inf
    processed.to_csv(csv,index=False)
    with pytest.raises(ValueError, match='NaN o infinitas'):
        prepare(tmp_path/'nonfinite', csvs=[csv])


def test_one_take_never_has_windows_in_multiple_splits(tmp_path):
    session = make_session(tmp_path/'inputs')
    prepare(tmp_path/'first', [session])
    result = pd.read_csv(tmp_path/'first/ventanas_real_v3.csv')
    second = result.copy()
    second['split']='test'
    second['start_ms']=250
    second['end_ms']=1750
    csv = tmp_path/'conflict.csv'
    pd.concat([result,second],ignore_index=True).to_csv(csv,index=False)
    with pytest.raises(ValueError, match='toma en varios splits'):
        prepare(tmp_path/'prepared', csvs=[csv])


def test_resize_adapter_matches_max960_without_patching_global_cv2():
    source = np.zeros((1080,1920,3),dtype=np.uint8)
    class Capture:
        def __init__(self):self.closed=False
        def isOpened(self):return True
        def get(self,key):return {3:1920,4:1080,5:15}[key]
        def read(self):return True,source
        def release(self):self.closed=True
    capture = Capture()
    cv = prep.legacy.cv2
    wrapped = prep._ResizedCapture(capture,cv)
    assert wrapped.get(cv.CAP_PROP_FRAME_WIDTH)==960
    assert wrapped.get(cv.CAP_PROP_FRAME_HEIGHT)==540
    assert wrapped.get(cv.CAP_PROP_FPS)==15
    ok,frame = wrapped.read()
    assert ok and frame.shape==(540,960,3) and source.shape==(1080,1920,3)
    wrapped.release();assert capture.closed
    assert prep.scaled_size(640,480)==(640,480)
    assert prep.scaled_size(1920,1081)==(960,540)


def test_no_overwrite_no_outside_video_and_pseudonym_validation(tmp_path):
    session = make_session(tmp_path/'inputs')
    prepare(tmp_path/'output', [session])
    with pytest.raises(ValueError, match='debe ser nueva'):
        prepare(tmp_path/'output', [session])
    with pytest.raises(ValueError, match='fuera'):
        prep.checked_video_path(session,'../outside.mp4')
    (session/'session_config.json').write_text(json.dumps({'participant_id':'name@example.org'}),encoding='utf-8')
    with pytest.raises(ValueError, match='pseudónimo'):
        prepare(tmp_path/'invalid', [session])


def test_cli_requires_explicit_inputs_and_accepts_repeated_sessions():
    with pytest.raises(SystemExit):prep.parse_args(['--output','new'])
    args = prep.parse_args(['--session','one','--session','two','--mode','test','--output','new'])
    assert args.session==[Path('one'),Path('two')] and args.split=='test'


def test_recorded_test_session_cannot_be_relabelled_by_moving_folder(tmp_path):
    session = make_session(tmp_path/'inputs','train')
    (session/'session_config.json').write_text(json.dumps({'mode':'test','participant_id':'p01'}),encoding='utf-8')
    with pytest.raises(ValueError, match='modo guardado'):
        prepare(tmp_path/'prepared', [session])


def test_imported_csv_takes_are_included_in_take_inventory(tmp_path):
    session = make_session(tmp_path/'inputs')
    prepare(tmp_path/'first', [session])
    prepare(tmp_path/'second', csvs=[tmp_path/'first/ventanas_real_v3.csv'])
    inventory = pd.read_csv(tmp_path/'second/resumen_tomas_v3.csv')
    assert len(inventory)==1 and inventory.iloc[0]['input_kind']=='processed_csv'


def test_reuses_actual_legacy_170_feature_extractor_without_pose_or_training(tmp_path):
    session = make_session(tmp_path/'inputs')
    clean = pd.DataFrame({'elapsed_ms':np.arange(20)*100,
                          'pose_source':['detected']*20,'fall_frame':[0]*20})
    for signal in prep.legacy.SIGNALS:
        clean[signal]=.1
    def processor(**kwargs):return clean,10.,960,540
    summary = prep.prepare_dataset(sessions=[session], output=tmp_path/'prepared',processor=processor)
    windows = pd.read_csv(tmp_path/'prepared/ventanas_real_v3.csv')
    assert len(windows)>0 and summary['feature_count']==170
    assert np.isfinite(windows[list(prep.FEATURE_COLUMNS)].to_numpy(dtype=float)).all()
    assert np.allclose(windows['f_center_x_mean'],.1)
    assert windows['target_fall'].eq(0).all()
