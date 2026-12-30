# 1 — Configuration and resource guard. Edit only before starting a new run.
from pathlib import Path
import os, sys, shutil, subprocess, json, time, hashlib, gc, random, math, re, statistics
import torch
BASE = "Qwen/Qwen3-4B-Instruct-2507"
REVISION = "f5d253c7173262c9fbfd68aee1eda21bdc375fb5"
RUN_DIR = Path('/content/jarvis_core_t4_v4')
PHASE = 2
WIDTHS = [6656, 5376]
STEPS = [100, 200]
ACCUM = 4
LR = 3e-5
RANK = 16
TEMP = 2.0
KD_WEIGHT = 0.6
MAX_LENGTH = 256
MAX_NEW = 256
CALIBRATION_N = 64
VAL_PER_SKILL = 6
TEST_PER_SKILL = 12
CHECKPOINT_EVERY = 25
MAX_ACCURACY_DROP = 0.05
MAX_CATEGORY_DROP = 0.25
STOP_ON_REGRESSION = True
EXPORT_GGUF = False
GGUF_CASES_PER_SKILL = 2
SEED = 7403
assert len(WIDTHS) == len(STEPS) == 2 and 9728 > WIDTHS[0] > WIDTHS[1] > 0
assert all(w % 256 == 0 for w in WIDTHS) and all(s > 0 for s in STEPS)
assert torch.cuda.is_available(), 'Select a CUDA GPU runtime first.'
assert torch.cuda.get_device_capability()[0]>=7,'Need a CUDA GPU with FP16 support.'
free, total = torch.cuda.mem_get_info()
print(torch.cuda.get_device_name(0), 'free GiB:', round(free/2**30,1), 'total:',round(total/2**30,1))
assert free >= 13*2**30, 'Need at least 13 GiB free GPU memory.'
RUN_DIR.mkdir(parents=True, exist_ok=True)
min_output_gib = 30 if (RUN_DIR/'config.json').exists() else 55
assert shutil.disk_usage(RUN_DIR).free >= min_output_gib*2**30, f'Need at least {min_output_gib} GiB free output space.'
cache_root = Path(os.environ.get('HF_HOME', str(Path.home()/'.cache/huggingface')))
cache_root.mkdir(parents=True, exist_ok=True)
assert shutil.disk_usage(cache_root).free >= 10*2**30, 'Need additional cache space for original checkpoint.'
if not (RUN_DIR/'config.json').exists() and os.stat(RUN_DIR).st_dev==os.stat(cache_root).st_dev:
    assert shutil.disk_usage(RUN_DIR).free >= 65*2**30, 'Shared disk needs at least 65 GiB free.'
print('Output:', RUN_DIR)

# 2 — Install pinned training dependencies. Keep the CUDA torch provided by the runtime.
subprocess.run([sys.executable,'-m','pip','install','-q','transformers==4.55.4','peft==0.17.1','accelerate==1.10.1','safetensors>=0.4.5,<1'],check=True)
import transformers, peft, accelerate
assert transformers.__version__ == '4.55.4' and peft.__version__ == '0.17.1', 'Restart the runtime if old packages were already imported.'
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import LoraConfig, get_peft_model, PeftModel
import torch.nn as nn
import torch.nn.functional as F
from tqdm.auto import tqdm
print('Versions:',torch.__version__,transformers.__version__,peft.__version__,accelerate.__version__)

