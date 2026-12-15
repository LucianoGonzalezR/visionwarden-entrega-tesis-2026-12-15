"""Synthetic annotation tests: no personal video, GUI, camera or training."""
import csv
import json
from types import SimpleNamespace

import pytest

from investigacion import anotar_caidas_v3 as annotation
from investigacion import procesar_dataset_v3 as processing
def make_session(root, labels=('FALL_SIMULATED',), split='train'):
    session = root/split/'session_example'
    session.mkdir(parents=True)
    (session/'session_config.json').write_text(json.dumps({'dataset_version':'v3','mode':split}),encoding='utf-8')
    with (session/'manifest.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=('take_id','class_take','label','target_fall','status','video_path'))
        writer.writeheader()
        for number,label in enumerate(labels,1):
            video=session/f'take_{number}.mp4'
            video.write_bytes(f'synthetic-video-{number}'.encode())
            writer.writerow(dict(take_id=number,class_take=number,label=label,
                target_fall=annotation.LABEL_TARGETS[label],status='recorded',video_path=video.name))
    return session


def row_for(take):
    state=SimpleNamespace(take=take,fall_start_frame=2,fall_end_frame=8,
        fps=10.,total_frames=20,duration_s=2.,time_for_frame=lambda number:number/10.)
    return annotation.legacy.annotation_row(state,'annotated')


def save_all(**values):
    values['save']({take['take_id']:row_for(take) for take in values['takes']})


def test_variable_fall_count_and_normal_takes_use_processor_compatible_annotations(tmp_path):
    session=make_session(tmp_path,('FALL_SIMULATED','BED_LIE_DOWN_NORMAL','FALL_SIMULATED'))
    result=annotation.annotate_session(session,ui_runner=save_all)
    assert result['fall_takes']==result['annotated']==2
    frame=processing.load_annotations(session,{1,3})
    assert set(frame.index)=={1,3}
    assert frame.loc[1,'fall_start_frame']==2
    assert set(annotation.read_existing(result['output'],annotation.load_session(session)[2]))=={1,3}


def test_normal_only_needs_no_csv_or_ui(tmp_path):
    session=make_session(tmp_path,('BED_LIE_DOWN_NORMAL',))
    result=annotation.annotate_session(session,ui_runner=lambda **_:pytest.fail('Must not open UI'))
    assert result['annotation_required'] is False and result['output'] is None
    assert not (session/annotation.legacy.OUTPUT_FILENAME).exists()


def test_existing_annotations_require_explicit_resume_and_verify_video_identity(tmp_path):
    session=make_session(tmp_path)
    annotation.annotate_session(session,ui_runner=save_all)
    with pytest.raises(ValueError,match='Ya existen'):
        annotation.annotate_session(session,ui_runner=save_all)
    result=annotation.annotate_session(session,resume=True,ui_runner=save_all)
    assert result['annotated']==1
    (session/'take_1.mp4').write_bytes(b'changed-video')
    with pytest.raises(ValueError,match='verificar'):
        annotation.annotate_session(session,resume=True,ui_runner=save_all)


def test_explicit_overwrite_preserves_backup(tmp_path):
    session=make_session(tmp_path)
    original=annotation.annotate_session(session,ui_runner=save_all)
    from pathlib import Path
    previous=Path(original['output']).read_bytes()
    result=annotation.annotate_session(session,overwrite=True,ui_runner=save_all)
    assert Path(result['backup']).read_bytes()==previous
    assert result['annotated']==1


def test_concurrent_csv_edits_are_not_overwritten(tmp_path):
    session=make_session(tmp_path)
    _,_,takes=annotation.load_session(session)
    output=session/annotation.legacy.OUTPUT_FILENAME
    first=annotation.AnnotationWriter(output,takes)
    stale=annotation.AnnotationWriter(output,takes)
    values={take['take_id']:row_for(take) for take in takes}
    first.save(values)
    before=output.read_bytes()
    with pytest.raises(ValueError,match='otra instancia'):
        stale.save(values)
    assert output.read_bytes()==before


def test_split_mismatch_and_outside_video_are_rejected(tmp_path):
    session=make_session(tmp_path)
    config=session/'session_config.json'
    config.write_text(json.dumps({'dataset_version':'v3','mode':'test'}),encoding='utf-8')
    with pytest.raises(ValueError,match='contradicen'):
        annotation.load_session(session)
    config.write_text(json.dumps({'dataset_version':'v3','mode':'train'}),encoding='utf-8')
    manifest=session/'manifest.csv'
    manifest.write_text(manifest.read_text().replace('take_1.mp4','../outside.mp4'))
    with pytest.raises(ValueError,match='fuera'):
        annotation.load_session(session)


def test_legacy_ui_adapter_binds_exact_session_without_mutating_original_globals(tmp_path,monkeypatch):
    session=make_session(tmp_path)
    _,_,takes=annotation.load_session(session)
    calls=[]
    def fake_main():
        manifest=resolve_manifest_path(parse_args().manifest)
        chosen=load_fall_takes(manifest)
        output_path=manifest.parent/annotation.legacy.OUTPUT_FILENAME
        assert load_existing_annotations(output_path)=={}
        save_annotations(output_path,chosen,{})
    monkeypatch.setattr(annotation.legacy,'main',fake_main)
    before=vars(annotation.legacy).copy()
    annotation.launch_legacy_ui(session=session,takes=takes,annotations={},save=calls.append)
    assert calls==[{}] and vars(annotation.legacy)==before


def test_session_selection_is_mandatory():
    with pytest.raises(SystemExit):annotation.parse_args([])
    with pytest.raises(SystemExit):annotation.parse_args(['--session','fake','--resume','--overwrite'])


@pytest.mark.parametrize('letter','RADQSLJ')
def test_uppercase_shortcuts_are_accepted(letter):
    assert annotation.annotation_key(ord(letter))==ord(letter.lower())


@pytest.mark.parametrize('left,right',[(0x250000,0x270000),(65361,65363),(16777234,16777236)])
def test_extended_arrows_do_not_collide_with_uppercase_q_and_s(left,right):
    assert annotation.annotation_key(left)==81
    assert annotation.annotation_key(right)==83
    assert annotation.annotation_key(ord('Q'))==ord('q')
    assert annotation.annotation_key(ord('S'))==ord('s')
    assert annotation.annotation_key(-1)==-1


def headless_ui(monkeypatch, keys):
    """Exercise the real inherited event loop with synthetic video states."""
    states=[]
    events=[]
    pending=iter(keys)
    class Frame:
        def copy(self):return self
    class Video:
        def __init__(self,take):
            self.take=take
            self.fps=10.
            self.total_frames=20
            self.duration_s=2.
            self.frame_index=0
            self.frame=Frame()
            self.playing=True
            self.fall_start_frame=self.fall_end_frame=None
            self.closed=False
            states.append(self)
        def seek(self,index):
            self.frame_index=max(0,min(index,self.total_frames-1))
            return True
        def time_for_frame(self,index):return index/self.fps
        def advance_one(self):pytest.fail('Video must open/reset paused')
        def close(self):self.closed=True
    class CV2:
        WINDOW_NORMAL=0
        tick=0
        def namedWindow(self,*args):pass
        def resizeWindow(self,*args):pass
        def imshow(self,*args):pass
        def destroyAllWindows(self):pass
        def getTickCount(self):
            self.tick+=1000
            return self.tick
        def getTickFrequency(self):return 1000
        def waitKeyEx(self,delay):
            state=states[-1]
            assert state.playing is False
            key=next(pending)
            events.append((key,state.frame_index,state.fall_start_frame,state.fall_end_frame))
            if key is KeyboardInterrupt:raise KeyboardInterrupt()
            return key
    monkeypatch.setattr(annotation.legacy,'cv2',CV2())
    monkeypatch.setattr(annotation.legacy,'VideoState',Video)
    monkeypatch.setattr(annotation.legacy,'draw_overlay',lambda frame,*args:frame)
    return states,events


def test_real_loop_restarts_paused_and_confirms_only_replacement_marks(tmp_path,monkeypatch):
    session=make_session(tmp_path,('FALL_SIMULATED','FALL_SIMULATED'))
    right=0x270000
    states,events=headless_ui(monkeypatch,[right,ord('A'),right,ord('D'),ord('R'),
        right,right,ord('A'),right,right,right,ord('D'),13,ord('Q')])
    result=annotation.annotate_session(session)
    assert result['annotated']==1
    rows=annotation.read_existing(result['output'],annotation.load_session(session)[2])
    assert rows[1]['fall_start_frame']=='2' and rows[1]['fall_end_frame']=='5'
    reset_index=next(index for index,event in enumerate(events) if event[0]==ord('R'))
    assert events[reset_index+1][1:]==(0,None,None)
    assert all(state.closed for state in states)


def test_reset_then_quit_preserves_previous_confirmed_annotation(tmp_path,monkeypatch):
    session=make_session(tmp_path)
    previous=annotation.annotate_session(session,ui_runner=save_all)
    from pathlib import Path
    original=Path(previous['output']).read_bytes()
    headless_ui(monkeypatch,[ord('R'),ord('Q')])
    annotation.annotate_session(session,resume=True)
    assert Path(previous['output']).read_bytes()==original


def test_interrupt_keeps_confirmed_progress_for_resume(tmp_path,monkeypatch):
    session=make_session(tmp_path,('FALL_SIMULATED','FALL_SIMULATED'))
    right=0x270000
    states,_=headless_ui(monkeypatch,[right,ord('A'),right,ord('D'),13,KeyboardInterrupt])
    with pytest.raises(KeyboardInterrupt):annotation.annotate_session(session)
    output=session/annotation.legacy.OUTPUT_FILENAME
    saved=annotation.read_existing(output,annotation.load_session(session)[2])
    assert set(saved)=={1} and all(state.closed for state in states)
    result=annotation.annotate_session(session,resume=True,ui_runner=save_all)
    assert result['annotated']==2


def test_reset_after_end_of_video_leaves_first_frame_paused():
    class Video:
        def __init__(self,take):
            self.playing=True
            self.frame_index=179
        def seek(self,index):
            self.frame_index=index
            return True
    state=annotation.paused_video_state(Video)({})
    assert state.playing is False
    state.rewind()
    assert state.frame_index==0 and state.playing is False
