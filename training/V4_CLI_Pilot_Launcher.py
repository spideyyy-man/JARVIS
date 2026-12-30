"""V4 bounded RL pilot; no new runtime or automatic extension."""
from pathlib import Path
import subprocess,sys,hashlib,zipfile,json,re,threading
R=Path(__file__).resolve().parent
CLI=str(Path.home()/'.local/bin/colab')
SESSION='jarvis-v4'
ID='gpu-t4-s-usw4a2-2cfh7sb4n032b'
D=Path('/mnt/c/Users/GOD/Downloads')
WARM='912e7026c0df3b01d2cf30dec05f8d519a5ad7b540ec98c81301585784fcabf6'
LOG=R/'V4_CLI_Pilot_Launcher.log'
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run(args,timeout,input_text=None):
    lines=[]
    with LOG.open('a',encoding='utf-8') as log:
        p=subprocess.Popen(args,stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace')
        def collect():
            for line in p.stdout:
                line=re.sub(r'https://accounts\.google\.com/\S+','[authorization URL omitted]',line)
                lines.append(line);log.write(line);log.flush();print(line,end='',flush=True)
        t=threading.Thread(target=collect,daemon=True);t.start()
        if input_text is not None:
            try:p.stdin.write(input_text);p.stdin.close()
            except BrokenPipeError:pass
        try:rc=p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill();p.wait();t.join(10);raise RuntimeError('Timeout; inspect before retrying')
        t.join(15)
        if rc:raise RuntimeError(f'Command failed: {rc}')
    return ''.join(lines)
def status():
    s=run([CLI,'status','-s',SESSION],60)
    assert ID in s and 'Status: IDLE' in s,'Expected original idle V4 runtime'
p=D/'jarvis_v4_warmup.zip'
assert sha(p)==WARM
with zipfile.ZipFile(p) as z:
    assert z.testzip() is None
    report=json.loads(z.read('report.json'))
    assert report['gate_pass'] and len(report['history'])==96
assert not (D/'jarvis_v4_pilot.zip').exists(),'Pilot backup already present'
status()
print('V4_PILOT_LAUNCH',flush=True)
out=run([CLI,'exec','-s',SESSION,'--timeout','1800'],3600,input_text="import runpy,sys; sys.argv=['/content/V4_Reasoning_Lab.py','pilot','--backup-sha','"+WARM+"']; runpy.run_path(sys.argv[0],run_name='__main__')\n")
matches=re.findall(r'BACKUP_REQUIRED\s+(/content/jarvis_v4/jarvis_v4_pilot\.zip)\s+SHA256\s+([a-f0-9]{64})',out)
assert len(matches)==1,'Pilot archive marker missing; inspect before retry'
remote,h=matches[0]
status()
dest=D/'jarvis_v4_pilot.zip'
run([sys.executable,str(R/'colab_transfer.py'),'download','--session',SESSION,'--local',str(dest),'--remote',remote,'--sha256',h],1800)
assert sha(dest)==h
with zipfile.ZipFile(dest) as z:
    assert z.testzip() is None
    report=json.loads(z.read('report.json'))
print('V4_PILOT_BACKUP_VERIFIED',dest,h,flush=True)
print('V4_PILOT_REPORT',json.dumps({'groups':report['groups'],'actual_updates':report['updates'],'development_accuracy':report['after']['accuracy'],'by_family':report['after']['by_family'],'retention':report['retention'],'gate_pass':report['gate_pass']}),flush=True)
print('V4_PILOT_COMPLETE: no automatic extension',flush=True)