# Data generation. All templates are original; no private memory.
SKILLS=('arithmetic','algebra','python','data','logic','evidence','verification','instruction')
SYSTEM='Solve using only the supplied facts. Keep your explanation concise. End with Answer: followed by the requested value.'
def make_case(skill, rng, held):
    a,b,c,d=[rng.randint(12,150) for _ in range(4)]
    n=rng.randint(2,12); m=rng.randint(2,8); tag=rng.randint(100000,999999)
    variant=rng.randrange(2)
    if skill=='arithmetic':
        if held:
            c=min(c,a*b); q=f'Each of {a} boxes contains {b} pencils. Remove {c}, then add {d}. How many pencils remain?'; v=a*b-c+d; why=f'{a}*{b}-{c}+{d}={v}.'
        elif variant:
            q=f'Compute ({a}+{b})*{n}-{c}.'; v=(a+b)*n-c; why=f'Add first: {a+b}; multiply by {n}; subtract {c}.'
        else:
            q=f'Divide {(a+b)*n} into {n} equal groups. Add {d} to one group. What is that group size?'; v=a+b+d; why=f'Each group begins with {a+b}; add {d}.'
    elif skill=='algebra':
        if held:
            q=f'Solve {n}(x+{b})-{c}={n*(a+b)-c}. Give x.';v=a;why=f'Add {c}, divide by {n}, subtract {b}.'
        elif variant:
            q=f'Solve {n}x+{b}={n*a+b}.';v=a;why=f'Subtract {b} and divide by {n}.'
        else:
            q=f'Solve x/{n}+{b}={a+b}.';v=n*a;why=f'Subtract {b}, multiply by {n}.'
    elif skill=='python':
        if held:
            q=f'What does this Python print? xs=[{a},{b},{c},{d}]; print(sum(x for x in xs if x%2==0))';v=sum(x for x in (a,b,c,d) if x%2==0);why=f'The even values are {[x for x in (a,b,c,d) if x%2==0]}; sum them.'
        elif variant:
            q=f'Trace Python:\ns={a}\nfor i in range({n}):\n    s+=i*{m}\nWhat is s?';v=a+m*n*(n-1)//2;why=f'Add {m} times the sum of integers 0 to {n-1} to {a}.'
        else:
            q=f'Python: x=[{a},{b},{c}]; y=x[:]; y[1]={d}; print(x[1]+y[1]). What is printed?';v=b+d;why=f'The lists are separate; their index 1 values are {b} and {d}.'
    elif skill=='data':
        if held:
            q=f'Table: A has {a} successes out of {a+b}; B has {c} successes out of {c+d}. How many total failures?';v=b+d;why=f'A has {b} failures; B has {d}; add both.'
        elif variant:
            z=min(c,a+b);q=f'Counts {a} and {b} are combined, then corrected by subtracting {z}. Give the corrected count.';v=a+b-z;why=f'{a}+{b}-{z}={v}.'
        else:
            q=f'A={a}, B={b}, C={c}, D={d}. Sum A, C and D only.';v=a+c+d;why=f'Exclude B. {a}+{c}+{d}={v}.'
    elif skill=='logic':
        A,B,C,D,E=[f'F{x}' for x in rng.sample(range(100,999),5)]
        if held:
            q=f'{E} follows {C}; {B} follows {A}; {D} precedes {A}; {C} follows {B}. All five are ordered. Which is third?';v=B;why=f'The order is {D}, {A}, {B}, {C}, {E}.'
        elif variant:
            q=f'{A} precedes {B}; {B} precedes {C}; {C} precedes {D}. Which of these four is last?';v=D;why=f'The chain ends at {D}.'
        else:
            q=f'{A} precedes {B}; {C} precedes {A}; {B} precedes {D}. Which is first?';v=C;why=f'The chain starts at {C}.'
    elif skill=='evidence':
        if held:
            q=f'Record {tag}: report planned for day {a}; completion date is missing. What day was it completed? Say UNKNOWN if not stated.';v='UNKNOWN';why='A planned date is not a completion date.'
        elif variant:
            q=f'Record {tag}: draft budget {a}; approved budget {b}. What is the approved budget?';v=b;why='Use approved rather than draft amount.'
        else:
            q=f'Record {tag}: report A has {a} pages. What is its price? Say UNKNOWN if not stated.';v='UNKNOWN';why='No price is supplied.'
    elif skill=='verification':
        if held:
            q=f'A draft claims {a}*{n}+{b}={a*n+2*b}. Correct the result.';v=a*n+b;why=f'Add {b} exactly once to {a*n}.'
        elif variant:
            q=f'A draft claims sum({a},{b},{c})={a+b+c+d}. Give the correct sum.';v=a+b+c;why='Sum only the stated three numbers.'
        else:
            q=f'A draft gives ({a}+{b})*{n} as {a+b*n}. What is correct?';v=(a+b)*n;why='The parentheses are evaluated first.'
    else:
        if held:
            q=f'Record {tag}: give the smaller of {a} and {b}, not their sum.';v=min(a,b);why='Compare the two values.'
        elif variant:
            q=f'Record {tag}: give the second value in {a}, {b}, {c}.';v=b;why='Select the second item.'
        else:
            q=f'Record {tag}: count the entries {a}, {b}, {c}, {d}, rather than adding them.';v=4;why='There are four entries.'
    return q,str(v),why

