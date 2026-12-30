"""Back up pilot, evaluate preserved warmup, back up evidence, then release exact runtime."""
from pathlib import Path
import subprocess, sys, json, hashlib, zipfile, re
ROOT=Path(__file__).resolve().parent
CLI=str(Path.home()/'.local/bin/colab')
DOWNLOADS=Path('/mnt/c/Users/GOD/Downloads')
SESSION='jarvis-v3'
ID='gpu-t4-s-ass1b0-3fsuvfabj6aib'
RUN='/content/jarvis_intelligence_lab_v3/run_20261205_182144_109757'
PILOT='c35548b95a9351c540eb3f52a576e26f7938da765d763834ee792dd697e1ad1a'
WARM='8490a8da83c0d016f555d750f7da28d52c0088062ec40f25f9e225224b0c7354'
def verify(p,sha):
    with p.open('rb') as f: assert hashlib.file_digest(f,'sha256').hexdigest()==sha
    with zipfile.ZipFile(p) as z: assert z.testzip() is None
    print('LOCAL_VERIFIED',p,flush=True)
def run(args,timeout=900,input_text=None,capture=False):
    kwargs={'input':input_text} if input_text is not None else {'stdin':subprocess.DEVNULL}
    r=subprocess.run(args,timeout=timeout,check=True,text=True,stdout=subprocess.PIPE if capture else None,**kwargs)
    return r.stdout if capture else ''
def status():
    s=run([CLI,'status','-s',SESSION],60,capture=True)
    print(s,flush=True)
    assert ID in s and 'Status: IDLE' in s, 'Expected exact idle runtime'
def backup(name,sha):
    p=DOWNLOADS/name
    if not p.exists():
        run([sys.executable,str(ROOT/'colab_transfer.py'),'download','--session',SESSION,'--remote',RUN+'/'+name,'--local',str(p),'--sha256',sha],1800)
    verify(p,sha)
    return p
verify(DOWNLOADS/'jarvis_lab_v3_warmup.zip',WARM)
status()
backup('jarvis_lab_v3_pilot.zip',PILOT)
status()
script=ROOT/'V3_CLI_Warmup_Eval.py'
compile(script.read_text(encoding='utf-8'),str(script),'exec')
run([CLI,'upload','-s',SESSION,str(script),'/content/V3_CLI_Warmup_Eval.py'],180)
print('EVALUATION_LAUNCH',flush=True)
out=run([CLI,'exec','-s',SESSION,'--timeout','900'],3600,input_text="exec(compile(open('/content/V3_CLI_Warmup_Eval.py',encoding='utf-8').read(),'/content/V3_CLI_Warmup_Eval.py','exec'),globals())\n",capture=True)
print(out,flush=True)
markers=[line.split('V3_EVAL_ARCHIVE=',1)[1] for line in out.splitlines() if line.startswith('V3_EVAL_ARCHIVE=')]
assert len(markers)==1, 'Evaluation did not produce verified archive marker; inspect runtime, do not rerun frozen test'
info=json.loads(markers[0])
name='jarvis_lab_v3_warmup_evaluation.zip'
assert info['path']==RUN+'/'+name and re.fullmatch('[0-9a-f]{64}',info['sha256'])
p=backup(name,info['sha256'])
assert p.stat().st_size==info['bytes']
with zipfile.ZipFile(p) as z:
    report=json.loads(z.read('warmup_only_report.json'))
    assert report['mode']=='warmup_only_no_extended_RL' and report['actual_rl_updates']==0
    assert report['eligible_for_extended_rl'] is False
print('EVALUATION_VERIFIED',json.dumps(report),flush=True)
status()
run([CLI,'stop','-s',SESSION],120)
print('STOP_REQUEST_RETURNED; verify session absence',flush=True)
sessions=run([CLI,'sessions'],60,capture=True)
print(sessions,flush=True)
assert ID not in sessions, 'Runtime still listed; check manually'
print('FINALIZATION_COMPLETE',flush=True)
