from pathlib import Path
import sys, subprocess, os, hashlib, json, shutil, torch
run=Path('/content/jarvis_core_lowmem_v3')
assert torch.cuda.is_available() and torch.cuda.is_bf16_supported()
free,total=torch.cuda.mem_get_info()
assert free>=20*2**30 and shutil.disk_usage('/content').free>=50*2**30
print('GPU_PREFLIGHT_OK',torch.cuda.get_device_name(0),round(free/2**30,2),flush=True)
subprocess.run([sys.executable,'-m','pip','install','-q','bitsandbytes==0.49.0'],check=True)
import bitsandbytes as bnb
layer=bnb.nn.Linear4bit(128,128,bias=False,compute_dtype=torch.bfloat16,quant_type='nf4',compress_statistics=True).to('cuda')
with torch.inference_mode(): y=layer(torch.randn(2,128,device='cuda',dtype=torch.bfloat16))
assert torch.isfinite(y).all() and y.shape==(2,128)
del y,layer
torch.cuda.empty_cache()
print('NF4_PREFLIGHT_OK',bnb.__version__,flush=True)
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
