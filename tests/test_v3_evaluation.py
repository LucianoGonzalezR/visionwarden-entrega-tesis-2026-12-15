"""Synthetic checks for the frozen TEST comparison; no personal video/model."""
import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from investigacion import evaluar_modelo_visionwarden_v3 as evaluation
def real_row(session,take_id,label,target,signal,*,domain='real_v3',split='test'):
    uid=f'{session}:take_{take_id:06d}'
    return dict(domain=domain,take_uid=uid,session_uid=session,session=session,take_id=take_id,
        label=label,target_fall=target,signal=signal,split=split,start_ms=0,end_ms=1500,
        window_id=uid+':window_000001',participant_id='p01',
        video_sha256=hashlib.sha256(uid.encode()).hexdigest(),
        preprocessing_profile=('offline_v3_max960_legacy_pose_and_features' if domain=='real_v3'
                               else 'legacy_csv_preprocessing_not_verified'))


def inventory_for(rows):
    frame=pd.DataFrame(rows)
    return frame[[field for field in ('take_uid','session_uid','session','take_id','split','label',
        'preprocessing_profile','video_sha256','participant_id') if field in frame]].drop_duplicates('take_uid')


def test_a_false_alarm_outside_positive_truth_is_not_a_detected_fall():
    rows=[real_row('session_a',1,'FALL_SIMULATED',0,.9),
          real_row('session_a',1,'FALL_SIMULATED',1,.1)]
    report,events=evaluation.take_metrics(pd.DataFrame(rows),[.9,.1],.5,model_name='v3')
    assert report['fall_takes_detected']==0 and report['fall_event_recall']==0
    assert events.iloc[0]['predicted_positive_windows']==1
    assert events.iloc[0]['matched_positive_windows']==0


def test_local_take_id_reuse_in_different_sessions_does_not_merge_takes():
    rows=[real_row('session_a',1,'FALL_SIMULATED',1,.9),
          real_row('session_b',1,'BED_LIE_DOWN_NORMAL',0,.8)]
    report,events=evaluation.take_metrics(pd.DataFrame(rows),[.9,.8],.5,model_name='v3')
    assert len(events)==2
    assert report['fall_takes_detected']==1 and report['normal_takes_with_false_alarm']==1


def test_inventory_retains_zero_window_and_no_positive_truth_coverage():
    normal=real_row('normal',1,'BED_LIE_DOWN_NORMAL',0,.1)
    no_positive=real_row('no_positive',1,'FALL_SIMULATED',0,.9)
    missing_fall=real_row('missing_fall',1,'FALL_SIMULATED',1,.9)
    missing_normal=real_row('missing_normal',1,'BED_LIE_DOWN_NORMAL',0,.1)
    inventory=inventory_for([normal,no_positive,missing_fall,missing_normal])
    inventory['domain']='real_v3'
    report,events=evaluation.take_metrics(pd.DataFrame([normal,no_positive]),[.1,.9],.5,
        model_name='v3',inventory=inventory)
    assert report['takes_total']==4 and report['takes_evaluable']==1
    assert report['fall_takes_total']==2 and report['fall_takes_not_evaluable']==2
    assert report['fall_event_recall'] is None
    assert report['normal_takes_evaluable']==1 and report['normal_takes_not_evaluable']==1
    assert set(events['coverage_reason'])=={'','no_positive_truth_windows','no_retained_windows'}
    assert events.loc[events['evaluable'].eq(False),'fall_take_detected'].isna().all()


def test_upfall_trials_are_evaluated_by_activity_and_positive_truth():
    rows=[dict(domain='upfall',take_uid='s8:a1:t1:c1',activity=1,target_fall=1),
          dict(domain='upfall',take_uid='s8:a6:t1:c1',activity=6,target_fall=0)]
    report,_=evaluation.take_metrics(pd.DataFrame(rows),[.8,.7],.5,model_name='v3')
    assert report['fall_takes_detected']==1 and report['normal_takes_with_false_alarm']==1


def test_inventory_must_match_window_labels_and_video_identity(tmp_path):
    rows=[real_row('session_a',1,'FALL_SIMULATED',1,.9)]
    path=tmp_path/'takes.csv'
    inventory=inventory_for(rows)
    inventory['label']='BED_LIE_DOWN_NORMAL'
    inventory.to_csv(path,index=False)
    with pytest.raises(ValueError,match='contradice'):
        evaluation.checked_inventory(path,pd.DataFrame(rows))


