"""Train an explicit RF v3 candidate from UP-Fall and both own-data generations.

Fit uses TRAIN only. The fixed three-domain validation policy selects the
threshold; TEST is validated for integrity but is neither predicted nor used
for fitting/selection here. A separate evaluator handles the frozen candidate.
No current model, camera, app configuration or earlier experiment is changed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import RandomForestClassifier

from investigacion import procesar_dataset_v3 as preparation
from investigacion.metricas import binary_metrics

DOMAINS = ('upfall','real_original','real_v3')
FEATURE_COLUMNS = tuple(preparation.FEATURE_COLUMNS)
THRESHOLDS = tuple(np.round(np.arange(.05,.951,.01),2))
WINDOW_MS = 1500
STRIDE_MS = 250
RANDOM_STATE = 42
RF_PARAMETERS = dict(n_estimators=500,min_samples_leaf=2,max_features='sqrt',
    class_weight='balanced_subsample',random_state=RANDOM_STATE,n_jobs=-1)
THRESHOLD_POLICY = ('Maximize the unweighted mean window F1 of the three VALIDATION '
    'domains (upfall, real_original, real_v3); break ties by mean recall, mean '
    'specificity, distance to 0.50, then lower threshold. Grid 0.05..0.95 step 0.01. '
    'Policy fixed before TEST evaluation.')
TRAINING_POLICY = ('TRAIN only; each of the three domains receives equal total '
    'sample_weight before balanced_subsample class weighting. Raw per-window '
    'weight is N_upfall_train/N_domain_train. No train/validation/test reassignment.')


def file_digest(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):
            digest.update(block)
    return digest.hexdigest()


def load_bundle(path):
    bundle=joblib.load(Path(path))
    if not isinstance(bundle,dict) or not {'model','feature_columns','threshold'}.issubset(bundle):
        raise ValueError('El modelo debe ser un bundle con model, feature_columns y threshold')
    if tuple(bundle['feature_columns'])!=FEATURE_COLUMNS or len(FEATURE_COLUMNS)!=170:
        raise ValueError('Las 170 features y su orden deben coincidir con el contrato offline/runtime')
    for name,expected in (('window_ms',WINDOW_MS),('stride_ms',STRIDE_MS)):
        if name in bundle and bundle[name]!=expected:
            raise ValueError(f'{name} del bundle contradice el contrato temporal')
    threshold=float(bundle['threshold'])
    if not math.isfinite(threshold) or not 0 < threshold < 1:
        raise ValueError('Threshold del modelo inválido')
    model=bundle['model']
    if not callable(getattr(model,'predict_proba',None)):
        raise ValueError('El modelo debe admitir predict_proba')
    if getattr(model,'n_features_in_',len(FEATURE_COLUMNS))!=len(FEATURE_COLUMNS):
        raise ValueError('El clasificador no admite las 170 features del bundle')
    if hasattr(model,'feature_names_in_') and tuple(model.feature_names_in_)!=FEATURE_COLUMNS:
        raise ValueError('El orden de features del clasificador contradice el bundle')
    if set(np.asarray(getattr(model,'classes_',[])).tolist())!={0,1}:
        raise ValueError('El clasificador debe contener ambas clases binarias 0/1')
    return bundle


def _integer(frame,name,minimum=0):
    frame[name]=preparation.integer_column(frame,name,minimum)


def _validate_common(frame,features,source):
    required=set(features)|{'split','target_fall','start_ms','end_ms'}
    missing=required-set(frame.columns)
    if missing or frame.empty:
        raise ValueError(f'{source}: CSV vacío o columnas faltantes: {sorted(missing)}')
    if not frame['split'].isin(preparation.SPLITS).all():
        raise ValueError(f'{source}: split inválido')
    _integer(frame,'target_fall')
    if not frame['target_fall'].isin((0,1)).all():
        raise ValueError(f'{source}: target_fall debe ser binario')
    for name in ('start_ms','end_ms'):
        _integer(frame,name)
    if not frame['end_ms'].sub(frame['start_ms']).eq(WINDOW_MS).all():
        raise ValueError(f'{source}: las ventanas deben durar {WINDOW_MS} ms')
    for name in features:
        frame[name]=pd.to_numeric(frame[name],errors='raise')
    if not np.isfinite(frame[list(features)].to_numpy(dtype=float)).all():
        raise ValueError(f'{source}: features NaN o infinitas')


def validate_upfall(frame,features):
    frame=frame.copy()
    _validate_common(frame,features,'UP-Fall')
    required={'subject','activity','trial','camera','window_id'}
    if not required.issubset(frame.columns):
        raise ValueError('UP-Fall: faltan identificadores subject/activity/trial/camera/window_id')
    for name in ('subject','activity','trial','camera'):
        _integer(frame,name,1)
    expected={**dict.fromkeys(range(1,6),'train'),**dict.fromkeys((6,7),'validation'),
              **dict.fromkeys((8,9),'test')}
    if not frame['split'].eq(frame['subject'].map(expected)).all():
        raise ValueError('UP-Fall: subjects 1-5 TRAIN, 6-7 VALIDATION y 8-9 TEST; no reasignar')
    if frame['window_id'].isna().any() or frame['window_id'].astype(str).str.strip().eq('').any() or frame['window_id'].duplicated().any():
        raise ValueError('UP-Fall: window_id vacío o repetido')
    frame=frame.copy()  # Consolidate numeric feature blocks before metadata.
    frame['domain']='upfall'
    frame['take_uid']=['upfall:S%02d_A%02d_T%02d_C%d'%tuple(values) for values in
        frame[['subject','activity','trial','camera']].itertuples(index=False,name=None)]
    if frame.groupby('take_uid')['split'].nunique().gt(1).any():
        raise ValueError('UP-Fall: una actuación aparece en varios splits')
    if frame.duplicated(['take_uid','start_ms','end_ms']).any():
        raise ValueError('UP-Fall: ventanas repetidas de la misma actuación')
    return frame


def validate_real(frame,features):
    frame=frame.copy()
    _validate_common(frame,features,'REAL')
    required={'session','session_uid','take_uid','take_id','video_sha256',
              'preprocessing_profile','input_kind','label','participant_id'}
    if not required.issubset(frame.columns):
        raise ValueError(f'REAL: procedencia incompleta: {sorted(required-set(frame.columns))}')
    frame['participant_id']=frame['participant_id'].fillna('')
    frame=preparation.validate_windows(frame).copy()
    if frame['session_uid'].isna().any() or frame['session_uid'].astype(str).str.strip().eq('').any():
        raise ValueError('REAL: session_uid ausente')
    expected_uid=frame['session_uid'].astype(str)+':take_'+frame['take_id'].map(lambda value:f'{int(value):06d}')
    if not frame['take_uid'].eq(expected_uid).all():
        raise ValueError('REAL: take_uid no coincide con sesión y toma')
    if not frame['input_kind'].isin(('video','processed_csv')).all():
        raise ValueError('REAL: input_kind desconocido')
    profile_domains={'legacy_csv_preprocessing_not_verified':'real_original',preparation.PROFILE:'real_v3'}
    frame['domain']=frame['preprocessing_profile'].map(profile_domains)
    if frame['domain'].isna().any():
        raise ValueError('REAL: perfil de preprocesamiento desconocido; no se puede asignar origen')
    if frame.groupby('take_uid')['domain'].nunique().gt(1).any():
        raise ValueError('REAL: una toma aparece como dos orígenes')
    return frame


def load_inputs(upfall_csv,real_csv,baseline_model):
    """Return validated frames, baseline bundle and the canonical feature order."""
    baseline=load_bundle(baseline_model)
    features=list(baseline['feature_columns'])
    up=validate_upfall(pd.read_csv(upfall_csv,low_memory=False),features)
    real=validate_real(pd.read_csv(real_csv,low_memory=False),features)
    return up,real,baseline,features


def predict_prob(model,frame,features):
    if frame.empty:
        raise ValueError('No se puede predecir un bloque vacío')
    matrix=model.predict_proba(frame[list(features)].copy())
    classes=np.asarray(model.classes_)
    matches=np.flatnonzero(classes==1)
    if len(matches)!=1:
        raise ValueError('El clasificador no identifica la clase positiva 1')
    matrix=np.asarray(matrix,dtype=float)
    if matrix.ndim!=2 or matrix.shape!=(len(frame),len(classes)):
        raise ValueError('Forma inválida en predict_proba')
    probabilities=matrix[:,matches[0]]
    if not np.isfinite(probabilities).all() or ((probabilities<0)|(probabilities>1)).any():
        raise ValueError('Probabilidades inválidas')
    return probabilities


def required_splits(up,real):
    combined=pd.concat([up,real],ignore_index=True)
    for domain in DOMAINS:
        for split in ('train','validation'):
            part=combined.loc[combined['domain'].eq(domain)&combined['split'].eq(split)]
            if part.empty or set(part['target_fall'].unique())!={0,1}:
                raise ValueError(f'{domain}/{split}: se requieren ventanas válidas de ambas clases 0/1')
    return combined


def domain_sample_weights(train):
    if not train['split'].eq('train').all():
        raise ValueError('Los pesos se calculan exclusivamente sobre TRAIN')
    counts=train['domain'].value_counts()
    if set(counts.index)!=set(DOMAINS):
        raise ValueError('Se requieren los tres dominios de entrenamiento')
    by_domain={domain:float(counts['upfall']/counts[domain]) for domain in DOMAINS}
    return train['domain'].map(by_domain).to_numpy(dtype=float),by_domain


def select_threshold(validation,probabilities):
    if not validation['split'].eq('validation').all():
        raise ValueError('El umbral se selecciona exclusivamente con VALIDATION')
    if set(validation['domain'].unique())!=set(DOMAINS):
        raise ValueError('Se requieren los tres dominios de validación')
    probabilities=np.asarray(probabilities,dtype=float)
    if probabilities.shape!=(len(validation),):
        raise ValueError('Probabilidades de validación desalineadas')
    rows=[]
    for threshold in THRESHOLDS:
        row={'threshold':float(threshold)}
        metrics=[]
        for domain in DOMAINS:
            mask=validation['domain'].eq(domain).to_numpy()
            result=binary_metrics(validation.loc[mask,'target_fall'],probabilities[mask],threshold)
            metrics.append(result)
            for name in ('f1','recall','specificity','precision'):
                row[f'{domain}_{name}']=result[name]
        for name in ('f1','recall','specificity'):
            row[f'mean_{name}']=float(np.mean([value[name] for value in metrics]))
        row['distance_to_half']=abs(float(threshold)-.5)
        rows.append(row)
    search=pd.DataFrame(rows)
    ranked=search.sort_values(['mean_f1','mean_recall','mean_specificity','distance_to_half','threshold'],
        ascending=[False,False,False,True,True],kind='stable')
    return float(ranked.iloc[0]['threshold']),search


def _counts(frame):
    return {f'{domain}/{split}':dict(windows=int(len(part)),takes=int(part['take_uid'].nunique()),
        positive_windows=int(part['target_fall'].sum()),negative_windows=int(part['target_fall'].eq(0).sum()))
        for (domain,split),part in frame.groupby(['domain','split'],sort=True)}


def train_candidate(*,upfall_csv,real_csv,baseline_model,output,model_factory=None):
    """Train once with a predeclared policy, saving a new reviewable candidate."""
    output=Path(output).resolve()
    if output.exists():
        raise ValueError('La carpeta de salida debe ser nueva; no se sobrescriben modelos')
    paths={'upfall_csv':Path(upfall_csv).resolve(),'real_csv':Path(real_csv).resolve(),
           'baseline_model':Path(baseline_model).resolve()}
    fingerprints={name:dict(path=str(path),sha256=file_digest(path)) for name,path in paths.items()}
    up,real,baseline,features=load_inputs(**paths)
    all_data=required_splits(up,real)
    train=all_data.loc[all_data['split'].eq('train')].copy().reset_index(drop=True)
    validation=all_data.loc[all_data['split'].eq('validation')].copy().reset_index(drop=True)
    sample_weight,weights=domain_sample_weights(train)
    factory=model_factory or RandomForestClassifier
    model=factory(**RF_PARAMETERS)
    print('Entrenando RF v3 con TRAIN de UP-Fall + propio original + propio nuevo...',flush=True)
    model.fit(train[features].copy(),train['target_fall'].to_numpy(dtype=int),sample_weight=sample_weight)
    probabilities=predict_prob(model,validation,features)
    selected_threshold,search=select_threshold(validation,probabilities)
    baseline_probabilities=predict_prob(baseline['model'],validation,features)
    validation_metrics={}
    for domain in DOMAINS:
        mask=validation['domain'].eq(domain).to_numpy()
        truth=validation.loc[mask,'target_fall'].to_numpy(dtype=int)
        validation_metrics[domain]={
            'v2':binary_metrics(truth,baseline_probabilities[mask],baseline['threshold']),
            'v3':binary_metrics(truth,probabilities[mask],selected_threshold)}
    # Recheck inputs after fitting to avoid attributing a model to modified CSVs.
    for name,path in paths.items():
        if file_digest(path)!=fingerprints[name]['sha256']:
            raise ValueError('Una entrada cambió durante el entrenamiento; no se guarda el candidato')
    manifest=dict(version='v3',inputs=fingerprints,feature_count=len(features),
        feature_columns=features,window_ms=WINDOW_MS,stride_ms=STRIDE_MS,
        training_policy=TRAINING_POLICY,threshold_policy=THRESHOLD_POLICY,
        domain_sample_weights=weights,
        domain_weight_totals={domain:float(sample_weight[train['domain'].eq(domain).to_numpy()].sum()) for domain in DOMAINS},
        row_counts=_counts(all_data),
        test_used_for_fit=False,test_used_for_threshold=False,test_predictions_created=False,
        feature_and_provenance_integrity_verified=True,
        software=dict(python=platform.python_version(),numpy=np.__version__,pandas=pd.__version__,
                      scikit_learn=sklearn.__version__,joblib=joblib.__version__),
        rf_parameters=dict(RF_PARAMETERS),
        limitations=['Window-level selection uses correlated overlapping windows, not independent people.',
            'Equal source sample weights are applied before balanced_subsample class weighting.',
            'REAL preprocessing profiles include inherited offline processing; full runtime equivalence is unverified.',
            'New own-data sessions share the same participant; no unseen-person generalization claim.',
            'Exact hashes detect copied files, not different encodings or multiple views of one performance.',
            'This is a candidate artifact. The current app/model is not replaced.'])
    bundle=dict(model=model,feature_columns=features,threshold=selected_threshold,
        random_state=RANDOM_STATE,version='v3',window_ms=WINDOW_MS,stride_ms=STRIDE_MS,
        training_sources={name:str(path) for name,path in paths.items()},training_manifest=manifest,
        note='TRAIN fit; VALIDATION-only three-domain threshold selection; TEST not predicted or used.')
    predictions=validation.drop(columns=features).copy()
    predictions['prob_fall_v2']=baseline_probabilities
    predictions['pred_fall_v2']=(baseline_probabilities>=float(baseline['threshold'])).astype(int)
    predictions['prob_fall_v3']=probabilities
    predictions['pred_fall_v3']=(probabilities>=selected_threshold).astype(int)
    report=dict(model_version='v3',selected_threshold=selected_threshold,
        baseline_threshold=float(baseline['threshold']),validation=validation_metrics,training_manifest=manifest)
    output.mkdir(parents=True,exist_ok=False)
    model_path=output/'modelo_random_forest_v3.joblib'
    joblib.dump(bundle,model_path)
    search.to_csv(output/'threshold_search_v3.csv',index=False)
    predictions.to_csv(output/'predicciones_validation_v2_v3.csv',index=False)
    if hasattr(model,'feature_importances_'):
        pd.DataFrame({'feature':features,'importance':model.feature_importances_}).sort_values(
            'importance',ascending=False).to_csv(output/'feature_importance_v3.csv',index=False)
    (output/'training_manifest_v3.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'metricas_validacion_v3.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    result=dict(output=str(output),model=str(model_path),selected_threshold=selected_threshold,
        validation=validation_metrics,test_evaluated=False)
    print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
    return result


def parse_args(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upfall-csv',required=True,type=Path)
    parser.add_argument('--real-csv',required=True,type=Path)
    parser.add_argument('--baseline-model',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path,help='Nueva carpeta para el candidato y la evidencia; nunca latest.')
    return parser.parse_args(argv)


def main(argv=None):
    args=parse_args(argv)
    return train_candidate(**vars(args))


if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,RuntimeError) as exc:
        raise SystemExit(str(exc)) from None
