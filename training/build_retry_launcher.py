from pathlib import Path
p=Path('/mnt/d/spideyy/Automation and Agents/Jarvis/training/JARVIS_Core_Gradual_Launcher.py')
s=p.read_text(encoding='utf-8')
old="""    usage=call(['usage'],timeout=90)
    units=re.search(r'Current balance:\\s*([\\d.]+)',usage.stdout)
    assignments=re.search(r'Active assignments:\\s*(\\d+)',usage.stdout)
    assert usage.returncode==0 and units and float(units[1])>=50 and assignments and int(assignments[1])==0,'Require verified >=50 CU and no other assignments.'
    r=call(['new','-s',session,'--gpu','A100'],timeout=180)
    assert r.returncode==0 and 'Session READY' in r.stdout,'Allocation did not confirm readiness; do not retry automatically.'
    allocated=True;save_state(stage='preflight')"""
new="""    def verify_clear():
        usage=call(['usage'],timeout=90)
        units=re.search(r'Current balance:\\s*([\\d.]+)',usage.stdout)
        assignments=re.search(r'Active assignments:\\s*(\\d+)',usage.stdout)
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
    save_state(stage='preflight')"""
assert s.count(old)==1,'Original allocation block mismatch'
s=s.replace(old,new,1)
dst=p.with_name('JARVIS_Core_Gradual_RetryLauncher.py')
compile(s,str(dst),'exec')
if dst.exists():assert dst.read_text(encoding='utf-8')==s
else:
    with dst.open('x',encoding='utf-8') as f:f.write(s)
print('RETRY_LAUNCHER_COMPILED',dst.name)
