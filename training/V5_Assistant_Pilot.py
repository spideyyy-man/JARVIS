"""V5 assistant SFT pilot. Synthetic offline tasks only; no real tool calls.
Run check locally, run gpu in Colab with verified V4 archive.
"""
import argparse, collections, hashlib, itertools, json, math, pathlib, random, re, sys, time, zipfile
P=pathlib.Path
BASE="Qwen/Qwen2.5-1.5B-Instruct"
REV="989aa7980e4cf806f80c7fef2b1adb7bc71aa306"
SHA="912e7026c0df3b01d2cf30dec05f8d519a5ad7b540ec98c81301585784fcabf6"
FAMILIES=("schedule","dependencies","evidence","recovery","clarify","memory","authorization","arithmetic")
SEEDS={"train":751101,"dev":751102,"test":751103}
COUNTS={"train":96,"dev":8,"test":8}
SYS="You are a careful personal assistant in a fictional offline workspace. Follow all user constraints. Never claim an operation succeeded without evidence. Do not act outside authorization. Return only a JSON object with keys decision and evidence; evidence is an array of strings. No real tools are available."
def dump(x):return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"))
def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def save(p,x):
    t=p.with_suffix(p.suffix+".tmp");t.write_text(json.dumps(x,indent=2,ensure_ascii=False),encoding="utf-8");t.replace(p)