def build_splits():
    rng=random.Random(SEED); seen=set(); splits={}
    for split,n in [('train',160),('validation',VAL_PER_SKILL),('test',TEST_PER_SKILL)]:
        rows=[]
        for skill in SKILLS:
            for i in range(n):
                while True:
                    q,a,why=make_case(skill,rng,split=='test')
                    if q not in seen:break
                seen.add(q)
                rows.append({'id':f'{split}-{skill}-{i:03}', 'skill':skill, 'question':q,'answer':a,'solution':why+'\nAnswer: '+a})
        rng.shuffle(rows);splits[split]=rows
    return splits
splits=build_splits()
assert len({r['question'] for rows in splits.values() for r in rows})==sum(map(len,splits.values()))
assert all(r['solution'].endswith('Answer: '+r['answer']) for rows in splits.values() for r in rows)

def extract_answer(text):
    # Only explicit final answers, no guessing from arbitrary numbers in explanations.
    text=text.strip(); hits=list(re.finditer(r'(?i)\b(?:final\s+)?answer\s*:\s*([^\n]*)',text))
    val=hits[-1][1].strip() if hits else ''
    val=val.strip(' *`$')
    if not val:
        boxes=re.findall(r'\\boxed\{([^{}]+)\}',text)
        if boxes:val=boxes[-1].strip()
        elif hits:
            tail=text[hits[-1].end():].strip(' \n*$`')
            if re.fullmatch(r'-?[\d,]+|[A-Za-z0-9_]+',tail):val=tail
        elif re.fullmatch(r'-?[\d,]+|[A-Za-z0-9_]+',text):val=text
    box=re.fullmatch(r'\\boxed\{([^{}]+)\}',val)
    if box:val=box[1]
    val=val.strip(' *`$.')
    if re.fullmatch(r'-?[\d,]+',val): return str(int(val.replace(',','')))
    units=re.fullmatch(r'(-?[\d,]+)\s+(?:pencils?|items?|units?|failures?)(?:\s+remain)?',val,re.I)
    if units:return str(int(units[1].replace(',','')))
    return val.upper()

def grade(text,expected):return extract_answer(text)==expected.upper()
assert grade('Answer: 600 pencils remain.','600')
assert grade('The result is clear. Answer: 17','17')
assert grade('### Final Answer:\n$$\\boxed{344}$$','344')
assert not grade('Answer: 17 or 19','17')
assert not grade('The steps involve 17 and 19','17')
assert grade('Answer: UNKNOWN','UNKNOWN')
print({k:len(v) for k,v in splits.items()})

# 4 — Reproducible run configuration, atomic reports, versioned output paths.
def atomic_json(path,obj):
    path=Path(path);tmp=path.with_name(path.name+'.tmp');tmp.write_text(json.dumps(obj,indent=2,ensure_ascii=False),encoding='utf-8');tmp.replace(path)
