"""Run a fixed feature/cutoff comparison without selecting settings on test results."""
import argparse
import copy
import json
from importlib.metadata import version
from pathlib import Path
import pickle
import platform

from assign_splits import text_hash
from build_feature import write_outputs
from isolation_forest import PARAMETERS as FOREST_PARAMETERS
from package_experiment import stamp
from prepared_training import load_prepared_split, normal_partitions
from train_prototype import (DETECTORS, DEFAULT_FEATURES, LOF_PARAMETERS, SVM_PARAMETERS,
    anomaly_scores, default_device_features, feature_values, fit_profiles, metrics, predict,
    profile_features, score_cutoff)


BUDGETS = {'zero': 0.0, 'small': 0.001}
POLICY_FEATURES = {'device': ['publish_denied_count','unexpected_topic_count'],
                   'broker': ['publish_denied_count','connection_rejected_count']}
TRAFFIC_FEATURES = {'publish_rate','publish_peak_1s','payload_size_mean'}


def calibrate_profiles(models, profiles, validation, features, scope, budget):
    calibrated = copy.deepcopy(profiles)
    for user, profile in calibrated.items():
        rows = [r for r in validation if scope=='broker' or r['username']==user]
        values = feature_values(rows,profile_features(features,user))
        for detector in DETECTORS[1:]:
            scores = anomaly_scores(models[user][detector],values)
            cutoff = score_cutoff(scores,budget)
            profile['models'][detector].update(threshold_score=cutoff,
                allowed_validation_false_positive_fraction=budget,
                observed_validation_false_positive_windows=sum(s>cutoff for s in scores))
    return calibrated


def add_policy(predictions, scope):
    values = feature_values(predictions,POLICY_FEATURES[scope])
    combined = copy.deepcopy(predictions)
    for row, vector in zip(combined,values):
        row['policy_triggered'] = any(v>0 for v in vector)
        if row['policy_triggered']:
            for detector in DETECTORS[1:]:
                row[f'{detector}_prediction']='abnormal'
    return combined


