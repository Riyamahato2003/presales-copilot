"""Durable local checkpoints for one trusted-user, single-worker prototype."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from contextlib import contextmanager

from .models import Requirement, MatchResult

VERSION = 1


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def identity(llm, tender, brochures, top_k, model_name):
    # Bind reuse to the exact documents, configuration and analysis code.
    root = Path(__file__).resolve().parent
    return {
        "version": VERSION,
        "files": [{"name": Path(p).name, "sha256": digest(Path(p))} for p in [tender, *brochures]],
        "top_k": top_k,
        "model": model_name or getattr(llm, "model", ""),
        "embedding_model": getattr(llm, "embed_model", ""),
        "embedding_backend": getattr(llm, "embed_backend", ""),
        "provider_class": type(llm).__name__,
        "ocr_language": os.getenv("COPILOT_OCR_LANG", "eng"),
        "code": {p.name: digest(p) for p in sorted(root.glob("*.py"))},
    }


@contextmanager
def open_checkpoint(path: str | Path, manifest: dict):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("Checkpoint must not be a symbolic link.")
    db = sqlite3.connect(path, timeout=10)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS rows (product TEXT, req_id TEXT, payload TEXT NOT NULL, PRIMARY KEY(product, req_id))")
        value = json.dumps(manifest, sort_keys=True)
        old = db.execute("SELECT v FROM meta WHERE k='identity'").fetchone()
        if old is None:
            db.execute("INSERT INTO meta VALUES ('identity',?)", (value,))
            db.commit()
        elif old[0] != value:
            raise ValueError("Checkpoint does not match documents, model, settings or analysis version. Start a new job.")
        yield Checkpoint(db)
    finally:
        db.close()


class Checkpoint:
    def __init__(self, db):
        self.db = db

    def requirements(self):
        found = self.db.execute("SELECT v FROM meta WHERE k='requirements'").fetchone()
        return [Requirement.model_validate(r) for r in json.loads(found[0])] if found else None

    def save_requirements(self, reqs):
        with self.db:
            self.db.execute("INSERT INTO meta VALUES ('requirements',?)",
                            (json.dumps([r.model_dump(mode="json") for r in reqs]),))

    def row(self, product, req_id):
        found = self.db.execute("SELECT payload FROM rows WHERE product=? AND req_id=?", (product, req_id)).fetchone()
        if not found:
            return None
        row = MatchResult.model_validate_json(found[0])
        if row.product != product or row.req_id != req_id or row.run_state != "completed":
            raise ValueError("Invalid checkpoint row.")
        return row

    def save_row(self, row):
        if row.run_state != "completed":
            return
        with self.db:
            self.db.execute("INSERT INTO rows VALUES (?,?,?)", (row.product, row.req_id, row.model_dump_json()))
