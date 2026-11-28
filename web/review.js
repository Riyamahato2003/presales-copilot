/* Private evidence review. All source/model strings are rendered as text. */
(() => {
  const $ = id => document.getElementById(id);
  let result = null, job = "", revision = 0, selected = -1;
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
    ++revision; clearPreview(); result=null; job=""; selected=-1; inspected.clear();
    $("review").classList.add("hidden"); $("review-detail").replaceChildren();
    $("review-list").replaceChildren(); $("review-product").replaceChildren();
    $("review-search").value=""; $("review-status").value="";
    $("review-message").textContent="";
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
      for(const product of Object.keys(data.results)) {
        const o=el("option",product);o.value=product;$("review-product").append(o);
      }
      $("review-message").textContent="AI-generated draft. Inspect both sources before making a compliance decision.";
      renderList(true);
    } catch(e) {
      if(epoch===revision) $("review-message").textContent=e.message;
    }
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
               el("span",r.status+(inspected.has(key(i))?" · Inspected":""),"row-status"));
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
  }
  $("review-product").onchange=()=>{selected=-1;renderList(true);};
  $("review-status").onchange=()=>renderList(true);
  $("review-search").oninput=()=>renderList(true);
  window.CopilotReview={load,reset};
})();