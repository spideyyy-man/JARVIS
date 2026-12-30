"""JARVIS V4 supervised stage. Existing runtime only; no new GPU or RL."""
from pathlib import Path
import subprocess, hashlib, json, sys, re, zipfile, threading
ROOT=Path(__file__).resolve().parent
CLI=str(Path.home()/'.local/bin/colab')
SESSION='jarvis-v4'
ID='gpu-t4-s-usw4a2-2cfh7sb4n032b'
DOWNLOADS=Path('/mnt/c/Users/GOD/Downloads')
SRC=DOWNLOADS/'jarvis_lab_v3_warmup.zip'
V3='8490a8da83c0d016f555d750f7da28d52c0088062ec40f25f9e225224b0c7354'
V4='a32cd4721e3ab73aa5d6b0677b534670b41b8b02dedc9ad9fbc5923d531d7e5d'
SCRIPT=ROOT/'V4_Reasoning_Lab.py'
LOG=ROOT/'V4_CLI_Warmup_Launcher.log'
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run(args,timeout,input_text=None):
    lines=[]
    print('COMMAND',args[0],args[1] if len(args)>1 else '',flush=True)
    with LOG.open('a',encoding='utf-8') as log:
        p=subprocess.Popen(args,stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace')
        def collect():
            for line in p.stdout:
                line=re.sub(r'https://accounts\.google\.com/\S+','[Google authorization URL omitted; authorize in Ubuntu]',line)
                lines.append(line);log.write(line);log.flush();print(line,end='',flush=True)
        thread=threading.Thread(target=collect,daemon=True);thread.start()
        if input_text is not None:
            try:p.stdin.write(input_text);p.stdin.close()
            except BrokenPipeError:pass
        try:rc=p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill();p.wait();thread.join(10)
            raise RuntimeError('Local command timed out; inspect runtime before retrying')
        thread.join(15)
    out=''.join(lines)
    if rc:raise RuntimeError(f'Command failed (exit {rc}); see {LOG}')
    return out
def status():
    out=run([CLI,'status','-s',SESSION],60)
    assert ID in out and 'Status: IDLE' in out,'Expected exact idle V4 runtime'
def remote(code,timeout,marker):
    out=run([CLI,'exec','-s',SESSION,'--timeout',str(min(timeout,1800))],timeout,code+'\n')
    assert marker in out,'Remote completion marker missing; inspect before proceeding'
    return out
def transfer(action,local,remote_path,expected,timeout=1800):
    run([sys.executable,str(ROOT/'colab_transfer.py'),action,'--session',SESSION,'--local',str(local),'--remote',remote_path,'--sha256',expected],timeout)
assert SRC.stat().st_size==210006695 and sha(SRC)==V3,'Local V3 archive mismatch'
assert sha(SCRIPT)==V4,'Local V4 source differs from CPU-tested version'
assert not (DOWNLOADS/'jarvis_v4_warmup.zip').exists(),'Existing warmup backup; inspect before starting another run'
status()
print('V4_STAGE: upload verified V3 checkpoint',flush=True)
transfer('upload',SRC,'/content/jarvis_lab_v3_warmup.zip',V3)
status()
run([CLI,'upload','-s',SESSION,str(SCRIPT),'/content/V4_Reasoning_Lab.py'],180)
print('V4_STAGE: GPU preflight and dependencies',flush=True)
preflight="""from pathlib import Path
import hashlib,shutil,subprocess,sys,torch
p=Path('/content/V4_Reasoning_Lab.py')
with p.open('rb') as f: assert hashlib.file_digest(f,'sha256').hexdigest()==%r
assert not Path('/content/jarvis_v4').exists(),'Existing V4 run; inspect rather than overwrite'
assert torch.cuda.is_available() and torch.cuda.mem_get_info()[0]>=10*2**30
assert shutil.disk_usage('/content').free>=12*2**30
print('GPU',torch.cuda.get_device_name(0),'free GiB',round(torch.cuda.mem_get_info()[0]/2**30,2),flush=True)
subprocess.run([sys.executable,'-m','pip','install','-q','transformers==4.55.4','peft==0.17.1','accelerate==1.10.1','datasets==3.6.0','safetensors>=0.4.5,<1'],check=True)
print('V4_PREFLIGHT_COMPLETE',flush=True)
""" % V4
remote("exec("+repr(preflight)+",globals())",900,'V4_PREFLIGHT_COMPLETE')
print('V4_STAGE: freeze splits and public dataset revisions',flush=True)
remote("import runpy,sys; sys.argv=['/content/V4_Reasoning_Lab.py','prepare','--resolve-public']; runpy.run_path(sys.argv[0],run_name='__main__')",900,'PUBLIC_REVISIONS_FROZEN True')
print('V4_STAGE: supervised warmup; no reinforcement learning',flush=True)
out=remote("import runpy,sys; sys.argv=['/content/V4_Reasoning_Lab.py','warmup']; runpy.run_path(sys.argv[0],run_name='__main__')",7200,'BACKUP_REQUIRED')
matches=re.findall(r'BACKUP_REQUIRED\s+(/content/jarvis_v4/jarvis_v4_warmup\.zip)\s+SHA256\s+([a-f0-9]{64})',out)
assert len(matches)==1,'Missing unambiguous archive marker'
path,h=matches[0];dest=DOWNLOADS/'jarvis_v4_warmup.zip'
status()
transfer('download',dest,path,h)
assert sha(dest)==h
with zipfile.ZipFile(dest) as z:
    assert z.testzip() is None
    report=json.loads(z.read('report.json'))
    manifest=json.loads(z.read('manifest.json'))
    assert manifest['code_sha']==V4 and manifest['v3_sha256']==V3
print('V4_LOCAL_BACKUP_VERIFIED',str(dest),h,flush=True)
print('V4_WARMUP_RESULTS',json.dumps({'before':report['before']['accuracy'],'after':report['after']['accuracy'],'retention':report['retention'],'gate_pass':report['gate_pass'],'updates':sum(x['updated'] for x in report['history'])}),flush=True)
print('V4_WARMUP_COMPLETE: stop here; no RL or new runtime started',flush=True)
