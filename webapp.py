"""Browser interface for Pre-Sales Copilot."""
from __future__ import annotations
import base64, hmac, json, logging, os, threading, time, uuid, zipfile, re
from io import BytesIO
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from copilot.llm import GeminiLLM, QuotaExceeded
from copilot.pipeline import run_pipeline
from copilot.evidence_view import job_folder, read_result, resolve_evidence, render_preview
from copilot.review_store import Decision, get_reviews, save_review, reviewed_workbook

ROOT=Path(__file__).resolve().parent
JOBS=Path(os.getenv('COPILOT_DATA_DIR',str(ROOT/'data'/'web_jobs')))
try: JOBS.mkdir(parents=True,exist_ok=True)
except OSError: pass
app=FastAPI(title='Pre-Sales Copilot')
app.mount('/static',StaticFiles(directory=ROOT/'web'),name='static')
state={}; lock=threading.Lock(); logging.basicConfig(level=logging.INFO)

def persist(jid, strict=False):
    folder=JOBS/jid
    try:
        temp=folder/'.state.tmp'
        temp.write_text(json.dumps(state[jid]),encoding='utf-8')
        temp.replace(folder/'state.json')
    except OSError:
        logging.exception('Could not persist job state')
        if strict: raise

def restore_jobs():
    if not JOBS.exists(): return
    for f in JOBS.glob('*/state.json'):
        try:
            if not re.fullmatch(r'[0-9a-f]{32}',f.parent.name) or f.parent.is_symlink() or f.is_symlink(): continue
            saved=json.loads(f.read_text(encoding='utf-8'))
            if saved.get('status') in ('queued','running'):
                saved.update(status='interrupted',download=None,error='Server restarted. Resume the same job to restore completed assessments.')
            state[f.parent.name]=saved
            if saved.get('status') == 'interrupted': persist(f.parent.name)
        except Exception:
            logging.warning('Ignoring unreadable job state: %s',f)

restore_jobs()

@app.middleware('http')
async def access_and_size_guard(request: Request, call_next):
    password=os.getenv('COPILOT_ACCESS_PASSWORD','')
    if os.getenv('APP_ENV','').lower()=='production' and not password:
        from starlette.responses import PlainTextResponse
        return PlainTextResponse('Service is not configured with an access password.',status_code=503)
    if password:
        auth=request.headers.get('authorization','')
        try:
            scheme, token=auth.split(' ',1)
            user, supplied=base64.b64decode(token,validate=True).decode().split(':',1)
        except Exception:
            user=supplied=''
            scheme=''
        if scheme.lower()!='basic' or user!='copilot' or not hmac.compare_digest(supplied,password):
            from starlette.responses import Response
            return Response('Authentication required',status_code=401,headers={'WWW-Authenticate':'Basic realm="Pre-Sales Copilot"'})
    length=request.headers.get('content-length')
    try: too_large=bool(length and int(length)>30*1024*1024)
    except ValueError: too_large=True
    if too_large:
        from starlette.responses import PlainTextResponse
        return PlainTextResponse('Upload is too large (30 MB total limit).',status_code=413)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Frame-Options'] = 'DENY'
    return response

@app.get('/',response_class=HTMLResponse)
def home(): return (ROOT/'web'/'index.html').read_text(encoding='utf-8')

def execute(jid,tender,brochures,out):
    def log(msg):
        with lock:
            state[jid]['logs'].append(str(msg))
            state[jid]['logs']=state[jid]['logs'][-500:]
            persist(jid)
    llm=None
    try:
        with lock: state[jid]['status']='running'; persist(jid)
        folder=JOBS/jid
        llm=GeminiLLM(cache_path=folder/'provider_cache.sqlite')
        result=run_pipeline(llm,str(tender),[str(p) for p in brochures],str(out),log=log,
                            model_name=llm.model,checkpoint_path=folder/'checkpoint.sqlite')
        meta=result['meta']
        with lock:
            state[jid].update(status=meta['run_status'],download=f'/api/jobs/{jid}/download',
                              completed_rows=meta['completed_rows'],total_rows=meta['total_rows'],
                              reused_rows=meta['reused_rows'],error=None)
            persist(jid)
    except QuotaExceeded:
        with lock:
            state[jid].update(status='interrupted',download=None,error='Provider quota exhausted before the matrix was generated. Resume after quota is available.')
            persist(jid)
    except Exception:
        logging.exception('Job failed')
        with lock: state[jid].update(status='failed',download=None,error=f'Run failed. Resume if the cause has been resolved, or contact the administrator with job ID {jid}.'); persist(jid)
    finally:
        if llm is not None:
            llm.cache.db.close()


