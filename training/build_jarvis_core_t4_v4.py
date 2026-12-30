from pathlib import Path
root=Path(__file__).resolve().parent
def rep(s,a,b):
    assert s.count(a)==1,a[:120]
    return s.replace(a,b,1)
def write(name,s):
    p=root/name;compile(s,str(p),'exec')
    if p.exists():assert p.read_text(encoding='utf-8')==s,str(p)
    else:
        with p.open('x',encoding='utf-8',newline='\n') as f:f.write(s)
    print('COMPILED',p.name,flush=True)
cache=r'''
def sample_index(cycle,step,micro):
    return random.Random(SEED+cycle*1_000_000+step*ACCUM+micro).randrange(len(encoded))

@torch.inference_mode()
def cache_teacher_logits(model,cycle):
    from safetensors.torch import save_file,load_file
    folder=RUN_DIR/f'teacher_logits_cycle_{cycle}';folder.mkdir(exist_ok=True)
    indices=sorted({sample_index(cycle,step,micro) for step in range(STEPS[cycle-1]) for micro in range(ACCUM)})
    vocab=model.config.vocab_size
    needed=sum((len(encoded[i][0])-encoded[i][1])*vocab*2+4096 for i in indices if not (folder/f'{i:05d}.safetensors').exists())
    assert shutil.disk_usage(folder).free>=needed+20*2**30,'Insufficient space for full-vocabulary teacher cache.'
    print('CACHE_PLAN',cycle,len(indices),round(needed/2**30,2),'GiB',flush=True)
    model.eval()
    for j,i in enumerate(indices):
        full,prefix=encoded[i];p=folder/f'{i:05d}.safetensors'
        if not p.exists():
            ids=torch.tensor([full],device='cuda',dtype=torch.long)
            positions=torch.arange(prefix-1,len(full)-1,device='cuda')
            t=model(input_ids=ids,attention_mask=torch.ones_like(ids),use_cache=False,logits_to_keep=positions).logits[0]
            assert t.shape==(len(full)-prefix,vocab) and torch.isfinite(t).all()
            tmp=p.with_suffix('.partial')
            save_file({'logits':t.to(device='cpu',dtype=torch.float16).contiguous()},str(tmp))
            tmp.replace(p);del t
        if (j+1)%50==0 or j+1==len(indices):print('CACHE_PROGRESS',cycle,j+1,len(indices),flush=True)
    atomic_json(folder/'manifest.json',{'cycle':cycle,'indices':indices,'vocab_size':vocab,'data_hash':config['data_hash'],'dtype':'float16'})
    print('CACHE_READY',cycle,len(indices),flush=True)
'''
for phase in (1,2):
    s=(root/f'JARVIS_Core_LowMem_Phase{phase}.py').read_text(encoding='utf-8').replace('/content/jarvis_core_lowmem_v3','/content/jarvis_core_t4_v4')
    s=rep(s,"assert torch.cuda.is_bf16_supported(), 'This notebook needs BF16 CUDA support (e.g. A100).'","assert torch.cuda.get_device_capability()[0]>=7,'Need a CUDA GPU with FP16 support.'")
    s=rep(s,"assert free >= 20*2**30, 'Need at least 20 GiB free BF16 VRAM for this experiment.'","assert free >= 13*2**30, 'Need at least 13 GiB free GPU memory.'")
    s=rep(s,"min_output_gib = 12 if (RUN_DIR/'config.json').exists() else 35","min_output_gib = 30 if (RUN_DIR/'config.json').exists() else 55")
    s=rep(s,"assert shutil.disk_usage(RUN_DIR).free >= 45*2**30, 'Shared output/cache drive needs at least 45 GiB free for the full run.'","assert shutil.disk_usage(RUN_DIR).free >= 65*2**30, 'Shared disk needs at least 65 GiB free.'")
    s=s.replace(",'bitsandbytes==0.49.0'","").replace(', BitsAndBytesConfig\nimport bitsandbytes as bnb','')
    s=rep(s,"teacher_precision='NF4-double-quant-BF16-compute',bitsandbytes=bnb.__version__","teacher_precision='FP16-full-vocab-cached',student_precision='FP16',gradient_scale=16")
    s=s.replace('torch.bfloat16','torch.float16').replace('recovered_bf16','recovered_fp16').replace('FP32 adapters + BF16 base','FP32 adapters + FP16 base').replace('merge in BF16','merge in FP16')
    start=s.index('def load_quantized_teacher():')
    end=s.index('def messages(row,with_answer=False):',start)
    s=s[:start]+s[end:]
    s=rep(s,"encoded=[encode(r) for r in splits['train']]","encoded=[encode(r) for r in splits['train']]\n"+cache)
    s=rep(s,"original_stress=evaluate(TEACHER,stress_rows,RUN_DIR/'original_stress.json')\ndel TEACHER;cleanup()","original_stress=evaluate(TEACHER,stress_rows,RUN_DIR/'original_stress.json')\nif PHASE==2:assert (RUN_DIR/'cycle_1'/'completed.json').exists(),'Phase 1 must be complete first.'\ncache_teacher_logits(TEACHER,PHASE)\ndel TEACHER;cleanup()")
    s=rep(s,"            TEACHER=load_quantized_teacher()\n            torch.cuda.reset_peak_memory_stats()","            torch.cuda.reset_peak_memory_stats()")
    s=rep(s,"            del TEACHER;cleanup()\n            assert param_count(student)==count","            cleanup()\n            assert param_count(student)==count")
    s=rep(s,"            rng=random.Random(SEED+cycle*1_000_000+step*ACCUM+micro)\n            full,prefix=encoded[rng.randrange(len(encoded))]","            idx=sample_index(cycle,step,micro)\n            full,prefix=encoded[idx]")
    s=rep(s,"            with torch.no_grad():t=TEACHER(**kw).logits[0]","            from safetensors.torch import load_file\n            t=load_file(str(RUN_DIR/f'teacher_logits_cycle_{cycle}'/f'{idx:05d}.safetensors'),device='cpu')['logits'].to('cuda')")
    s=rep(s,"(loss/ACCUM).backward();vals.append","(loss*16/ACCUM).backward();vals.append")
    s=rep(s,"        grad=torch.nn.utils.clip_grad_norm_(trainable,1.0,error_if_nonfinite=True)","        for param in trainable:\n            if param.grad is not None:param.grad.div_(16)\n        grad=torch.nn.utils.clip_grad_norm_(trainable,1.0,error_if_nonfinite=True)\n        assert torch.isfinite(grad) and float(grad)>0,'Nonfinite or zero gradient.'")
    s=rep(s,"    assert trainable and all(torch.isfinite(p).all() for p in trainable)","    assert trainable and all(p.dtype==torch.float32 and torch.isfinite(p).all() for p in trainable)")
    write(f'JARVIS_Core_T4_Phase{phase}.py',s)
