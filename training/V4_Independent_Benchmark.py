"""JARVIS Benchmark Lab: evaluation-only, no training, no API keys.
Local: python3 V4_Independent_Benchmark.py check
Local: python3 V4_Independent_Benchmark.py launch (existing named T4)
Remote modes are invoked by the launcher, not by the user.
"""
from pathlib import Path
import argparse, gc, hashlib, importlib.metadata, json, re, subprocess, sys, time, zipfile
BASE='Qwen/Qwen2.5-1.5B-Instruct'
REV='989aa7980e4cf806f80c7fef2b1adb7bc71aa306'
VERSION='0.4.9.1'
SEEDS={'random_seed':741201,'numpy_random_seed':741202,'torch_random_seed':741203,'fewshot_random_seed':741204}
MODELS={'warmup':'912e7026c0df3b01d2cf30dec05f8d519a5ad7b540ec98c81301585784fcabf6','pilot':'136247bbbef7bef43387f06efa3fd12c1b7ae16ca2812b7d69892cc35340b492'}
TASKS=['ifeval','gsm8k','arc_challenge','hellaswag']
LIMIT=64
ROOT=Path('/content/jarvis_benchmark_v4')
DOWNLOADS=Path('/mnt/c/Users/GOD/Downloads')
SESSION='jarvis-benchmark-v4'
def sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def write(p,obj):
    tmp=p.with_suffix(p.suffix+'.tmp')
    tmp.write_text(json.dumps(obj,indent=2,default=str,ensure_ascii=False),encoding='utf-8');tmp.replace(p)
def verified(p,h):
    assert p.is_file() and sha(p)==h, f'Checkpoint integrity failure: {p}'
    with zipfile.ZipFile(p) as z:
        assert z.testzip() is None
        assert 'adapter/adapter_model.safetensors' in z.namelist()
        m=json.loads(z.read('manifest.json'));r=json.loads(z.read('report.json'))
        assert m['base']==BASE and m['revision']==REV
        assert m['code_sha']=='a32cd4721e3ab73aa5d6b0677b534670b41b8b02dedc9ad9fbc5923d531d7e5d'
    return r,m
def check():
    for name,h in MODELS.items():
        r,m=verified(DOWNLOADS/f'jarvis_v4_{name}.zip',h)
        print('CHECKPOINT_VERIFIED',name,r['after']['accuracy'],flush=True)
    print('CPU_PREFLIGHT_PASS: both checkpoint hashes, CRCs, model revisions and manifests verified',flush=True)
def install():
    import torch
    assert torch.cuda.is_available() and torch.cuda.mem_get_info()[0]>=10*2**30
    assert not ROOT.exists(), 'Evaluation directory already exists; inspect first'
    ROOT.mkdir()
    subprocess.run([sys.executable,'-m','pip','install','-q',f'lm_eval[hf]=={VERSION}','transformers==4.55.4','peft==0.17.1','accelerate==1.10.1'],check=True,timeout=600)
    write(ROOT/'protocol.json',{'harness':VERSION,'base':BASE,'revision':REV,'adapter_zip_sha256':MODELS,'tasks':TASKS,'limit_per_task':LIMIT,'fewshot':'task defaults','chat_template':True,'seeds':SEEDS,'mode':'sampled screening; not official leaderboard scores','source_sha256':sha(Path(__file__))})
    subprocess.run([sys.executable,'-m','pip','freeze'],stdout=(ROOT/'pip-freeze.txt').open('w'),check=True)
    print('BENCHMARK_SETUP_COMPLETE',flush=True)
def evaluate(name):
    assert name in MODELS and ROOT.is_dir()
    protocol=json.loads((ROOT/'protocol.json').read_text())
    assert protocol['source_sha256']==sha(Path(__file__))
    assert importlib.metadata.version('lm_eval')==VERSION
    assert importlib.metadata.version('transformers')=='4.55.4'
    assert importlib.metadata.version('peft')=='0.17.1'
    source=Path('/content')/f'jarvis_v4_{name}.zip'
    verified(source,MODELS[name])
    adapter=ROOT/name/'adapter'
    assert not adapter.parent.exists(),'Model evaluation already started; preserve evidence'
    adapter.mkdir(parents=True)
    with zipfile.ZipFile(source) as z:
        for f in ['adapter_config.json','adapter_model.safetensors']:
            (adapter/f).write_bytes(z.read('adapter/'+f))
    import torch
    from lm_eval import evaluator
    from lm_eval.models.huggingface import HFLM
    assert torch.cuda.is_available()
    gc.collect();torch.cuda.empty_cache()
    lm=HFLM(pretrained=BASE,revision=REV,peft=str(adapter),dtype='float16',device='cuda:0',batch_size=4,trust_remote_code=False,max_length=4096)
    assert not lm.model.training or lm.model.eval() is not None
    lm.model.eval()
    for task in TASKS:
        print('EVALUATING',name,task,flush=True);t=time.monotonic()
        result=evaluator.simple_evaluate(model=lm,tasks=[task],limit=LIMIT,apply_chat_template=True,log_samples=True,bootstrap_iters=1000,**SEEDS)
        assert result and result.get('results') and result.get('samples'), 'Harness returned no results/samples'
        result['wall_seconds']=time.monotonic()-t
        result['model_label']=name
        write(ROOT/name/f'{task}.json',result)
        print('TASK_COMPLETE',name,task,json.dumps(result['results'],default=str),flush=True)
    del lm
    gc.collect();torch.cuda.empty_cache()
    print('MODEL_EVAL_COMPLETE',name,flush=True)
