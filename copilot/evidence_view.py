"""Read-only, bounded evidence rendering from a completed local job."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Literal

import pymupdf
from fastapi import HTTPException
from .models import MatchResult, Requirement

MAX_RESULT_BYTES = 32 * 1024 * 1024
MAX_PREVIEW_PIXELS = 2_000_000
MAX_REGIONS = 250


def job_folder(root: Path, jid: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", jid):
        raise HTTPException(404, "Job not found")
    folder = root / jid
    if folder.is_symlink() or not folder.is_dir() or folder.resolve().parent != root.resolve():
        raise HTTPException(404, "Job not found")
    return folder


def read_result(folder: Path) -> dict:
    path = folder / "compliance_matrix.json"
    try:
        if path.is_symlink() or not path.is_file():
            raise HTTPException(404, "Result not found")
        if path.stat().st_size > MAX_RESULT_BYTES:
            raise HTTPException(413, "Result exceeds review viewer limit")
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result.get("requirements"), list) or not isinstance(result.get("results"), dict):
            raise ValueError("Unexpected result")
        return result
    except HTTPException:
        raise
    except (OSError, ValueError, AttributeError):
        raise HTTPException(422, "Result could not be read")


def resolve_evidence(folder: Path, payload: dict, product: str, row: int,
                     side: Literal["tender", "supplier"]):
    """Resolve from stored result only, never from a client filename/page/rectangle."""
    try:
        rows = payload["results"][product]
        if row < 0 or row >= len(rows):
            raise IndexError
        match = MatchResult.model_validate(rows[row])
        req = next(Requirement.model_validate(r) for r in payload["requirements"] if r["req_id"] == match.req_id)
    except (KeyError, IndexError, StopIteration, TypeError, ValueError):
        raise HTTPException(404, "Evidence row not found")
    if side == "tender":
        name, page, regions = req.source_file, req.source_page, req.source_regions
        if not name.startswith("00_"):
            raise HTTPException(404, "Tender source not established")
    else:
        name, page, regions = match.source_file, match.page, match.evidence_regions
        if not re.match(r"^0[1-5]_", name) or Path(name).stem != product:
            raise HTTPException(404, "Supplier source not established")
    if not name or Path(name).name != name or "/" in name or "\\" in name:
        raise HTTPException(404, "Source not established")
    if not page or Path(name).suffix.lower() != ".pdf":
        raise HTTPException(404, "PDF page reference unavailable")
    path = folder / name
    if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
        raise HTTPException(404, "Source not found")
    return path, page, regions


def render_preview(path: Path, page_number: int, regions: list) -> tuple[bytes, bool]:
    try:
        with pymupdf.open(str(path)) as doc:
            if doc.needs_pass or not 1 <= page_number <= len(doc):
                raise HTTPException(404, "PDF page unavailable")
            page = doc[page_number-1]
            area = abs(page.rect)
            if not math.isfinite(area) or area <= 0:
                raise ValueError("Invalid page geometry")
            scale = min(2.0, 1600 / max(page.rect.width, page.rect.height), math.sqrt(MAX_PREVIEW_PIXELS / area))
            highlighted = False
            # Regions are whole-chunk/row rectangles, not quote-level proof.
            # Rendering is in-memory and does not modify the stored PDF.
            if not page.rotation:
                for coords in regions[:MAX_REGIONS]:
                    if len(coords) != 4 or not all(math.isfinite(v) for v in coords):
                        continue
                    rect = pymupdf.Rect(coords) & page.rect
                    if rect.is_empty or rect.is_infinite:
                        continue
                    page.draw_rect(rect, color=(0.8, 0.45, 0.05), fill=(1, 0.82, 0.2),
                                   fill_opacity=0.22, width=0.7, overlay=True)
                    highlighted = True
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False, annots=False)
            return pix.tobytes("png"), highlighted
    except HTTPException:
        raise
    except (OSError, RuntimeError, ValueError, TypeError):
        raise HTTPException(422, "PDF preview could not be rendered; inspect the original locally")
