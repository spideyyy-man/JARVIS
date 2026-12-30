from pathlib import Path
import json, hashlib, ast
root=Path(__file__).resolve().parent
old=root/'JARVIS_Cognitive_Core_Two_Cycles.py'
src=old.read_text(encoding='utf-8')
def replace_once(s,a,b):
    assert s.count(a)==1, a[:100]
    return s.replace(a,b,1)
def write_new(name, content):
    p=root/name
    compile(content,str(p),'exec')
    if p.exists(): assert p.read_text(encoding='utf-8')==content, str(p)
    else:
        with p.open('x',encoding='utf-8',newline='\n') as f: f.write(content)
    print(p.name, len(content), hashlib.sha256(content.encode()).hexdigest()[:16])
s=src.split('# Official llama.cpp pinned release.',1)[0]
s=replace_once(s,"RUN_DIR = Path('/content/jarvis_core_two_cycle')","RUN_DIR = Path('/content/jarvis_core_gradual_v2')\nPHASE = __PHASE__")
s=replace_once(s,"WIDTHS = [6656, 3584]","WIDTHS = [6656, 5376]")
s=replace_once(s,"STEPS = [100, 100]","STEPS = [100, 200]")
s=replace_once(s,"STOP_ON_REGRESSION = False","STOP_ON_REGRESSION = True")
s=replace_once(s,"EXPORT_GGUF = True","EXPORT_GGUF = False")
s=replace_once(s,"rng.sample(splits['train'],min(CALIBRATION_N,len(splits['train'])))","rng.sample(splits['train'],min(CALIBRATION_N*(2 if target==WIDTHS[1] else 1),len(splits['train'])))")
s=replace_once(s,"calibration_n=CALIBRATION_N,seed=SEED","calibration_n=CALIBRATION_N,second_calibration_n=2*CALIBRATION_N,stress_version=1,seed=SEED")
s=replace_once(s,"for cycle,(width,steps) in enumerate(zip(WIDTHS,STEPS),1):","for cycle,(width,steps) in enumerate(zip(WIDTHS[:PHASE],STEPS[:PHASE]),1):")
stress=r'''
# Separate stress set; generated using independent seed and structures, never used in training.
def stress_cases():
    rng=random.Random(20261203)
    rows=[]
    for skill in SKILLS:
        for i in range(12):
            a,b,c,d=[rng.randint(15,125) for _ in range(4)]
            n=rng.randint(3,9); m=rng.randint(2,7)
            if skill=='arithmetic':
                if i%2: q=f'{a} tickets cost {b} rupees each. A discount of {c} rupees applies to the whole purchase. What is the final bill?';v=a*b-c
                else: q=f'Three bags contain {a}, {b}, and {c} marbles. Share all equally among {n} groups, ignoring leftover marbles. How many in each group?';v=(a+b+c)//n
            elif skill=='algebra':
                if i%2:q=f'Solve {n}x-{b}={n*a-b}. Give x.';v=a
                else:q=f'Solve {n}x+{b}={n*a+b+m*a}-{m}x. Give x.';v=a
            elif skill=='python':
                if i%2:q=f'What does Python print? x=[{a},{b},{c}]; x.append({d}); print(x[-1]-x[0])';v=d-a
                else:q=f'What does Python print? print(sum(range({n}, {n+m})))';v=sum(range(n,n+m))
            elif skill=='data':
                if i%2:q=f'A stock report lists opening {a+b}, received {c}, sold {b}, returned to stock {d}. Find closing stock.';v=a+c+d
                else:q=f'Table: P={a}, Q={b}, R={c}, S={d}. What is the difference between the largest and smallest counts?';v=max(a,b,c,d)-min(a,b,c,d)
            elif skill=='logic':
                A,B,C,D=[f'L{x}' for x in rng.sample(range(100,999),4)]
                if i%2:q=f'{A} is after {B}. {C} is before {B}. {D} is after {A}. Which is second?';v=B
                else:q=f'{D} is after {C}; {A} is before {C}; {B} is before {A}. Which is third?';v=C
            elif skill=='evidence':
                if i%2:q=f'A delivery record says planned quantity {a} and received quantity {b}. What quantity was received?';v=b
                else:q=f'The order total is {a}, but no payment status is given. What is the payment date? Say UNKNOWN if absent.';v='UNKNOWN'
            elif skill=='verification':
                if i%2:q=f'A calculation says ({a}-{b})+{c}={a-b-c}. Correct the result.';v=a-b+c
                else:q=f'A report says {n} packs of {a} plus {b} loose items total {n*(a+b)}. Give the correct total.';v=n*a+b
            else:
                if i%2:q=f'Given values {a}, {b}, {c}, {d}, report only the third value.';v=c
                else:q=f'Given {a}, {b}, {c}, report the largest number, not its position.';v=max(a,b,c)
            rows.append({'id':f'stress-{skill}-{i:03}','skill':skill,'question':q,'answer':str(v)})
    rng.shuffle(rows)
    assert len({x['question'] for x in rows})==len(rows)
    assert not {x['question'] for x in rows}&{x['question'] for rs in splits.values() for x in rs}
    return rows
stress_rows=stress_cases()
atomic_json(RUN_DIR/'stress_cases.json',stress_rows)
'''
s=replace_once(s,"baseline=evaluate(TEACHER,splits['validation'],RUN_DIR/'original_validation.json')",stress+"\nbaseline=evaluate(TEACHER,splits['validation'],RUN_DIR/'original_validation.json')")
s=replace_once(s,"original_final=evaluate(TEACHER,final_rows,RUN_DIR/'original_heldout.json')","original_final=evaluate(TEACHER,final_rows,RUN_DIR/'original_heldout.json')\noriginal_stress=evaluate(TEACHER,stress_rows,RUN_DIR/'original_stress.json')")
s=replace_once(s,"report=evaluate(model,final_rows,sd/'recovered_heldout.json');del model;cleanup()","report=evaluate(model,final_rows,sd/'recovered_heldout.json')\n    stress_report=evaluate(model,stress_rows,sd/'recovered_stress.json');del model;cleanup()\n    stress_gate=quality_gate(stress_report,original_stress)")
s=replace_once(s,"'eligible_for_further_testing':stage['passed'] and gate['passed']","'stress_accuracy':stress_report['accuracy'],'stress_gate':stress_gate,'eligible_for_further_testing':stage['passed'] and gate['passed'] and stress_gate['passed']")
s=replace_once(s,"'median_seconds':original_final['median_seconds']},'candidates'","'median_seconds':original_final['median_seconds'],'stress_accuracy':original_stress['accuracy']},'candidates'")
pack=r'''
# Transfer a compact reconstruction bundle immediately, before further expensive work.
import zipfile
def stream_hash(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()
def make_transfer(source,name):
    transfer=RUN_DIR/'transfer';transfer.mkdir(exist_ok=True)
    pieces=[]
    with Path(source).open('rb') as f:
        i=0
        while True:
            chunk=f.read(16*1024*1024)
            if not chunk:break
            p=transfer/f'{name}.{i:04d}.part';p.write_bytes(chunk)
            pieces.append({'name':p.name,'bytes':len(chunk),'sha256':sha(chunk)});i+=1
    atomic_json(transfer/f'{name}.manifest.json',{'name':name,'bytes':Path(source).stat().st_size,'sha256':stream_hash(source),'pieces':pieces})
    print('TRANSFER_READY',name,len(pieces),flush=True)
current=stages[-1]
sd=RUN_DIR/f"cycle_{current['cycle']}"
cp=latest_checkpoint(sd/'checkpoints')
assert cp is not None and read_json(cp/'state.json')['step']==STEPS[current['cycle']-1]
recovery=RUN_DIR/f"cycle_{current['cycle']}_recovery.zip"
files=[p for p in RUN_DIR.glob('*.json*') if p.is_file()]+[p for p in sd.glob('*.json') if p.is_file()]
files += [p for p in (cp/'adapter').rglob('*') if p.is_file()]+[cp/'state.json',sd/'recovered_bf16'/'LICENSE']
with zipfile.ZipFile(recovery,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
    for p in files:z.write(p,p.relative_to(RUN_DIR))
    z.writestr('RECOVERY_README.txt','Restore the original revision, apply cycle 1 selected_channels.json and adapter; merge in BF16, then apply cycle 2 selection and adapter if desired. Keep both archives for cycle 2. Completed-stage reconstruction only; optimizer checkpoints remain ephemeral until explicitly backed up. No production deployment.')
make_transfer(recovery,recovery.name)
print('PHASE_COMPLETE',PHASE,'ACTUAL_CYCLE',current['cycle'],'PASS',final_reports[-1]['eligible_for_further_testing'],flush=True)
'''
for phase in (1,2):
    write_new(f'JARVIS_Core_Gradual_Phase{phase}.py',s.replace('__PHASE__',str(phase))+pack)
