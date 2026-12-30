# 1 — Configuration and resource guard. Edit only before starting a new run.
from pathlib import Path
import os, sys, shutil, subprocess, json, time, hashlib, gc, random, math, re, statistics
import torch
BASE = "Qwen/Qwen3-4B-Instruct-2507"
REVISION = "f5d253c7173262c9fbfd68aee1eda21bdc375fb5"
RUN_DIR = Path('/content/jarvis_core_two_cycle')
WIDTHS = [6656, 3584]
STEPS = [100, 100]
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
STOP_ON_REGRESSION = False
EXPORT_GGUF = True
GGUF_CASES_PER_SKILL = 2
SEED = 7403
assert len(WIDTHS) == len(STEPS) == 2 and 9728 > WIDTHS[0] > WIDTHS[1] > 0
assert all(w % 256 == 0 for w in WIDTHS) and all(s > 0 for s in STEPS)
assert torch.cuda.is_available(), 'Select a CUDA GPU runtime first.'
assert torch.cuda.is_bf16_supported(), 'This notebook needs BF16 CUDA support (e.g. A100).'
free, total = torch.cuda.mem_get_info()
print(torch.cuda.get_device_name(0), 'free GiB:', round(free/2**30,1), 'total:',round(total/2**30,1))
assert free >= 28*2**30, 'Less than 28 GiB free VRAM. Use a larger GPU; no CPU training fallback.'
RUN_DIR.mkdir(parents=True, exist_ok=True)
min_output_gib = 12 if (RUN_DIR/'config.json').exists() else 35
assert shutil.disk_usage(RUN_DIR).free >= min_output_gib*2**30, f'Need at least {min_output_gib} GiB free output space.'
cache_root = Path(os.environ.get('HF_HOME', str(Path.home()/'.cache/huggingface')))
cache_root.mkdir(parents=True, exist_ok=True)
assert shutil.disk_usage(cache_root).free >= 10*2**30, 'Need additional cache space for original checkpoint.'
if not (RUN_DIR/'config.json').exists() and os.stat(RUN_DIR).st_dev==os.stat(cache_root).st_dev:
    assert shutil.disk_usage(RUN_DIR).free >= 45*2**30, 'Shared output/cache drive needs at least 45 GiB free for the full run.'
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
config=dict(base=BASE,revision=REVISION,widths=WIDTHS,steps=STEPS,accum=ACCUM,lr=LR,rank=RANK,temperature=TEMP,kd_weight=KD_WEIGHT,max_length=MAX_LENGTH,max_new=MAX_NEW,calibration_n=CALIBRATION_N,seed=SEED,val_per_skill=VAL_PER_SKILL,test_per_skill=TEST_PER_SKILL,max_accuracy_drop=MAX_ACCURACY_DROP,max_category_drop=MAX_CATEGORY_DROP,checkpoint_every=CHECKPOINT_EVERY,gguf_cases_per_skill=GGUF_CASES_PER_SKILL,torch=str(torch.__version__),transformers=transformers.__version__,peft=peft.__version__,data_hash=sha(json.dumps(splits,sort_keys=True).encode()))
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
    return AutoModelForCausalLM.from_pretrained(str(source),**opts,torch_dtype=torch.bfloat16,device_map={'':0},attn_implementation='sdpa',use_safetensors=True,trust_remote_code=False,low_cpu_mem_usage=True)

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
        for row in tqdm(rng.sample(splits['train'],min(CALIBRATION_N,len(splits['train']))),desc='Activation calibration'):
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
    assert trainable and all(torch.isfinite(p).all() for p in trainable)
    # FP32 adapters + BF16 base, no base optimizer states.
    opt=torch.optim.AdamW(trainable,lr=LR,weight_decay=0.01)
    if checkpoint:opt.load_state_dict(torch.load(checkpoint/'optimizer.pt',map_location='cpu',weights_only=True))
    model.config.use_cache=False;model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={'use_reentrant':False});model.train()
    for step in tqdm(range(start,steps),desc=f'Cycle {cycle} KD'):
        opt.zero_grad(set_to_none=True)
        vals=[]
        lr=LR*min(1,(step+1)/max(1,min(10,steps//10)))*(0.1+0.9*(1+math.cos(math.pi*step/max(1,steps-1)))/2)
        for pg in opt.param_groups:pg['lr']=lr
        for micro in range(ACCUM):
            rng=random.Random(SEED+cycle*1_000_000+step*ACCUM+micro)
            full,prefix=encoded[rng.randrange(len(encoded))]
            ids=torch.tensor([full],device='cuda',dtype=torch.long)
            positions=torch.arange(prefix-1,len(full)-1,device='cuda')
            labels=ids[0,prefix:];assert positions.numel()==labels.numel()
            kw=dict(input_ids=ids,attention_mask=torch.ones_like(ids),use_cache=False,logits_to_keep=positions)
            with torch.no_grad():t=TEACHER(**kw).logits[0]
            s=model(**kw).logits[0]
            assert s.shape==t.shape and s.shape[0]==labels.numel()
            loss,ce,kl=kd_loss(s,t,labels)
            if not torch.isfinite(loss):raise FloatingPointError('Non-finite loss; original model/checkpoint preserved.')
            (loss/ACCUM).backward();vals.append([float(loss.detach()),float(ce.detach()),float(kl.detach())]);del s,t,loss,ce,kl
        grad=torch.nn.utils.clip_grad_norm_(trainable,1.0,error_if_nonfinite=True)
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

baseline=evaluate(TEACHER,splits['validation'],RUN_DIR/'original_validation.json')
parent=BASE;previous=baseline;stages=[]
for cycle,(width,steps) in enumerate(zip(WIDTHS,STEPS),1):
    stage_dir=RUN_DIR/f'cycle_{cycle}';stage_dir.mkdir(exist_ok=True)
    model_path=stage_dir/'recovered_bf16';done_path=stage_dir/'completed.json'
    if done_path.exists():
        summary=read_json(done_path);assert model_path.is_dir();post=read_json(stage_dir/'recovered_validation.json')
    else:
        if not model_path.exists():
            student=load_model(parent)
            assert student.config.intermediate_size==(9728 if cycle==1 else WIDTHS[cycle-2])
            selections=calibrate(student,width,stage_dir/'selected_channels.json')
            count=prune(student,width,selections)
            before=evaluate(student,splits['validation'],stage_dir/'pruned_validation.json')
            student=recover(student,steps,stage_dir,cycle)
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

final_rows=splits['test']
original_final=evaluate(TEACHER,final_rows,RUN_DIR/'original_heldout.json')
del TEACHER;cleanup()
final_reports=[]
for stage in stages:
    model=load_model(stage['model_path']);sd=RUN_DIR/f"cycle_{stage['cycle']}"
    report=evaluate(model,final_rows,sd/'recovered_heldout.json');del model;cleanup()
    gate=quality_gate(report,original_final)
    final_reports.append({'cycle':stage['cycle'],'parameters':stage['parameters'],'accuracy':report['accuracy'],'median_seconds':report['median_seconds'],'development_gate':stage['passed'],'heldout_gate':gate,'eligible_for_further_testing':stage['passed'] and gate['passed']})
atomic_json(RUN_DIR/'final_comparison.json',{'original':{'parameters':BASE_PARAMS,'accuracy':original_final['accuracy'],'median_seconds':original_final['median_seconds']},'candidates':final_reports})
print(json.dumps(read_json(RUN_DIR/'final_comparison.json'),indent=2))

# Official llama.cpp pinned release. CPU build keeps the CUDA training environment unchanged.
LLAMA_TAG='v1.1.0'
if EXPORT_GGUF:
    build_root=Path('/content/jarvis_llama_cpp_'+LLAMA_TAG.replace('.','_'))
    if not build_root.exists():
        subprocess.run(['git','clone','--depth','1','--branch',LLAMA_TAG,'https://github.com/ggml-org/llama.cpp.git',str(build_root)],check=True)
    assert subprocess.check_output(['git','-C',str(build_root),'describe','--tags','--exact-match'],text=True).strip()==LLAMA_TAG
    print('llama.cpp commit:',subprocess.check_output(['git','-C',str(build_root),'rev-parse','HEAD'],text=True).strip())
    # Use an isolated environment for converter dependencies.
    converter_env=Path('/content/jarvis_gguf_converter_'+LLAMA_TAG.replace('.','_'))
    if not (converter_env/'bin/python').exists():subprocess.run([sys.executable,'-m','venv','--system-site-packages',str(converter_env)],check=True)
    conv_python=converter_env/'bin/python'
    converter=build_root/'convert_hf_to_gguf.py'
    assert converter.exists(),'Pinned converter script not found. Preserve dense models and inspect upstream release.'
    req=build_root/'requirements'/'requirements-convert_hf_to_gguf.txt'
    if req.exists():subprocess.run([str(conv_python),'-m','pip','install','-q','-r',str(req)],check=True)
    else:subprocess.run([str(conv_python),'-m','pip','install','-q','-e',str(build_root/'gguf-py'),'sentencepiece','protobuf','numpy','safetensors','transformers','torch','tqdm'],check=True)
    build=build_root/'build-jarvis'
    subprocess.run(['cmake','-S',str(build_root),'-B',str(build),'-DCMAKE_BUILD_TYPE=Release','-DGGML_CUDA=OFF','-DGGML_NATIVE=OFF','-DLLAMA_CURL=OFF','-DLLAMA_BUILD_TESTS=OFF','-DLLAMA_BUILD_EXAMPLES=ON','-DLLAMA_BUILD_TOOLS=ON'],check=True)
    subprocess.run(['cmake','--build',str(build),'--config','Release','-j',str(min(4,os.cpu_count() or 2)),'--target','llama-quantize','llama-server'],check=True)
    quantizer=build/'bin/llama-quantize';server_bin=build/'bin/llama-server'
    assert quantizer.is_file() and server_bin.is_file()
    for stage in stages:
        sd=RUN_DIR/f"cycle_{stage['cycle']}"; f16=sd/'candidate-f16.gguf'; q4=sd/'candidate-Q4_K_M.gguf'
        if not f16.exists():
            tmp=sd/'candidate-f16.partial.gguf'
            subprocess.run([str(conv_python),str(converter),stage['model_path'],'--outfile',str(tmp),'--outtype','f16'],check=True)
            assert tmp.stat().st_size>1000000;tmp.rename(f16)
        if not q4.exists():
            tmp=sd/'candidate-Q4_K_M.partial.gguf'
            subprocess.run([str(quantizer),str(f16),str(tmp),'Q4_K_M'],check=True)
            assert tmp.stat().st_size>1000000;tmp.rename(q4)
        with q4.open('rb') as f:assert f.read(4)==b'GGUF'
        print('Exported',q4,round(q4.stat().st_size/2**30,3),'GiB')
else:print('GGUF export disabled by configuration; dense models preserved.')

# Post-quantization smoke benchmark; local loopback only, no actual tool execution.
import socket, urllib.request, urllib.error

def request_json(url,body=None,timeout=180):
    req=urllib.request.Request(url,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=timeout) as response:return json.load(response)

def eval_gguf(stage):
    sd=RUN_DIR/f"cycle_{stage['cycle']}";out=sd/'quantized_smoke.json'
    if out.exists():return read_json(out)
    q4=sd/'candidate-Q4_K_M.gguf';assert q4.exists()
    rows=[]
    for skill in SKILLS:rows.extend([r for r in final_rows if r['skill']==skill][:GGUF_CASES_PER_SKILL])
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    endpoint=f'http://127.0.0.1:{port}'
    partial=sd/'quantized_smoke.partial.json'
    results=read_json(partial) if partial.exists() else []
    assert [x['id'] for x in results]==[r['id'] for r in rows[:len(results)]]
    with (sd/'llama_server.log').open('w',encoding='utf-8') as log:
        proc=subprocess.Popen([str(server_bin),'-m',str(q4),'--host','127.0.0.1','--port',str(port),'-c','1024','-ngl','0','-t',str(min(8,os.cpu_count() or 2))],stdout=log,stderr=subprocess.STDOUT)
        try:
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                if proc.poll() is not None:raise RuntimeError('llama-server stopped; see log')
                try:
                    if request_json(endpoint+'/health',timeout=2).get('status')=='ok':break
                except (OSError,ValueError):pass
                time.sleep(2)
            else:raise TimeoutError('GGUF server did not become ready')
            for row in tqdm(rows[len(results):],desc='GGUF smoke'):
                prompt=TOK.apply_chat_template(messages(row),tokenize=False,add_generation_prompt=True)
                start=time.perf_counter();response=request_json(endpoint+'/completion',{'prompt':prompt,'n_predict':MAX_NEW,'temperature':0,'seed':SEED,'stream':False,'cache_prompt':False,'stop':['<|im_end|>','<|im_start|>']})
                text=response['content'];results.append({'id':row['id'],'skill':row['skill'],'expected':row['answer'],'answer':text,'correct':grade(text,row['answer']),'seconds':round(time.perf_counter()-start,4)})
                atomic_json(partial,results)
            r=summarize(results)
            dense={x['id']:x for x in read_json(sd/'recovered_heldout.json')['results']}
            dense_correct=sum(dense[x['id']]['correct'] for x in results)
            r['dense_same_subset_correct']=dense_correct;r['drop_from_dense']=(dense_correct-r['correct'])/r['total'];r['passed']=r['drop_from_dense']<=MAX_ACCURACY_DROP+1e-9
            r['note']='CPU GGUF smoke subset; latency not comparable to GPU BF16.';atomic_json(out,r);return r
        finally:
            proc.terminate()
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()

quant_reports=[]
if EXPORT_GGUF:
    for stage in stages:
        report=eval_gguf(stage)
        quant_reports.append({'cycle':stage['cycle'],'correct':report['correct'],'total':report['total'],'dense_same_subset_correct':report['dense_same_subset_correct'],'passed':report['passed']})
    atomic_json(RUN_DIR/'quantized_comparison.json',quant_reports)
    print(json.dumps(quant_reports,indent=2))

from IPython.display import display
import pandas as pd
comparison=read_json(RUN_DIR/'final_comparison.json');q={x['cycle']:x for x in quant_reports}
rows=[{'model':'Original Qwen3','parameters':comparison['original']['parameters'],'heldout accuracy':comparison['original']['accuracy'],'GPU median seconds':comparison['original']['median_seconds'],'development gate':'baseline','heldout gate':'baseline','GGUF gate':'not tested'}]
for c in comparison['candidates']:
    qr=q.get(c['cycle']);rows.append({'model':f"Cycle {c['cycle']}",'parameters':c['parameters'],'heldout accuracy':c['accuracy'],'GPU median seconds':c['median_seconds'],'development gate':c['development_gate'],'heldout gate':c['heldout_gate']['passed'],'GGUF gate':qr['passed'] if qr else 'not tested','eligible for further testing':bool(c['eligible_for_further_testing'] and qr and qr['passed'])})
df=pd.DataFrame(rows);display(df)
df.to_csv(RUN_DIR/'summary.csv',index=False)
import matplotlib.pyplot as plt
fig,ax=plt.subplots(figsize=(7,4));ax.bar(df['model'],df['parameters']/1e9);ax.set_ylabel('Dense parameters (billions)');ax.set_title('Physical parameter reduction');fig.tight_layout();fig.savefig(RUN_DIR/'parameter_comparison.png',dpi=160);plt.show()
fig,ax=plt.subplots(figsize=(7,4));ax.bar(df['model'],df['heldout accuracy']*100);ax.set_ylim(0,100);ax.set_ylabel('Correct final answers (%)');ax.set_title('Held-out synthetic evaluation');fig.tight_layout();fig.savefig(RUN_DIR/'accuracy_comparison.png',dpi=160);plt.show()
print('Output folder:',RUN_DIR)
for stage in stages:
    sd=RUN_DIR/f"cycle_{stage['cycle']}";print(sd/'recovered_bf16');print(sd/'candidate-Q4_K_M.gguf' if (sd/'candidate-Q4_K_M.gguf').exists() else 'GGUF not exported')
# Reports (small files) can be downloaded explicitly if using Colab.
# from google.colab import files
# files.download(str(RUN_DIR/'summary.csv'))