def read_json(path):return json.loads(Path(path).read_text(encoding='utf-8'))
def sha(data):return hashlib.sha256(data).hexdigest()
config=dict(base=BASE,revision=REVISION,widths=WIDTHS,steps=STEPS,accum=ACCUM,lr=LR,rank=RANK,temperature=TEMP,kd_weight=KD_WEIGHT,max_length=MAX_LENGTH,max_new=MAX_NEW,calibration_n=CALIBRATION_N,second_calibration_n=2*CALIBRATION_N,stress_version=1,teacher_precision='FP16-full-vocab-cached',student_precision='FP16',gradient_scale=16,seed=SEED,val_per_skill=VAL_PER_SKILL,test_per_skill=TEST_PER_SKILL,max_accuracy_drop=MAX_ACCURACY_DROP,max_category_drop=MAX_CATEGORY_DROP,checkpoint_every=CHECKPOINT_EVERY,gguf_cases_per_skill=GGUF_CASES_PER_SKILL,torch=str(torch.__version__),transformers=transformers.__version__,peft=peft.__version__,data_hash=sha(json.dumps(splits,sort_keys=True).encode()))
config_path=RUN_DIR/'config.json'
if config_path.exists():assert read_json(config_path)==config,'Config changed. Select a new RUN_DIR or restore original settings.'
else:atomic_json(config_path,config)
for name,rows in splits.items():
    path=RUN_DIR/f'{name}.jsonl'
    content=''.join(json.dumps(r,ensure_ascii=False)+chr(10) for r in rows)
    if path.exists():assert path.read_text(encoding='utf-8')==content
    else:path.write_text(content,encoding='utf-8')

def cleanup():gc.collect();torch.cuda.empty_cache()
def param_count(model):return sum(p.numel() for p in model.parameters())
def seed_all(seed):random.seed(seed);torch.manual_seed(seed);torch.cuda.manual_seed_all(seed)
seed_all(SEED)
TOK=AutoTokenizer.from_pretrained(BASE,revision=REVISION,trust_remote_code=False)
if TOK.pad_token_id is None:TOK.pad_token=TOK.eos_token

def load_model(source):
    opts={'revision':REVISION} if str(source)==BASE else {}
    return AutoModelForCausalLM.from_pretrained(str(source),**opts,torch_dtype=torch.float16,device_map={'':0},attn_implementation='sdpa',use_safetensors=True,trust_remote_code=False,low_cpu_mem_usage=True)

def messages(row,with_answer=False):
    m=[{'role':'system','content':SYSTEM},{'role':'user','content':row['question']}]
    if with_answer:m.append({'role':'assistant','content':row['solution']})
    return m

def encode(row):
    prefix=TOK.apply_chat_template(messages(row),tokenize=True,add_generation_prompt=True)
    full=TOK.apply_chat_template(messages(row,True),tokenize=True,add_generation_prompt=False)
    assert full[:len(prefix)]==prefix,'Unexpected chat template prefix.'
    assert len(prefix)<len(full)<=MAX_LENGTH,'Sample too long; no silent truncation.'
    return full,len(prefix)
encoded=[encode(r) for r in splits['train']]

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

print('Training encoded:',len(encoded),'max length:',max(len(x[0]) for x in encoded))
TEACHER=load_model(BASE).eval().requires_grad_(False)
assert TEACHER.config.model_type=='qwen3' and TEACHER.config.intermediate_size==9728 and TEACHER.config.num_hidden_layers==36
BASE_PARAMS=param_count(TEACHER)
print('Actual original parameters:',f'{BASE_PARAMS:,}')

def summarize(results):
    by={}
    for r in results:
        g=by.setdefault(r['skill'],{'correct':0,'total':0});g['total']+=1;g['correct']+=int(r['correct'])
    return {'correct':sum(r['correct'] for r in results),'total':len(results),'accuracy':sum(r['correct'] for r in results)/len(results),'median_seconds':statistics.median(r['seconds'] for r in results),'categories':by,'results':results}

@torch.inference_mode()
def evaluate(model,rows,path):
    path=Path(path)
    # Save every completed example; interrupted evaluation resumes at the next row.
    partial=path.with_suffix('.partial.json')
    if path.exists():
        result=read_json(path);assert [r['id'] for r in result['results']]==[r['id'] for r in rows];return result
    results=read_json(partial) if partial.exists() else []
    assert [r['id'] for r in results]==[r['id'] for r in rows[:len(results)]]
    model.eval()
    for row in tqdm(rows[len(results):],desc=path.stem):
        ids=TOK.apply_chat_template(messages(row),tokenize=True,add_generation_prompt=True,return_tensors='pt').to('cuda')
        torch.cuda.synchronize();start=time.perf_counter()
        out=model.generate(input_ids=ids,attention_mask=torch.ones_like(ids),do_sample=False,max_new_tokens=MAX_NEW,use_cache=True,pad_token_id=TOK.pad_token_id,temperature=None,top_p=None,top_k=None)
        torch.cuda.synchronize();secs=time.perf_counter()-start
        text=TOK.decode(out[0,ids.shape[1]:],skip_special_tokens=True)
        results.append({'id':row['id'],'skill':row['skill'],'expected':row['answer'],'answer':text,'correct':grade(text,row['answer']),'new_tokens':int(out.shape[1]-ids.shape[1]),'seconds':round(secs,4)})
        atomic_json(partial,results)
    report=summarize(results);atomic_json(path,report)
    print(path.name,report['correct'],'/',report['total'])
    return report

