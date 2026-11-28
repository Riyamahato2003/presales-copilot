"""Browser smoke test of actual review UI, no model calls or customer files."""
import json
import os
import socket
import tempfile
import threading
import time
from pathlib import Path

import pymupdf
import uvicorn
from playwright.sync_api import sync_playwright, expect

import webapp
from copilot.models import Requirement, MatchResult

JID = "a" * 32
PASSWORD = "synthetic-browser-test"
os.environ["APP_ENV"] = "production"
os.environ["COPILOT_ACCESS_PASSWORD"] = PASSWORD

with tempfile.TemporaryDirectory() as temp:
    webapp.JOBS = Path(temp)
    folder = webapp.JOBS / JID
    folder.mkdir()
    for name, line in [("00_tender.pdf","Travel minimum 25 mm"),("01_offer.pdf","Travel: 110 mm")]:
        with pymupdf.open() as doc:
            p = doc.new_page(width=400,height=300)
            p.insert_text((40,70),line)
            doc.save(folder/name)
    req = Requirement(req_id="R1",clause_ref="1",parameter="Travel",clause_text="Travel minimum 25 mm",
                      required_value="25 mm",category="technical",priority="mandatory",
                      source_file="00_tender.pdf",source_page=1,source_regions=[(35,50,180,80)])
    other = req.model_copy(update={"req_id":"R2","parameter":"Warranty","clause_text":"Warranty required","source_page":None,"source_regions":[]})
    match = MatchResult(req_id="R1",product="01_offer",status="Compliant",offered_value="110 mm",
                        evidence_chunk_id="c1",evidence_quote="Travel: 110 mm",confidence=.9,
                        reasoning='<img src=x onerror="window.injection=true">',source_file="01_offer.pdf",
                        page=1,evidence_regions=[(35,50,180,80)],numeric_outcome="satisfied")
    missing = MatchResult(req_id="R2",product="01_offer",status="Not found",offered_value="",
                          evidence_chunk_id="",evidence_quote="",confidence=.8,reasoning="No source")
    (folder/"compliance_matrix.json").write_text(json.dumps({
        "requirements":[req.model_dump(),other.model_dump()],
        "results":{"01_offer":[match.model_dump(),missing.model_dump()]}}))
    webapp.state = {JID:{"status":"complete","logs":[],"download":f"/api/jobs/{JID}/download"}}
    sock = socket.socket()
    sock.bind(("127.0.0.1",0))
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(webapp.app,log_level="warning"))
    worker=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
    worker.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.1)
        assert server.started
        with sync_playwright() as p:
            browser=p.chromium.launch()
            context=browser.new_context(http_credentials={"username":"copilot","password":PASSWORD})
            page=context.new_page()
            page.add_init_script(f"sessionStorage.setItem('presales_job_id','{JID}')")
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.locator("#review-count")).to_contain_text("2 of 2")
            expect(page.locator("#review-detail")).to_contain_text("Travel minimum 25 mm")
            expect(page.locator("#review-detail")).to_contain_text("satisfied")
            expect(page.locator("#review-detail")).to_contain_text("<img src=x")
            assert page.evaluate("window.injection === undefined")
            for button in page.get_by_role("button",name="Show source page").all():
                button.click()
            expect(page.locator(".source-image")).to_have_count(2)
            page.wait_for_function("Array.from(document.querySelectorAll('.source-image')).every(i => i.complete && i.naturalWidth > 0)")
            page.get_by_role("button",name="Mark as inspected (this tab)").click()
            expect(page.locator("#review-count")).to_contain_text("1 inspected")
            page.locator("#review-status").select_option("Not found")
            expect(page.locator("#review-detail")).to_contain_text("No supporting quotation")
            expect(page.locator(".source-image")).to_have_count(0)
            page.locator("#review-search").fill("no match")
            expect(page.locator("#review-list")).to_contain_text("No matching requirements")
            page.reload()
            expect(page.locator("#review-count")).to_contain_text("0 inspected")
            expect(page.locator("#review-summary")).to_contain_text("0 of 2")
            page.locator("#decision-status").select_option("Partial")
            page.locator("#decision-reviewer").fill("Synthetic reviewer")
            page.locator("#decision-value").fill("25 mm")
            page.locator("#decision-reason").fill("Review actual configuration.")
            page.locator("#decision-reference").fill("Offer page 1")
            page.locator("#decision-checked").check()
            page.get_by_role("button",name="Record reviewer decision").click()
            expect(page.locator("#review-summary")).to_contain_text("1 of 2")
            expect(page.locator("#review-detail")).to_contain_text("Revision 1")
            expect(page.locator("#reviewed-download")).to_be_hidden()
            page.reload()
            expect(page.locator("#review-summary")).to_contain_text("1 of 2")
            expect(page.locator("#decision-value")).to_have_value("25 mm")
            page.locator("#review-status").select_option("Not found")
            page.locator("#decision-status").select_option("Not found")
            page.locator("#decision-reviewer").fill("Synthetic reviewer")
            page.locator("#decision-reason").fill("No supplier evidence.")
            page.locator("#decision-checked").check()
            page.get_by_role("button",name="Record reviewer decision").click()
            expect(page.locator("#review-summary")).to_contain_text("2 of 2")
            expect(page.locator("#review-summary")).to_contain_text("1 unresolved")
            expect(page.locator("#reviewed-download")).to_be_visible()
            with page.expect_download() as download:
                page.locator("#reviewed-download").click()
            assert download.value.suggested_filename=="reviewed_compliance_draft.xlsx"
            context.close()
            browser.close()
        print("Browser review smoke passed: protected results, two source images, safe text, filters and temporary inspection.")
    finally:
        server.should_exit=True
        worker.join(timeout=5)
