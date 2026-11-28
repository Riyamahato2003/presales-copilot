"""Synthetic restart, quota and HTTP reservation regressions."""
import json
import time
import uuid

import pymupdf
import pytest
from fastapi.testclient import TestClient

import webapp
from copilot.llm import FakeLLM, QuotaExceeded
from copilot.pipeline import run_pipeline
from copilot.requirements_extract import SYSTEM as REQ_SYSTEM


@pytest.fixture
def inputs(tmp_path):
    tender=tmp_path/"tender.pdf"
    offer=tmp_path/"offer.pdf"
    for path,text in [(tender,"Travel minimum 25 mm\nVoltage at least 5 V"),
                      (offer,"Travel: 110 mm\nVoltage: 12 V")]:
        with pymupdf.open() as d:
            d.new_page().insert_text((40,70),text)
            d.save(path)
    return tender,offer,tmp_path/"output.xlsx",tmp_path/"checkpoint.sqlite"


def responder(calls, stop=None):
    def response(prompt,system):
        if system==REQ_SYSTEM:
            calls.append("extract")
            return [
                dict(clause_ref="A",clause_text="Travel minimum 25 mm",parameter="Travel",
                     required_value="25 mm",category="technical",priority="mandatory"),
                dict(clause_ref="B",clause_text="Voltage at least 5 V",parameter="Voltage",
                     required_value="5 V",category="technical",priority="mandatory"),
            ]
        if "Parameter: Voltage" in prompt:
            calls.append("voltage")
            if stop:
                raise stop
        else:
            calls.append("travel")
        return dict(status="Not found",offered_value="",evidence_chunk_id="",evidence_quote="",
                    reasoning="Synthetic test response.",confidence=.9)
    return FakeLLM(response)


def run(inputs,llm):
    t,b,o,c=inputs
    return run_pipeline(llm,str(t),[str(b)],str(o),checkpoint_path=c,model_name="synthetic",log=lambda *_:None)


def test_quota_resume_reuses_only_completed_assessments(inputs):
    first=[]
    result=run(inputs,responder(first,QuotaExceeded("synthetic")))
    assert first==["extract","travel","voltage"]
    assert result["meta"]["run_status"]=="partial"
    assert result["meta"]["completed_rows"]==1
    assert result["results"]["offer"][1]["run_state"]=="api_error"
    second=[]
    result=run(inputs,responder(second))
    assert second==["voltage"]
    assert result["meta"]["reused_rows"]==1
    assert result["meta"]["run_status"]=="complete"
    third=[]
    result=run(inputs,responder(third))
    assert third==[]
    assert result["meta"]["reused_rows"]==2


def test_interruption_before_export_restores_committed_rows(inputs):
    calls=[]
    with pytest.raises(KeyboardInterrupt):
        run(inputs,responder(calls,KeyboardInterrupt()))
    assert not inputs[2].exists()
    again=[]
    result=run(inputs,responder(again))
    assert again==["voltage"]
    assert result["meta"]["reused_rows"]==1


def test_changed_source_cannot_reuse_checkpoint(inputs):
    run(inputs,responder([]))
    with pymupdf.open() as d:
        d.new_page().insert_text((40,70),"Different specification")
        d.save(inputs[1])
    with pytest.raises(ValueError,match="Checkpoint does not match"):
        run(inputs,responder([]))


def test_provider_error_remains_retryable(inputs):
    result=run(inputs,responder([],RuntimeError("temporary provider failure")))
    assert result["meta"]["run_status"]=="partial"
    again=[]
    result=run(inputs,responder(again))
    assert again==["voltage"]
    assert result["meta"]["run_status"]=="complete"


def test_restore_and_resume_http_reservation(tmp_path,monkeypatch):
    monkeypatch.setenv("APP_ENV","production")
    monkeypatch.setenv("COPILOT_ACCESS_PASSWORD","test-only")
    monkeypatch.setenv("MAX_DAILY_JOBS","2")
    monkeypatch.setattr(webapp,"JOBS",tmp_path)
    monkeypatch.setattr(webapp,"state",{})
    jid=uuid.uuid4().hex
    folder=tmp_path/jid
    folder.mkdir()
    for name in ("00_tender.pdf","01_offer.pdf"):
        (folder/name).write_bytes(b"%PDF-1.7 synthetic")
    now=time.time()
    initial={"status":"running","created_at":now,"attempts":[now],"logs":[],
             "inputs":["00_tender.pdf","01_offer.pdf"]}
    (folder/"state.json").write_text(json.dumps(initial))
    webapp.restore_jobs()
    assert webapp.state[jid]["status"]=="interrupted"
    assert json.loads((folder/"state.json").read_text())["status"]=="interrupted"
    threads=[]
    class DummyThread:
        def __init__(self,**kw): self.kw=kw
        def start(self): threads.append(self.kw)
    monkeypatch.setattr(webapp,"threading",type("ThreadStub",(),{"Thread":DummyThread}))
    client=TestClient(webapp.app)
    route=f"/api/jobs/{jid}/resume"
    auth=("copilot","test-only")
    hdr={"X-Copilot-Resume":"1"}
    assert client.post(route,headers=hdr).status_code==401
    assert client.post(route,auth=auth).status_code==403
    assert client.post(route,headers=hdr,auth=auth).status_code==200
    assert len(threads)==1
    assert threads[0]["args"][1]==folder/"00_tender.pdf"
    assert json.loads((folder/"state.json").read_text())["status"]=="queued"
    assert client.post(route,headers=hdr,auth=auth).status_code==409
    webapp.state[jid]["status"]="partial"
    assert client.post(route,headers=hdr,auth=auth).status_code==429
    assert len(threads)==1
