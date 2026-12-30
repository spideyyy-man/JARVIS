# Evaluate the preserved warm-up model; do not run extended RL.
import json, hashlib, zipfile
from pathlib import Path
assert 'MODEL' in globals() and 'WARM_STATE' in globals(), 'Training kernel unavailable'
assert RUN == Path('/content/jarvis_intelligence_lab_v3/run_20261205_182144_109757')
assert sha_file(WARM_ZIP)=='8490a8da83c0d016f555d750f7da28d52c0088062ec40f25f9e225224b0c7354'
assert sha_file(PILOT_ZIP)=='c35548b95a9351c540eb3f52a576e26f7938da765d763834ee792dd697e1ad1a'
assert len(HISTORY)==PILOT_GROUPS and RL_UPDATES==0 and REPLAY_UPDATES==0
assert not (RUN/'final_test_started.json').exists(), 'Frozen test already opened; do not repeat'
cfg=json.loads((RUN/'config.json').read_text())
for k,h in cfg['split_sha256'].items():
    assert sha_file(RUN/(k+'.json'))==h, 'Frozen split mismatch'
for k,rows in [('train',TRAIN),('dev',DEV),('test',TEST),('counterfactual',CF)]:
    assert json.loads((RUN/(k+'.json')).read_text())==json.loads(json.dumps([asdict(x) for x in rows]))
assert json.loads((RUN/'general.json').read_text())==json.loads(json.dumps(GENERAL))
current=snapshot()
assert current.keys()==WARM_STATE.keys() and all(torch.equal(current[k],WARM_STATE[k]) for k in current), 'Pilot altered weights'
disk=load_file(str(RUN/'checkpoint_warmup'/'adapter'/'adapter_model.safetensors'),device='cpu')
assert disk.keys()==WARM_STATE.keys() and all(torch.equal(disk[k],WARM_STATE[k]) for k in disk), 'Warmup disk mismatch'
write_json('final_test_started.json',{'mode':'warmup_only_after_failed_RL_gate','timestamp':datetime.datetime.now(datetime.timezone.utc).isoformat(),'no_retraining_on_results':True})
try:
    restore(START_STATE)
    print('EVAL: V2 starting adapter on frozen test',flush=True)
    START_HELDOUT=evaluate(MODEL,TOK,TEST,DEVICE,EVAL_BATCH)
    write_json('warmup_only_start_test.json',START_HELDOUT)
    restore(WARM_STATE)
    print('EVAL: warm-up adapter on frozen test',flush=True)
    WARM_HELDOUT=evaluate(MODEL,TOK,TEST,DEVICE,EVAL_BATCH)
    write_json('warmup_only_test.json',WARM_HELDOUT)
    print('EVAL: counterfactual pairs',flush=True)
    WARM_CF=evaluate(MODEL,TOK,CF,DEVICE,EVAL_BATCH)
    write_json('warmup_only_cf.json',WARM_CF)
    print('EVAL: general retention',flush=True)
    WARM_GENERAL=general_eval(MODEL,TOK,GENERAL,DEVICE,EVAL_BATCH)
    write_json('warmup_only_general.json',WARM_GENERAL)
    with MODEL.disable_adapter():
        BASE_GENERAL=general_eval(MODEL,TOK,GENERAL,DEVICE,EVAL_BATCH)
    write_json('warmup_only_base_general.json',BASE_GENERAL)
finally:
    restore(current)
s=START_HELDOUT['metrics'];w=WARM_HELDOUT['metrics'];cf=WARM_CF['metrics']
report={'mode':'warmup_only_no_extended_RL','pilot_groups':len(HISTORY),'actual_rl_updates':RL_UPDATES,'start_test':s,'warmup_test':w,'counterfactual':cf,'counterfactual_pair_success':pair_accuracy(WARM_CF['episodes']),'base_general_accuracy':BASE_GENERAL['accuracy'],'warmup_general_accuracy':WARM_GENERAL['accuracy'],'warmup_dev':WARM_DEV['metrics'],'pilot_dev':PILOT_DEV['metrics'],'eligible_for_extended_rl':False,'eligible_for_deployment':False,'limitations':'Frozen synthetic task families with shared protocol; no claim of general intelligence, real-device competence, or successful RL. No tuning on test results.'}
write_json('warmup_only_report.json',report)
z=RUN/'jarvis_lab_v3_warmup_evaluation.zip'
assert not z.exists()
with zipfile.ZipFile(z,'w',compression=zipfile.ZIP_DEFLATED) as f:
    for p in RUN.glob('*.json'): f.write(p,p.name)
with zipfile.ZipFile(z) as f: assert f.testzip() is None
print('WARMUP_EVAL_REPORT',json.dumps(report),flush=True)
print('V3_EVAL_ARCHIVE='+json.dumps({'path':str(z),'sha256':sha_file(z),'bytes':z.stat().st_size}),flush=True)
