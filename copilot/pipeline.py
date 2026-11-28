from __future__ import annotations

import json
import os
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from .checkpoint import identity, open_checkpoint
from .export import write_workbook
from .ingest import ingest_file
from .match import match_requirement
from .models import MatchResult, Requirement
from .llm import QuotaExceeded
from .requirements_extract import extract_requirements
from .retrieve import Index
from .source_layout import link_requirements


def incomplete(req, product, error=False):
    return MatchResult(status="Needs human review", offered_value="", evidence_chunk_id="",
                       evidence_quote="", reasoning="No completed assessment; provider quota exhausted.",
                       confidence=0.0, req_id=req.req_id, product=product,
                       verifier_note="Provider quota exhausted; resume after quota is available.",
                       extraction_note=req.extraction_note, run_state="api_error" if error else "not_run")


def run_pipeline(llm, tender: str, brochures: list[str], out_xlsx: str, top_k: int = 6,
                 model_name: str = "", log=print, checkpoint_path=None) -> dict:
    if len({Path(b).stem for b in brochures}) != len(brochures):
        raise ValueError("Product file stems must be unique.")
    context = open_checkpoint(checkpoint_path, identity(llm, tender, brochures, top_k, model_name)) if checkpoint_path else nullcontext(None)
    with context as cp:
        return _run(llm, tender, brochures, out_xlsx, top_k, model_name, log, cp)


def _run(llm, tender, brochures, out_xlsx, top_k, model_name, log, cp):
    reqs = cp.requirements() if cp else None
    if reqs is None:
        log(f"Reading tender: {Path(tender).name}")
        tender_chunks = ingest_file(tender)
        if not tender_chunks:
            raise ValueError("No readable tender content.")
        tender_ocr = any(c.kind == "ocr" for c in tender_chunks)
        reqs = extract_requirements(llm, "\n".join(c.text for c in tender_chunks if c.kind != "pdf_table"))
        if not reqs:
            raise ValueError("No requirements extracted; inspect the tender before proceeding.")
        link_requirements(reqs, tender_chunks)
        if tender_ocr:
            for r in reqs:
                r.extraction_note = (r.extraction_note + " OCR used in tender; verify requirement against source page.").strip()
        if cp:
            cp.save_requirements(reqs)
    else:
        log(f"Resumed {len(reqs)} checkpointed requirements")
    log(f"  extracted {len(reqs)} requirements")

    results: dict[str, list[MatchResult]] = {}
    quota_stopped = False
    reused = 0
    for b in brochures:
        product = Path(b).stem
        rows = []
        index = None
        for i, r in enumerate(reqs, 1):
            saved = cp.row(product, r.req_id) if cp else None
            if saved is not None:
                reused += 1
                rows.append(saved)
                log(f"  [{product}] {i}/{len(reqs)} {r.req_id}: restored checkpoint")
                continue
            if quota_stopped:
                rows.append(incomplete(r, product))
                continue
            try:
                if index is None:
                    chunks = ingest_file(b)
                    log(f"Brochure {Path(b).name}: {len(chunks)} chunks")
                    index = Index(chunks, llm, product)
                log(f"  [{product}] {i}/{len(reqs)} {r.req_id} {r.parameter[:40]}")
                match = match_requirement(llm, r, index, k=top_k)
            except QuotaExceeded:
                log(f"  Provider quota exhausted at {r.req_id}; unfinished rows can be resumed.")
                quota_stopped = True
                rows.append(incomplete(r, product, error=True))
                continue
            match.extraction_note = r.extraction_note
            if r.extraction_note and match.status in {"Compliant", "Partial", "Non-compliant"}:
                match.verifier_note = (match.verifier_note + f" Downgraded from {match.status}: tender extraction requires review.").strip()
                match.status = "Needs human review"
            if cp:
                cp.save_row(match)
            rows.append(match)
        results[product] = rows

    total = sum(len(v) for v in results.values())
    completed = sum(m.run_state == "completed" for v in results.values() for m in v)
    meta = {"tender": Path(tender).name, "model": model_name, "run_at": datetime.now().isoformat(timespec="seconds"),
            "run_status": "complete" if completed == total else "partial",
            "completed_rows": completed, "total_rows": total, "reused_rows": reused}
    payload = {"meta": meta, "requirements": [r.model_dump() for r in reqs],
               "results": {p: [m.model_dump() for m in ms] for p, ms in results.items()}}
    output = Path(out_xlsx)
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_xlsx = output.with_name("." + output.stem + ".tmp.xlsx")
    tmp_json = output.with_name("." + output.stem + ".tmp.json")
    try:
        write_workbook(str(tmp_xlsx), reqs, results, meta)
        tmp_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_xlsx, output)
        os.replace(tmp_json, output.with_suffix(".json"))
    finally:
        tmp_xlsx.unlink(missing_ok=True)
        tmp_json.unlink(missing_ok=True)
    log(f"Completed {completed}/{total} rows; reused {reused}. Wrote {output.name}.")
    return payload
