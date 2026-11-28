"""Private evidence API regression tests with generated documents."""
import json
import uuid

import pymupdf
import pytest
from fastapi.testclient import TestClient

import webapp
from copilot.models import Requirement, MatchResult


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("COPILOT_ACCESS_PASSWORD", "test-password")
    monkeypatch.setattr(webapp, "JOBS", tmp_path)
    jid=uuid.uuid4().hex
    folder=tmp_path/jid
    folder.mkdir()
    for name, text in [("00_tender.pdf","Travel minimum 25 mm"),("01_offer.pdf","Travel: 110 mm")]:
        with pymupdf.open() as d:
            p=d.new_page(width=400,height=300)
            p.insert_text((40,70), text)
            d.save(folder/name)
    req=Requirement(req_id="R1",clause_ref="1",clause_text="Travel minimum 25 mm",
                    parameter="Travel",required_value="25 mm",category="technical",priority="mandatory",
                    source_file="00_tender.pdf",source_page=1,source_regions=[(35,50,180,80)])
    match=MatchResult(req_id="R1",product="01_offer",status="Compliant",offered_value="110 mm",
                      evidence_chunk_id="c1",evidence_quote="Travel: 110 mm",reasoning="example",
                      confidence=.9,source_file="01_offer.pdf",page=1,evidence_regions=[(35,50,180,80)])
    data={"requirements":[req.model_dump()],"results":{"01_offer":[match.model_dump()]}}
    (folder/"compliance_matrix.json").write_text(json.dumps(data))
    monkeypatch.setattr(webapp,"state",{jid:{"status":"complete"}})
    return TestClient(webapp.app),jid,folder,data


AUTH=("copilot","test-password")


def test_results_and_both_evidence_pages_are_protected(job):
    c,jid,folder,data=job
    root=f"/api/jobs/{jid}"
    assert c.get(root+"/results").status_code==401
    assert c.get(root+"/evidence",params={"product":"01_offer","row":0,"side":"tender"}).status_code==401
    r=c.get(root+"/results",auth=AUTH)
    assert r.status_code==200 and r.json()==json.loads(json.dumps(data))
    assert r.headers["cache-control"]=="no-store"
    original=(folder/"00_tender.pdf").read_bytes()
    for side in ("tender","supplier"):
        r=c.get(root+"/evidence",params={"product":"01_offer","row":0,"side":side},auth=AUTH)
        assert r.status_code==200 and r.headers["content-type"]=="image/png"
        assert r.headers["x-evidence-highlight"]=="region"
        assert r.headers["cache-control"]=="no-store"
        assert r.content.startswith(b"\x89PNG\r\n\x1a\n")
        pix=pymupdf.Pixmap(r.content)
        assert pix.width*pix.height<=2_010_000
    assert (folder/"00_tender.pdf").read_bytes()==original


def test_rejects_invalid_job_rows_and_cross_product_reference(job):
    c,jid,folder,data=job
    root=f"/api/jobs/{jid}/evidence"
    for product,row,side in [("unknown",0,"tender"),("01_offer",-1,"supplier"),("01_offer",1,"supplier")]:
        assert c.get(root,params=dict(product=product,row=row,side=side),auth=AUTH).status_code==404
    assert c.get(root,params=dict(product="01_offer",row=0,side="other"),auth=AUTH).status_code==422
    assert c.get("/api/jobs/not-a-job/results",auth=AUTH).status_code==404
    data["results"]["01_offer"][0]["source_file"]="00_tender.pdf"
    (folder/"compliance_matrix.json").write_text(json.dumps(data))
    assert c.get(root,params=dict(product="01_offer",row=0,side="supplier"),auth=AUTH).status_code==404
    data["results"]["01_offer"][0]["source_file"]="01_../../outside.pdf"
    (folder/"compliance_matrix.json").write_text(json.dumps(data))
    assert c.get(root,params=dict(product="01_offer",row=0,side="supplier"),auth=AUTH).status_code==404


def test_page_only_and_missing_page(job):
    c,jid,folder,data=job
    root=f"/api/jobs/{jid}/evidence"
    data["requirements"][0]["source_regions"]=[]
    (folder/"compliance_matrix.json").write_text(json.dumps(data))
    r=c.get(root,params=dict(product="01_offer",row=0,side="tender"),auth=AUTH)
    assert r.status_code==200 and r.headers["x-evidence-highlight"]=="page-only"
    data["requirements"][0]["source_page"]=None
    (folder/"compliance_matrix.json").write_text(json.dumps(data))
    assert c.get(root,params=dict(product="01_offer",row=0,side="tender"),auth=AUTH).status_code==404
    webapp.state[jid]["status"]="running"
    assert c.get(f"/api/jobs/{jid}/results",auth=AUTH).status_code==409


def test_viewer_assets_and_no_external_fonts(job):
    c,*_=job
    html=c.get("/",auth=AUTH).text
    assert 'id="review-detail"' in html and '/static/review.js' in html
    assert c.get("/static/review.js",auth=AUTH).status_code==200
    assert "fonts.googleapis.com" not in c.get("/static/style.css",auth=AUTH).text
