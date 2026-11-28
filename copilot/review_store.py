"""Single-workspace reviewer decisions, separate from immutable analysis results."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field, ConfigDict

from .models import MatchResult, Requirement, Status

MAX_EVENTS = 10000


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product: str = Field(min_length=1, max_length=200)
    req_id: str = Field(min_length=1, max_length=100)
    expected_revision: int = Field(ge=0)
    status: Status
    reviewer: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=5, max_length=2000)
    evidence_reference: str = Field(default="", max_length=1000)
    reviewed_value: str = Field(default="", max_length=500)
    source_checked: Literal[True]

    def cleaned(self):
        values = self.model_dump()
        for field in ("reviewer", "reason", "evidence_reference", "reviewed_value"):
            values[field] = values[field].strip()
            # Excel and XML cannot represent control characters.
            if any(ord(c) < 32 and c not in "\n\t\r" for c in values[field]):
                raise HTTPException(422, "Review contains unsupported characters.")
        if not values["reviewer"] or len(values["reason"]) < 5:
            raise HTTPException(422, "Enter reviewer label and a meaningful reason.")
        if self.status in ("Compliant", "Non-compliant", "Partial") and not values["evidence_reference"]:
            raise HTTPException(422, "A source reference is required for a substantive assessment.")
        return values


def snapshot(payload):
    try:
        reqs = [Requirement.model_validate(x) for x in payload["requirements"]]
        by_id = {r.req_id:r for r in reqs}
        if not reqs or len(by_id) != len(reqs):
            raise ValueError("Invalid requirement IDs")
        rows = {}
        for product, matches in payload["results"].items():
            parsed = [MatchResult.model_validate(x) for x in matches]
            if len(parsed) != len(reqs) or {m.req_id for m in parsed} != set(by_id):
                raise ValueError("Missing or repeated assessment rows")
            for m in parsed:
                if m.product != product or m.run_state != "completed":
                    raise ValueError("Incomplete assessment")
                rows[(product,m.req_id)] = (by_id[m.req_id],m)
        if not rows:
            raise ValueError("Empty matrix")
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",",":"))
        return hashlib.sha256(serialized.encode()).hexdigest(), rows
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(409, "A complete, internally consistent analysis is required before review.")


@contextmanager
def review_db(folder: Path, fingerprint: str):
    path = folder/"review.sqlite"
    if path.is_symlink():
        raise HTTPException(409,"Invalid review store.")
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            product TEXT NOT NULL, req_id TEXT NOT NULL, revision INTEGER NOT NULL,
            draft_status TEXT NOT NULL, previous_status TEXT, status TEXT NOT NULL,
            reviewer TEXT NOT NULL, reason TEXT NOT NULL, evidence_reference TEXT NOT NULL, reviewed_value TEXT NOT NULL,
            recorded_at TEXT NOT NULL, UNIQUE(product, req_id, revision))""")
        if "reviewed_value" not in {r[1] for r in db.execute("PRAGMA table_info(events)")}:
            db.execute("ALTER TABLE events ADD COLUMN reviewed_value TEXT NOT NULL DEFAULT ''")
            db.commit()
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO meta VALUES ('snapshot',?)",(fingerprint,))
        if db.execute("SELECT v FROM meta WHERE k='snapshot'").fetchone()[0] != fingerprint:
            raise HTTPException(409,"Analysis snapshot changed; previous decisions cannot be reused.")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def events_from(db):
    return [dict(r) for r in db.execute("SELECT * FROM events ORDER BY event_id")]


def summarize(events, rows):
    latest = {}
    for e in events:
        latest[(e["product"],e["req_id"])] = e
    unresolved = sum(e["status"] in ("Needs human review","Not found","Partial") for e in latest.values())
    return {"total":len(rows), "reviewed":len(latest), "unresolved":unresolved,
            "all_reviewed":len(latest)==len(rows), "latest":list(latest.values()), "history":events}


def get_reviews(folder, payload):
    fingerprint, rows = snapshot(payload)
    with review_db(folder,fingerprint) as db:
        return summarize(events_from(db),rows)


