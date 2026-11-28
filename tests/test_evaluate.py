"""Offline evaluation must not inflate accuracy through fuzzy or incomplete matches."""
import json
import pytest
from copilot.evaluate import evaluate


def fixture(tmp_path, clauses, gold, states=None, statuses=None):
    reqs=[dict(req_id=f"R{i}",clause_text=c,clause_ref=str(i)) for i,c in enumerate(clauses,1)]
    matches=[dict(req_id=r["req_id"],status=(statuses or ["Compliant"]*len(reqs))[i],
                  run_state=(states or ["completed"]*len(reqs))[i],
                  source_file="offer.pdf",page=2,evidence_quote="Travel: 110 mm") for i,r in enumerate(reqs)]
    r=tmp_path/"result.json"; g=tmp_path/"gold.json"
    r.write_text(json.dumps({"requirements":reqs,"results":{"offer":matches}}))
    g.write_text(json.dumps(gold))
    return str(r),str(g)


def test_numeric_or_unit_changes_do_not_match(tmp_path):
    paths=fixture(tmp_path,["Travel minimum 25 mm","Power minimum 8 mW"],{"rows":[
        {"clause":"Travel minimum 20 mm","status":"Compliant"},
        {"clause":"Power minimum 8 MW","status":"Compliant"}]})
    rep=evaluate(*paths)
    assert rep["unmatched"]==2 and rep["scored_rows"]==0
    assert rep["accuracy"]==0 and rep["agreement_among_scored"] is None


def test_duplicate_reference_cannot_score_same_requirement_twice(tmp_path):
    paths=fixture(tmp_path,["Travel minimum 25 mm"],{"rows":[
        {"clause":"Travel minimum 25 mm","status":"Compliant"},
        {"clause":"Travel minimum 25 mm","status":"Compliant"}]})
    rep=evaluate(*paths)
    assert rep["ambiguous"]==2 and rep["exact_match"]==0


def test_incomplete_rows_not_scored(tmp_path):
    paths=fixture(tmp_path,["Travel minimum 25 mm","Warranty"],{"rows":[
        {"clause":"Travel minimum 25 mm","status":"Non-compliant"},
        {"clause":"Warranty","status":"Needs human review"}]},
        states=["completed","not_run"],statuses=["Compliant","Needs human review"])
    rep=evaluate(*paths)
    assert rep["matched_requirements"]==2 and rep["incomplete_rows"]==1
    assert rep["unsafe_compliant"]==1 and rep["exact_match"]==0
    assert rep["scored_rows"]==1


def test_duplicate_clause_requires_explicit_alignment(tmp_path):
    paths=fixture(tmp_path,["Warranty","Warranty"],{"rows":[
        {"clause":"Warranty","clause_ref":"2","status":"Compliant"}]})
    assert evaluate(*paths)["rows"][0]["req_id"]=="R2"


def test_manual_mapping_and_citation_reference(tmp_path):
    paths=fixture(tmp_path,["Travel minimum 25 mm"],{"reference_kind":"independently_reviewed","rows":[
        {"clause":"Travel specification","req_id":"R1","mapping_confirmed":True,
         "source_reference":"Tender page 1, item 1; offer page 2","status":"Compliant",
         "expected_evidence":{"source_file":"offer.pdf","page":2,"quote":"Travel: 110 mm"}}]})
    rep=evaluate(*paths)
    assert rep["reference_kind"]=="independently_reviewed" and rep["exact_match"]==1
    assert rep["citation_reference_checks"]==1 and rep["citation_reference_matches"]==1


def test_independent_reference_requires_source(tmp_path):
    paths=fixture(tmp_path,["Warranty"],{"reference_kind":"independently_reviewed","rows":[
        {"clause":"Warranty","status":"Compliant"}]})
    with pytest.raises(ValueError,match="source references"):
        evaluate(*paths)
