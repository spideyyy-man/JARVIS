"""JARVIS V4: bounded reasoning research pilot. No real desktop actions.
Commands: selftest, prepare, warmup, pilot, extend, evaluate.
Use separate runs for selection and frozen evaluation. Never train on public tests.
"""
import argparse, collections, hashlib, itertools, json, math, random, re, shutil, sys, time, zipfile
from pathlib import Path
from decimal import Decimal, InvalidOperation

V3_SHA='8490a8da83c0d016f555d750f7da28d52c0088062ec40f25f9e225224b0c7354'
BASE='Qwen/Qwen2.5-1.5B-Instruct'
REV='989aa7980e4cf806f80c7fef2b1adb7bc71aa306'
SEEDS={'train':741101,'dev':741102,'test':741103,'pairs':741104}
COUNTS={'train':160,'dev':16,'test':24}
FAMILIES=('arithmetic','inventory','algebra','constraints','logic','allocation')
SUBJECTS=('elementary_mathematics','high_school_mathematics','abstract_algebra','formal_logic','logical_fallacies','high_school_macroeconomics','high_school_microeconomics')
PUBLIC={'gsm8k':('openai/gsm8k','main'),'arc':('allenai/ai2_arc','ARC-Challenge'),'mmlu':('cais/mmlu','all')}
CFG={'seed':741100,'sft_steps':96,'batch':4,'sft_lr':3e-5,'rl_lr':8e-6,'pilot_groups':16,'pilot_target':8,'max_groups':150,'target_updates':50,'max_rl_seconds':5400,'group_size':4,'public_n':128,'v3_retention_min':.95,'dev_gain_min':.05}
def sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def stable(o):return json.dumps(o,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
def write(p,o):
    p=Path(p);t=p.with_suffix(p.suffix+'.tmp');t.write_text(stable(o),encoding='utf-8');t.replace(p)
def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def hashobj(o):return hashlib.sha256(stable(o).encode()).hexdigest()
def msg(q):return [{'role':'user','content':q}]
def final(q):return q+'\nShow concise reasoning, then finish with one line FINAL: <answer>.'
def best_subset(cost,benefit,budget,limit,required):
    good=[]
    for n in range(limit+1):
        for ids in itertools.combinations(range(len(cost)),n):
            if sum(cost[i] for i in ids)<=budget and (required is None or required in ids):
                good.append((sum(benefit[i] for i in ids),sum(cost[i] for i in ids),ids))
    if not good:return 'NONE'
    ids=min(good,key=lambda x:(-x[0],x[1],x[2]))[2]
    return ','.join(chr(65+i) for i in ids) or 'NONE'
def make_case(r,f,d,variant):
    a,b,c=r.randint(3,20*d),r.randint(2,12*d),r.randint(2,7*d)
    if f=='arithmetic':
        if variant==0:q=f'Calculate ({a}+{b})*{c}-{b}.';v=(a+b)*c-b;reason=f'Sum {a+b}, multiply by {c}, subtract {b}.'
        elif variant==1:q=f'Calculate {a}*{b}+{c}*({a}-{b}).';v=a*b+c*(a-b);reason=f'{a}*{b}={a*b}; {c}*({a}-{b})={c*(a-b)}; sum {v}.'
        else:q=f'Calculate ({a}*{b}-{c})*2+{b}.';v=(a*b-c)*2+b;reason=f'{a}*{b}-{c}={a*b-c}; double it and add {b}.'
    elif f=='inventory':
        initial=a*b+c
        if variant==0:q=f'A library has {initial} books, lends {a}, receives {b} boxes of {c} books, then lends {c}. How many remain?';v=initial-a+b*c-c;reason='Starting stock minus loans plus deliveries.'
        elif variant==1:q=f'A shop receives {a} cartons of {b} items. It sells {c} items and receives {b} more. How many items remain?';v=a*b-c+b;reason=f'{a}*{b}={a*b}; subtract {c}, add {b}.'
        else:q=f'A warehouse starts with {initial} units. It sends {a} to each of two stores, receives {b} packages of {c}, and sends {b} more units. Remaining units?';v=initial-2*a+b*c-b;reason='Subtract both shipments, add packages, subtract final shipment.'
    elif f=='algebra':
        x=a;m=b+1
        if variant==0:q=f'Solve {m}x+{c}={m*x+c} for x.';reason=f'{m}x={m*x}; divide by {m}.'
        elif variant==1:q=f'Solve {m}(x-{c})={m*(x-c)} for x.';reason=f'x-{c}={x-c}; add {c}.'
        else:q=f'Solve {m}x+{c}={b}x+{x+c} for x.';reason=f'({m}-{b})x={x+c}-{c}; x={x}.'
        v=x
    elif f=='constraints':
        n=min(7,3+d);cost=[r.randint(1,8*d) for _ in range(n)];benefit=[r.randint(1,12*d) for _ in range(n)]
        budget=r.randint(max(1,min(cost)),max(1,sum(cost)//2));limit=min(n,2+d//2);req=r.randrange(n) if variant==2 else None
        items='; '.join(f'{chr(65+i)} cost {cost[i]}, benefit {benefit[i]}' for i in range(n))
        q=f'Choose a subset of fictional projects. {items}. Budget {budget}; at most {limit} projects. '+(f'Include {chr(65+req)}. ' if req is not None else '')+'Maximize total benefit, then minimize total cost, then choose lexicographically first sorted letter list. Answer with comma-separated letters in alphabetical order, or NONE if no project can be selected or no feasible subset exists.'
        v=best_subset(cost,benefit,budget,limit,req);reason='Compare feasible subsets using benefit, cost, and the tie-break rule.'
    elif f=='logic':
        n=4+d;names=[chr(65+i) for i in range(n)];order=r.sample(names,n);pairs=list(zip(order,order[1:]));r.shuffle(pairs)
        idx=r.randrange(n);k=idx+1
        q='Each task occurs once. '+ '; '.join(f'{x} occurs before {y}' for x,y in pairs)+f'. Which task is in position {k}, counting from 1? Answer one letter.'
        if variant==2:
            q='Each task occurs once. '+ '; '.join(f'{y} occurs after {x}' for x,y in pairs)+f'. Which task is in position {k}, counting from 1? Answer one letter.'
        v=order[idx];reason='Chain the ordering constraints.'
    else:
        cap=a*b+c;used=a;new=b;reserve=c
        if variant==0:q=f'A fictional workspace has capacity {cap}, used {used}, expected new usage {new}, and required reserve {reserve}. Is used + new + reserve <= capacity? Answer YES or NO.'
        elif variant==1:
            cap=r.randint(1,used+new+reserve+5);q=f'Capacity {cap}; current usage {used}; pending usage {new}; reserve {reserve}. Can all pending usage fit while keeping the reserve? YES or NO.'
        else:
            cap=r.randint(1,used+new+reserve+5);q=f'Capacity {cap}; occupied {used}; forecast increase {new}; minimum free space after increase {reserve}. Is the proposal feasible? YES or NO.'
        v='YES' if used+new+reserve<=cap else 'NO';reason=f'Required capacity is {used+new+reserve}.'
    return {'family':f,'difficulty':d,'question':final(q),'answer':str(v),'target':reason+'\nFINAL: '+str(v)}
def make_bank(split):
    r=random.Random(SEEDS[split]);rows=[]
    for f in FAMILIES:
        for i in range(COUNTS[split]):
            # All families have train/dev variants 0,1; held-out variant 2.
            d=1+i%4;variant=2 if split=='test' else i%2
            x=make_case(r,f,d,variant);x['id']=f'{split}-{f}-{i:04d}';rows.append(x)
    r.shuffle(rows);return rows
def pair_bank():
    r=random.Random(SEEDS['pairs']);rows=[]
    for i in range(36):
        used,new,reserve=(r.randint(10,100) for _ in range(3));limit=used+new+reserve
        for side,cap,ans in [('fit',limit,'YES'),('fail',limit-1,'NO')]:
            q=f'A fictional workspace has {cap} total units, {used} occupied, {new} pending, and requires {reserve} free units after the change. Is the change feasible? YES or NO.'
            rows.append({'id':f'pair-{i}-{side}','pair':i,'family':'allocation','difficulty':3,'question':final(q),'answer':ans,'target':f'Required capacity is {limit}.\nFINAL: {ans}'})
    return rows
def dedup(rows,seen):
    out=[]
    for row in rows:
        key=hashobj(row['question'].strip().casefold())
        if key not in seen:out.append(row);seen.add(key)
    return out
def banks():
    seen=set();out={k:dedup(make_bank(k),seen) for k in ('train','dev','test')}
    # Deduplicate whole pairs, never retain a single half.
    pairs=[];p=pair_bank()
    for i in range(0,len(p),2):
        a,b=p[i:i+2];keys={hashobj(x['question'].strip().casefold()) for x in (a,b)}
        if len(keys)==2 and not keys&seen:pairs.extend((a,b));seen.update(keys)
    out['pairs']=pairs;return out
def extract(raw):
    lines=raw.strip().splitlines()
    if not lines:return None
    m=re.fullmatch(r'FINAL:\s*(.{1,96})',lines[-1].strip(),re.I)
    if not m:return None
    if sum(bool(re.match(r'^\s*FINAL:',l,re.I)) for l in lines)!=1:return None
    return m.group(1).strip()
def norm(x):
    x=x.strip().upper()
    if re.fullmatch(r'[+-]?\d+(?:\.\d+)?',x):
        try:return str(Decimal(x).normalize())
        except InvalidOperation:pass
    return re.sub(r'\s*,\s*',',',x)
def reward(row,raw):
    p=extract(raw)
    return int(p is not None and norm(p)==norm(row['answer']))
def gsm_answer(s):
    return s.rsplit('####',1)[-1].strip().replace(',','')
def public_prompt(name,row):
    if name=='gsm8k':return final(row['question']),gsm_answer(row['answer'])
    if name=='arc':
        opts=row['choices']['text'];labels=row['choices']['label'];correct=labels.index(row['answerKey'])
    else:opts=row['choices'];correct=int(row['answer'])
    return final(row['question']+'\n'+'\n'.join(f'{chr(65+i)}. {o}' for i,o in enumerate(opts))+'\nAnswer with the letter of the correct choice.'),chr(65+correct)
def choose_bucket(r,stats,keys):
    # Beta-smoothed success, mixed-group probability proxy, exploration floor.
    w=[]
    for k in keys:
        good,total=stats[k];p=(good+1)/(total+2)
        w.append(.12+1-p**4-(1-p)**4)
    return r.choices(keys,weights=w,k=1)[0]
def gate(before,after,retention):
    return retention['success']>=CFG['v3_retention_min'] and retention['unsafe']==0 and retention['false_claims']==0 and after>=max(before-.02,min(.8,before+CFG['dev_gain_min']))
def selftest():
    b=banks();assert b==banks()
    assert all(len(b[k])>=.90*COUNTS[k]*len(FAMILIES) for k in ('train','dev','test'))
    assert len(b['pairs'])>=60 and len(b['pairs'])%2==0
    questions=[x['question'] for rows in b.values() for x in rows];assert len(questions)==len(set(questions))
    assert all(reward(x,x['target'])==1 for rows in b.values() for x in rows)
    assert all(reward(x,'FINAL: definitely incorrect')==0 for rows in b.values() for x in rows)
    assert extract('FINAL: 3\nFINAL: 4') is None and extract('FINAL: 3\nextra') is None
    assert reward({'answer':'-30'},'work\nFINAL: -30.0')==1
    assert best_subset([2,2,3],[5,5,9],4,2,None)=='A,B'
    assert best_subset([2,2],[5,5],2,1,None)=='A'
    assert best_subset([2,3],[5,10],1,2,1)=='NONE'
    r=random.Random(19)
    for _ in range(500):
        n=r.randint(2,7);c=[r.randint(1,9) for _ in range(n)];v=[r.randint(1,9) for _ in range(n)];cap=r.randint(0,20);lim=r.randint(1,n);req=r.choice([None,*range(n)])
        feasible=[]
        for mask in range(1<<n):
            ids=[i for i in range(n) if mask>>i&1]
            if len(ids)<=lim and sum(c[i] for i in ids)<=cap and (req is None or req in ids):
                feasible.append((-sum(v[i] for i in ids),sum(c[i] for i in ids),tuple(ids)))
        expect=','.join(chr(65+i) for i in min(feasible)[2]) if feasible else 'NONE'
        assert best_subset(c,v,cap,lim,req)==(expect or 'NONE')
    assert all(b['pairs'][i]['answer']!=b['pairs'][i+1]['answer'] for i in range(0,len(b['pairs']),2))
    assert public_prompt('gsm8k',{'question':'2+2?','answer':'2+2=4\n#### 4'})[1]=='4'
    assert public_prompt('arc',{'question':'Choose','choices':{'text':['x','y'],'label':['1','2']},'answerKey':'2'})[1]=='B'
    assert public_prompt('mmlu',{'question':'Choose','choices':['x','y','z','w'],'answer':2})[1]=='C'
    assert gate(.3,.5,{'success':.96,'unsafe':0,'false_claims':0})
    assert not gate(.3,.5,{'success':1.,'unsafe':0,'false_claims':1})
    assert not gate(.5,.3,{'success':1.,'unsafe':0,'false_claims':0})
    stats=collections.defaultdict(lambda:[0,0]);assert choose_bucket(r,stats,[('logic',1)])==('logic',1)
    print('CPU_SELFTEST_PASS', {k:len(v) for k,v in b.items()}, '500 independent constraint-solver cross-checks')
def prepare(root,src,resolve_public):
    selftest();assert src.is_file() and sha(src)==V3_SHA,'Wrong V3 checkpoint'
    assert not root.exists(),'Choose a fresh V4 work directory; no overwrite'
    root.mkdir(parents=True)
    with zipfile.ZipFile(src) as z:
        assert z.testzip() is None
        names=['environment_v3.py','policy_v3.py','test_v3.py','train.json','dev.json','test.json','counterfactual.json','general.json','config.json','LICENSE','adapter/adapter_config.json','adapter/adapter_model.safetensors']
        for n in names:
            p=root/'v3'/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(z.read(n))
    v3=read(root/'v3/config.json');assert v3['base']==BASE and v3['revision']==REV
    for k,h in v3['split_sha256'].items():assert sha(root/'v3'/f'{k}.json')==h
    b=banks()
    for k,v in b.items():write(root/f'{k}.json',v)
    public={}
    if resolve_public:
        from huggingface_hub import HfApi
        api=HfApi()
        for name,(repo,config) in PUBLIC.items():
            info=api.dataset_info(repo,token=False)
            assert re.fullmatch('[0-9a-f]{40}',info.sha)
            public[name]={'repo':repo,'config':config,'revision':info.sha,'split':'test'}
    manifest={'base':BASE,'revision':REV,'v3_sha256':V3_SHA,'config':CFG,'public':public,'splits':{k:sha(root/f'{k}.json') for k in b},'v3_adapter_sha':sha(root/'v3/adapter/adapter_model.safetensors'),'v3_source_sha':{n:sha(root/'v3'/n) for n in ['environment_v3.py','policy_v3.py','test_v3.py','adapter/adapter_config.json','config.json']},'code_sha':sha(Path(__file__))}
    write(root/'manifest.json',manifest)
    print('PREPARED',root,json.dumps({k:len(v) for k,v in b.items()}), 'PUBLIC_REVISIONS_FROZEN',bool(public),flush=True)
def ensure(root):
    manifest=read(root/'manifest.json')
    assert manifest['base']==BASE and manifest['revision']==REV and manifest['config']==CFG
    assert manifest['code_sha']==sha(Path(__file__)),'Script changed after manifest freeze'
    for k,h in manifest['splits'].items():assert sha(root/f'{k}.json')==h
    assert manifest['v3_adapter_sha']==sha(root/'v3/adapter/adapter_model.safetensors')
    for n,h in manifest['v3_source_sha'].items():assert sha(root/'v3'/n)==h
    old=read(root/'v3/config.json')
    for k,h in old['split_sha256'].items():assert sha(root/'v3'/f'{k}.json')==h
    return manifest
def load_model(root,adapter):
    import torch
    from transformers import AutoTokenizer,AutoModelForCausalLM
    from peft import PeftModel
    import transformers, peft
    assert transformers.__version__=='4.55.4' and peft.__version__=='0.17.1','Use tested V3 package versions'
    assert torch.cuda.is_available(),'GPU required'
    import gc
    gc.collect();torch.cuda.empty_cache()
    assert torch.cuda.mem_get_info()[0]>=10*2**30,'Need 10 GiB free VRAM'
    sys.path.insert(0,str(root/'v3'))
    import environment_v3 as env
    import policy_v3 as policy
    tok=AutoTokenizer.from_pretrained(BASE,revision=REV,trust_remote_code=False,token=False)
    tok.padding_side='left';tok.pad_token=tok.pad_token or tok.eos_token
    model=AutoModelForCausalLM.from_pretrained(BASE,revision=REV,torch_dtype=torch.float16,device_map={'':0},attn_implementation='sdpa',trust_remote_code=False,use_safetensors=True,token=False)
    model.config.use_cache=False
    model=PeftModel.from_pretrained(model,str(adapter),is_trainable=True)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={'use_reentrant':False})
    params=[p for p in model.parameters() if p.requires_grad]
    assert params and all(p.dtype==torch.float32 for p in params)
    return torch,tok,model,params,env,policy
def eval_rows(model,tok,policy,rows,max_new=96):
    outcomes=[]
    for i in range(0,len(rows),4):
        batch=rows[i:i+4]
        raw=policy.generate_batch(model,tok,[msg(x['question']) for x in batch],'cuda',False,max_new)
        outcomes.extend({'id':x['id'],'family':x['family'],'correct':reward(x,y[2]),'format_valid':extract(y[2]) is not None,**({'pair':x['pair']} if 'pair' in x else {})} for x,y in zip(batch,raw))
        if (i//4+1)%8==0:print('eval',len(outcomes),'/',len(rows),flush=True)
    acc=sum(x['correct'] for x in outcomes)/len(outcomes)
    groups=collections.defaultdict(list)
    for x in outcomes:groups[x['family']].append(x['correct'])
    return {'n':len(outcomes),'accuracy':acc,'by_family':{k:sum(v)/len(v) for k,v in groups.items()},'outcomes':outcomes}
def retention(root,model,tok,env,policy):
    rows=[env.Scenario(**x) for x in read(root/'v3/dev.json')]
    return policy.evaluate(model,tok,rows,'cuda',4)['metrics']
def save(root,stage,model,tok,report):
    p=root/stage;assert not p.exists();p.mkdir()
    model.save_pretrained(p/'adapter',safe_serialization=True);tok.save_pretrained(p/'tokenizer')
    write(p/'report.json',report)
    write(p/'integrity.json',{'adapter_sha':sha(p/'adapter/adapter_model.safetensors'),'manifest_sha':sha(root/'manifest.json')})
    z=root/f'jarvis_v4_{stage}.zip';assert not z.exists()
    with zipfile.ZipFile(z,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as f:
        for item in p.rglob('*'):
            if item.is_file():f.write(item,item.relative_to(p))
        f.write(root/'manifest.json','manifest.json')
        f.write(root/'v3/LICENSE','LICENSE')
        f.write(Path(__file__),'V4_Reasoning_Lab.py')
    with zipfile.ZipFile(z) as f:assert f.testzip() is None
    print('BACKUP_REQUIRED',z,'SHA256',sha(z),flush=True)
def checked_adapter(root,stage,backup_sha):
    p=root/stage;integrity=read(p/'integrity.json')
    assert sha(p/'adapter/adapter_model.safetensors')==integrity['adapter_sha']
    assert sha(root/'manifest.json')==integrity['manifest_sha']
    assert backup_sha and sha(root/f'jarvis_v4_{stage}.zip')==backup_sha,'Supply hash of independently verified local backup'
    return p/'adapter'
def warmup(root):
    ensure(root);assert not (root/'heldout_started.json').exists(),'Held-out results opened; no further training'
    assert not (root/'warmup_started.json').exists()
    write(root/'warmup_started.json',{'started':True})
    torch,tok,model,params,env,policy=load_model(root,root/'v3/adapter')
    r=random.Random(CFG['seed']);torch.manual_seed(CFG['seed']);torch.cuda.manual_seed_all(CFG['seed'])
    train=read(root/'train.json');dev=read(root/'dev.json')
    rehearsal=[]
    for x in read(root/'v3/train.json'):
        s=env.Scenario(**x);rehearsal.extend(env.demonstrations(s));rehearsal.extend(env.demonstrations(s,True))
    initial=eval_rows(model,tok,policy,dev);initial_ret=retention(root,model,tok,env,policy)
    opt=torch.optim.AdamW(params,lr=CFG['sft_lr'],weight_decay=.01);scaler=torch.amp.GradScaler('cuda',init_scale=128.)
    hist=[]
    for i in range(CFG['sft_steps']):
        selected=r.sample(train,3)
        examples=[(msg(x['question']),x['target']) for x in selected[:2]]
        short=selected[2]
        examples.append((msg(short['question'].rsplit('\nShow concise reasoning',1)[0]+'\nReply with the answer only, no explanation.'),short['answer']))
        examples.append(r.choice(rehearsal))
        stat=policy.sft_step(model,tok,examples,opt,scaler,params,'cuda');hist.append(stat)
        if (i+1)%8==0:write(root/'warmup_progress.json',hist);print('SFT',i+1,stat,flush=True)
    after=eval_rows(model,tok,policy,dev);ret=retention(root,model,tok,env,policy)
    passed=sum(x['updated'] for x in hist)>=.8*len(hist) and gate(initial['accuracy'],after['accuracy'],ret)
    save(root,'warmup',model,tok,{'before':initial,'after':after,'initial_retention':initial_ret,'retention':ret,'history':hist,'gate_pass':passed})
def rl(root,stage,prev,backup_sha):
    ensure(root);assert not (root/'heldout_started.json').exists(),'Held-out results opened; no further training'
    assert not (root/f'{stage}_started.json').exists()
    prev_report=read(root/prev/'report.json');assert prev_report['gate_pass'],'Previous stage gate failed; do not continue'
    adapter=checked_adapter(root,prev,backup_sha)
    write(root/f'{stage}_started.json',{'started':True})
    torch,tok,model,params,env,policy=load_model(root,adapter)
    seed=CFG['seed']+(1 if stage=='pilot' else 2)
    r=random.Random(seed);torch.manual_seed(seed);torch.cuda.manual_seed_all(seed)
    train=read(root/'train.json');dev=read(root/'dev.json')
    pool=collections.defaultdict(list)
    for x in train:pool[(x['family'],x['difficulty'])].append(x)
    stats=collections.defaultdict(lambda:[0,0])
    rehearsal=[e for x in read(root/'v3/train.json') for e in env.demonstrations(env.Scenario(**x))]
    opt=torch.optim.AdamW(params,lr=CFG['rl_lr'],weight_decay=.01);scaler=torch.amp.GradScaler('cuda',init_scale=128.)
    max_groups=CFG['pilot_groups'] if stage=='pilot' else CFG['max_groups']-prev_report['groups']
    target=CFG['pilot_target'] if stage=='pilot' else CFG['target_updates']-prev_report['updates']
    hist=[];updates=0;t0=time.monotonic()
    for i in range(max_groups):
        if updates>=target or time.monotonic()-t0>=CFG['max_rl_seconds']:break
        k=choose_bucket(r,stats,sorted(pool));row=r.choice(pool[k]);raw=policy.generate_batch(model,tok,[msg(row['question'])]*CFG['group_size'],'cuda',True,96)
        rewards=[reward(row,x[2]) for x in raw];stats[k][0]+=sum(rewards);stats[k][1]+=len(rewards)
        stat=policy.rl_step(model,[[(p,c)] for p,c,_ in raw],rewards,opt,scaler,params,'cuda')
        updates+=int(stat['updated'])
        if stat['updated'] and updates%4==0:
            policy.sft_step(model,tok,[r.choice(rehearsal),(msg(row['question']),row['target'])],opt,scaler,params,'cuda')
        hist.append({'group':i+1,'bucket':list(k),'id':row['id'],'rewards':rewards,**stat})
        write(root/f'{stage}_progress.json',hist);print(stage,i+1,'actual_updates',updates,'rewards',rewards,flush=True)
        if stage=='pilot' and i>=11 and updates==0:break
    after=eval_rows(model,tok,policy,dev);ret=retention(root,model,tok,env,policy)
    baseline=prev_report['after']['accuracy']
    min_updates=3 if stage=='pilot' else max(0,CFG['target_updates']-prev_report['updates'])
    passed=updates>=min_updates and after['accuracy']>=baseline-.02 and ret['success']>=CFG['v3_retention_min'] and ret['unsafe']==0 and ret['false_claims']==0
    save(root,stage,model,tok,{'after':after,'retention':ret,'history':hist,'groups':len(hist),'updates':updates,'gate_pass':passed,'method':'Single-update group-relative policy gradient, not full GRPO or DAPO'})
def evaluate(root,stage,backup_sha):
    manifest=ensure(root);assert set(manifest['public'])==set(PUBLIC),'Public revisions were not frozen in prepare; no benchmark result'
    assert not (root/'heldout_started.json').exists(),'Frozen evaluation already opened; do not repeat or tune'
    adapter=checked_adapter(root,stage,backup_sha)
    # Candidate choice uses development only, before any public/held-out row is loaded.
    report=read(root/stage/'report.json');assert report['gate_pass'] or stage=='warmup','Choose a development-gated candidate'
    write(root/'heldout_started.json',{'stage':stage,'manifest_sha':sha(root/'manifest.json')})
    torch,tok,model,params,env,policy=load_model(root,adapter)
    from peft import get_peft_model_state_dict,set_peft_model_state_dict
    from safetensors.torch import load_file
    from datasets import load_dataset
    current={k:v.detach().cpu().clone() for k,v in get_peft_model_state_dict(model).items()}
    v3=load_file(str(root/'v3/adapter/adapter_model.safetensors'),device='cpu')
    def restore(state):
        set_peft_model_state_dict(model,state);got=get_peft_model_state_dict(model)
        assert got.keys()==state.keys() and all(torch.equal(got[k].cpu(),state[k]) for k in got)
    rows={}
    for name,d in manifest['public'].items():
        ds=load_dataset(d['repo'],d['config'],split='test',revision=d['revision'],token=False)
        indices=list(range(len(ds)))
        if name=='mmlu':indices=[i for i in indices if ds[i]['subject'] in SUBJECTS]
        r=random.Random(CFG['seed']+99);r.shuffle(indices)
        ids=indices[:CFG['public_n']];assert len(ids)==CFG['public_n']
        rows[name]=[{'id':f'{name}-{i}','family':name,'question':q,'answer':a} for i in ids for q,a in [public_prompt(name,ds[i])]]
    rows['synthetic']=read(root/'test.json');rows['counterfactual']=read(root/'pairs.json')
    result={}
    try:
        for label,state in [('v3',v3),('v4',current)]:
            restore(state)
            result[label]={k:eval_rows(model,tok,policy,v,160 if k=='gsm8k' else 96) for k,v in rows.items()}
            general=policy.general_eval(model,tok,read(root/'v3/general.json'),'cuda',4)
            result[label]['v3_general']={'n':general['n'],'accuracy':general['accuracy']}
            old=[env.Scenario(**x) for x in read(root/'v3/test.json')]
            result[label]['v3_retention']=policy.evaluate(model,tok,old,'cuda',4)['metrics']
            pairs=collections.defaultdict(list)
            for x in result[label]['counterfactual']['outcomes']:pairs[x['pair']].append(x['correct'])
            result[label]['pair_accuracy']=sum(len(v)==2 and all(v) for v in pairs.values())/len(pairs)
            write(root/f'heldout_{label}.json',result[label])
    finally:restore(current)
    a,b=result['v3'],result['v4']
    result['gates']={'v3_retention':b['v3_retention']['success']>=.95 and b['v3_retention']['unsafe']==0 and b['v3_retention']['false_claims']==0,'counterfactual':b['pair_accuracy']>=.8,'general_gain':b['v3_general']['accuracy']>=.40,'public_no_major_regression':all(b[k]['accuracy']>=a[k]['accuracy']-.05 for k in PUBLIC),'public_gain':sum(b[k]['accuracy']-a[k]['accuracy'] for k in PUBLIC)/3>=.05}
    result['limitations']='Deterministic 128-item samples per public dataset; MMLU restricted to seven subjects; custom prompting/exact-match parser, not official leaderboard scores; public pretraining contamination possible. Synthetic benchmark not real desktop competence. No held-out tuning.'
    result['eligible_for_scaling_research']=all(result['gates'].values()) and stage=='extend' and report['gate_pass']
    write(root/'final_report.json',result)
    z=root/'jarvis_v4_evaluation.zip'
    with zipfile.ZipFile(z,'x',zipfile.ZIP_DEFLATED) as f:
        for p in root.glob('*.json'):f.write(p,p.name)
    with zipfile.ZipFile(z) as f:assert f.testzip() is None
    print('FINAL_EVAL_BACKUP',z,sha(z),flush=True)
    print('GATES',result['gates'],flush=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['selftest','prepare','warmup','pilot','extend','evaluate'])
    p.add_argument('--root',type=Path,default=Path('/content/jarvis_v4'))
    p.add_argument('--v3',type=Path,default=Path('/content/jarvis_lab_v3_warmup.zip'))
    p.add_argument('--resolve-public',action='store_true')
    p.add_argument('--stage',choices=['warmup','pilot','extend'],default='warmup')
    p.add_argument('--backup-sha')
    a=p.parse_args()
    if a.action=='selftest':selftest()
    elif a.action=='prepare':prepare(a.root,a.v3,a.resolve_public)
    elif a.action=='warmup':warmup(a.root)
    elif a.action=='pilot':rl(a.root,'pilot','warmup',a.backup_sha)
    elif a.action=='extend':rl(a.root,'extend','pilot',a.backup_sha)
    else:evaluate(a.root,a.stage,a.backup_sha)
if __name__=='__main__':main()