def save_review(folder,payload,decision:Decision):
    fingerprint, rows = snapshot(payload)
    fields = decision.cleaned()
    key = (decision.product,decision.req_id)
    if key not in rows:
        raise HTTPException(404,"Assessment not found.")
    _, draft = rows[key]
    with review_db(folder,fingerprint) as db:
        prev = db.execute("SELECT revision,status FROM events WHERE product=? AND req_id=? ORDER BY revision DESC LIMIT 1",key).fetchone()
        revision = prev["revision"] if prev else 0
        if revision != decision.expected_revision:
            raise HTTPException(409,"Review changed in another tab. Refresh before saving.")
        if db.execute("SELECT COUNT(*) FROM events").fetchone()[0] >= MAX_EVENTS:
            raise HTTPException(409,"Review history limit reached; export and archive this job.")
        db.execute("""INSERT INTO events(product,req_id,revision,draft_status,previous_status,status,reviewer,reason,evidence_reference,reviewed_value,recorded_at)
                      VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                   (*key,revision+1,draft.status,prev["status"] if prev else None,decision.status,
                    fields["reviewer"],fields["reason"],fields["evidence_reference"],fields["reviewed_value"],datetime.now(timezone.utc).isoformat(timespec="seconds")))
        return summarize(events_from(db),rows)


def literal_row(ws,values):
    ws.append(values)
    for cell in ws[ws.max_row]:
        if isinstance(cell.value,str):
            cell.data_type="s"
        cell.alignment=Alignment(wrap_text=True,vertical="top")


def reviewed_workbook(folder,payload):
    fingerprint, rows=snapshot(payload)
    with review_db(folder,fingerprint) as db:
        audit=events_from(db)
        summary=summarize(audit,rows)
        if not summary["all_reviewed"]:
            raise HTTPException(409,"Record a decision for every assessment before exporting a reviewed matrix.")
        latest={(e["product"],e["req_id"]):e for e in summary["latest"]}
        wb=Workbook()
        info=wb.active; info.title="Review summary"
        for line in [
            ["Engineer-reviewed draft — not customer approval"],
            ["Analysis snapshot",fingerprint],
            ["Reviewed assessments",summary["reviewed"]],
            ["Outstanding (Partial / Not found / Needs human review)",summary["unresolved"]],
            ["Reviewer labels are self-reported; shared workspace account."],
            ["Human decisions are not independent proof of compliance. Recheck all deviations and commitments before issue."],
        ]: literal_row(info,line)
        matrix=wb.create_sheet("Reviewed matrix")
        literal_row(matrix,["Product","Requirement ID","Tender clause","Required value","Original draft status","Original offered value","Original source quote","Original source","Reviewer decision","Reviewer offered value","Reviewer rationale","Reviewer source reference","Reviewer label","UTC timestamp","Revision"])
        for key,(r,m) in rows.items():
            e=latest[key]
            literal_row(matrix,[key[0],key[1],r.clause_text,r.required_value,m.status,m.offered_value,m.evidence_quote,
                               " · ".join(filter(None,[m.source_file,m.evidence_locator or (f"PDF page {m.page}" if m.page else "")])),
                               e["status"],e["reviewed_value"],e["reason"],e["evidence_reference"],e["reviewer"],e["recorded_at"],e["revision"]])
        history=wb.create_sheet("Decision history")
        columns=["event_id","product","req_id","revision","draft_status","previous_status","status","reviewer","reason","evidence_reference","reviewed_value","recorded_at"]
        literal_row(history,columns)
        for e in audit:
            literal_row(history,[e[c] for c in columns])
        for ws in (info,matrix,history):
            ws.freeze_panes="A2"
            for cell in ws[1]:
                cell.font=Font(bold=True,color="FFFFFF")
                cell.fill=PatternFill("solid",fgColor="205A45")
            for i in range(1,ws.max_column+1):
                ws.column_dimensions[get_column_letter(i)].width=22
            if ws is not info: ws.auto_filter.ref=ws.dimensions
        for col in ("C","G","K","L"): matrix.column_dimensions[col].width=48
        for col in ("I","J"): history.column_dimensions[col].width=45
        info.column_dimensions["A"].width=76
        info.column_dimensions["B"].width=72
        out=BytesIO();wb.save(out)
        return out.getvalue()
