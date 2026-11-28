"""Scope and cross-excerpt review signals, with synthetic sources only."""
from copilot.models import Chunk, Requirement, RawMatch, MatchResult
from copilot.scope_review import scan, apply_review
from copilot.match import match_requirement
from copilot.llm import FakeLLM
from copilot.retrieve import Index


def requirement(parameter="Calibration kit", clause="Calibration kit required", category="technical"):
    return Requirement(req_id="R1", clause_ref="1", parameter=parameter, clause_text=clause,
                       required_value="", category=category, priority="mandatory")


def chunk(cid, text, section="", **kw):
    return Chunk(id=cid, source_file="sample.pdf", page=int(cid[1:]), text=text, section=section, **kw)


def match(req, status="Compliant"):
    return MatchResult(req_id=req.req_id, product="sample", status=status, offered_value="",
                       evidence_chunk_id="c1" if status != "Not found" else "",
                       evidence_quote="Calibration kit included" if status != "Not found" else "",
                       reasoning="model proposal", confidence=.9)


def test_exclusions_and_options_are_relevant_not_blanket():
    req = requirement()
    chunks = [chunk("c1","Calibration kit included"),
              chunk("c2","Calibration kit",section="Optional accessories"),
              chunk("c3","Spare cable not included"),
              chunk("c4","Calibration kit",section="Not included in scope of supply")]
    flags, limited = scan(req,chunks)
    assert not limited
    assert {(f.kind,f.chunk_id) for f in flags} == {("optional","c2"),("exclusion","c4")}
    result = apply_review(req,match(req),flags,limited,retrieved_count=4)
    assert result.status == "Needs human review"
    assert result.evidence_signals[0].source_file == "sample.pdf"


def test_qualitative_warranty_claim_requires_offer_confirmation():
    req = requirement("Warranty","Warranty for equipment", "warranty")
    result = apply_review(req,match(req),[],False,retrieved_count=1)
    assert result.status == "Needs human review"
    assert result.commitment_state == "requires_offer_confirmation"


def test_missing_evidence_is_not_noncompliance():
    req = requirement()
    result = apply_review(req,match(req,"Not found"),[],False,retrieved_count=2)
    assert result.status == "Not found"
    assert result.coverage_state == "not_found_in_retrieved_evidence"
    assert "does not prove absence" in result.coverage_note


def test_conflicting_numeric_candidates_both_referenced():
    req = requirement("Travel","Travel minimum 25 mm")
    flags, limited = scan(req,[chunk("c1","Travel: 110 mm"),chunk("c2","Travel: 20 mm"),
                               chunk("c3","Height: 20 mm")])
    assert not limited
    assert {f.chunk_id for f in flags if f.kind=="potential_conflict"} == {"c1","c2"}
    assert apply_review(req,match(req),flags,limited,retrieved_count=3).status == "Needs human review"


def test_form_echo_cannot_create_scope_signal():
    flags,_=scan(requirement(),[chunk("c1","Calibration kit excluded",is_form=True)])
    assert not flags


def test_scan_limit_prevents_clearance(monkeypatch):
    monkeypatch.setattr("copilot.scope_review.MAX_LINES",1)
    req=requirement()
    flags,limited=scan(req,[chunk("c1","Calibration kit included\nCalibration kit optional")])
    assert limited
    assert apply_review(req,match(req),flags,limited,retrieved_count=1).status=="Needs human review"


def test_signal_outside_top_k_is_shown_and_vetoes_llm():
    req=requirement()
    chunks=[chunk("c1","Calibration kit is supplied as standard."),chunk("c2","Calibration kit",section="Optional accessories")]
    def response(prompt,system):
        assert "[c2]" in prompt
        return dict(status="Compliant",offered_value="",evidence_chunk_id="c1",
                    evidence_quote="Calibration kit is supplied as standard.",reasoning="model proposal",confidence=.99)
    llm=FakeLLM(response)
    idx=Index(chunks,llm,"sample")
    idx.search=lambda *args,**kwargs:[chunks[0]]
    result=match_requirement(llm,req,idx,k=1)
    assert result.status=="Needs human review"
    assert result.evidence_retrieved_count==2
    assert any(f.chunk_id=="c2" for f in result.evidence_signals)