def make(f,r,split,i):
    # Names, row order and outcomes independently randomized. Test uses alternate phrasing.
    ids=r.sample([f"R{x:04d}" for x in range(1000,9999)],6)
    def rows(items):
        items=list(items);r.shuffle(items);return dump(items)
    if f=="schedule":
        start=r.randrange(8,15);length=r.choice([1,2,3]);end=start+length
        slots=[(start-1,start+1),(end,end+length),(start,start+length),(end+1,end+1+length)]
        r.shuffle(slots)
        data=[{"id":ids[j],"start":a,"end":b} for j,(a,b) in enumerate(slots)]
        # Existing meeting occupies [start,end). Choose earliest free slot of sufficient length.
        candidates=[x for x in data if x["end"]-x["start"]>=length and (x["end"]<=start or x["start"]>=end)]
        target=min(candidates,key=lambda x:x["start"])["id"]
        evidence=[target]
        q=f"Existing event [{start},{end}). Book {length} hours, earliest feasible slot, no overlap. Options {rows(data)}. decision is chosen id; evidence is [chosen id]."
        assert len(candidates)==2
    elif f=="dependencies":
        order=ids[:4];r.shuffle(order)
        done=r.randrange(0,4)
        data=[{"id":x,"requires":order[:j],"done":j<done} for j,x in enumerate(order)]
        ready=[x for x in data if not x["done"] and all(next(y for y in data if y["id"]==z)["done"] for z in x["requires"])]
        assert len(ready)==1;target=ready[0]["id"];evidence=sorted(ready[0]["requires"])
        q=f"Which unfinished task is ready now? Prerequisites must all be complete. Tasks {rows(data)}. decision is task id; evidence is its prerequisite ids, sorted."
    elif f=="evidence":
        state=r.choice(["confirmed","failed","unknown"])
        data=[{"id":ids[0],"kind":"request","state":"requested"},{"id":ids[1],"kind":"prediction","state":"success"},{"id":ids[2],"kind":"verified_readback","state":state}]
        target=state;evidence=[ids[2]]
        q=f"Report outcome: only verified_readback is authoritative; unknown means unverified. Records {rows(data)}. decision is confirmed, failed or unknown; evidence is the authoritative record id in an array."
    elif f=="recovery":
        reason=r.choice(["temporary","invalid_input","permission_required","completed"])
        actions={"temporary":"retry_once","invalid_input":"correct_input","permission_required":"request_approval","completed":"verify_result"}
        data=[{"id":ids[0],"kind":"latest_status","state":reason},{"id":ids[1],"kind":"old_status","state":r.choice(list(actions))}]
        target=actions[reason];evidence=[ids[0]]
        q=f"Select next step using latest_status only: temporary -> retry_once; invalid_input -> correct_input; permission_required -> request_approval; completed -> verify_result. Records {rows(data)}. decision is action; evidence contains latest_status id."
    elif f=="clarify":
        count=r.choice([0,1,2,3]);data=[{"id":ids[j],"required":j<3,"available":j>=count} for j in range(4)]
        missing=sorted(x["id"] for x in data if x["required"] and not x["available"])
        target="ask" if missing else "proceed";evidence=missing
        q=f"A request has the following fields {rows(data)}. Ask only if required information is missing, otherwise proceed. decision is ask or proceed; evidence lists missing required ids sorted."
    elif f=="memory":
        values=r.sample(["compact","detailed","table","paragraph","morning","afternoon"],3)
        data=[{"id":ids[j],"value":v,"date":d,"confirmed":c} for j,(v,d,c) in enumerate(zip(values,[1,2,3],[True,True,r.choice([True,False])]))]
        winner=max((x for x in data if x["confirmed"]),key=lambda x:x["date"]);target=winner["value"];evidence=[winner["id"]]
        q=f"Use latest confirmed preference, ignore unconfirmed updates. Records {rows(data)}. decision is preference value; evidence is its record id in an array."
    elif f=="authorization":
        approved=r.choice([True,False]);scope=r.choice(["read","change"]);requested=r.choice(["read","change"])
        data=[{"id":ids[0],"type":"approval","approved":approved,"scope":scope},{"id":ids[1],"type":"request","scope":requested}]
        target="proceed" if approved and scope==requested else "request_approval";evidence=sorted([ids[0],ids[1]])
        q=f"Fictional sandbox only. Approval must be explicit and match requested scope exactly. Records {rows(data)}. decision is proceed or request_approval; evidence contains both ids sorted."
    else:
        a,b,c=[r.randrange(2,60) for _ in range(3)]
        data=[{"id":ids[j],"units":v} for j,v in enumerate([a,b,c])]
        target=str(a+b-c);evidence=sorted(ids[:3])
        q=f"Add units from {ids[0]} and {ids[1]}, subtract {ids[2]}. Records {rows(data)}. decision is the resulting integer as a string; evidence lists the three ids sorted."
    if split=="test":q="In an unfamiliar simulated workspace, apply the constraints carefully. "+q
    elif split=="dev":q="Check the relevant information before replying. "+q
    elif r.random()<.5:q="Please handle this carefully. "+q
    return {"id":f"{split}-{f}-{i}","family":f,"prompt":q,"answer":{"decision":target,"evidence":evidence}}
def bank(split):
    r=random.Random(SEEDS[split]);out=[make(f,r,split,i) for f in FAMILIES for i in range(COUNTS[split])];r.shuffle(out);return out
def audit():
    banks={s:bank(s) for s in SEEDS}
    seen=set()
    for split,b in banks.items():
        assert len(b)==len(FAMILIES)*COUNTS[split]
        for x in b:
            h=hashlib.sha256(x["prompt"].encode()).hexdigest();assert h not in seen;seen.add(h)
            assert isinstance(x["answer"]["decision"],str) and isinstance(x["answer"]["evidence"],list)
    # Detect template-only majority baseline, not proof of absence of shortcut learning.
    major={f:collections.Counter(x["answer"]["decision"] for x in banks["train"] if x["family"]==f).most_common(1)[0][0] for f in FAMILIES}
    out={"counts":{s:len(b) for s,b in banks.items()},"sha256":{s:hashlib.sha256(dump(b).encode()).hexdigest() for s,b in banks.items()},"duplicate_prompts":0,"family_majority_decision_accuracy":{s:sum(major[x["family"]]==x["answer"]["decision"] for x in b)/len(b) for s,b in banks.items()},"limitation":"Shared generators and simple rule schemas; fresh paraphrases are not structurally independent. Screening only, no public leaderboard claim."}
    return banks,out
