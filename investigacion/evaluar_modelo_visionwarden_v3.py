"""Compare frozen v2/v3 models on TEST only, with explicit input provenance.

This is an offline window/take evaluation, not a simulation of the complete
tracking, quality gates, alert state machine or email delivery in VisionWarden.
No fit or threshold search is performed. The REAL take inventory includes clips
with no retained windows, which must remain visible as non-evaluable coverage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from investigacion import entrenar_modelo_visionwarden_v3 as training
DOMAINS = ('upfall', 'real_original', 'real_v3')
PROFILES = {'legacy_csv_preprocessing_not_verified':'real_original',
            'offline_v3_max960_legacy_pose_and_features':'real_v3'}
FALL_ACTIVITIES = {1,2,3,4,5}
NORMAL_ACTIVITIES = {6,8,9,10,11}
IDENTITY_FIELDS = ('domain','take_uid','session_uid','session','take_id','label',
                   'subject','activity','trial','camera','participant_id',
                   'preprocessing_profile','video_sha256')
EVENT_COLUMNS = ('model',)+IDENTITY_FIELDS+(
    'is_fall_take','evaluable','coverage_reason','windows','true_positive_windows',
    'predicted_positive_windows','matched_positive_windows','false_positive_windows',
    'max_prob_fall','fall_take_detected','normal_take_with_false_alarm')


def file_digest(path):
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):
            digest.update(chunk)
    return digest.hexdigest()


def source_record(path):
    path=Path(path).resolve()
    return {'path':str(path),'sha256':file_digest(path)}


def json_value(value):
    if isinstance(value,dict):return {str(key):json_value(item) for key,item in value.items()}
    if isinstance(value,(list,tuple)):return [json_value(item) for item in value]
    if isinstance(value,np.generic):return json_value(value.item())
    if isinstance(value,float) and not math.isfinite(value):return None
    return value


def checked_inventory(path, real):
    inventory=pd.read_csv(path,encoding='utf-8-sig',low_memory=False)
    required={'take_uid','session_uid','take_id','split','label','preprocessing_profile','video_sha256'}
    if not required.issubset(inventory.columns):
        raise ValueError('El inventario de tomas REAL no tiene procedencia completa')
    if inventory.empty or inventory['take_uid'].isna().any() or inventory['take_uid'].duplicated().any():
        raise ValueError('Inventario REAL vacío o con identidad de toma duplicada')
    if not inventory['split'].isin({'train','validation','test'}).all():
        raise ValueError('El inventario contiene splits inválidos')
    inventory=inventory.copy()
    if not inventory['label'].isin(training.preparation.LABEL_TARGETS).all():
        raise ValueError('El inventario contiene etiquetas de toma inválidas')
    inventory['take_id']=training.preparation.integer_column(inventory,'take_id',1)
    if inventory['session_uid'].isna().any() or inventory['session_uid'].astype(str).str.strip().eq('').any():
        raise ValueError('El inventario no identifica la sesión de cada toma')
    expected_uid=inventory['session_uid'].astype(str)+':take_'+inventory['take_id'].map(lambda value:f'{int(value):06d}')
    if not inventory['take_uid'].eq(expected_uid).all():
        raise ValueError('take_uid del inventario no coincide con la sesión y la toma')
    inventory['domain']=inventory['preprocessing_profile'].map(PROFILES)
    if inventory['domain'].isna().any():
        raise ValueError('Preprocesamiento desconocido en el inventario REAL')
    if not inventory['video_sha256'].astype(str).str.fullmatch(r'[a-f0-9]{64}').all():
        raise ValueError('Hash de video inválido en el inventario REAL')
    if inventory.groupby('video_sha256')['split'].nunique().gt(1).any():
        raise ValueError('El inventario REAL contiene el mismo video en varios splits')
    by_id=inventory.set_index('take_uid')
    if not set(real['take_uid']).issubset(by_id.index):
        raise ValueError('Hay ventanas REAL sin su toma correspondiente en el inventario')
    for take_uid,group in real.groupby('take_uid',sort=False):
        expected=by_id.loc[take_uid]
        for field in ('session_uid','split','label','video_sha256','domain'):
            if field not in group or not group[field].eq(expected[field]).all():
                raise ValueError(f'El inventario contradice las ventanas REAL: {field}')
    return inventory


def take_metrics(frame, probabilities, threshold, *,model_name,inventory=None):
    """A fall is detected only by a positive prediction on positive truth.

    The supplied inventory is the denominator, including takes absent from the
    retained windows. Absent or non-positive fall coverage is never a success.
    """
    work=frame.copy()
    probabilities=np.asarray(probabilities,dtype=float)
    if len(probabilities)!=len(work) or not np.isfinite(probabilities).all() or ((probabilities<0)|(probabilities>1)).any():
        raise ValueError('Probabilidades inválidas para la evaluación por toma')
    work['prob_fall']=probabilities
    work['pred_fall']=(probabilities>=float(threshold)).astype(int)
    if inventory is None:
        columns=[field for field in IDENTITY_FIELDS if field in work]
        universe=work[columns].drop_duplicates('take_uid').copy()
    else:
        universe=inventory.copy()
    if 'take_uid' not in universe or universe['take_uid'].duplicated().any():
        raise ValueError('El universo de evaluación contiene IDs de toma repetidos')
    if not set(work['take_uid']).issubset(set(universe['take_uid'])):
        raise ValueError('Hay ventanas fuera del universo de tomas de TEST')
    groups={key:group for key,group in work.groupby('take_uid',sort=False)}
    rows=[]
    for record in universe.to_dict('records'):
        group=groups.get(record['take_uid'],work.iloc[0:0])
        domain=str(record['domain'])
        if domain=='upfall':
            activity=int(record['activity'])
            if activity not in FALL_ACTIVITIES|NORMAL_ACTIVITIES:
                raise ValueError('Actividad UP-Fall no admitida para la evaluación')
            is_fall=activity in FALL_ACTIVITIES
        else:
            is_fall=str(record['label'])=='FALL_SIMULATED'
        positive_truth=group['target_fall'].astype(int).eq(1)
        predicted=group['pred_fall'].eq(1)
        evaluable=bool(len(group) and (positive_truth.any() if is_fall else True))
        coverage_reason=('no_retained_windows' if group.empty else
                         'no_positive_truth_windows' if is_fall and not positive_truth.any() else '')
        row={field:record.get(field,'') for field in IDENTITY_FIELDS}
        if domain=='upfall':row['label']=f'UPFALL_ACTIVITY_{activity}'
        row.update(model=model_name,is_fall_take=is_fall,evaluable=evaluable,
            coverage_reason=coverage_reason,windows=int(len(group)),
            true_positive_windows=int(positive_truth.sum()),
            predicted_positive_windows=int(predicted.sum()),
            matched_positive_windows=int((predicted&positive_truth).sum()),
            false_positive_windows=int((predicted&~positive_truth).sum()),
            max_prob_fall=float(group['prob_fall'].max()) if len(group) else None,
            fall_take_detected=bool((predicted&positive_truth).any()) if is_fall and evaluable else None,
            normal_take_with_false_alarm=bool(predicted.any()) if not is_fall and evaluable else None)
        rows.append(row)
    events=pd.DataFrame(rows,columns=EVENT_COLUMNS)
    return summarize_takes(events),events


def summarize_takes(events):
    falls=events.loc[events['is_fall_take'].eq(True)]
    normal=events.loc[events['is_fall_take'].eq(False)]
    valid_falls=falls.loc[falls['evaluable'].eq(True)]
    valid_normal=normal.loc[normal['evaluable'].eq(True)]
    detected=int(valid_falls['fall_take_detected'].eq(True).sum())
    false_alarm=int(valid_normal['normal_take_with_false_alarm'].eq(True).sum())
    total=len(events)
    return dict(takes_total=int(total),takes_evaluable=int(events['evaluable'].eq(True).sum()),
        take_coverage=float(events['evaluable'].eq(True).sum()/total) if total else None,
        fall_takes_total=int(len(falls)),fall_takes_evaluable=int(len(valid_falls)),
        fall_takes_not_evaluable=int(len(falls)-len(valid_falls)),fall_takes_detected=detected,
        fall_event_recall=detected/len(valid_falls) if len(valid_falls) else None,
        normal_takes_total=int(len(normal)),normal_takes_evaluable=int(len(valid_normal)),
        normal_takes_not_evaluable=int(len(normal)-len(valid_normal)),
        normal_takes_with_false_alarm=false_alarm,
        normal_take_false_alarm_rate=false_alarm/len(valid_normal) if len(valid_normal) else None)


def validate_training_provenance(candidate, sources):
    manifest=candidate.get('training_manifest')
    if not isinstance(manifest,dict) or not isinstance(manifest.get('inputs'),dict):
        raise ValueError('El candidato no tiene un manifiesto de entrenamiento verificable')
    if manifest.get('test_used_for_fit') is not False or manifest.get('test_used_for_threshold') is not False:
        raise ValueError('El manifiesto no confirma la separación de TEST del entrenamiento/umbral')
    for name in ('upfall_csv','real_csv','baseline_model'):
        if name=='baseline_model' and name not in sources:
            continue  # Final delivery can evaluate v3 without distributing the historical baseline.
        expected=manifest['inputs'].get(name,{})
        if expected.get('sha256')!=sources[name]['sha256']:
            raise ValueError(f'La evaluación no usa la misma entrada que el entrenamiento: {name}')


def evaluate(*,upfall_csv,real_csv,candidate_model,take_inventory,output,baseline_model=None):
    output=Path(output).resolve()
    if output.exists():
        raise ValueError('La carpeta de evaluación debe ser nueva; no se sobrescriben resultados')
    sources={name:source_record(path) for name,path in dict(upfall_csv=upfall_csv,real_csv=real_csv,
        baseline_model=baseline_model,candidate_model=candidate_model,take_inventory=take_inventory).items() if path is not None}
    up,real,baseline,features=training.load_inputs(upfall_csv,real_csv,baseline_model or candidate_model)
    candidate=training.load_bundle(candidate_model)
    if list(candidate['feature_columns'])!=list(features):
        raise ValueError('Las features del candidato y el baseline no coinciden en orden')
    validate_training_provenance(candidate,sources)
    inventory=checked_inventory(take_inventory,real)
    test=pd.concat([up.loc[up['split'].eq('test')],real.loc[real['split'].eq('test')]],ignore_index=True)
    test_inventory=inventory.loc[inventory['split'].eq('test')].copy()
    if test.empty:
        raise ValueError('No hay ventanas TEST para evaluar')
    all_predictions=[]
    all_events=[]
    results={domain:{} for domain in DOMAINS}
    label_results={}
    for domain in DOMAINS:
        frame=test.loc[test['domain'].eq(domain)].copy()
        domain_inventory=test_inventory.loc[test_inventory['domain'].eq(domain)] if domain!='upfall' else None
        if frame.empty and (domain_inventory is None or domain_inventory.empty):
            raise ValueError(f'No hay tomas TEST del dominio {domain}')
        label_results[domain]={}
        models=(('v2',baseline),('v3',candidate)) if baseline_model is not None else (('v3',candidate),)
        for name,bundle in models:
            threshold=float(bundle['threshold'])
            probabilities=training.predict_prob(bundle['model'],frame,features) if len(frame) else np.empty(0)
            summary,events=take_metrics(frame,probabilities,threshold,model_name=name,inventory=domain_inventory)
            window_metrics=training.binary_metrics(frame['target_fall'],probabilities,threshold) if len(frame) else None
            results[domain][name]={'threshold':threshold,'windows':window_metrics,'takes':summary}
            all_events.append(events)
            for label,group in events.groupby('label',dropna=False,sort=True):
                label_results[domain].setdefault(str(label),{})[name]=summarize_takes(group)
            predictions=frame[[field for field in ('window_id','split','start_ms','end_ms','target_fall')+IDENTITY_FIELDS if field in frame]].copy()
            predictions['model']=name
            predictions['threshold']=threshold
            predictions['prob_fall']=probabilities
            predictions['pred_fall']=(probabilities>=threshold).astype(int)
            all_predictions.append(predictions)
    events=pd.concat(all_events,ignore_index=True)
    predictions=pd.concat(all_predictions,ignore_index=True)
    failed=events.loc[events['evaluable'].eq(False)|events['fall_take_detected'].eq(False)|events['normal_take_with_false_alarm'].eq(True)]
    cohort={}
    for domain in ('real_original','real_v3'):
        part=test_inventory.loc[test_inventory['domain'].eq(domain)]
        cohort[domain]={field:sorted({str(value) for value in part[field].dropna() if str(value).strip()})
                        for field in ('participant_id','camera_id') if field in part}
    report=dict(version='offline_test_comparison_v3',training_executed=False,threshold_search_executed=False,
        model_promotion_executed=False,test_used_for_fit=False,test_used_for_threshold=False,
        inputs=sources,feature_columns=list(features),feature_count=len(features),
        by_domain=results,by_label=label_results,real_test_cohort=cohort,
        coverage_universe={'real':'explicit_take_inventory_including_zero_window_takes',
                           'upfall':'only_trials_present_in_the_provided_window_csv'},
        limitations=['Offline window/take proxy; tracking, quality gates, alert state machine and email are not simulated.',
                     'A fall is detected only by a positive prediction on a positive-truth window, not outside its annotated interval.',
                     'Non-evaluable takes remain in coverage counts and are excluded from sensitivity/false-alarm denominators.',
                     'UP-Fall trials without retained windows cannot be counted from the provided window CSV alone.',
                     'Legacy and new REAL preprocessing profiles differ; full runtime equivalence is not established.',
                     'Same-person captures across splits do not establish performance on unseen people.',
                     'A small cohort and camera set do not establish clinical or general population accuracy.',
                     'UP-Fall TEST and original REAL TEST were previously evaluated for v2; they are historical regression sets, not newly untouched holdouts.',
                     'Only the new REAL v3 TEST session is the newly reserved v3 holdout; it is not used for fit or threshold selection.',
                     'Camera identity is not included in the prepared CSV unless explicitly present in the take inventory; it cannot be inferred from participant identity.',
                     'TEST is not used to select another threshold or retrain a replacement model.'])
    for name,source in sources.items():
        if file_digest(source['path'])!=source['sha256']:
            raise ValueError(f'Una entrada cambió durante la evaluación: {name}')
    output.mkdir(parents=True,exist_ok=False)
    suffix='test_v2_vs_v3' if baseline_model is not None else 'test_v3'
    if baseline_model is None:
        report['version']='offline_test_v3'
        report['historical_baseline_evaluated']=False
    predictions.to_csv(output/f'predicciones_{suffix}.csv',index=False)
    events.to_csv(output/f'resumen_tomas_{suffix}.csv',index=False)
    failed.to_csv(output/f'fallas_{suffix}.csv',index=False)
    (output/f'metricas_{suffix}.json').write_text(json.dumps(json_value(report),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    return report


def parse_args(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upfall-csv',required=True,type=Path)
    parser.add_argument('--real-csv',required=True,type=Path)
    parser.add_argument('--baseline-model',type=Path,help='Opcional: modelo histórico para una comparación adicional. La evaluación final solo requiere v3.')
    parser.add_argument('--candidate-model',required=True,type=Path)
    parser.add_argument('--take-inventory',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    return parser.parse_args(argv)


def main(argv=None):
    args=parse_args(argv)
    report=evaluate(upfall_csv=args.upfall_csv,real_csv=args.real_csv,baseline_model=args.baseline_model,
        candidate_model=args.candidate_model,take_inventory=args.take_inventory,output=args.output)
    print(json.dumps(json_value({'output':str(args.output.resolve()),'by_domain':report['by_domain'],
        'training_executed':False,'threshold_search_executed':False}),ensure_ascii=False,indent=2,allow_nan=False))
    return report


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,RuntimeError) as exc:raise SystemExit(str(exc)) from None
