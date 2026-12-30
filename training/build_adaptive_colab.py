from pathlib import Path
import json, hashlib, ast
root=Path(__file__).resolve().parent
families={'full':'Gradual','lowmem':'LowMem','t4':'T4'}
scripts={}
for mode,tag in families.items():
    scripts[mode]={key:(root/f'JARVIS_Core_{tag}_{suffix}.py').read_text(encoding='utf-8') for key,suffix in [('preflight','Preflight'),('phase1','Phase1'),('phase2','Phase2'),('export','Export')]}
    for key,source in scripts[mode].items(): compile(source,f'{mode}-{key}','exec')
cells=[]
def md(s):cells.append({'cell_type':'markdown','metadata':{},'source':s.splitlines(keepends=True)})
def code(s):
    compile(s,'notebook-cell','exec')
    cells.append({'cell_type':'code','metadata':{},'execution_count':None,'outputs':[],'source':s.splitlines(keepends=True)})
md("""# JARVIS Cognitive Core — adaptive manual Colab edition
**Experimental model compression; not production deployment.**

Use Runtime → Change runtime type → select an available GPU. Connect only one runtime. Run cells in order, individually, **not Run all**. A100/H100 with >=28 GiB free uses full BF16 distillation. G4/L4 with >=20 GiB free and native BF16 uses a quantized teacher. T4 with >=13 GiB free uses staged FP16 full-vocabulary teacher logits cached to disk. The actual hardware determines the selection. No CLI or credentials needed.

Targets: 4.02B → 3.17B → 2.82B parameters. 100 + 200 optimizer steps. 48 validation cases, 96 held-out cases, 96 additional stress cases. These are small synthetic benchmarks; no guarantee of broader reasoning retention. Stop on quality regression. Recovery archives are required after each phase. All runtime files are ephemeral unless copied off the runtime.""")
code("""import torch, shutil
assert torch.cuda.is_available(), 'Connect to a GPU runtime first.'
free_gib=torch.cuda.mem_get_info()[0]/2**30
native_bf16=torch.cuda.get_device_capability()[0]>=8 and torch.cuda.is_bf16_supported()
if native_bf16 and free_gib>=28: MANUAL_MODE='full'
elif native_bf16 and free_gib>=20: MANUAL_MODE='lowmem'
elif free_gib>=13 and torch.cuda.get_device_capability()[0]>=7: MANUAL_MODE='t4'
else: raise RuntimeError('GPU does not meet minimum requirements.')
print('GPU:',torch.cuda.get_device_name(0),'free GiB:',round(free_gib,2),'disk GiB:',round(shutil.disk_usage('/content').free/2**30,2))
print('Selected pipeline:',MANUAL_MODE)
""")
md("## 1. Load embedded pipeline source\nThe three previously compiled CLI pipelines are embedded here. This cell only defines Python source strings; no training is launched.")
code("MANUAL_SCRIPTS = "+repr(scripts)+"\nprint('Embedded source loaded for',MANUAL_MODE)\n")
md("## 2. Preflight\nChecks GPU resources and tries to prepare the converter. A converter setup failure is reported separately; it does not invalidate dense model training. A GPU or precision check failure must be resolved before continuing.")
code("""MANUAL_PREFLIGHT=False
exec(compile(MANUAL_SCRIPTS[MANUAL_MODE]['preflight'],'preflight','exec'),globals())
MANUAL_PREFLIGHT=True
print('Preflight cell finished; inspect converter status above.')
""")
md("## 3. Train and evaluate Cycle 1 (3.17B)\nThis may take considerable time. Do not interrupt the cell unnecessarily. A completion message and recovery archive are required before proceeding.")
code("""assert MANUAL_PREFLIGHT
exec(compile(MANUAL_SCRIPTS[MANUAL_MODE]['phase1'],'phase1','exec'),globals())
assert current['cycle']==1
MANUAL_CYCLE1_GATE=bool(final_reports[-1]['eligible_for_further_testing'])
print('Cycle 1 gate:',MANUAL_CYCLE1_GATE)
""")
md("""## 4. Save Cycle 1 recovery archive
Download the ZIP to your PC. Wait for the download to complete and verify its SHA-256 against the printed hash. Do not proceed if the download failed. The ZIP stores pruning selections, adapter and reports for reconstruction, not a standalone merged model or full optimizer state. If the browser download fails, use the Colab Files panel to download the ZIP, or copy it to your own mounted Drive manually.""")
code("""from google.colab import files
MANUAL_ARCHIVE1=RUN_DIR/'cycle_1_recovery.zip'
assert MANUAL_ARCHIVE1.is_file()
print('Size:',MANUAL_ARCHIVE1.stat().st_size,'SHA256:',stream_hash(MANUAL_ARCHIVE1))
files.download(str(MANUAL_ARCHIVE1))
""")
md("## 5. Confirm backup and train Cycle 2 (2.82B)\nEdit the confirmation to True only after you have saved and verified the first ZIP. Cycle 2 runs only if Cycle 1 passed all evaluation gates.")
code("""MANUAL_BACKUP1_VERIFIED=False # Change to True after verifying the downloaded ZIP
assert MANUAL_BACKUP1_VERIFIED,'Save and verify cycle 1 first.'
if MANUAL_CYCLE1_GATE:
    exec(compile(MANUAL_SCRIPTS[MANUAL_MODE]['phase2'],'phase2','exec'),globals())
    print('Cycle 2 gate:',final_reports[-1]['eligible_for_further_testing'])
else:
    print('Cycle 1 failed quality gate. Cycle 2 skipped.')
""")
md("## 6. Save Cycle 2 recovery archive (if generated)\nKeep both ZIPs. Verify the SHA-256 of the second ZIP before export. If cycle 2 was skipped, no second archive is required.")
code("""MANUAL_ARCHIVE2=RUN_DIR/'cycle_2_recovery.zip'
if MANUAL_ARCHIVE2.is_file():
    print('Size:',MANUAL_ARCHIVE2.stat().st_size,'SHA256:',stream_hash(MANUAL_ARCHIVE2))
    files.download(str(MANUAL_ARCHIVE2))
else:
    print('No cycle 2 archive.')
""")
md("""## 7. Optional GGUF export and smoke benchmark
Only the smallest candidate that passed the dense gates is exported. This is optional: converter or CPU build problems must not destroy your saved recovery packages. Change the confirmation only after saving the relevant archives. A passed smoke test is not production acceptance.""")
code("""MANUAL_BACKUP2_VERIFIED=False # Change to True after verifying cycle 2 ZIP, if generated.
assert MANUAL_BACKUP1_VERIFIED
assert not MANUAL_ARCHIVE2.exists() or MANUAL_BACKUP2_VERIFIED
if any(c['eligible_for_further_testing'] for c in final_reports):
    exec(compile(MANUAL_SCRIPTS[MANUAL_MODE]['export'],'export','exec'),globals())
else:
    print('No eligible candidate; export skipped.')
""")
md("## 8. Save results and release the GPU\nDownload reports and, if exported, the GGUF. Large browser downloads may fail; the verified recovery archives remain sufficient to reconstruct candidates with the pinned original revision and matching precision. Disconnect and delete the runtime only after checking your local copies. No automatic deployment.")
code("""print((RUN_DIR/'final_comparison.json').read_text())
files.download(str(RUN_DIR/'final_comparison.json'))
for model_file in RUN_DIR.glob('cycle_*/candidate-Q4_K_M.gguf'):
    print('GGUF:',model_file,'size:',model_file.stat().st_size,'SHA256:',stream_hash(model_file))
    print('Use the Colab Files panel to download this file; verify it locally before deleting the runtime.')
""")
nb={'cells':cells,'metadata':{'colab':{'provenance':[]},'kernelspec':{'display_name':'Python 3','language':'python','name':'python3'},'language_info':{'name':'python'},'accelerator':'GPU'},'nbformat':4,'nbformat_minor':0}
data=json.dumps(nb,ensure_ascii=False,indent=1).encode('utf-8')
name='JARVIS_Cognitive_Core_Adaptive_Colab.ipynb'
p=root/name
if p.exists():assert p.read_bytes()==data
else:
    with p.open('xb') as f:f.write(data)
# Also create a copy in Downloads for easy browser upload.
downloads=Path('C:/Users/GOD/Downloads') if __import__('os').name=='nt' else Path('/mnt/c/Users/GOD/Downloads')
q=downloads/name
if q.exists():assert q.read_bytes()==data
else:
    with q.open('xb') as f:f.write(data)
for dst in (p,q):
    parsed=json.loads(dst.read_bytes())
    assert len(parsed['cells'])==len(cells)
    for c in parsed['cells']:
        if c['cell_type']=='code':compile(''.join(c['source']),str(dst),'exec')
    assert dst.read_bytes()==data
    print('VERIFIED',dst, dst.stat().st_size,'bytes',flush=True)
print('NOTEBOOK_SHA256',hashlib.sha256(data).hexdigest(),flush=True)