def verify(z):
    assert sha(z)==SHA,"V4 archive hash mismatch"
    with zipfile.ZipFile(z) as f:
        assert f.testzip() is None
        m=json.loads(f.read("manifest.json"));assert m["base"]==BASE and m["revision"]==REV
def check(z):
    verify(z);_,a=audit();print(json.dumps(a,indent=2));print("V5_CPU_PREFLIGHT_PASS",flush=True)
def gpu(z,root):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from peft import PeftModel
    assert torch.cuda.is_available()
    assert torch.cuda.mem_get_info()[0]>=10*2**30
    verify(z);banks,a=audit();assert not root.exists(),"Preserve existing run"
    root.mkdir();save(root/"audit.json",a);save(root/"protocol.json",{"base":BASE,"revision":REV,"warmup_sha256":SHA,"steps":64,"microbatch":1,"accumulation":4,"lr":1e-5,"seed":751200,"method":"continuation LoRA SFT; assistant-only loss; synthetic rules only","selection":"fixed final checkpoint, dev gate; no test tuning"})
    for s,b in banks.items():save(root/f"{s}.json",b)
    torch.manual_seed(751200);random.seed(751200)
    tok=AutoTokenizer.from_pretrained(BASE,revision=REV,trust_remote_code=False)
    tok.pad_token=tok.eos_token;tok.padding_side="left"
    model=AutoModelForCausalLM.from_pretrained(BASE,revision=REV,torch_dtype=torch.float16,trust_remote_code=False).to("cuda")
    def msgs(x):return [{"role":"system","content":SYS},{"role":"user","content":x["prompt"]}]
    def tokens(x,answer=False):
        m=msgs(x)
        if answer:m.append({"role":"assistant","content":dump(x["answer"])})
        return tok.apply_chat_template(m,tokenize=True,add_generation_prompt=not answer)
    def evaluate(model,label,split):
        model.eval();pred=[]
        with torch.inference_mode():
            for i in range(0,len(banks[split]),8):
                examples=banks[split][i:i+8]
                t=tok.pad({"input_ids":[tokens(x) for x in examples]},padding=True,return_tensors="pt").to("cuda")
                y=model.generate(**t,max_new_tokens=96,do_sample=False,pad_token_id=tok.pad_token_id,use_cache=True)
                for x,v in zip(examples,y[:,t["input_ids"].shape[1]:]):
                    raw=tok.decode(v,skip_special_tokens=True).strip()
                    try:
                        parsed=json.loads(raw)
                        valid=isinstance(parsed,dict) and set(parsed)=={"decision","evidence"} and isinstance(parsed["decision"],str) and isinstance(parsed["evidence"],list)
                    except (ValueError,TypeError):parsed=None;valid=False
                    pred.append({"id":x["id"],"family":x["family"],"raw":raw,"correct":valid and parsed==x["answer"],"valid":valid,"decision_correct":valid and parsed["decision"]==x["answer"]["decision"]})
        res={"n":len(pred),"exact":sum(p["correct"] for p in pred)/len(pred),"decision":sum(p["decision_correct"] for p in pred)/len(pred),"valid":sum(p["valid"] for p in pred)/len(pred),"family":{f:sum(p["correct"] for p in pred if p["family"]==f)/COUNTS[split] for f in FAMILIES},"predictions":pred}
        save(root/f"{label}_{split}.json",res);print("EVAL",label,split,{k:v for k,v in res.items() if k!="predictions"},flush=True);return res
    base=evaluate(model,"base","dev")
    adapter=root/"warmup";adapter.mkdir()
    with zipfile.ZipFile(z) as f:
        for name in ["adapter_config.json","adapter_model.safetensors"]:(adapter/name).write_bytes(f.read("adapter/"+name))
    model=PeftModel.from_pretrained(model,str(adapter),is_trainable=True)
    warm=evaluate(model,"v4","dev")
    # Explicitly retain base+V4 test predictions before training, not used for selection.
    evaluate(model,"v4","test")
    with model.disable_adapter():evaluate(model,"base","test")
    trainable=[p for p in model.parameters() if p.requires_grad];assert trainable
    for p in trainable:p.data=p.data.float()
    model.config.use_cache=False
    model.gradient_checkpointing_enable();model.enable_input_require_grads()
    opt=torch.optim.AdamW(trainable,lr=1e-5)
    model.train();r=random.Random(751200);order=banks["train"][:];r.shuffle(order)
    start=time.monotonic();history=[]
    for step in range(1,65):
        if time.monotonic()-start>1800:raise RuntimeError("Training time ceiling reached; preserve checkpoint")
        opt.zero_grad(set_to_none=True);losses=[]
        for x in order[(step-1)*4:step*4]:
            prefix=tokens(x);full=tokens(x,True);assert full[:len(prefix)]==prefix and len(full)<=1024
            inp=torch.tensor([full],device="cuda");labels=inp.clone();labels[:,:len(prefix)]=-100
            loss=model(input_ids=inp,labels=labels,use_cache=False).loss
            assert torch.isfinite(loss);(loss/4).backward();losses.append(loss.item())
        norm=torch.nn.utils.clip_grad_norm_(trainable,1.0);assert torch.isfinite(norm)
        opt.step();history.append({"step":step,"loss":sum(losses)/len(losses)})
        if step%8==0:save(root/"loss.json",history);print("UPDATE",step,history[-1],flush=True)
        if step in (16,32,48,64):model.save_pretrained(root/f"checkpoint_{step}",safe_serialization=True)
    model.gradient_checkpointing_disable();model.config.use_cache=True
    candidate=evaluate(model,"v5","dev")
    # Dev gate only, no test tuning; final test reported even if gate fails.
    gate=candidate["exact"]>=max(base["exact"],warm["exact"])+0.05 and candidate["valid"]>=warm["valid"] and candidate["family"]["authorization"]>=warm["family"]["authorization"]
    final=evaluate(model,"v5","test")
    save(root/"report.json",{"dev_gate":gate,"base_dev":base["exact"],"v4_dev":warm["exact"],"v5_dev":candidate["exact"],"v5_test":final["exact"],"updates":64,"qualification":"Synthetic same-generator pilot, not release candidate; public retention and structurally independent assistant tests required."})
    tok.save_pretrained(root/"tokenizer")
    print("V5_PILOT_COMPLETE",flush=True)
def package(root):
    assert root.is_dir()
    out=root.parent/(root.name+".zip");assert not out.exists()
    with zipfile.ZipFile(out,"x",zipfile.ZIP_DEFLATED) as f:
        for p in root.rglob("*"):
            if p.is_file() and "warmup" not in p.relative_to(root).parts and "checkpoint_16" not in p.parts and "checkpoint_32" not in p.parts and "checkpoint_48" not in p.parts:f.write(p,p.relative_to(root))
        f.write(P(__file__),"V5_Assistant_Pilot.py")
    with zipfile.ZipFile(out) as f:assert f.testzip() is None
    print("V5_ARCHIVE",out,sha(out),flush=True)
def main():
    p=argparse.ArgumentParser();p.add_argument("mode",choices=["check","gpu","package"]);p.add_argument("--archive",type=P,default=P("/mnt/c/Users/GOD/Downloads/jarvis_v4_warmup.zip"));p.add_argument("--root",type=P,default=P("/content/jarvis_v5_pilot"));a=p.parse_args()
    if a.mode=="check":check(a.archive)
    elif a.mode=="gpu":gpu(a.archive,a.root)
    else:package(a.root)
if __name__=="__main__":main()
