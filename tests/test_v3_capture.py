import json
import sqlite3
from types import SimpleNamespace

import pytest

from investigacion import capturar_dataset_v3 as capture
def test_camera_catalog_reads_only_installed_metadata(tmp_path):
    path=tmp_path/'source.sqlite3'
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE cameras(id INTEGER PRIMARY KEY,name TEXT,enabled INTEGER,connection_json TEXT,credential_ref TEXT)')
        con.execute('INSERT INTO cameras VALUES (7,?,1,?,NULL)',('Mock camera',json.dumps({'url':'rtsp://fake.invalid/live','username':''})))
    before=path.read_bytes()
    assert capture.read_cameras(path)==[{'id':7,'name':'Mock camera','enabled':1}]
    assert capture.read_cameras(path,7)['connection_json']
    assert capture.read_cameras(path,999) is None
    assert path.read_bytes()==before


def test_authenticated_url_is_only_returned_in_memory():
    ref='camera/'+'a'*32+'/'+'b'*32
    camera=dict(enabled=1,connection_json=json.dumps({'url':'rtsp://fake.invalid:554/live','username':'test user'}),credential_ref=ref)
    requested=[]
    url=capture.camera_url(camera,lambda reference: requested.append(reference) or 'synthetic@password')
    assert url=='rtsp://test%20user:synthetic%40password@fake.invalid:554/live'
    assert requested==[ref]
    camera['enabled']=0
    with pytest.raises(capture.CaptureSetupError):capture.camera_url(camera,lambda _:pytest.fail('Must not read disabled credentials'))


def test_negative_only_schedule_and_validation_partition():
    args=capture.parse_args(['--camera-id','7','--mode','validation','--takes','3','--participant','p02'])
    rows=capture.build_schedule(args)
    assert len(rows)==3 and {row['label'] for row in rows}=={'BED_LIE_DOWN_NORMAL'}
    assert [row['take_id'] for row in rows]==[1,2,3]
    assert args.mode=='validation'
    with pytest.raises(SystemExit):capture.parse_args(['--camera-id','7','--record','nan'])
    with pytest.raises(SystemExit):capture.parse_args(['--camera-id','7','--participant','real@example.org'])


def test_mixed_and_falls_only_recording_keep_distinct_labels_and_take_ids():
    args=capture.parse_args(['--fall','2','--bed','3'])
    rows=capture.build_schedule(args)
    assert [row['take_id'] for row in rows]==[1,2,3,4,5]
    assert [row['label'] for row in rows]==['FALL_SIMULATED']*2+['BED_LIE_DOWN_NORMAL']*3
    assert [row['class_take'] for row in rows]==[1,2,1,2,3]
    assert len(capture.build_schedule(capture.parse_args(['--fall','1','--bed','0'])))==1
    with pytest.raises(SystemExit):capture.parse_args(['--fall','0','--takes','0'])


def test_capture_reuses_ui_without_rewriting_v2_and_stores_safe_metadata(tmp_path):
    class Writer:
        def __init__(self,**values):
            self.folder=tmp_path/'session'
            self.folder.mkdir()
            (self.folder/'session_config.json').write_text('{"rtsp_url_saved":false}')
        def close(self):pass
    engine=SimpleNamespace(RTSP_URL='old',OUTPUT_ROOT=tmp_path,WINDOW_NAME='old',LABELS={'old':{}},parse_args=lambda:None,
                           build_schedule=lambda _:[],SessionWriter=Writer,cv2=SimpleNamespace())
    def record():
        args=engine.parse_args()
        assert args.mode=='test'
        assert engine.LABELS[capture.LABEL]['target_fall']==0
        assert all(row['label']==capture.LABEL for row in engine.build_schedule(args))
        engine.SessionWriter()
    engine.main=record
    original=vars(engine).copy()
    args=capture.parse_args(['--camera-id','7','--mode','test','--output-root',str(tmp_path)])
    capture.run_capture(args,'rtsp://user:synthetic-secret@fake.invalid/live',engine=engine)
    config=(tmp_path/'session/session_config.json').read_text()
    assert 'synthetic-secret' not in config and 'fake.invalid' not in config
    assert json.loads(config)['participant_id']=='p01'
    assert json.loads(config)['camera_id']==7
    assert vars(engine)==original


def test_actual_session_writer_has_v2_manifest_and_v3_negative_label(tmp_path,monkeypatch):
    import csv
    from investigacion import captura_base as legacy
    output=[]
    def write_only():
        args=legacy.parse_args()
        schedule=legacy.build_schedule(args)
        writer=legacy.SessionWriter(mode=args.mode,schedule=schedule,args=args,width=160,height=90,fps=15)
        try:
            writer.append_manifest(take=schedule[0],status='recorded',video_path=writer.video_path_for(schedule[0]),
                                   started_at='2026-11-16T12:00:00',finished_at='2026-11-16T12:00:12',
                                   actual_duration_s=12,frames_written=180)
            first_path=writer.video_path_for(schedule[0])
            first_path.write_bytes(b'synthetic-first-attempt')
            retry_path=writer.video_path_for(schedule[0])
            assert first_path!=retry_path
            writer.append_manifest(take=schedule[0],status='recorded_early',video_path=retry_path,
                                   started_at='2026-11-16T12:01:00',finished_at='2026-11-16T12:01:06',
                                   actual_duration_s=6,frames_written=90)
            assert first_path.read_bytes()==b'synthetic-first-attempt'
            output.append(writer.folder)
        finally:writer.close()
    monkeypatch.setattr(legacy,'main',write_only)
    args=capture.parse_args(['--camera-id','700','--mode','train','--output-root',str(tmp_path),'--takes','1'])
    capture.run_capture(args,'rtsp://user:synthetic-secret@fake.invalid/live',engine=legacy)
    with (output[0]/'manifest.csv').open(encoding='utf-8',newline='') as handle:
        rows=list(csv.DictReader(handle))
    assert rows[0]['label']=='BED_LIE_DOWN_NORMAL' and rows[0]['target_fall']=='0'
    assert len(rows)==1
    assert rows[0]['status']=='recorded_early' and rows[0]['mode']=='train'
    config=(output[0]/'session_config.json').read_text(encoding='utf-8')
    assert json.loads(config)['camera_id']==700
    assert 'synthetic-secret' not in config and 'fake.invalid' not in config