class ProbabilityModel:
    classes_=np.asarray([0,1])
    def __init__(self):self.seen=[]
    def fit(self,*args,**kwargs):pytest.fail('Evaluation must not fit any model')
    def predict_proba(self,frame):
        signal=frame['signal'].to_numpy(dtype=float)
        self.seen.extend(signal.tolist())
        return np.column_stack([1-signal,signal])


def comparison_inputs(tmp_path,monkeypatch):
    real_rows=[real_row('old_test',1,'SIT',0,.6,domain='real_original'),
               real_row('new_test',1,'FALL_SIMULATED',1,.9),
               real_row('new_test',2,'BED_LIE_DOWN_NORMAL',0,.6),
               real_row('new_train',1,'FALL_SIMULATED',1,.987,split='train'),
               real_row('new_validation',1,'FALL_SIMULATED',1,.986,split='validation')]
    real=pd.DataFrame(real_rows)
    up=pd.DataFrame([dict(domain='upfall',take_uid='upfall_test',subject=8,activity=1,
        trial=1,camera=1,target_fall=1,signal=.9,split='test',start_ms=0,end_ms=1500),
        dict(domain='upfall',take_uid='upfall_train',subject=1,activity=1,
        trial=1,camera=1,target_fall=1,signal=.985,split='train')])
    sources={name:tmp_path/(name+'.csv' if 'csv' in name or name=='take_inventory' else name+'.joblib')
             for name in ('upfall_csv','real_csv','baseline_model','candidate_model','take_inventory')}
    for name,path in sources.items():path.write_bytes(('synthetic '+name).encode())
    inventory_for(real_rows).to_csv(sources['take_inventory'],index=False)
    baseline=dict(model=ProbabilityModel(),feature_columns=['signal'],threshold=.43)
    candidate=dict(model=ProbabilityModel(),feature_columns=['signal'],threshold=.8,
        training_manifest=dict(test_used_for_fit=False,test_used_for_threshold=False,
            inputs={name:evaluation.source_record(sources[name]) for name in ('upfall_csv','real_csv','baseline_model')}))
    monkeypatch.setattr(evaluation.training,'load_inputs',lambda *args:(up,real,baseline,['signal']))
    monkeypatch.setattr(evaluation.training,'load_bundle',lambda path:candidate)
    return sources,baseline,candidate


def test_comparison_predicts_only_test_uses_frozen_thresholds_and_writes_provenance(tmp_path,monkeypatch):
    sources,baseline,candidate=comparison_inputs(tmp_path,monkeypatch)
    output=tmp_path/'evaluation'
    report=evaluation.evaluate(**sources,output=output)
    assert report['training_executed'] is report['threshold_search_executed'] is False
    assert baseline['model'].seen==candidate['model'].seen==[.9,.6,.9,.6]
    assert report['by_domain']['real_v3']['v2']['takes']['normal_takes_with_false_alarm']==1
    assert report['by_domain']['real_v3']['v3']['takes']['normal_takes_with_false_alarm']==0
    assert report['by_label']['real_v3']['BED_LIE_DOWN_NORMAL']['v3']['normal_takes_total']==1
    disk=json.loads((output/'metricas_test_v2_vs_v3.json').read_text(encoding='utf-8'))
    assert disk['inputs']['take_inventory']['sha256']==evaluation.file_digest(sources['take_inventory'])
    assert (output/'predicciones_test_v2_vs_v3.csv').is_file()
    assert (output/'resumen_tomas_test_v2_vs_v3.csv').is_file()
    assert (output/'fallas_test_v2_vs_v3.csv').is_file()
    with pytest.raises(ValueError,match='nueva'):
        evaluation.evaluate(**sources,output=output)


def test_candidate_cannot_be_evaluated_against_different_training_sources(tmp_path,monkeypatch):
    sources,_,candidate=comparison_inputs(tmp_path,monkeypatch)
    candidate['training_manifest']['inputs']['real_csv']['sha256']='0'*64
    with pytest.raises(ValueError,match='misma entrada'):
        evaluation.evaluate(**sources,output=tmp_path/'evaluation')