# Phase-specific exports run independently, only after local recovery packages are verified.
export=src.split('# Official llama.cpp pinned release.',1)[1]
export=export[:export.index('from IPython.display import display')]
export='# Official llama.cpp pinned release.'+export
export=replace_once(export,"if not (converter_env/'bin/python').exists():subprocess.run([sys.executable,'-m','venv','--system-site-packages',str(converter_env)],check=True)","assert (converter_env/'bin/python').exists(),'Converter preflight was not completed.'")
export=replace_once(export,"if req.exists():subprocess.run([str(conv_python),'-m','pip','install','-q','-r',str(req)],check=True)\n    else:subprocess.run([str(conv_python),'-m','pip','install','-q','-e',str(build_root/'gguf-py'),'sentencepiece','protobuf','numpy','safetensors','transformers','torch','tqdm'],check=True)","subprocess.run([str(conv_python),str(converter),'--help'],stdout=subprocess.DEVNULL,check=True)")
# Existing kernel has phase2 globals; stage1-only export also supported. Filter to best eligible.
export_prefix=r'''
EXPORT_GGUF=True
assert RUN_DIR==Path('/content/jarvis_core_gradual_v2')
eligible={c['cycle'] for c in final_reports if c['eligible_for_further_testing']}
stages=[s for s in stages if s['cycle'] in eligible]
assert stages,'No passing candidate; no quantization.'
stages=[min(stages,key=lambda x:x['parameters'])]
'''
export_suffix=r'''
sd=RUN_DIR/f"cycle_{stages[0]['cycle']}"
q=sd/'candidate-Q4_K_M.gguf'
assert q.exists()
make_transfer(q,f"cycle_{stages[0]['cycle']}-Q4_K_M.gguf")
make_transfer(RUN_DIR/'quantized_comparison.json','quantized_comparison.json')
print('EXPORT_COMPLETE',stages[0]['cycle'],flush=True)
'''
write_new('JARVIS_Core_Gradual_Export.py',export_prefix+export+export_suffix)
print('BUILD_OK')
