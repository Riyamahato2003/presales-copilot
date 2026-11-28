"""Protected review workflow, immutable draft and audit export tests."""
import json
import time
import uuid
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

import webapp
from copilot.models import Requirement, MatchResult

AUTH=("copilot","test-password")
HDR={"X-Copilot-Review":"1"}


@pytest.fixture
def case(tmp_path,monkeypatch):
    monkeypatch.setenv("APP_ENV","production")
    monkeypatch.setenv("COPILOT_ACCESS_PASSWORD","test-password")
    monkeypatch.setattr(webapp,"JOBS",tmp_path)
    jid=uuid.uuid4().hex
    folder=tmp_path/jid
    folder.mkdir()
    reqs=[Requirement(req_id=f"R{i}",clause_ref=str(i),parameter="Travel",clause_text="Minimum travel 25 mm",
                      required_value="25 mm",category="technical",priority="mandatory") for i in (1,2)]
    matches=[MatchResult(req_id=r.req_id,product="01_offer",status="Compliant",offered_value="110 mm",
                        evidence_chunk_id="c1",evidence_quote="Travel: 110 mm",confidence=.9,reasoning="synthetic") for r in reqs]
    payload={"requirements":[r.model_dump() for r in reqs],"results":{"01_offer":[m.model_dump() for m in matches]}}
    path=folder/"compliance_matrix.json"
    path.write_text(json.dumps(payload))
    monkeypatch.setattr(webapp,"state",{jid:{"status":"complete","created_at":time.time()}})
    return TestClient(webapp.app),f"/api/jobs/{jid}",folder,payload,jid


def decision(**changes):
    data=dict(product="01_offer",req_id="R1",expected_revision=0,status="Partial",
              reviewer="Test engineer",reason="Configuration needs confirmation.",
              evidence_reference="Offer page 1",reviewed_value="25 mm",source_checked=True)
    data.update(changes)
    return data


def test_auth_validation_and_partial_run_gate(case):
    c,root,folder,_,jid=case
    assert c.get(root+"/reviews").status_code==401
    assert c.post(root+"/reviews",json=decision(),headers=HDR).status_code==401
    assert c.post(root+"/reviews",json=decision(),auth=AUTH).status_code==403
    assert c.post(root+"/reviews",json=decision(source_checked=False),headers=HDR,auth=AUTH).status_code==422
    assert c.post(root+"/reviews",json=decision(evidence_reference=" "),headers=HDR,auth=AUTH).status_code==422
    assert c.post(root+"/reviews",json=decision(reason="     "),headers=HDR,auth=AUTH).status_code==422
    assert c.post(root+"/reviews",json=decision(req_id="missing"),headers=HDR,auth=AUTH).status_code==404
    webapp.state[jid]["status"]="partial"
    assert c.get(root+"/reviews",auth=AUTH).status_code==409
    assert c.post(root+"/reviews",json=decision(),headers=HDR,auth=AUTH).status_code==409
    assert c.get(root+"/reviewed-download",auth=AUTH).status_code==409


def test_revision_history_export_and_original_unchanged(case):
    c,root,folder,_,jid=case
    original=(folder/"compliance_matrix.json").read_bytes()
    assert c.get(root+"/reviews",auth=AUTH).json()["reviewed"]==0
    assert c.get(root+"/reviewed-download",auth=AUTH).status_code==409
    first=c.post(root+"/reviews",json=decision(),headers=HDR,auth=AUTH)
    assert first.status_code==200
    assert first.json()["latest"][0]["revision"]==1
    assert c.post(root+"/reviews",json=decision(),headers=HDR,auth=AUTH).status_code==409
    second=c.post(root+"/reviews",json=decision(expected_revision=1,status="Non-compliant",reason="=1+100",reviewed_value="20 mm"),headers=HDR,auth=AUTH)
    assert second.status_code==200
    assert second.json()["latest"][0]["previous_status"]=="Partial"
    assert c.get(root+"/reviewed-download",auth=AUTH).status_code==409
    assert c.post(root+"/reviews",json=decision(req_id="R2",status="Not found",evidence_reference=""),headers=HDR,auth=AUTH).status_code==200
    # New client and fresh state restore from disk.
    webapp.state.clear()
    webapp.restore_jobs()
    c=TestClient(webapp.app)
    state=c.get(root+"/reviews",auth=AUTH).json()
    assert state["all_reviewed"] and state["reviewed"]==2 and state["unresolved"]==1
    assert len(state["history"])==3
    assert (folder/"compliance_matrix.json").read_bytes()==original
    r=c.get(root+"/reviewed-download",auth=AUTH)
    assert r.status_code==200 and r.headers["cache-control"]=="no-store"
    wb=load_workbook(BytesIO(r.content))
    matrix=wb["Reviewed matrix"]
    assert matrix["E2"].value=="Compliant"
    assert matrix["I2"].value=="Non-compliant"
    assert matrix["J2"].value=="20 mm"
    assert matrix["K2"].value=="=1+100" and matrix["K2"].data_type=="s"
    assert wb["Decision history"].max_row==4
    assert (folder/"compliance_matrix.json").read_bytes()==original


def test_changed_result_cannot_inherit_reviews(case):
    c,root,folder,payload,_=case
    assert c.post(root+"/reviews",json=decision(),headers=HDR,auth=AUTH).status_code==200
    payload["results"]["01_offer"][0]["offered_value"]="20 mm"
    (folder/"compliance_matrix.json").write_text(json.dumps(payload))
    assert c.get(root+"/reviews",auth=AUTH).status_code==409
    assert c.post(root+"/reviews",json=decision(expected_revision=1),headers=HDR,auth=AUTH).status_code==409


def test_incomplete_payload_cannot_be_reviewed(case):
    c,root,folder,payload,_=case
    payload["results"]["01_offer"][1]["run_state"]="not_run"
    (folder/"compliance_matrix.json").write_text(json.dumps(payload))
    assert c.get(root+"/reviews",auth=AUTH).status_code==409