def test_final_model_can_be_evaluated_without_loading_the_historical_model(tmp_path,monkeypatch):
    sources,baseline,candidate=comparison_inputs(tmp_path,monkeypatch)
    sources.pop('baseline_model').unlink()
    output=tmp_path/'final_v3'
    report=evaluation.evaluate(**sources,output=output)
    assert report['historical_baseline_evaluated'] is False
    assert baseline['model'].seen==[] and candidate['model'].seen==[.9,.6,.9,.6]
    assert all(set(domain)=={'v3'} for domain in report['by_domain'].values())
    assert (output/'metricas_test_v3.json').is_file()
    assert 'baseline_model' not in report['inputs']


def test_v3_only_evaluation_still_rejects_different_training_data(tmp_path,monkeypatch):
    sources,_,candidate=comparison_inputs(tmp_path,monkeypatch)
    sources.pop('baseline_model')
    candidate['training_manifest']['inputs']['real_csv']['sha256']='0'*64
    with pytest.raises(ValueError,match='misma entrada'):
        evaluation.evaluate(**sources,output=tmp_path/'final_v3')
    assert not (tmp_path/'evaluation').exists()


def test_candidate_must_confirm_test_was_not_used_for_tuning(tmp_path,monkeypatch):
    sources,_,candidate=comparison_inputs(tmp_path,monkeypatch)
    candidate['training_manifest']['test_used_for_threshold']=True
    with pytest.raises(ValueError,match='separación'):
        evaluation.evaluate(**sources,output=tmp_path/'evaluation')


def test_all_cli_inputs_are_explicit():
    with pytest.raises(SystemExit):evaluation.parse_args([])


def test_real_loader_and_170_feature_bundle_contract_integrate_on_synthetic_csvs(tmp_path):
    import joblib
    from sklearn.dummy import DummyClassifier
    features=list(evaluation.training.FEATURE_COLUMNS)
    feature_rows=[{name:float(target) for name in features} for target in (0,1)]
    up=[]
    real=[]
    for split,subject in (('train',1),('validation',6),('test',8)):
        for target in (0,1):
            up.append(dict(feature_rows[target],split=split,target_fall=target,start_ms=0,end_ms=1500,
                subject=subject,activity=1 if target else 6,trial=1,camera=1,
                window_id=f'up_{subject}_{target}'))
            for domain in ('real_original','real_v3'):
                row=real_row(f'{domain}_{split}',target+1,'FALL_SIMULATED' if target else
                    'BED_LIE_DOWN_NORMAL' if domain=='real_v3' else 'SIT',target,float(target),
                    domain=domain,split=split)
                row.pop('domain')
                row.pop('signal')
                row['input_kind']='video' if domain=='real_v3' else 'processed_csv'
                real.append(dict(row,**feature_rows[target]))
    up_path=tmp_path/'upfall.csv'
    real_path=tmp_path/'real.csv'
    inventory_path=tmp_path/'takes.csv'
    pd.DataFrame(up).to_csv(up_path,index=False)
    pd.DataFrame(real).to_csv(real_path,index=False)
    inventory_for(real).to_csv(inventory_path,index=False)
    model=DummyClassifier(strategy='prior').fit(pd.DataFrame(feature_rows),np.array([0,1]))
    baseline_path=tmp_path/'baseline.joblib'
    candidate_path=tmp_path/'candidate.joblib'
    joblib.dump(dict(model=model,feature_columns=features,threshold=.43),baseline_path)
    inputs=dict(upfall_csv=evaluation.source_record(up_path),real_csv=evaluation.source_record(real_path),
                baseline_model=evaluation.source_record(baseline_path))
    joblib.dump(dict(model=model,feature_columns=features,threshold=.8,
        training_manifest=dict(inputs=inputs,test_used_for_fit=False,test_used_for_threshold=False)),candidate_path)
    report=evaluation.evaluate(upfall_csv=up_path,real_csv=real_path,baseline_model=baseline_path,
        candidate_model=candidate_path,take_inventory=inventory_path,output=tmp_path/'evaluation')
    assert report['feature_count']==170
    assert report['by_domain']['real_v3']['v3']['takes']['takes_total']==2
    predictions=pd.read_csv(tmp_path/'evaluation/predicciones_test_v2_vs_v3.csv')
    assert predictions['split'].eq('test').all()
    assert len(predictions)==12
