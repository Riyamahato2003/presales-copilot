const form=document.querySelector('#form'),t=document.querySelector('#tender'),b=document.querySelector('#brochures');
const $=id=>document.getElementById(id);
t.onchange=()=>$('tname').textContent=t.files[0]?.name||'';
b.onchange=()=>$('bnames').textContent=[...b.files].map(x=>x.name).join(' · ');
let activeJob=null, generation=0;
function clearOutputs(){
  window.CopilotReview.reset();$('download').classList.add('hidden');
  $('resume').classList.add('hidden');$('run-count').textContent='';$('error').textContent='';
}
function startPoll(id){
  activeJob=id;sessionStorage.setItem('presales_job_id',id);
  $('submit').disabled=true;$('resume').disabled=false;
  $('progress').classList.remove('hidden');poll(id,0,++generation);
}
const previous=sessionStorage.getItem('presales_job_id');
if(previous) startPoll(previous);
form.onsubmit=async e=>{
  e.preventDefault();$('submit').disabled=true;activeJob=null;++generation;clearOutputs();
  $('progress').classList.remove('hidden');$('status').textContent='Uploading…';
  const fd=new FormData();fd.append('tender',t.files[0]);[...b.files].forEach(x=>fd.append('brochures',x));
  try{
    const r=await fetch('/api/jobs',{method:'POST',body:fd});const d=await r.json();
    if(!r.ok)throw Error(d.detail||'Upload failed ('+r.status+')');
    startPoll(d.job_id);
  }catch(x){$('error').textContent=x.message;$('submit').disabled=false;}
};
$('resume').onclick=async()=>{
  if(!activeJob)return;
  const id=activeJob;$('resume').disabled=true;$('submit').disabled=true;
  $('error').textContent='';
  try{
    const r=await fetch('/api/jobs/'+encodeURIComponent(id)+'/resume',{method:'POST',headers:{'X-Copilot-Resume':'1'}});
    const d=await r.json();if(!r.ok)throw Error(d.detail||'Resume failed ('+r.status+')');
    clearOutputs();$('status').textContent='Resuming…';startPoll(id);
  }catch(e){$('error').textContent=e.message;$('resume').disabled=false;$('submit').disabled=false;}
};
async function poll(id,errors,epoch){
  if(id!==activeJob||epoch!==generation)return;
  try{
    const r=await fetch('/api/jobs/'+encodeURIComponent(id),{cache:'no-store'});
    if(!r.ok)throw Error('Status check failed ('+r.status+')');
    const j=await r.json();if(id!==activeJob||epoch!==generation)return;
    const labels={complete:'Matrix ready',partial:'Partial matrix — unfinished rows remain',interrupted:'Run interrupted — resume available',failed:'Run failed',queued:'Waiting to start…',running:'Analyzing uploaded evidence…'};
    $('status').textContent=labels[j.status]||'Unknown run status';
    $('logs').textContent=(j.logs||[]).join('\n');
    $('error').textContent=j.error||'';
    if(typeof j.total_rows==='number')$('run-count').textContent=(j.completed_rows||0)+' of '+j.total_rows+' assessments completed · '+(j.reused_rows||0)+' restored in the last attempt';
    if(j.status==='complete'||j.status==='partial'){
      const a=$('download');a.href=j.download;a.classList.remove('hidden');
      a.textContent=j.status==='partial'?'Download partial Excel draft ↓':'Download Excel matrix ↓';
      window.CopilotReview.load(id);$('submit').disabled=false;
      if(j.status==='partial')$('resume').classList.remove('hidden');
      return;
    }
    if(j.status==='failed'||j.status==='interrupted'){
      $('resume').classList.remove('hidden');$('submit').disabled=false;return;
    }
    setTimeout(()=>poll(id,0,epoch),2000);
  }catch(e){
    if(id!==activeJob||epoch!==generation)return;
    if(errors<5){$('error').textContent='Connection interrupted; retrying status check ('+(errors+1)+'/5)…';setTimeout(()=>poll(id,errors+1,epoch),3000);}
    else{$('error').textContent='Could not reconnect. Refresh this tab to check the saved job.';$('submit').disabled=false;}
  }
}
