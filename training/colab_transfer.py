"""Verified resumable transfers using the installed Colab CLI. Run in WSL.
No GPU allocation, authentication changes, or public file server.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import shutil

CLI = str(Path.home()/".local/bin/colab")
CHUNK = 8*1024*1024
MARK = "JARVIS_TRANSFER_RESULT="
def digest(p):
    with open(p,"rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

def run(*args, capture=False):
    p = subprocess.run([CLI,*map(str,args)], check=True,
                       stdout=subprocess.PIPE if capture else None, text=True,
                       timeout=300)
    return p.stdout if capture else None

def remote(session, code):
    with tempfile.TemporaryDirectory() as d:
        f=Path(d)/"transfer.py"
        f.write_text("exec(" + repr(code) + ", {'__name__': '__main__'})\n",encoding="utf-8")
        out=run("exec","-s",session,"-f",f,"--timeout","120",capture=True)
    rows=[s.split(MARK,1)[1].strip() for s in out.splitlines() if MARK in s]
    if len(rows)!=1:
        raise RuntimeError("Remote verification result missing; check CLI session and authentication.")
    return json.loads(rows[0])

PRELUDE = """
from pathlib import Path
import os, hashlib, json, shutil, tempfile
def digest(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()
def result(x):
    print('JARVIS_TRANSFER_RESULT='+json.dumps(x))
"""
def check_remote_path(value):
    p=PurePosixPath(value)
    if not p.is_absolute() or ".." in p.parts or p.parts[:2]!=("/", "content") or len(p.parts)<3:
        raise ValueError("Use an explicit file path under /content.")
    if not re.fullmatch(r"/content/[A-Za-z0-9_. /-]+",str(p)):
        raise ValueError("Remote path contains unsupported characters.")
    return str(p)

def parts(p, folder):
    rows=[]
    with p.open("rb") as f:
        i=0
        while b:=f.read(CHUNK):
            name=f"part_{i:06d}.bin"
            (folder/name).write_bytes(b)
            rows.append([name,len(b),hashlib.sha256(b).hexdigest()])
            i+=1
    return rows

def upload(a):
    p=Path(a.local).resolve(strict=True)
    assert p.is_file(), "Source must be a file"
    dst=check_remote_path(a.remote)
    h=digest(p); size=p.stat().st_size
    if a.sha256 and h!=a.sha256.lower(): raise ValueError("Local SHA-256 mismatch")
    print(f"Source {p}: {size} bytes SHA256={h}",flush=True)
    if a.dry_run: return
    stage=f"/content/.jarvis_transfer/{h}"
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp); rows=parts(p,folder)
        cfg=dict(dst=dst,stage=stage,rows=rows,hash=h,size=size,replace=a.replace)
        setup=PRELUDE+f"\nc={cfg!r}\n"+"""
p=Path(c['dst']); s=Path(c['stage'])
if p.is_file() and digest(p)==c['hash']:
    result({'complete':True})
elif p.exists() and (not p.is_file() or not c['replace']):
    result({'error':'Destination exists and differs; use --replace only if intended.'})
else:
    s.mkdir(parents=True,exist_ok=True)
    missing=[]
    for n,size,h in c['rows']:
        q=s/n
        if not q.is_file() or q.stat().st_size!=size or digest(q)!=h:
            missing.append(n)
    result({'complete':False,'missing':missing})
"""
        state=remote(a.session,setup)
        if "error" in state: raise RuntimeError(state["error"])
        if state["complete"]:
            print("Destination already verified."); return
        missing=set(state["missing"])
        for i,(name,n,hh) in enumerate(rows,1):
            if name in missing:
                print(f"Uploading {i}/{len(rows)}",flush=True)
                run("upload","-s",a.session,folder/name,stage+"/"+name)
        finish=PRELUDE+f"\nc={cfg!r}\n"+"""
p=Path(c['dst']); s=Path(c['stage'])
if p.exists() and not c['replace'] and digest(p)!=c['hash']:
    raise RuntimeError('Destination changed')
p.parent.mkdir(parents=True,exist_ok=True)
with tempfile.NamedTemporaryFile(dir=p.parent,prefix='.jarvis_',delete=False) as f:
    tmp=Path(f.name)
    try:
        for n,size,h in c['rows']:
            q=s/n
            if q.stat().st_size!=size or digest(q)!=h: raise ValueError(n+' corrupt; rerun transfer')
            with q.open('rb') as r: shutil.copyfileobj(r,f)
        f.flush()
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
if tmp.stat().st_size!=c['size'] or digest(tmp)!=c['hash']:
    tmp.unlink(missing_ok=True)
    raise ValueError('Reassembled file mismatch')
if p.exists() and digest(p)!=c['hash']:
    if not c['replace']:
        tmp.unlink(); raise ValueError('Destination exists')
    backup=p.with_name(p.name+'.previous-'+digest(p)[:12])
    if not backup.exists(): shutil.copy2(p,backup)
os.replace(tmp,p)
result({'size':p.stat().st_size,'sha256':digest(p)})
"""
        end=remote(a.session,finish)
        if end!={"size":size,"sha256":h}: raise RuntimeError("Final verification failed")
        print("VERIFIED",end,flush=True)

def download(a):
    src=check_remote_path(a.remote)
    dest=Path(a.local).resolve()
    if dest.exists(): raise FileExistsError("Choose a new local destination; existing files are preserved.")
    if a.dry_run: print("Download plan:",src,"->",dest); return
    cfg=dict(src=src,chunk=CHUNK,expected=a.sha256.lower() if a.sha256 else None)
    info=remote(a.session,PRELUDE+f"\nc={cfg!r}\n"+"""
p=Path(c['src'])
h=digest(p)
if c['expected'] and h!=c['expected']: raise ValueError('Remote hash mismatch')
s=Path('/content/.jarvis_transfer')/('download-'+h);s.mkdir(parents=True,exist_ok=True)
rows=[]
with p.open('rb') as f:
    i=0
    while b:=f.read(c['chunk']):
        n=f'part_{i:06d}.bin'; q=s/n; hh=hashlib.sha256(b).hexdigest()
        if not q.is_file() or digest(q)!=hh: q.write_bytes(b)
        rows.append([n,len(b),hh]);i+=1
result({'hash':h,'size':p.stat().st_size,'stage':str(s),'rows':rows})
""")
    dest.parent.mkdir(parents=True,exist_ok=True)
    stage=dest.parent/(".jarvis_download_"+info["hash"])
    stage.mkdir(exist_ok=True)
    for i,(name,n,h) in enumerate(info["rows"],1):
        q=stage/name
        if not q.is_file() or q.stat().st_size!=n or digest(q)!=h:
            print(f"Downloading {i}/{len(info['rows'])}",flush=True)
            run("download","-s",a.session,info["stage"]+"/"+name,q)
        if q.stat().st_size!=n or digest(q)!=h: raise ValueError(name+" corrupt; rerun")
    with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False,prefix=".jarvis_") as f:
        temp=Path(f.name)
        for name,_,_ in info["rows"]:
            with (stage/name).open("rb") as r: shutil.copyfileobj(r,f)
    if temp.stat().st_size!=info["size"] or digest(temp)!=info["hash"]:
        temp.unlink(); raise ValueError("Final download mismatch")
    if dest.exists(): temp.unlink(); raise FileExistsError(dest)
    os.link(temp,dest); temp.unlink()
    print("VERIFIED",dest,info["hash"],flush=True)

def selftest():
    global CHUNK
    CHUNK=13
    with tempfile.TemporaryDirectory() as d:
        p=Path(d)/"source"; p.write_bytes(bytes(range(256)))
        folder=Path(d)/"chunks";folder.mkdir()
        rows=parts(p,folder)
        out=b"".join((folder/n).read_bytes() for n,_,_ in rows)
        assert hashlib.sha256(out).hexdigest()==digest(p)
        assert all((folder/n).stat().st_size==s and digest(folder/n)==h for n,s,h in rows)
        assert len(rows)==20
        for bad in ["/etc/passwd","/content/../etc/passwd","/content"]:
            try: check_remote_path(bad)
            except ValueError: continue
            raise AssertionError(bad)
    print("PASS: chunk reconstruction, per-part SHA-256, path validation")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="action",required=True)
    sub.add_parser("selftest")
    sub.add_parser("sessions")
    for action in ["upload","download"]:
        q=sub.add_parser(action);q.add_argument("--session",required=True)
        q.add_argument("--local",required=True);q.add_argument("--remote",required=True)
        q.add_argument("--sha256");q.add_argument("--dry-run",action="store_true")
        if action=="upload": q.add_argument("--replace",action="store_true")
    a=p.parse_args()
    if a.action=="selftest": selftest()
    elif a.action=="sessions": run("sessions")
    elif a.action=="upload": upload(a)
    else: download(a)

if __name__=="__main__": main()