@torch.no_grad()
def calibrate(model, target, ids_path):
    if ids_path.exists():return read_json(ids_path)
    model.eval();layers=model.model.layers
    sums=[torch.zeros(l.mlp.intermediate_size,device='cuda',dtype=torch.float32) for l in layers]
    counts=[0]*len(layers);hooks=[]
    def hook(i):
        def record(module,args):
            x=args[0].detach().reshape(-1,args[0].shape[-1]).float()
            sums[i].add_(x.square().sum(0));counts[i]+=x.shape[0]
        return record
    try:
        for i,l in enumerate(layers):hooks.append(l.mlp.down_proj.register_forward_pre_hook(hook(i)))
        rng=random.Random(SEED+target)
        for row in tqdm(rng.sample(splits['train'],min(CALIBRATION_N*(2 if target==WIDTHS[1] else 1),len(splits['train']))),desc='Activation calibration'):
            ids=torch.tensor([encode(row)[0]],device='cuda')
            model(input_ids=ids,attention_mask=torch.ones_like(ids),use_cache=False,logits_to_keep=1)
    finally:
        for h in hooks:h.remove()
    selections=[]
    for i,l in enumerate(layers):
        assert counts[i]>0
        norm=l.mlp.down_proj.weight.detach().float().norm(dim=0)
        scores=(sums[i]/counts[i]).sqrt()*norm
        assert torch.isfinite(scores).all()
        selections.append(sorted(scores.topk(target).indices.cpu().tolist()))
    atomic_json(ids_path,selections);return selections

@torch.no_grad()
def slice_mlp(mlp, selection):
    # Supports both the real architecture and the toy unit test below.
    old=mlp.intermediate_size;idx=torch.tensor(selection,device=mlp.gate_proj.weight.device,dtype=torch.long)
    assert 0<len(selection)<old and len(set(selection))==len(selection) and min(selection)>=0 and max(selection)<old
    for name,axis in [('gate_proj',0),('up_proj',0),('down_proj',1)]:
        linear=getattr(mlp,name);assert linear.bias is None
        w=linear.weight.detach().index_select(axis,idx).contiguous()
        new=nn.Linear(w.shape[1],w.shape[0],bias=False,device='meta',dtype=w.dtype)
        new.weight=nn.Parameter(w,requires_grad=False)
        setattr(mlp,name,new)
    mlp.intermediate_size=len(selection)

def prune(model,target,selections):
    before=param_count(model);old=model.config.intermediate_size
    assert len(selections)==len(model.model.layers)
    for layer,indices in zip(model.model.layers,selections):
        assert len(indices)==target;slice_mlp(layer.mlp,indices)
    model.config.intermediate_size=target
    for layer in model.model.layers:
        assert layer.mlp.gate_proj.out_features==target and layer.mlp.up_proj.out_features==target and layer.mlp.down_proj.in_features==target
    after=param_count(model)
    expected=len(model.model.layers)*3*model.config.hidden_size*(old-target)
    assert before-after==expected,(before,after,expected)
    print(f'Width {old} -> {target}; {before:,} -> {after:,} parameters')
    return after

def kd_loss(s,t,labels,temperature=TEMP,mix=KD_WEIGHT):
    s=s.float();t=t.detach().float()
    ce=F.cross_entropy(s,labels)
    kld=F.kl_div(F.log_softmax(s/temperature,dim=-1),F.softmax(t/temperature,dim=-1),reduction='batchmean')*temperature**2
    return (1-mix)*ce+mix*kld,ce,kld