s=(root/'JARVIS_Core_LowMem_Preflight.py').read_text(encoding='utf-8').replace('/content/jarvis_core_lowmem_v3','/content/jarvis_core_t4_v4')
s=rep(s,"assert torch.cuda.is_available() and torch.cuda.is_bf16_supported()","assert torch.cuda.is_available() and torch.cuda.get_device_capability()[0]>=7")
s=rep(s,'free>=20*2**30 and shutil.disk_usage(\'/content\').free>=50*2**30','free>=13*2**30 and shutil.disk_usage(\'/content\').free>=65*2**30')
start=s.index("subprocess.run([sys.executable,'-m','pip','install','-q','bitsandbytes==0.49.0']")
end=s.index('run.mkdir(exist_ok=True)',start)
s=s[:start]+"""x=torch.randn(32,128,device='cuda',dtype=torch.float16,requires_grad=True)
w=torch.randn(128,128,device='cuda',dtype=torch.float16)
y=x@w
y.float().square().mean().backward()
assert torch.isfinite(y).all() and torch.isfinite(x.grad).all()
del x,w,y
torch.cuda.empty_cache()
print('FP16_PREFLIGHT_OK',flush=True)
"""+s[end:]
write('JARVIS_Core_T4_Preflight.py',s)
s=(root/'JARVIS_Core_LowMem_Export.py').read_text(encoding='utf-8').replace('/content/jarvis_core_lowmem_v3','/content/jarvis_core_t4_v4')
write('JARVIS_Core_T4_Export.py',s)
s=(root/'JARVIS_Core_LowMem_Launcher.py').read_text(encoding='utf-8')
s=s.replace('jarvis-core-lowmem-v3','jarvis-core-t4-v4').replace('jarvis_core_lowmem_v3','jarvis_core_t4_v4').replace('JARVIS_Core_LowMem_v3_','JARVIS_Core_T4_v4_').replace('JARVIS_Core_LowMem_Preflight.py','JARVIS_Core_T4_Preflight.py').replace('JARVIS_Core_LowMem_Phase','JARVIS_Core_T4_Phase').replace('JARVIS_Core_LowMem_Export.py','JARVIS_Core_T4_Export.py').replace('REQUEST_GPU L4','REQUEST_GPU T4').replace("'--gpu','L4'","'--gpu','T4'").replace('NF4_PREFLIGHT_OK','FP16_PREFLIGHT_OK')
write('JARVIS_Core_T4_Launcher.py',s)
print('T4_BUILD_OK',flush=True)
