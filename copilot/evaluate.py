"""Offline benchmark. Reference labels are not automatically ground truth."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from .models import STATUSES
from .numeric import prepare


def canonical(text: str) -> str:
    # Only formatting normalization. Preserve case, sign, units and numbers.
    return " ".join(prepare(text.replace("ROW:", " ").replace("||", " ")).split())


def unique_map(items, key):
    result = {}
    for item in items:
        k = item[key]
        if k in result:
            raise ValueError("Duplicate ID in benchmark input: " + str(k))
        result[k] = item
    return result


def evaluate(results_json: str, gold_json: str, product: str | None = None, min_sim: float = 0.6) -> dict:
    """Legacy min_sim argument retained, but fuzzy matches are never auto-scored."""
    res = json.loads(Path(results_json).read_text(encoding="utf-8"))
    gold = json.loads(Path(gold_json).read_text(encoding="utf-8"))
    if product is None:
        if len(res["results"]) != 1:
            raise ValueError("Specify --product for multi-product analyses.")
        product = next(iter(res["results"]))
    reqs = unique_map(res["requirements"], "req_id")
    matches = unique_map(res["results"][product], "req_id")
    if not gold["rows"]:
        raise ValueError("Benchmark contains no reference rows.")
    if set(matches) - set(reqs):
        raise ValueError("Assessment refers to an unknown requirement.")
    reference_kind = gold.get("reference_kind", "unverified_reference")
    if reference_kind not in ("unverified_reference", "supplier_self_assessment", "independently_reviewed"):
        raise ValueError("Unknown reference kind.")
    candidates = []
    for g in gold["rows"]:
        if not g["clause"].strip() or g["status"] not in STATUSES:
            raise ValueError("Reference clause and valid status are required.")
        if reference_kind == "independently_reviewed" and not str(g.get("source_reference", "")).strip():
            raise ValueError("Independently reviewed labels require source references.")
        ref = g.get("clause_ref")
        ids = [rid for rid,r in reqs.items() if canonical(r["clause_text"]) == canonical(g["clause"])
               and (not ref or canonical(r["clause_ref"]) == canonical(ref))]
        # Manual alignment can resolve paraphrases/duplicate clauses, but only
        # when the reference reviewer explicitly confirms that alignment.
        if g.get("req_id"):
            rid = g["req_id"]
            if rid in ids or (g.get("mapping_confirmed") is True and rid in reqs):
                ids = [rid]
            else:
                ids = []
        candidates.append(ids)
    use_counts = Counter(ids[0] for ids in candidates if len(ids)==1)
    rows, confusion = [], Counter()
    for g, ids in zip(gold["rows"],candidates):
        row = {"clause":g["clause"],"gold":g["status"],"tool":None,"ok":False,"unsafe":False,
               "req_id":None,"alignment":"unmatched","run_state":"not_assessed",
               "citation_match":None,"note":g.get("note","")}
        if len(ids)>1 or (len(ids)==1 and use_counts[ids[0]]>1):
            row["alignment"]="ambiguous"
        elif len(ids)==1:
            rid=ids[0]
            row["req_id"]=rid
            row["alignment"]="matched"
            m=matches.get(rid)
            if m:
                row["run_state"]=m.get("run_state","unknown")
                if row["run_state"]=="completed":
                    status=m["status"]
                    if status not in STATUSES:
                        raise ValueError("Unknown assessment status.")
                    row["tool"]=status
                    row["ok"]=status==g["status"]
                    row["unsafe"]=status=="Compliant" and g["status"]!="Compliant"
                    confusion[(g["status"],status)]+=1
                    expected=g.get("expected_evidence")
                    if expected:
                        # Exact reference agreement, not an independent truth
                        # check. Require explicit document and quote.
                        if not expected.get("source_file") or not expected.get("quote"):
                            raise ValueError("Expected evidence requires source_file and quote.")
                        row["citation_match"]=(m.get("source_file")==expected["source_file"]
                            and canonical(m.get("evidence_quote",""))==canonical(expected["quote"])
                            and ("page" not in expected or m.get("page")==expected["page"]))
        rows.append(row)
    n=len(rows)
    aligned=sum(r["alignment"]=="matched" for r in rows)
    scored=sum(r["tool"] is not None for r in rows)
    exact=sum(r["ok"] for r in rows)
    citation=[r["citation_match"] for r in rows if r["citation_match"] is not None]
    return {
        "product":product,"reference_kind":reference_kind,"gold_rows":n,
        "matched_requirements":aligned,"reference_alignment_rate":round(aligned/n,3),
        "scored_rows":scored,"incomplete_rows":aligned-scored,
        "ambiguous":sum(r["alignment"]=="ambiguous" for r in rows),
        "unmatched":sum(r["alignment"]=="unmatched" for r in rows),
        "exact_match":exact,"accuracy":round(exact/n,3),
        "agreement_among_scored":round(exact/scored,3) if scored else None,
        "unsafe_compliant":sum(r["unsafe"] for r in rows),
        "abstentions":sum(r["tool"] in ("Needs human review","Not found") for r in rows),
        "citation_reference_checks":len(citation),"citation_reference_matches":sum(citation),
        "rows":rows,"confusion":{f"{a} -> {b}":c for (a,b),c in sorted(confusion.items())},
    }


def print_report(rep: dict) -> None:
    print(f"\nProduct: {rep['product']} | reference: {rep['reference_kind']} | rows: {rep['gold_rows']}")
    print(f"Aligned: {rep['matched_requirements']} | scored: {rep['scored_rows']} | incomplete: {rep['incomplete_rows']}")
    print(f"Unmatched: {rep['unmatched']} | ambiguous: {rep['ambiguous']}")
    print(f"Exact status agreement across all reference rows: {rep['exact_match']}/{rep['gold_rows']} ({rep['accuracy']:.0%})")
    print(f"Compliant disagreements: {rep['unsafe_compliant']} | abstentions: {rep['abstentions']}")
    print(f"Citation reference agreement: {rep['citation_reference_matches']}/{rep['citation_reference_checks']} (not independent citation verification)")
    print("Reference agreement is not a certified accuracy or completeness claim.")
    for r in rep["rows"]:
        mark="OK " if r["ok"] else "!! " if r["unsafe"] else "-- "
        print(f"{mark}ref={r['gold']:<18} tool={str(r['tool']):<18} {r['alignment']}/{r['run_state']} | {r['clause'][:70]}")
