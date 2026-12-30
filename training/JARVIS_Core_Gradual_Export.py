
EXPORT_GGUF=True
assert RUN_DIR==Path('/content/jarvis_core_gradual_v2')
eligible={c['cycle'] for c in final_reports if c['eligible_for_further_testing']}
stages=[s for s in stages if s['cycle'] in eligible]
assert stages,'No passing candidate; no quantization.'
stages=[min(stages,key=lambda x:x['parameters'])]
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
    assert (converter_env/'bin/python').exists(),'Converter preflight was not completed.'
    conv_python=converter_env/'bin/python'
    converter=build_root/'convert_hf_to_gguf.py'
    assert converter.exists(),'Pinned converter script not found. Preserve dense models and inspect upstream release.'
    req=build_root/'requirements'/'requirements-convert_hf_to_gguf.txt'
    subprocess.run([str(conv_python),str(converter),'--help'],stdout=subprocess.DEVNULL,check=True)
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


sd=RUN_DIR/f"cycle_{stages[0]['cycle']}"
q=sd/'candidate-Q4_K_M.gguf'
assert q.exists()
make_transfer(q,f"cycle_{stages[0]['cycle']}-Q4_K_M.gguf")
make_transfer(RUN_DIR/'quantized_comparison.json','quantized_comparison.json')
print('EXPORT_COMPLETE',stages[0]['cycle'],flush=True)
