from pathlib import Path
import importlib.util,tempfile,shutil,io,contextlib,json,types
p=Path(__file__).with_name('colab_transfer.py')
src=p.read_text(encoding='utf-8')
old='f.write_text(code,encoding="utf-8")'
new='f.write_text("exec(" + repr(code) + ", {\'__name__\': \'__main__\'})\\n",encoding="utf-8")'
if old in src:
 updated=src.replace(old,new,1)
 compile(updated,str(p),'exec')
 p.write_text(updated,encoding='utf-8')
spec=importlib.util.spec_from_file_location('transfer',p)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
m.selftest()
m.CHUNK=16
with tempfile.TemporaryDirectory() as d:
 root=Path(d); cloud=root/'cloud';cloud.mkdir()
 def mapped(s): return str(s).replace('/content',cloud.as_posix(),1)
 def fake_remote(session,code):
  out=io.StringIO()
  with contextlib.redirect_stdout(out): exec(code.replace('/content',cloud.as_posix()),{'__name__':'__main__'})
  return json.loads(out.getvalue().split(m.MARK)[1])
 calls=[]
 def fake_run(*args,**kwargs):
  action=args[0]; a,b=args[-2:];calls.append(action)
  if action=='upload': shutil.copyfile(a,mapped(b))
  elif action=='download': shutil.copyfile(mapped(a),b)
  else: raise AssertionError(action)
 m.remote=fake_remote;m.run=fake_run
 src=root/'source.zip';src.write_bytes(bytes(range(70)))
 dest=cloud/'checkpoint.zip';dest.write_bytes(b'incomplete')
 a=types.SimpleNamespace(local=str(src),remote='/content/checkpoint.zip',session='test',sha256=m.digest(src),dry_run=False,replace=True)
 m.upload(a)
 assert dest.read_bytes()==src.read_bytes()
 assert list(cloud.glob('checkpoint.zip.previous-*'))[0].read_bytes()==b'incomplete'
 calls.clear();m.upload(a);assert not calls
 dest.unlink()
 stage=cloud/'.jarvis_transfer'/m.digest(src)
 (stage/'part_000001.bin').write_bytes(b'bad')
 calls.clear();m.upload(a);assert calls==['upload']
 out=root/'download.zip'
 a.local=str(out);m.download(a);assert out.read_bytes()==src.read_bytes()
 print('PASS: simulated end-to-end upload, corrupted chunk retry, original backup, idempotent upload and download')