def reserve_attempt(jid):
    """Caller holds lock; bound new and resumed provider runs together."""
    from datetime import datetime, timezone
    today=datetime.now(timezone.utc).date()
    def today_epoch(value):
        return datetime.fromtimestamp(value,timezone.utc).date()==today
    count=sum(sum(today_epoch(t) for t in s.get('attempts',[s.get('created_at',0)])) for s in state.values())
    if count>=max(1,int(os.getenv('MAX_DAILY_JOBS','5'))):
        raise HTTPException(429,'Daily run-attempt limit reached. Try again after the limit resets.')
    if any(s.get('status') in ('queued','running') for s in state.values()):
        raise HTTPException(429,'Another run is in progress.')
    if jid in state and len(state[jid].get('attempts',[]))>=20:
        raise HTTPException(429,'This job has reached its resume limit.')


def resume_inputs(jid):
    folder=job_folder(JOBS,jid)
    saved=state[jid]
    names=saved.get('inputs')
    if not isinstance(names,list) or not 2<=len(names)<=6:
        raise HTTPException(409,'This older job has no saved input manifest; upload again.')
    paths=[]
    for i,name in enumerate(names):
        if not isinstance(name,str) or not name.startswith(f'{i:02d}_') or Path(name).name!=name or '/' in name or chr(92) in name:
            raise HTTPException(409,'Invalid stored input manifest.')
        path=folder/name
        if path.is_symlink() or not path.is_file() or path.resolve().parent!=folder.resolve():
            raise HTTPException(409,'Original input unavailable; upload again.')
        paths.append(path)
    return paths


@app.post('/api/jobs/{jid}/resume')
def resume_job(jid:str, request:Request):
    # Custom same-origin request header prevents cross-site form submissions
    # from spending provider quota using a browser's cached Basic credentials.
    if request.headers.get('x-copilot-resume')!='1':
        raise HTTPException(403,'Resume must be initiated from the workspace.')
    with lock:
        if jid not in state: raise HTTPException(404,'Job not found')
        if state[jid].get('status') not in ('partial','interrupted','failed'):
            raise HTTPException(409,'Job is not resumable.')
        paths=resume_inputs(jid)
        reserve_attempt(jid)
        previous=dict(state[jid])
        state[jid]['attempts']=[*previous.get('attempts',[previous.get('created_at',0)]),time.time()]
        state[jid].update(status='queued',error=None,download=None)
        try: persist(jid, strict=True)
        except OSError:
            state[jid]=previous
            raise HTTPException(503,'Unable to save job state; resume was not started.')
    threading.Thread(target=execute,args=(jid,paths[0],paths[1:],JOBS/jid/'compliance_matrix.xlsx'),daemon=True).start()
    return {'job_id':jid,'status':'queued'}

def valid_file(filename:str, content:bytes)->bool:
    suffix=Path(filename).suffix.lower()
    if suffix=='.pdf': return content.startswith(b'%PDF-')
    if suffix=='.doc': return content.startswith(bytes.fromhex('d0cf11e0a1b11ae1'))
    if suffix in {'.docx','.xlsx'} and content.startswith(b'PK'):
        try:
            with zipfile.ZipFile(BytesIO(content)) as z:
                info=z.infolist()
                if len(info)>10000 or sum(i.file_size for i in info)>100*1024*1024:
                    return False
                if any(i.compress_size and i.file_size/i.compress_size>1000 for i in info):
                    return False
                names={i.filename for i in info}
                return ('word/document.xml' in names) if suffix=='.docx' else ('xl/workbook.xml' in names)
        except zipfile.BadZipFile: return False
    return False