def compare(dataset, output):
    if output.exists():
        raise FileExistsError(f'Output already exists: {output}')
    if (dataset/'INCOMPLETE.txt').exists():
        raise ValueError('Dataset is incomplete')
    reference_text=(dataset/'novelty-reference.json').read_text(encoding='utf-8-sig')
    reference=json.loads(reference_text)
    if reference.get('normal_split_method')!='chronological_whole_recording' and reference.get('normal_split_unit')!='recording':
        raise ValueError('This experiment requires whole-recording prepared splits')
    normal_partitions(reference)
    hashes={'novelty-reference.json':text_hash(reference_text)}

    def read(split,scope):
        rows,_,inputs,missing=load_prepared_split(dataset,split,scope,reference)
        if missing:
            raise ValueError('This experiment requires complete prepared captures')
        hashes.update(inputs)
        return rows

    normal={scope:{split:read(split,scope) for split in ('train','validation')} for scope in ('device','broker')}
    plan=dict(exploratory=True,budgets=BUDGETS,comparison='score > cutoff',
        cutoff_source='Normal validation only; ties kept together',
        rule_baseline='Full-input rules, fixed across all cases',
        policy_features=POLICY_FEATURES,
        policy_combination='Flag if model flags OR any policy counter is positive',
        parameters=dict(isolation_forest=FOREST_PARAMETERS,local_outlier_factor=LOF_PARAMETERS,one_class_svm=SVM_PARAMETERS),
        python_version=platform.python_version(),
        packages={name:version(name) for name in ('scikit-learn','numpy','scipy')},
        source_sha256_lf={name:text_hash(Path(__file__).with_name(name).read_text(encoding='utf-8-sig'))
            for name in ('compare_feature_sets.py','train_prototype.py','prepared_training.py','rule_baseline.py')},
        features={})
    for scope,data in normal.items():
        if max(stamp(r['window_end_utc']) for r in data['train'])>min(stamp(r['window_start_utc']) for r in data['validation']):
            raise ValueError('Training and validation overlap')
        full=default_device_features(data['train']) if scope=='device' else list(DEFAULT_FEATURES['broker'])
        traffic={u:[f for f in names if f in TRAFFIC_FEATURES] for u,names in full.items()} if scope=='device' \
            else [f for f in full if f in TRAFFIC_FEATURES]
        plan['features'][scope]=dict(full=full,traffic=traffic)
    output.mkdir(parents=True)
    marker=output/'INCOMPLETE.txt'
    marker.write_text('Comparison has not completed. Do not use partial results.\n',encoding='utf-8')
    (output/'plan.json').write_text(json.dumps(plan,indent=2)+'\n',encoding='utf-8')
    fitted={}
    # Freeze every planned case before opening development or normal-test rows.
    for scope,data in normal.items():
        fitted[scope]={}
        for variant,features in plan['features'][scope].items():
            print(f'Fitting {scope}: {variant}',flush=True)
            models,profiles=fit_profiles(data['train'],data['validation'],features,scope)
            folder=output/scope/variant
            folder.mkdir(parents=True)
            (folder/'models.pkl').write_bytes(pickle.dumps(models,protocol=pickle.HIGHEST_PROTOCOL))
            calibrated={name:calibrate_profiles(models,profiles,data['validation'],features,scope,budget)
                        for name,budget in BUDGETS.items()}
            (folder/'calibration.json').write_text(json.dumps(calibrated,indent=2,allow_nan=False)+'\n',encoding='utf-8')
            fitted[scope][variant]=dict(models=models,profiles=calibrated,features=features)
    report=dict(plan=plan,scopes={},limits=[
        'Exploratory: these recordings and previous test results have already been inspected.',
        'Attack trials target temperature only. Other devices have no labelled attack examples.',
        'An allowance applies to validation windows, not a guaranteed deployment false-alarm rate.',
        'Predictions count five-second windows, not separate alert incidents.',
        'Raw normal recording folders are absent; capture provenance cannot be reproduced.'])
    for scope,variants in fitted.items():
        populations=dict(validation=normal[scope]['validation'],development=read('development',scope),normal_test=read('test',scope))
        baseline={}
        cases={}
        for variant,fitted_case in variants.items():
            folder=output/scope/variant
            models=pickle.loads((folder/'models.pkl').read_bytes())
            for policy,profiles in fitted_case['profiles'].items():
                case={}
                for population,rows in populations.items():
                    predictions=predict(rows,models,profiles,fitted_case['features'],scope)
                    assert predictions==predict(rows,fitted_case['models'],profiles,fitted_case['features'],scope)
                    if variant=='full' and policy=='zero':
                        baseline[population]=[(r['upper_rule_prediction'],r['exceeded_rule_features']) for r in predictions]
                    for row,(decision,exceeded) in zip(predictions,baseline[population]):
                        row.update(upper_rule_prediction=decision,exceeded_rule_features=exceeded)
                    combined=add_policy(predictions,scope)
                    summary=dict(model_only=metrics(predictions),model_plus_policy=metrics(combined))
                    if population=='development':
                        summary['by_scenario']={kind:dict(
                            model_only=metrics([r for r in predictions if r['scenario_type']==kind]),
                            model_plus_policy=metrics([r for r in combined if r['scenario_type']==kind]))
                            for kind in sorted({r['scenario_type'] for r in predictions})}
                    case[population]=summary
                    for row,with_policy in zip(predictions,combined):
                        row['policy_triggered']=with_policy['policy_triggered']
                        for detector in DETECTORS[1:]:
                            row[f'{detector}_with_policy_prediction']=with_policy[f'{detector}_prediction']
                    write_outputs([(folder/f'{policy}-{population}.csv',list(predictions[0]),predictions)],
                                  [dataset/name for name in hashes])
                cases[f'{variant}-{policy}']=case
        report['scopes'][scope]=cases
    if any(text_hash((dataset/name).read_text(encoding='utf-8-sig'))!=digest for name,digest in hashes.items()):
        raise ValueError('Dataset changed during comparison')
    report.update(input_sha256_lf=hashes,inputs_unchanged=True,reload_predictions_identical=True)
    (output/'comparison.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    marker.unlink()
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    try:
        compare(args.dataset,args.output)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        parser.exit(1,f'Error: {exc}\n')
    print(f'Completed comparison: {args.output}')


if __name__=='__main__':
    main()
