from pathlib import Path
import sys, subprocess, os, hashlib, json, shutil, torch
run=Path('/content/jarvis_core_t4_v4')
assert torch.cuda.is_available() and torch.cuda.get_device_capability()[0]>=7
free,total=torch.cuda.mem_get_info()
assert free>=13*2**30 and shutil.disk_usage('/content').free>=65*2**30
print('GPU_PREFLIGHT_OK',torch.cuda.get_device_name(0),round(free/2**30,2),flush=True)
x=torch.randn(32,128,device='cuda',dtype=torch.float16,requires_grad=True)
w=torch.randn(128,128,device='cuda',dtype=torch.float16)
y=x@w
y.float().square().mean().backward()
assert torch.isfinite(y).all() and torch.isfinite(x.grad).all()
del x,w,y
torch.cuda.empty_cache()
print('FP16_PREFLIGHT_OK',flush=True)
run.mkdir(exist_ok=True)
probe=run/'transfer_probe.bin'
probe.write_bytes(os.urandom(16*1024*1024))
print('TRANSFER_PROBE_SHA256',hashlib.sha256(probe.read_bytes()).hexdigest(),flush=True)
# Converter preflight deliberately uses virtualenv, which supplies pip without the system ensurepip module.
try:
    tag='v1.1.0'; expected='171527522610996f5f0acf12334e185156ca8f44'
    repo=Path('/content/jarvis_llama_cpp_'+tag.replace('.','_'))
    env=Path('/content/jarvis_gguf_converter_'+tag.replace('.','_'))
    if not repo.exists():
        subprocess.run(['git','clone','--depth','1','--branch',tag,'https://github.com/ggml-org/llama.cpp.git',str(repo)],check=True)
    assert subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()==expected
    if not (env/'bin/python').exists():
        subprocess.run([sys.executable,'-m','pip','install','-q','virtualenv>=20.26,<21'],check=True)
        subprocess.run([sys.executable,'-m','virtualenv','--no-periodic-update','--system-site-packages',str(env)],check=True)
    py=env/'bin/python'
    req=repo/'requirements'/'requirements-convert_hf_to_gguf.txt'
    assert (repo/'convert_hf_to_gguf.py').is_file()
    if req.exists():
        subprocess.run([str(py),'-m','pip','install','-q','-r',str(req)],check=True)
    else:
        subprocess.run([str(py),'-m','pip','install','-q','-e',str(repo/'gguf-py'),'sentencepiece','protobuf','numpy','safetensors','transformers','tqdm'],check=True)
    subprocess.run([str(py),str(repo/'convert_hf_to_gguf.py'),'--help'],stdout=subprocess.DEVNULL,check=True)
    subprocess.run(['cmake','--version'],check=True)
    print('CONVERTER_PREFLIGHT_OK',flush=True)
except Exception as e:
    print('CONVERTER_PREFLIGHT_FAILED',type(e).__name__,str(e)[:350],flush=True)
print('PREFLIGHT_COMPLETE',flush=True)
