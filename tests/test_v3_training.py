"""Synthetic trainer checks: no personal videos, camera, or actual RF fit."""
import hashlib
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

from investigacion import entrenar_modelo_visionwarden_v3 as training
class SpyModel:
    fits=[]
    predictions=[]
    def __init__(self,**parameters):
        self.parameters=parameters
        self.classes_=np.array([0,1])
        self.n_features_in_=170
        self.feature_names_in_=np.array(training.FEATURE_COLUMNS)
        self.feature_importances_=np.ones(170)/170
    def fit(self,x,y,sample_weight=None):
        self.fits.append((x.copy(),np.asarray(y).copy(),np.asarray(sample_weight).copy(),self.parameters.copy()))
        return self
    def predict_proba(self,x):
        self.predictions.append(x.copy())
        probability=x.iloc[:,0].to_numpy(dtype=float)
        return np.column_stack((1-probability,probability))


def feature_row(target,split):
    row=dict.fromkeys(training.FEATURE_COLUMNS,.1)
    row[training.FEATURE_COLUMNS[0]]=.8 if target else .2
    row[training.FEATURE_COLUMNS[1]]={'train':100.,'validation':200.,'test':300.}[split]
    return row


def inputs(tmp_path):
    up_rows=[]
    real_rows=[]
    for split,subject in (('train',1),('validation',6),('test',8)):
        for index,target in enumerate((0,1)):
            up_rows.append(dict(feature_row(target,split),split=split,subject=subject,activity=1,
                trial=1,camera=1,window_id=f'subject_{subject}_window_{index}',
                start_ms=index*250,end_ms=index*250+1500,target_fall=target))
        for generation,profile,kind in (
            ('original','legacy_csv_preprocessing_not_verified','processed_csv'),
            ('v3',training.preparation.PROFILE,'video')):
            session=f'session_{generation}_{split}'
            # Deliberately reuse local take 1 across sessions/origins.
            uid=f'{session}__{"a"*16}'
            fingerprint=hashlib.sha256(session.encode()).hexdigest()
            for index,target in enumerate((0,1)):
                real_rows.append(dict(feature_row(target,split),session=session,session_uid=uid,
                    take_id=1,take_uid=f'{uid}:take_000001',video_sha256=fingerprint,
                    preprocessing_profile=profile,input_kind=kind,label='FALL_SIMULATED',
                    participant_id='p01',split=split,start_ms=index*250,end_ms=index*250+1500,
                    target_fall=target,window_id=f'{uid}_window_{index}'))
    up_path=tmp_path/'up.csv'
    real_path=tmp_path/'real.csv'
    baseline_path=tmp_path/'baseline.joblib'
    pd.DataFrame(up_rows).to_csv(up_path,index=False)
    pd.DataFrame(real_rows).to_csv(real_path,index=False)
    joblib.dump(dict(model=SpyModel(),feature_columns=list(training.FEATURE_COLUMNS),threshold=.43,version='v2'),baseline_path)
    return dict(upfall_csv=up_path,real_csv=real_path,baseline_model=baseline_path)


@pytest.fixture(autouse=True)
def reset_spies():
    SpyModel.fits.clear()
    SpyModel.predictions.clear()


def test_fit_and_threshold_never_use_test_rows_and_saved_bundle_keeps_contract(tmp_path):
    paths=inputs(tmp_path)
    before={name:training.file_digest(path) for name,path in paths.items()}
    result=training.train_candidate(**paths,output=tmp_path/'candidate',model_factory=SpyModel)
    assert len(SpyModel.fits)==1
    x,y,weights,parameters=SpyModel.fits[0]
    assert set(x.iloc[:,1])=={100.}  # Only TRAIN reached fit.
    assert all(set(frame.iloc[:,1])=={200.} for frame in SpyModel.predictions)  # Only VALIDATION predicted.
    assert parameters==training.RF_PARAMETERS and parameters['n_estimators']==500
    assert set(y)=={0,1} and (weights>0).all()
    bundle=training.load_bundle(result['model'])
    assert tuple(bundle['feature_columns'])==training.FEATURE_COLUMNS
    assert bundle['window_ms']==1500 and bundle['stride_ms']==250
    assert bundle['version']=='v3' and result['test_evaluated'] is False
    manifest=bundle['training_manifest']
    assert manifest['test_used_for_fit'] is manifest['test_used_for_threshold'] is False
    assert manifest['test_predictions_created'] is False
    assert {name:training.file_digest(path) for name,path in paths.items()}==before
    assert {name:value['sha256'] for name,value in manifest['inputs'].items()}==before
    saved=pd.read_csv(tmp_path/'candidate/predicciones_validation_v2_v3.csv')
    assert set(saved['domain'])==set(training.DOMAINS) and set(saved['split'])=={'validation'}
    assert (tmp_path/'candidate/metricas_validacion_v3.json').is_file()


def test_original_and_new_takes_with_same_local_id_are_kept_separate(tmp_path):
    up,real,baseline,features=training.load_inputs(**inputs(tmp_path))
    assert real['take_id'].nunique()==1
    assert real['take_uid'].nunique()==6
    assert real.groupby('domain')['take_uid'].nunique().to_dict()=={'real_original':3,'real_v3':3}
    assert len(features)==170 and baseline['threshold']==.43