def summarize():
    rows=[]
    for task in TASKS:
        a,b=[json.loads((ROOT/name/f'{task}.json').read_text()) for name in MODELS]
        assert a['results'].keys()==b['results'].keys()
        assert a.get('configs')==b.get('configs'),'Different task configs'
        for sub in a['samples']:
            def fingerprint(s):
                return [(x['doc_id'],x.get('doc_hash'),x.get('prompt_hash'),x.get('target_hash')) for x in s]
            assert fingerprint(a['samples'][sub])==fingerprint(b['samples'][sub]),'Sample or prompt mismatch'
            assert all(x.get('doc_hash') for x in a['samples'][sub]), 'Missing sample identity'
        rows.append({'task':task,'warmup':a['results'],'pilot':b['results'],'warmup_seconds':a['wall_seconds'],'pilot_seconds':b['wall_seconds'],'sample_identity_verified':True})
    write(ROOT/'summary.json',{'results':rows,'limitations':'64-item screening per task; no official full leaderboard comparison. Same model base, prompts and tasks. Public pretraining contamination cannot be excluded. No training on results. Frontier scores must use matching full evaluation protocols.'})
    z=ROOT/'jarvis_v4_independent_benchmark.zip'
    with zipfile.ZipFile(z,'x',zipfile.ZIP_DEFLATED) as f:
        for p in ROOT.rglob('*'):
            if p.is_file() and p.suffix in ('.json','.txt') and 'adapter' not in p.parts:f.write(p,p.relative_to(ROOT))
        f.write(Path(__file__),'V4_Independent_Benchmark.py')
    with zipfile.ZipFile(z) as f:assert f.testzip() is None
    print('BENCHMARK_ARCHIVE',z,sha(z),flush=True)
def launch():
    check()
    here=Path(__file__).resolve().parent
    cli=str(Path.home()/'.local/bin/colab')
    log=here/'V4_Independent_Benchmark.log'
    dest=DOWNLOADS/'jarvis_v4_independent_benchmark.zip'
    assert not dest.exists(),'Existing benchmark archive: preserve it'
    def run(args,timeout=900,stdin=None):
        # Retain all output in local logfile; no credentials are requested.
        import threading
        out=[]
        with log.open('a',encoding='utf-8') as f:
            p=subprocess.Popen(args,stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,errors='replace')
            def collect():
                for line in p.stdout:
                    line=re.sub(r'https://accounts\.google\.com/\S+','[authorization URL omitted]',line)
                    out.append(line);print(line,end='',flush=True);f.write(line);f.flush()
            t=threading.Thread(target=collect,daemon=True);t.start()
            if stdin is not None:
                try:p.stdin.write(stdin);p.stdin.close()
                except BrokenPipeError:pass
            try:rc=p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                p.kill();p.wait();t.join(10);raise RuntimeError('Command timed out: inspect session before retrying')
            t.join(15)
        assert rc==0,f'Command failed ({rc}); see {log}'
        return ''.join(out)
    status=run([cli,'status','-s',SESSION],60)
    assert 'Status: IDLE' in status and 'Hardware: T4' in status,'Existing idle benchmark T4 required'
    rid=re.search(r'\['+SESSION+r'\]\s+(\S+)',status).group(1)
    def same():
        s=run([cli,'status','-s',SESSION],60);assert rid in s and 'Status: IDLE' in s
    for name,h in MODELS.items():
        run([sys.executable,str(here/'colab_transfer.py'),'upload','--session',SESSION,'--local',str(DOWNLOADS/f'jarvis_v4_{name}.zip'),'--remote',f'/content/jarvis_v4_{name}.zip','--sha256',h],1800)
    same()
    run([cli,'upload','-s',SESSION,str(Path(__file__)),'/content/V4_Independent_Benchmark.py'],180)
    def remote(args,marker,timeout=1800):
        argv=['/content/V4_Independent_Benchmark.py']+args
        code='import runpy,sys; sys.argv='+repr(argv)+'; runpy.run_path(sys.argv[0],run_name="__main__")\n'
        out=run([cli,'exec','-s',SESSION,'--timeout',str(timeout)],timeout+60,stdin=code)
        assert marker in out,'Missing completion marker; inspect before retry'
        return out
    remote(['install'],'BENCHMARK_SETUP_COMPLETE',900)
    for name in MODELS:
        remote(['evaluate',name],'MODEL_EVAL_COMPLETE '+name,1800)
    out=remote(['summarize'],'BENCHMARK_ARCHIVE',300)
    match=re.findall(r'BENCHMARK_ARCHIVE\s+(/content/jarvis_benchmark_v4/jarvis_v4_independent_benchmark\.zip)\s+([a-f0-9]{64})',out)
    assert len(match)==1
    path,h=match[0];same()
    run([sys.executable,str(here/'colab_transfer.py'),'download','--session',SESSION,'--local',str(dest),'--remote',path,'--sha256',h],1800)
    assert sha(dest)==h
    with zipfile.ZipFile(dest) as f:assert f.testzip() is None;print(f.read('summary.json').decode(),flush=True)
    print('LOCAL_BENCHMARK_VERIFIED',dest,h,flush=True)
    same()
    run([cli,'stop','-s',SESSION],120)
    assert rid not in run([cli,'sessions'],60)
    print('BENCHMARK_COMPLETE_GPU_RELEASED',flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument('action',choices=['check','launch','install','evaluate','summarize']);p.add_argument('name',nargs='?');a=p.parse_args()
    if a.action=='evaluate':evaluate(a.name)
    else:globals()[a.action]()
if __name__=='__main__':main()
