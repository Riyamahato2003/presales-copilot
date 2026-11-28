/* Private evidence review. All source/model strings are rendered as text. */
(() => {
  const $ = id => document.getElementById(id);
  let result = null, job = "", revision = 0, selected = -1, reviews = null;
  const inspected = new Set(), objectUrls = [];
  const statuses = ["Compliant","Partial","Non-compliant","Not found","Needs human review"];
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }
  function clearPreview() { while(objectUrls.length) URL.revokeObjectURL(objectUrls.pop()); }
  function reset() {
    ++revision; clearPreview(); result=null; reviews=null; job=""; selected=-1; inspected.clear();
    $("review").classList.add("hidden"); $("review-detail").replaceChildren();
    $("review-list").replaceChildren(); $("review-product").replaceChildren();
    $("review-search").value=""; $("review-status").value="";
    $("review-message").textContent=""; $("reviewed-download").classList.add("hidden"); $("review-summary").textContent="";
  }
  function entries() {
    return result?.results?.[$("review-product").value] || [];
  }
  function reqFor(row) { return result.requirements.find(r=>r.req_id===row.req_id)||{}; }
  function key(i) { return $("review-product").value + ":" + i; }
  async function load(id) {
    reset(); job=id; const epoch=revision;
    $("review").classList.remove("hidden");
    $("review-message").textContent="Loading review results…";
    try {
      const r=await fetch("/api/jobs/"+encodeURIComponent(id)+"/results",{cache:"no-store"});
      if(!r.ok) throw Error("Review results unavailable ("+r.status+").");
      const data=await r.json();
      if(epoch!==revision) return;
      result=data;
      try {
        const reviewResponse=await fetch("/api/jobs/"+encodeURIComponent(id)+"/reviews",{cache:"no-store"});
        if(reviewResponse.ok){const saved=await reviewResponse.json();if(epoch!==revision)return;reviews=saved;}
      } catch (_) { /* No writable review state until explicitly loaded. */ }
      if(epoch!==revision)return;
      renderReviewSummary();
      for(const product of Object.keys(data.results)) {
        const o=el("option",product);o.value=product;$("review-product").append(o);
      }
      $("review-message").textContent="AI-generated draft. Inspect both sources before making a compliance decision.";
      renderList(true);
    } catch(e) {
      if(epoch===revision) $("review-message").textContent=e.message;
    }
  }
  function currentReview(product,reqId) {
    return reviews?.latest.find(e=>e.product===product&&e.req_id===reqId);
  }
  function renderReviewSummary(){
    $("review-summary").textContent=reviews?reviews.reviewed+" of "+reviews.total+" reviewer decisions recorded · "+reviews.unresolved+" unresolved":"Permanent review unavailable until a complete analysis is loaded.";
    const link=$("reviewed-download");
    link.classList.toggle("hidden",!reviews?.all_reviewed);
    if(reviews?.all_reviewed)link.href="/api/jobs/"+encodeURIComponent(job)+"/reviewed-download";
  }
  function renderList(auto) {
    if(!result) return;
    const rows=entries(), filter=$("review-status").value, q=$("review-search").value.toLowerCase();
    const filtered=rows.map((r,i)=>({r,i,req:reqFor(r)})).filter(({r,req})=>
      (!filter || r.status===filter) && (!q || [r.req_id,req.parameter,req.clause_text,r.status].join(" ").toLowerCase().includes(q)));
    $("review-count").textContent=filtered.length+" of "+rows.length+" requirements · "+rows.filter((_,i)=>inspected.has(key(i))).length+" inspected in this tab";
    const list=$("review-list");list.replaceChildren();
    if(!filtered.some(x=>x.i===selected)) selected=auto&&filtered.length?filtered[0].i:-1;
    for(const {r,i,req} of filtered) {
      const b=el("button",null,"review-row"+(i===selected?" active":"")); b.type="button";
      b.setAttribute("aria-pressed",String(i===selected));
      b.append(el("strong",r.req_id+" · "+(req.parameter||"Requirement")),
               el("span",r.status+(currentReview($("review-product").value,r.req_id)?" · Reviewed":"")+(inspected.has(key(i))?" · Inspected":""),"row-status"));
      b.onclick=()=>{selected=i;renderList(false);renderDetail();};
      list.append(b);
    }
    if(!filtered.length) list.append(el("p","No matching requirements."));
    if(auto||selected<0) renderDetail();
  }
  function field(parent, label, value) {
    if(value==null||value==="") return;
    parent.append(el("h4",label),el("p",value));
  }
  async function preview(parent, side, row, req, epoch, product) {
    const source=side==="tender"?req.source_file:row.source_file;
    const page=side==="tender"?req.source_page:row.page;
    const regions=side==="tender"?req.source_regions:row.evidence_regions;
    if(!source || !page || !source.toLowerCase().endsWith(".pdf")) {
      parent.append(el("p","PDF preview unavailable. Inspect the original file locally; no physical page is inferred.","muted"));
      return;
    }
    const button=el("button","Show source page","preview-button");button.type="button";parent.append(button);
    button.onclick=async()=>{
      button.disabled=true;
      try {
        const query=new URLSearchParams({product,row:String(selected),side});
        const r=await fetch("/api/jobs/"+encodeURIComponent(job)+"/evidence?"+query,{cache:"no-store"});
        if(!r.ok) throw Error("Source page unavailable ("+r.status+").");
        const blob=await r.blob();
        if(epoch!==revision) return;
        const url=URL.createObjectURL(blob);objectUrls.push(url);
        const img=el("img");img.src=url;img.alt=side+" original PDF page "+page;
        img.className="source-image";
        const note=el("p",r.headers.get("X-Evidence-Highlight")==="region"?
          "Highlighted whole source region(s), not exact quote coordinates.":"Page-level reference only; no exact highlight.","muted");
        button.replaceWith(note,img);
      } catch(e) {
        if(epoch===revision){button.disabled=false;parent.append(el("p",e.message,"muted"));}
      }
    };
  }
  function renderDetail() {
    const epoch=++revision;clearPreview();
    const detail=$("review-detail");detail.replaceChildren();
    const row=entries()[selected];
    if(!row){detail.append(el("p","Choose a requirement to inspect."));return;}
    const req=reqFor(row),product=$("review-product").value;
    detail.append(el("h3",row.req_id+" · "+(req.parameter||"Requirement")),
                  el("p","Draft assessment: "+row.status+" · Run: "+row.run_state,"review-verdict"));
    const pair=el("div",null,"evidence-pair"),left=el("section",null,"evidence-card"),right=el("section",null,"evidence-card");
    left.append(el("h3","Tender requirement"));field(left,"Clause",req.clause_text);
    field(left,"Required value",req.required_value);field(left,"Source",[req.source_file,req.source_locator|| (req.source_page?"PDF page "+req.source_page:"")].filter(Boolean).join(" · "));
    right.append(el("h3","Supplier evidence"));field(right,"Quoted evidence",row.evidence_quote||"No supporting quotation established.");
    field(right,"Offered value",row.offered_value);field(right,"Source",[row.source_file,row.evidence_locator||(row.page?"PDF page "+row.page:"")].filter(Boolean).join(" · "));
    preview(left,"tender",row,req,epoch,product);preview(right,"supplier",row,req,epoch,product);
    pair.append(left,right);detail.append(pair);
    const analysis=el("section",null,"evidence-card");
    analysis.append(el("h3","Verification & review"));
    field(analysis,"Model reasoning",row.reasoning);field(analysis,"Numerical check",row.numeric_outcome);
    field(analysis,"Numerical explanation",row.numeric_detail);field(analysis,"Evidence coverage",row.coverage_note);
    field(analysis,"Supplier commitment",row.commitment_state);field(analysis,"Verifier notes",row.verifier_note);
    field(analysis,"Extraction notes",row.extraction_note||req.extraction_note);
    for(const f of row.evidence_signals||[]) {
      const box=el("div",null,"review-signal");box.append(el("strong",f.kind.replaceAll("_"," ")),
        el("p",f.excerpt),el("small",[f.source_file,f.locator].filter(Boolean).join(" · ")),el("p",f.detail));analysis.append(box);
    }
    if(row.evidence_scan_limited) analysis.append(el("p","Evidence scan limited; inspect remaining material.","review-signal"));
    detail.append(analysis);
    const mark=el("button",inspected.has(key(selected))?"Undo inspection marker":"Mark as inspected (this tab)","preview-button");
    mark.type="button";mark.onclick=()=>{const k=key(selected);if(inspected.has(k))inspected.delete(k);else inspected.add(k);renderList(false);mark.textContent=inspected.has(k)?"Undo inspection marker":"Mark as inspected (this tab)";};
    detail.append(mark,el("p","Inspection markers are temporary, not approvals. They do not change the verdict or Excel export.","muted"));
    renderDecision(detail,product,row,epoch);
  }
  function renderDecision(detail,product,row,epoch){
    const panel=el("section",null,"evidence-card decision-card");
    panel.append(el("h3","Permanent reviewer decision"));
    detail.append(panel);
    if(!reviews){panel.append(el("p","Finish the analysis or reload the job to enable permanent review.","muted"));return;}
    const current=currentReview(product,row.req_id);
    if(current) {
      field(panel,"Latest reviewer decision",current.status);
      field(panel,"Recorded",current.reviewer+" · "+current.recorded_at+" · Revision "+current.revision);
    }
    const status=el("select");status.id="decision-status";
    for(const label of ["Choose decision",...statuses]){
      const o=el("option",label);o.value=label==="Choose decision"?"":label;status.append(o);
    }
    status.value=current?.status||"";
    const reviewer=el("input");reviewer.id="decision-reviewer";reviewer.maxLength=80;reviewer.value=current?.reviewer||"";
    const reason=el("textarea");reason.id="decision-reason";reason.maxLength=2000;reason.rows=3;
    reason.value=current?.reason||"";
    const value=el("input");value.id="decision-value";value.maxLength=500;value.value=current?.reviewed_value||"";
    const reference=el("textarea");reference.id="decision-reference";reference.maxLength=1000;reference.rows=2;
    reference.value=current?.evidence_reference||"";
    function input(label,control){const l=el("label",label,"decision-label");l.htmlFor=control.id;panel.append(l,control);}
    input("Reviewer decision",status);input("Reviewer name / label (self-reported)",reviewer);
    input("Reviewed offered value (optional)",value);input("Reason for decision or correction",reason);input("Source document and page / clause supporting the decision",reference);
    const checked=el("input");checked.type="checkbox";checked.id="decision-checked";
    const consent=el("label",null,"decision-confirm");consent.htmlFor=checked.id;
    consent.append(checked,el("span","I inspected the original material and accept responsibility for this recorded decision. Missing evidence remains unresolved."));
    panel.append(consent);
    const save=el("button","Record reviewer decision","preview-button");save.type="button";panel.append(save);
    const message=el("p","","muted");message.setAttribute("role","status");panel.append(message);
    save.onclick=async()=>{
      if(!status.value||!reviewer.value.trim()||reason.value.trim().length<5||!checked.checked){message.textContent="Choose a decision, enter your name and reason, and confirm source inspection.";return;}
      if(["Compliant","Partial","Non-compliant"].includes(status.value)&&!reference.value.trim()){message.textContent="A source reference is required for this decision.";return;}
      save.disabled=true;message.textContent="Saving…";
      const targetJob=job;
      try{
        const r=await fetch("/api/jobs/"+encodeURIComponent(targetJob)+"/reviews",{method:"POST",headers:{"Content-Type":"application/json","X-Copilot-Review":"1"},body:JSON.stringify({product,req_id:row.req_id,expected_revision:current?.revision||0,status:status.value,reviewer:reviewer.value,reason:reason.value,evidence_reference:reference.value,reviewed_value:value.value,source_checked:true})});
        const d=await r.json();
        if(!r.ok)throw Error(typeof d.detail==="string"?d.detail:"Could not save decision ("+r.status+").");
        if(job!==targetJob)return;
        reviews=d;renderReviewSummary();
        renderList(false);renderDetail();
      }catch(e){if(epoch===revision){message.textContent=e.message;save.disabled=false;}}
    };
    const events=reviews.history.filter(e=>e.product===product&&e.req_id===row.req_id).slice().reverse();
    if(events.length){
      const history=el("details");history.append(el("summary","Decision history ("+events.length+")"));
      for(const e of events){
        const box=el("div",null,"review-signal");
        box.append(el("strong","Revision "+e.revision+" · "+e.status),el("p",e.reason),el("p",e.reviewed_value),el("p",e.evidence_reference),el("small",e.reviewer+" · "+e.recorded_at));
        history.append(box);
      }panel.append(history);
    }
    panel.append(el("p","Recorded decisions are human judgments, not certified compliance. The original AI draft remains unchanged.","muted"));
  }
  $("review-product").onchange=()=>{selected=-1;renderList(true);};
  $("review-status").onchange=()=>renderList(true);
  $("review-search").oninput=()=>renderList(true);
  window.CopilotReview={load,reset};
})();