def test_domain_weights_equalize_total_mass_without_changing_splits():
    train=pd.DataFrame({'domain':['upfall']*8+['real_original']*4+['real_v3']*2,'split':'train'})
    weights,mapping=training.domain_sample_weights(train)
    assert mapping=={'upfall':1.,'real_original':2.,'real_v3':4.}
    totals={domain:weights[train['domain'].eq(domain)].sum() for domain in training.DOMAINS}
    assert set(totals.values())=={8.}
    with pytest.raises(ValueError,match='TRAIN'):
        training.domain_sample_weights(train.assign(split='test'))


def test_threshold_selection_is_validation_only_and_deterministic():
    validation=pd.DataFrame({'domain':np.repeat(training.DOMAINS,2),'split':'validation','target_fall':[0,1]*3})
    threshold,search=training.select_threshold(validation,[.1,.9]*3)
    assert threshold==.5 and len(search)==91
    with pytest.raises(ValueError,match='VALIDATION'):
        training.select_threshold(validation.assign(split='test'),[.1,.9]*3)


def test_modified_test_labels_do_not_change_fit_or_selected_threshold(tmp_path):
    paths=inputs(tmp_path)
    first=training.train_candidate(**paths,output=tmp_path/'first',model_factory=SpyModel)
    for name in ('upfall_csv','real_csv'):
        frame=pd.read_csv(paths[name])
        frame.loc[frame['split'].eq('test'),'target_fall']=1-frame.loc[frame['split'].eq('test'),'target_fall']
        frame.to_csv(paths[name],index=False)
    second=training.train_candidate(**paths,output=tmp_path/'second',model_factory=SpyModel)
    assert first['selected_threshold']==second['selected_threshold']
    pd.testing.assert_frame_equal(SpyModel.fits[0][0],SpyModel.fits[1][0])
    np.testing.assert_array_equal(SpyModel.fits[0][1],SpyModel.fits[1][1])


def test_cross_split_copy_of_video_is_rejected_before_fit(tmp_path):
    paths=inputs(tmp_path)
    frame=pd.read_csv(paths['real_csv'])
    first=frame.loc[frame['split'].eq('train'),'video_sha256'].iloc[0]
    frame.loc[frame['split'].eq('test'),'video_sha256']=first
    frame.to_csv(paths['real_csv'],index=False)
    with pytest.raises(ValueError,match='mismo video'):
        training.train_candidate(**paths,output=tmp_path/'candidate',model_factory=SpyModel)
    assert not SpyModel.fits and not (tmp_path/'candidate').exists()


def test_subject_partition_cannot_be_reassigned(tmp_path):
    paths=inputs(tmp_path)
    frame=pd.read_csv(paths['upfall_csv'])
    frame.loc[frame['subject'].eq(8),'split']='train'
    frame.to_csv(paths['upfall_csv'],index=False)
    with pytest.raises(ValueError,match='subjects'):
        training.load_inputs(**paths)


@pytest.mark.parametrize('kind',('feature_order','nonfinite','provenance','missing_class','wrong_window'))
def test_invalid_contract_or_data_is_rejected(tmp_path,kind):
    paths=inputs(tmp_path)
    if kind=='feature_order':
        bundle=joblib.load(paths['baseline_model'])
        bundle['feature_columns']=list(reversed(bundle['feature_columns']))
        joblib.dump(bundle,paths['baseline_model'])
    else:
        frame=pd.read_csv(paths['real_csv'])
        if kind=='nonfinite':frame.loc[0,training.FEATURE_COLUMNS[3]]=np.inf
        if kind=='provenance':frame.loc[0,'take_uid']='different_session:take_000001'
        if kind=='missing_class':frame.loc[frame['split'].eq('validation'),'target_fall']=0
        if kind=='wrong_window':frame.loc[0,'end_ms']=1600
        frame.to_csv(paths['real_csv'],index=False)
    with pytest.raises(ValueError):
        training.train_candidate(**paths,output=tmp_path/'candidate',model_factory=SpyModel)
    assert not SpyModel.fits and not (tmp_path/'candidate').exists()


def test_existing_output_is_never_overwritten(tmp_path):
    paths=inputs(tmp_path)
    output=tmp_path/'candidate'
    output.mkdir()
    (output/'keep.txt').write_text('keep')
    with pytest.raises(ValueError,match='nueva'):
        training.train_candidate(**paths,output=output,model_factory=SpyModel)
    assert (output/'keep.txt').read_text()=='keep' and not SpyModel.fits


def test_cli_requires_explicit_inputs():
    with pytest.raises(SystemExit):training.parse_args([])


@pytest.mark.parametrize('name,value',[('window_ms',2000),('stride_ms',500)])
def test_bundle_rejects_temporal_contract_contradictions_but_accepts_legacy_without_keys(tmp_path,name,value):
    paths=inputs(tmp_path)
    training.load_bundle(paths['baseline_model'])  # V2 has no temporal metadata.
    bundle=joblib.load(paths['baseline_model'])
    bundle[name]=value
    joblib.dump(bundle,paths['baseline_model'])
    with pytest.raises(ValueError,match='temporal'):
        training.load_bundle(paths['baseline_model'])
