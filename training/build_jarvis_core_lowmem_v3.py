from pathlib import Path
root=Path(__file__).resolve().parent
def rep(s,a,b):
    assert s.count(a)==1,a[:140]
    return s.replace(a,b,1)
def write(name,s):
    p=root/name;compile(s,str(p),'exec')
    if p.exists():assert p.read_text(encoding='utf-8')==s,str(p)
    else:
        with p.open('x',encoding='utf-8',newline='\n') as f:f.write(s)
    print('COMPILED',p.name,flush=True)
for phase in (1,2):
    s=(root/f'JARVIS_Core_Gradual_Phase{phase}.py').read_text(encoding='utf-8')
    s=s.replace('/content/jarvis_core_gradual_v2','/content/jarvis_core_lowmem_v3')
    s=rep(s,"assert free >= 28*2**30, 'Less than 28 GiB free VRAM. Use a larger GPU; no CPU training fallback.'","assert free >= 20*2**30, 'Need at least 20 GiB free BF16 VRAM for this experiment.'")
    s=rep(s,"'safetensors>=0.4.5,<1'],check=True)","'safetensors>=0.4.5,<1','bitsandbytes==0.49.0'],check=True)")
    s=rep(s,"from transformers import AutoModelForCausalLM, AutoTokenizer","from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig\nimport bitsandbytes as bnb")
    s=rep(s,"stress_version=1,seed=SEED","stress_version=1,teacher_precision='NF4-double-quant-BF16-compute',bitsandbytes=bnb.__version__,seed=SEED")
    s=rep(s,"def messages(row,with_answer=False):",'''def load_quantized_teacher():
    opts=BitsAndBytesConfig(load_in_4bit=True,bnb_4bit_quant_type='nf4',bnb_4bit_use_double_quant=True,bnb_4bit_compute_dtype=torch.bfloat16)
    m=AutoModelForCausalLM.from_pretrained(BASE,revision=REVISION,quantization_config=opts,torch_dtype=torch.bfloat16,device_map={'':0},attn_implementation='sdpa',use_safetensors=True,trust_remote_code=False,low_cpu_mem_usage=True)
    assert getattr(m,'is_loaded_in_4bit',False)
    m.eval().requires_grad_(False)
    ids=torch.tensor([encode(splits['train'][0])[0]],device='cuda')
    with torch.inference_mode(): logits=m(input_ids=ids,attention_mask=torch.ones_like(ids),use_cache=False,logits_to_keep=1).logits
    assert torch.isfinite(logits).all()
    print('QUANT_TEACHER_OK',round(torch.cuda.mem_get_info()[0]/2**30,2),'GiB free',flush=True)
    return m

def messages(row,with_answer=False):''')
    s=rep(s,"baseline=evaluate(TEACHER,splits['validation'],RUN_DIR/'original_validation.json')","baseline=evaluate(TEACHER,splits['validation'],RUN_DIR/'original_validation.json')\nfinal_rows=splits['test']\noriginal_final=evaluate(TEACHER,final_rows,RUN_DIR/'original_heldout.json')\noriginal_stress=evaluate(TEACHER,stress_rows,RUN_DIR/'original_stress.json')\ndel TEACHER;cleanup()")
    s=rep(s,"student=recover(student,steps,stage_dir,cycle)","TEACHER=load_quantized_teacher()\n            torch.cuda.reset_peak_memory_stats()\n            student=recover(student,steps,stage_dir,cycle)\n            print('TRAINING_PEAK_ALLOCATED_GIB',round(torch.cuda.max_memory_allocated()/2**30,3),flush=True)\n            del TEACHER;cleanup()")
    s=rep(s,"final_rows=splits['test']\noriginal_final=evaluate(TEACHER,final_rows,RUN_DIR/'original_heldout.json')\noriginal_stress=evaluate(TEACHER,stress_rows,RUN_DIR/'original_stress.json')\ndel TEACHER;cleanup()\nfinal_reports=[]","final_reports=[]")
    # Keep the baseline in BF16; only training teacher is quantized.
    s=rep(s,"(loss/ACCUM).backward();vals.append([float(loss.detach()),float(ce.detach()),float(kl.detach())]);del s,t,loss,ce,kl","(loss/ACCUM).backward();vals.append([float(loss.detach()),float(ce.detach()),float(kl.detach())]);del s,t,loss,ce,kl\n            if step==start and micro==0:\n                print('FIRST_BACKWARD_OK','free GiB',round(torch.cuda.mem_get_info()[0]/2**30,2),flush=True)")
    write(f'JARVIS_Core_LowMem_Phase{phase}.py',s)