@app.post('/api/jobs')
async def create_job(tender: UploadFile=File(...),brochures: list[UploadFile]=File(...)):
    if not JOBS.exists(): raise HTTPException(503,'Job storage is unavailable on this host.')
    if not brochures: raise HTTPException(400,'Upload at least one brochure or offer.')
    cutoff=time.time()-7*24*60*60
    with lock:
        for old in JOBS.iterdir():
            if not old.is_dir() or old.is_symlink() or not re.fullmatch(r'[0-9a-f]{32}',old.name): continue
            try:
                meta=state.get(old.name,{})
                last=max([*(meta.get('attempts') or [meta.get('created_at',old.stat().st_mtime)]),meta.get('last_review_at',0)])
                if meta.get('status') not in ('queued','running') and last<cutoff:
                    import shutil
                    shutil.rmtree(old)
                    state.pop(old.name,None)
            except (OSError,ValueError): pass
    if len(brochures)>5: raise HTTPException(400,'Upload no more than five manufacturer documents per run.')
    with lock:
        reserve_attempt(None)
    files=[tender,*brochures]; allowed={'.pdf','.doc','.docx','.xlsx'}
    if any(Path(f.filename or '').suffix.lower() not in allowed for f in files):
        raise HTTPException(400,'Only PDF, DOC, DOCX, and XLSX files are supported.')
    payloads=[]; total=0
    for f in files:
        content=await f.read(15*1024*1024+1)
        total+=len(content)
        if len(content)>15*1024*1024 or total>30*1024*1024:
            raise HTTPException(413,'Each file must be under 15 MB and total upload under 30 MB.')
        if not valid_file(f.filename or '',content):
            raise HTTPException(400,f'File content does not match supported format: {Path(f.filename or "file").name}')
        payloads.append(content)
    jid=uuid.uuid4().hex; folder=JOBS/jid; folder.mkdir(parents=True)
    def safe_name(i, upload):
        name=Path(upload.filename or f'document_{i}').name
        clean=''.join(c for c in Path(name).stem if c.isalnum() or c in ' ._-()').strip(' .')[:90]
        return f'{i:02d}_{clean or "document"}{Path(name).suffix.lower()}'
    tp=folder/safe_name(0,tender); tp.write_bytes(payloads[0])
    bp=[]
    for i,f in enumerate(brochures,1):
        p=folder/safe_name(i,f); p.write_bytes(payloads[i]); bp.append(p)
    with lock:
        try:
            reserve_attempt(None)
        except HTTPException:
            import shutil
            shutil.rmtree(folder,ignore_errors=True)
            raise
        now=time.time()
        state[jid]={'status':'queued','logs':[],'error':None,'download':None,'created_at':now,'attempts':[now],'inputs':[tp.name,*[p.name for p in bp]]}
        try: persist(jid, strict=True)
        except OSError:
            import shutil
            state.pop(jid,None)
            shutil.rmtree(folder,ignore_errors=True)
            raise HTTPException(503,'Unable to save job state; run was not started.')
    threading.Thread(target=execute,args=(jid,tp,bp,folder/'compliance_matrix.xlsx'),daemon=True).start()
    return {'job_id':jid,'status':'queued'}

@app.get('/api/jobs/{jid}')
def get_job(jid:str):
    with lock:
        if jid not in state: raise HTTPException(404,'Job not found')
        return dict(state[jid])

@app.get('/api/jobs/{jid}/download')
def download(jid:str):
    with lock:
        if state.get(jid,{}).get('status') not in ('complete','partial'): raise HTTPException(409,'Output not ready')
    p=JOBS/jid/'compliance_matrix.xlsx'
    if not p.is_file(): raise HTTPException(404,'Output not found')
    return FileResponse(p,filename='compliance_matrix.xlsx')

def completed_folder(jid: str):
    folder = job_folder(JOBS, jid)
    with lock:
        if jid not in state:
            raise HTTPException(404, "Job not found")
        if state[jid].get("status") not in ("complete", "partial"):
            raise HTTPException(409, "Output not ready")
    return folder


@app.get('/api/jobs/{jid}/results')
def job_results(jid: str):
    return JSONResponse(read_result(completed_folder(jid)))


@app.get('/api/jobs/{jid}/evidence')
def evidence_preview(jid: str, product: str, row: int, side: Literal["tender", "supplier"]):
    folder = completed_folder(jid)
    path, page, regions = resolve_evidence(folder, read_result(folder), product, row, side)
    image, highlighted = render_preview(path, page, regions)
    return Response(image, media_type="image/png",
                    headers={"X-Evidence-Highlight": "region" if highlighted else "page-only"})

def review_folder(jid: str):
    # Caller holds lock to serialize review/export against retention cleanup.
    folder = job_folder(JOBS, jid)
    if jid not in state:
        raise HTTPException(404, "Job not found")
    if state[jid].get("status") != "complete":
        raise HTTPException(409, "Finish analysis before recording reviewer decisions.")
    return folder


@app.get('/api/jobs/{jid}/reviews')
def job_reviews(jid: str):
    with lock:
        folder = review_folder(jid)
        return get_reviews(folder, read_result(folder))


@app.post('/api/jobs/{jid}/reviews')
def record_review(jid: str, decision: Decision, request: Request):
    if request.headers.get('x-copilot-review') != '1':
        raise HTTPException(403, "Review must be initiated from the workspace.")
    with lock:
        folder = review_folder(jid)
        result = save_review(folder, read_result(folder), decision)
        state[jid]['last_review_at'] = time.time()
        persist(jid)
        return result


@app.get('/api/jobs/{jid}/reviewed-download')
def download_reviewed(jid: str):
    with lock:
        folder = review_folder(jid)
        content = reviewed_workbook(folder, read_result(folder))
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="reviewed_compliance_draft.xlsx"'})
