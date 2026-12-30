"""One bounded, user-authorized Colab experiment; no credential access or automatic retries of paid allocations."""
from pathlib import Path
import hashlib, json, subprocess, sys, os, shutil, re, time, datetime, zipfile, threading
cli=Path.home()/'.local/bin/colab'
scripts=Path(__file__).resolve().parent
session='jarvis-core-gradual-v2'
base=Path('/mnt/c/Users/GOD/Downloads')
out=base/('JARVIS_Core_Gradual_v2_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S'))
assert cli.is_file() and base.is_dir() and shutil.disk_usage(base).free>15*2**30
out.mkdir()
log=out/'run.log'
remote='/content/jarvis_core_gradual_v2'
path_prefix=remote
allocated=False
training_started=False
backed=[]
def emit(s):
    s=re.sub(r'(colab-runtime-proxy-token|access_token|refresh_token|authorization_code)(=|%3D|:)[^\s&]+',r'\1=[redacted]',str(s),flags=re.I)
    print(s,flush=True)
    with log.open('a',encoding='utf-8') as f:f.write(s+'\n')
def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()
def call(args,timeout=180,quiet=False):
    r=subprocess.run([str(cli),*args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace',timeout=timeout)
    if not quiet:emit(r.stdout.rstrip())
    return r
def exec_script(name,limit=120*60):
    emit('EXEC '+name)
    args=[str(cli),'exec','-s',session,'-f',str(scripts/name),'--timeout','900']
    p=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace',bufsize=1)
    timer=threading.Timer(limit,p.kill);timer.daemon=True;timer.start()
    lines=[]
    try:
        for line in p.stdout:
            line=line.rstrip()
            lines.append(line);emit(line)
        code=p.wait()
    finally:timer.cancel()
    emit('CLI_EXIT '+str(code))
    return '\n'.join(lines)
def get_file(remote_path,local_path):
    local_path=Path(local_path)
    assert not local_path.exists()
    r=call(['download','-s',session,remote_path,str(local_path)],timeout=180,quiet=True)
    if r.returncode!=0 or not local_path.is_file():raise RuntimeError('Download failed: '+local_path.name)
def transfer_probe(expected):
    global path_prefix
    for candidate in (remote,'/jarvis_core_gradual_v2'):
        p=out/'transfer_probe.bin'
        try:
            get_file(candidate+'/transfer_probe.bin',p)
            assert p.stat().st_size==16*1024*1024 and digest(p)==expected
            p.unlink();path_prefix=candidate;emit('TRANSFER_PREFLIGHT_OK '+candidate);return
        except Exception:
            if p.exists():p.unlink()
    raise RuntimeError('No verified download path; no training will start.')
def download_bundle(name):
    assert re.fullmatch(r'[A-Za-z0-9_.-]+',name)
    manifest=out/(name+'.manifest.json')
    get_file(path_prefix+'/transfer/'+name+'.manifest.json',manifest)
    m=json.loads(manifest.read_text());assert m['name']==name and 0<m['bytes']<12*2**30
    assert len(m['pieces'])<=768
    temp=out/(name+'.partial')
    with temp.open('xb') as f:
        for i,piece in enumerate(m['pieces']):
            expected_name=f'{name}.{i:04d}.part'
            assert piece['name']==expected_name and 0<piece['bytes']<=16*1024*1024
            part=out/expected_name
            get_file(path_prefix+'/transfer/'+expected_name,part)
            assert part.stat().st_size==piece['bytes'] and digest(part)==piece['sha256']
            with part.open('rb') as src:shutil.copyfileobj(src,f)
            part.unlink()
            if i%8==0 or i+1==len(m['pieces']):emit(f'BACKUP {name} {i+1}/{len(m["pieces"])} chunks verified')
    assert temp.stat().st_size==m['bytes'] and digest(temp)==m['sha256']
    dest=out/name;assert not dest.exists();temp.rename(dest)
    if name.endswith('.zip'):
        with zipfile.ZipFile(dest) as z:assert z.testzip() is None and any(n.endswith('adapter_model.safetensors') for n in z.namelist())
    elif name.endswith('.gguf'):
        with dest.open('rb') as f:assert f.read(4)==b'GGUF'
    emit(f'VERIFIED_LOCAL {dest} {dest.stat().st_size} bytes SHA256 {m["sha256"]}')
    backed.append(name)
    return dest
def stop():
    r=call(['stop','-s',session],timeout=120)
    emit('STOP_REQUEST_EXIT '+str(r.returncode))
def save_state(**fields):
    p=out/'status.json';t=p.with_suffix('.tmp')
    t.write_text(json.dumps({'session':session,'backups':backed,**fields},indent=2));t.replace(p)
try:
    emit('LOCAL_BACKUP_FOLDER '+str(out))
    def verify_clear():
        usage=call(['usage'],timeout=90)
        units=re.search(r'Current balance:\s*([\d.]+)',usage.stdout)
        assignments=re.search(r'Active assignments:\s*(\d+)',usage.stdout)
        assert usage.returncode==0 and units and float(units[1])>=50 and assignments and int(assignments[1])==0,'Require verified >=50 CU and no other assignments.'
        sessions=call(['sessions'],timeout=90)
        assert sessions.returncode==0 and 'No active sessions found on server.' in sessions.stdout,'Cannot confirm no existing sessions; refusing duplicate allocation.'
    for attempt in range(1,4):
        verify_clear()
        emit(f'ALLOCATION_ATTEMPT {attempt}/3 (A100)')
        save_state(stage='allocating',attempt=attempt)
        try:
            r=call(['new','-s',session,'--gpu','A100'],timeout=300)
        except subprocess.TimeoutExpired:
            emit('Allocation response timed out; checking for orphan sessions before any retry.')
            verify_clear()
            if attempt==3:raise RuntimeError('Three allocation timeouts; no further retries.')
            time.sleep(30)
            continue
        assert r.returncode==0 and 'Session READY' in r.stdout,'Allocation did not confirm readiness; inspect response, no automatic retry.'
        allocated=True
        break
    assert allocated
    save_state(stage='preflight')
    result=exec_script('JARVIS_Core_Gradual_Preflight.py',limit=25*60)
    assert 'GPU_PREFLIGHT_OK' in result and 'PREFLIGHT_COMPLETE' in result
    probe=re.search(r'TRANSFER_PROBE_SHA256 ([a-f0-9]{64})',result);assert probe
    transfer_probe(probe[1])
    converter='CONVERTER_PREFLIGHT_OK' in result
    if not converter:emit('Converter preflight failed; training recovery bundles will still be saved; no export attempted.')
    for phase in (1,2):
        save_state(stage=f'cycle_{phase}')
        training_started=True
        result=exec_script(f'JARVIS_Core_Gradual_Phase{phase}.py')
        completion=re.search(r'PHASE_COMPLETE\s+'+str(phase)+r'\s+ACTUAL_CYCLE\s+(\d+)\s+PASS\s+(True|False)',result)
        assert completion and int(completion[1])==phase,'Phase not confirmed complete; preserve runtime for recovery.'
        download_bundle(f'cycle_{phase}_recovery.zip')
        save_state(stage=f'cycle_{phase}_backed_up',quality_gate=completion[2])
        if phase==1 and completion[2]=='False':
            emit('Cycle 1 failed the full gate; stopping before further pruning.')
            break
    # If the second candidate fails, export the passing first candidate.
    if converter and (phase==2 or completion[2]=='True'):
        save_state(stage='gguf_export')
        try:
            result=exec_script('JARVIS_Core_Gradual_Export.py',limit=60*60)
            match=re.search(r'EXPORT_COMPLETE\s+(\d+)',result)
            assert match,'Export not confirmed'
            download_bundle(f'cycle_{match[1]}-Q4_K_M.gguf')
            download_bundle('quantized_comparison.json')
        except Exception as e:emit('EXPORT_FAILED '+type(e).__name__+': '+str(e))
    save_state(stage='finished',converter_preflight=converter)
    stop();allocated=False
    emit('RUN_COMPLETE')
except Exception as e:
    emit('RUN_FAILED '+type(e).__name__+': '+str(e))
    save_state(stage='failed',error=type(e).__name__+': '+str(e),runtime_may_be_active=allocated)
    if allocated and not training_started:
        try:stop();allocated=False
        except Exception as stop_error:emit('STOP_FAILED '+type(stop_error).__name__)
    elif allocated:
        emit('Runtime left available for manual recovery; check promptly because it can consume units. No automatic restart or deletion.')
    sys.exit(1)
finally:
    try:call(['usage'],timeout=90)
    except Exception:emit('Usage check unavailable')