def save_checkpoint(model,opt,step,folder,history):
    dest=folder/f'checkpoint-{step:05d}'
    tmp=folder/f'.partial-{step:05d}-{time.time_ns()}'
    tmp.mkdir();model.save_pretrained(tmp/'adapter',safe_serialization=True)
    torch.save(opt.state_dict(),tmp/'optimizer.pt')
    atomic_json(tmp/'state.json',{'step':step,'history':history})
    assert not dest.exists();tmp.rename(dest)

def latest_checkpoint(folder):
    paths=[p for p in folder.glob('checkpoint-*') if p.is_dir() and (p/'state.json').exists() and (p/'adapter'/'adapter_model.safetensors').exists() and (p/'optimizer.pt').exists()]
    return max(paths,key=lambda p:int(p.name.split('-')[-1])) if paths else None

def recover(student,steps,stage_dir,cycle):
    folder=stage_dir/'checkpoints';folder.mkdir(exist_ok=True)
    checkpoint=latest_checkpoint(folder)
    student.requires_grad_(False)
    if checkpoint:
        model=PeftModel.from_pretrained(student,checkpoint/'adapter',is_trainable=True)
        state=read_json(checkpoint/'state.json');start=state['step'];history=state['history'];assert start<=steps
        print('Resuming cycle',cycle,'at optimizer step',start)
    else:
        seed_all(SEED+cycle)
        model=get_peft_model(student,LoraConfig(r=RANK,lora_alpha=2*RANK,lora_dropout=0.0,bias='none',target_modules=['q_proj','k_proj','v_proj','o_proj','gate_proj','up_proj','down_proj'],task_type='CAUSAL_LM'))
        start=0;history=[]
    trainable=[p for p in model.parameters() if p.requires_grad]
    assert trainable and all(p.dtype==torch.float32 and torch.isfinite(p).all() for p in trainable)
    # FP32 adapters + FP16 base, no base optimizer states.
    opt=torch.optim.AdamW(trainable,lr=LR,weight_decay=0.01)
    if checkpoint:opt.load_state_dict(torch.load(checkpoint/'optimizer.pt',map_location='cpu',weights_only=True))
    model.config.use_cache=False;model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={'use_reentrant':False});model.train()
    for step in tqdm(range(start,steps),desc=f'Cycle {cycle} KD'):
        opt.zero_grad(set_to_none=True)
        vals=[]
        lr=LR*min(1,(step+1)/max(1,min(10,steps//10)))*(0.1+0.9*(1+math.cos(math.pi*step/max(1,steps-1)))/2)
        for pg in opt.param_groups:pg['lr']=lr
        for micro in range(ACCUM):
            idx=sample_index(cycle,step,micro)
            full,prefix=encoded[idx]
            ids=torch.tensor([full],device='cuda',dtype=torch.long)
            positions=torch.arange(prefix-1,len(full)-1,device='cuda')
            labels=ids[0,prefix:];assert positions.numel()==labels.numel()
            kw=dict(input_ids=ids,attention_mask=torch.ones_like(ids),use_cache=False,logits_to_keep=positions)
            from safetensors.torch import load_file
            t=load_file(str(RUN_DIR/f'teacher_logits_cycle_{cycle}'/f'{idx:05d}.safetensors'),device='cpu')['logits'].to('cuda')
            s=model(**kw).logits[0]
            assert s.shape==t.shape and s.shape[0]==labels.numel()
            loss,ce,kl=kd_loss(s,t,labels)
            if not torch.isfinite(loss):raise FloatingPointError('Non-finite loss; original model/checkpoint preserved.')
            (loss*16/ACCUM).backward();vals.append([float(loss.detach()),float(ce.detach()),float(kl.detach())]);del s,t,loss,ce,kl
            if step==start and micro==0:
                print('FIRST_BACKWARD_OK','free GiB',round(torch.cuda.mem_get_info()[0]/2**30,2),flush=True)
        for param in trainable:
            if param.grad is not None:param.grad.div_(16)
        grad=torch.nn.utils.clip_grad_norm_(trainable,1.0,error_if_nonfinite=True)
        assert torch.isfinite(grad) and float(grad)>0,'Nonfinite or zero gradient.'
        opt.step()
        avg=[sum(v[i] for v in vals)/len(vals) for i in range(3)]
        history.append({'step':step+1,'loss':avg[0],'ce':avg[1],'kl':avg[2],'lr':lr,'grad_norm':float(grad)})
        if (step+1)%10==0:print('Step',step+1,'loss',round(avg[0],4),'CE',round(avg[1],4),'KL',round(avg[2],4))
        if (step+1)%CHECKPOINT_EVERY==0 or step+1==steps:save_checkpoint(model,opt,step+1,folder,history)
    atomic_json(stage_dir/'training_history.json',history)
    del opt,trainable
    model.gradient_checkpointing_disable();model.eval()
    merged=model.merge_and_unload(safe_merge=True)
    merged.config.use_cache=True;merged.tie_weights();merged.eval()
    return merged

# Local functional smoke checks before the expensive cycles.
class ToyMLP(nn.Module):
    def __init__(self):
        super().__init__();self.intermediate_size=8
        self.gate_proj=nn.Linear(4,8,bias=False);self.up_proj=nn.Linear(4,8,bias=False);self.down_proj=nn.Linear(8,4,bias=False)
    def forward(self,x):return self.down_proj(F.silu(self.gate_proj(x))*self.up_proj(x))
toy=ToyMLP(); x=torch.randn(2,4);keep=[0,2,5,7]
with torch.no_grad():
    original=toy.down_proj.weight[:,keep] @ (F.silu(toy.gate_proj(x)[:,keep])*toy.up_proj(x)[:,keep]).T
slice_mlp(toy,keep);assert param_count(toy)==48 and torch.allclose(toy(x).T,original,atol=1e-6)
a=torch.randn(3,11,requires_grad=True);b=torch.randn(3,11);loss,ce,kl=kd_loss(a,b,torch.tensor([1,2,3]));loss.backward();assert torch.isfinite(a.grad).all() and kl>=-1e-6
print('Toy structured-slice and distillation gradient checks passed.')

def quality_gate(candidate,reference):
    drops={k:reference['categories'][k]['correct']/reference['categories'][k]['total']-candidate['categories'][k]['correct']/candidate['categories'][k]['total'] for k in reference['categories']}
    overall=reference['accuracy']-candidate['accuracy']
    return {'passed':overall<=MAX_ACCURACY_DROP+1e-9 and all(d<=MAX_CATEGORY_DROP+1e-9 for d in drops.values()),'overall_drop':overall,'category_drops':drops}

def save_dense(model,path):
    if path.exists():raise FileExistsError(path)
    tmp=path.with_name(path.name+'.partial-'+str(time.time_ns()));tmp.mkdir()
    model.save_pretrained(tmp,safe_serialization=True,max_shard_size='2GB');TOK.save_pretrained(tmp)
    # Retain upstream license alongside the candidate; no publication.
    from huggingface_hub import hf_hub_download
    shutil.copy2(hf_hub_download(BASE,'LICENSE',revision=REVISION),tmp/'LICENSE')
    tmp.rename(path)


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

baseline=evaluate(TEACHER,splits['validation'],RUN_DIR/'original_validation.json')
final_rows=splits['test']
original_final=evaluate(TEACHER,final_rows,RUN_DIR/'original_heldout.json')
original_stress=evaluate(TEACHER,stress_rows,RUN_DIR/'original_stress.json')
if PHASE==2:assert (RUN_DIR/'cycle_1'/'completed.json').exists(),'Phase 1 must be complete first.'
cache_teacher_logits(TEACHER,PHASE)
del TEACHER;cleanup()
parent=BASE;previous=baseline;stages=[]
for cycle,(width,steps) in enumerate(zip(WIDTHS[:PHASE],STEPS[:PHASE]),1):
    stage_dir=RUN_DIR/f'cycle_{cycle}';stage_dir.mkdir(exist_ok=True)
    model_path=stage_dir/'recovered_fp16';done_path=stage_dir/'completed.json'
    if done_path.exists():
        summary=read_json(done_path);assert model_path.is_dir();post=read_json(stage_dir/'recovered_validation.json')
    else:
        if not model_path.exists():
            student=load_model(parent)
            assert student.config.intermediate_size==(9728 if cycle==1 else WIDTHS[cycle-2])
            selections=calibrate(student,width,stage_dir/'selected_channels.json')
            count=prune(student,width,selections)
            before=evaluate(student,splits['validation'],stage_dir/'pruned_validation.json')
            torch.cuda.reset_peak_memory_stats()
            student=recover(student,steps,stage_dir,cycle)
            print('TRAINING_PEAK_ALLOCATED_GIB',round(torch.cuda.max_memory_allocated()/2**30,3),flush=True)
            cleanup()
            assert param_count(student)==count and student.config.intermediate_size==width
            save_dense(student,model_path);del student;cleanup()
        student=load_model(model_path)
        count=param_count(student);assert student.config.intermediate_size==width
        post=evaluate(student,splits['validation'],stage_dir/'recovered_validation.json')
        before=read_json(stage_dir/'pruned_validation.json')
        g0=quality_gate(post,baseline);g1=quality_gate(post,previous)
        summary={'cycle':cycle,'width':width,'parameters':count,'reduction_from_original':1-count/BASE_PARAMS,'pruned_accuracy':before['accuracy'],'recovered_accuracy':post['accuracy'],'gate_vs_original':g0,'gate_vs_parent':g1,'passed':g0['passed'] and g1['passed'],'model_path':str(model_path)}
        atomic_json(done_path,summary);del student;cleanup()
    stages.append(summary);parent=model_path;previous=post
    print(json.dumps(summary,indent=2))
    if not summary['passed'] and STOP_ON_REGRESSION: print('Quality gate failed; stopping as configured.');break
atomic_json(RUN_DIR/'stage_summary.json',stages)

final_reports=[]
for stage in stages:
    model=load_model(stage['model_path']);sd=RUN_DIR/f"cycle_{stage['cycle']}"
    report=evaluate(model,final_rows,sd/'recovered_heldout.json')
    stress_report=evaluate(model,stress_rows,sd/'recovered_stress.json');del model;cleanup()
    stress_gate=quality_gate(stress_report,original_stress)
    gate=quality_gate(report,original_final)
    final_reports.append({'cycle':stage['cycle'],'parameters':stage['parameters'],'accuracy':report['accuracy'],'median_seconds':report['median_seconds'],'development_gate':stage['passed'],'heldout_gate':gate,'stress_accuracy':stress_report['accuracy'],'stress_gate':stress_gate,'eligible_for_further_testing':stage['passed'] and gate['passed'] and stress_gate['passed']})
atomic_json(RUN_DIR/'final_comparison.json',{'original':{'parameters':BASE_PARAMS,'accuracy':original_final['accuracy'],'median_seconds':original_final['median_seconds'],'stress_accuracy':original_stress['accuracy']},'candidates':final_reports})
print(json.dumps(read_json(RUN_DIR/'final_comparison.json'),indent=2))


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
files += [p for p in (cp/'adapter').rglob('*') if p.is_file()]+[cp/'state.json',sd/'recovered_fp16'/'LICENSE']
with zipfile.ZipFile(recovery,'w',compression=zipfile.ZIP_STORED,allowZip64=True) as z:
    for p in files:z.write(p,p.relative_to(RUN_DIR))
    z.writestr('RECOVERY_README.txt','Restore the original revision, apply cycle 1 selected_channels.json and adapter; merge in FP16, then apply cycle 2 selection and adapter if desired. Keep both archives for cycle 2. Completed-stage reconstruction only; optimizer checkpoints remain ephemeral until explicitly backed up. No production deployment.')
make_transfer(recovery,recovery.name)
print('PHASE_COMPLETE',PHASE,'ACTUAL_CYCLE',current['cycle'],'PASS',final_reports[-1]['eligible_for_further_testing'],flush=True)