s=(root/'JARVIS_Core_Gradual_Preflight.py').read_text(encoding='utf-8').replace('/content/jarvis_core_gradual_v2','/content/jarvis_core_lowmem_v3')
s=rep(s,'free>=28*2**30','free>=20*2**30')
s=rep(s,"run.mkdir(exist_ok=True)","""subprocess.run([sys.executable,'-m','pip','install','-q','bitsandbytes==0.49.0'],check=True)
import bitsandbytes as bnb
layer=bnb.nn.Linear4bit(128,128,bias=False,compute_dtype=torch.bfloat16,quant_type='nf4',compress_statistics=True).to('cuda')
with torch.inference_mode(): y=layer(torch.randn(2,128,device='cuda',dtype=torch.bfloat16))
assert torch.isfinite(y).all() and y.shape==(2,128)
del y,layer
torch.cuda.empty_cache()
print('NF4_PREFLIGHT_OK',bnb.__version__,flush=True)
run.mkdir(exist_ok=True)""")
write('JARVIS_Core_LowMem_Preflight.py',s)
s=(root/'JARVIS_Core_Gradual_Export.py').read_text(encoding='utf-8').replace('/content/jarvis_core_gradual_v2','/content/jarvis_core_lowmem_v3')
write('JARVIS_Core_LowMem_Export.py',s)
s=(root/'JARVIS_Core_Gradual_Launcher.py').read_text(encoding='utf-8')
s=s.replace('jarvis-core-gradual-v2','jarvis-core-lowmem-v3').replace('jarvis_core_gradual_v2','jarvis_core_lowmem_v3').replace('JARVIS_Core_Gradual_v2_','JARVIS_Core_LowMem_v3_').replace('JARVIS_Core_Gradual_Preflight.py','JARVIS_Core_LowMem_Preflight.py').replace('JARVIS_Core_Gradual_Phase','JARVIS_Core_LowMem_Phase').replace('JARVIS_Core_Gradual_Export.py','JARVIS_Core_LowMem_Export.py')
s=rep(s,"    r=call(['new','-s',session,'--gpu','A100'],timeout=180)\n    assert r.returncode==0 and 'Session READY' in r.stdout,'Allocation did not confirm readiness; do not retry automatically.'","""    sessions=call(['sessions'],timeout=90)
    assert sessions.returncode==0 and 'No active sessions found on server.' in sessions.stdout,'Existing session or unclear session status.'
    emit('REQUEST_GPU L4')
    r=call(['new','-s',session,'--gpu','L4'],timeout=300)
    assert r.returncode==0 and 'Session READY' in r.stdout,'Allocation did not confirm readiness; no overlapping retry.'""")
s=rep(s,"assert 'GPU_PREFLIGHT_OK' in result and 'PREFLIGHT_COMPLETE' in result","assert 'GPU_PREFLIGHT_OK' in result and 'NF4_PREFLIGHT_OK' in result and 'PREFLIGHT_COMPLETE' in result")
s=rep(s,"result=exec_script(f'JARVIS_Core_LowMem_Phase{phase}.py')","result=exec_script(f'JARVIS_Core_LowMem_Phase{phase}.py',limit=180*60)")
write('JARVIS_Core_LowMem_Launcher.py',s)
print('LOWMEM_BUILD_OK',flush=True)
