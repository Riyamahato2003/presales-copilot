"""Programmatic checks on the LLM's answer. The LLM proposes; this module disposes.

A row can only stay Compliant / Partial / Non-compliant if
  1. the cited chunk was actually shown to the model,
  2. the quoted evidence really appears in that chunk,
  3. the quote is not just the tender requirement echoed back,
  4. every number in `offered_value` appears in the cited chunk.
Otherwise it is downgraded to "Needs human review" with a note saying why.
"""
from __future__ import annotations

from difflib import SequenceMatcher

from .models import Chunk, MatchResult, RawMatch, Requirement
from .textutil import normalize, numbers_in, tokens
from .numeric import compare, prepare
import re

ASSERTIVE = {"Compliant", "Partial", "Non-compliant"}


def quote_in_text(quote: str, text: str, threshold: float = 0.9) -> bool:
    q, t = normalize(quote), normalize(text)
    if not q:
        return False
    # Fuzzy matching must never excuse changing a technical number.
    if not numbers_in(quote).issubset(numbers_in(text)):
        return False
    if q in t:
        return True
    matched = sum(b.size for b in SequenceMatcher(None, q, t, autojunk=False).get_matching_blocks())
    return matched / len(q) >= threshold


def verify(raw: RawMatch, req: Requirement, shown: dict[str, Chunk], product: str) -> MatchResult:
    res = MatchResult(**raw.model_dump(), req_id=req.req_id, product=product)
    chunk = shown.get(raw.evidence_chunk_id)
    if chunk:
        res.source_file, res.page = chunk.source_file, chunk.page
        res.evidence_kind = chunk.kind
        res.evidence_locator = chunk.locator
        if normalize(raw.evidence_quote) and normalize(raw.evidence_quote) in normalize(chunk.text):
            res.evidence_regions = chunk.regions
    notes: list[str] = []
    if chunk and chunk.kind == "pdf_table":
        notes.append("Detected table row requires source and column alignment review")
    if chunk and chunk.kind == "xlsx":
        res.page = None  # sheet is not a physical page
    if chunk and chunk.kind == "ocr":
        notes.append("OCR-derived evidence must be checked against the original page")
    if chunk and chunk.kind in {"legacy_doc", "docx"}:
        res.page = None  # Word text does not have reliable physical page numbers
        if chunk.kind == "legacy_doc":
            notes.append("Legacy Word extraction requires source review; no verified page number")

    if raw.status in ASSERTIVE:
        if not chunk:
            notes.append("cited chunk id was not among the excerpts provided")
        elif not quote_in_text(raw.evidence_quote, chunk.text):
            notes.append("quoted evidence not found in the cited excerpt")
        else:
            if chunk.is_form:
                notes.append("evidence comes from the supplier's compliance form, which restates the tender")
            if SequenceMatcher(None, normalize(raw.evidence_quote), normalize(req.clause_text)).ratio() > 0.8:
                notes.append("evidence just restates the tender requirement")
            quote_numbers = numbers_in(raw.evidence_quote)
            missing_quote_numbers = quote_numbers - numbers_in(chunk.text)
            if missing_quote_numbers:
                notes.append(f"evidence quote contains numbers absent from the source: {sorted(missing_quote_numbers)}")
            missing = numbers_in(raw.offered_value) - numbers_in(chunk.text)
            if missing:
                notes.append(f"offered value contains numbers not in the cited excerpt: {sorted(missing)}")
            # Arithmetic is independent of the model verdict. Use only a
            # case-sensitive, whitespace-normalized literal source quotation.
            # Fuzzy matching is not sufficient for a numeric assertion.
            numeric_quote = " ".join(prepare(raw.evidence_quote).split())
            source_text = " ".join(prepare(chunk.text).split())
            literal = bool(numeric_quote and re.search(r"(?<![\w.+-])" + re.escape(numeric_quote) + r"(?![\w/])", source_text))
            check = compare(req.clause_text, raw.offered_value, raw.evidence_quote)
            if check.outcome != "not_applicable" and not literal:
                res.numeric_outcome = "undetermined"
                res.numeric_detail = "Numerical quote is not literal (including unit case) in the source."
            else:
                res.numeric_outcome, res.numeric_detail = check.outcome, check.detail
            if res.numeric_outcome == "violated" and raw.status == "Compliant":
                notes.append("Deterministic numerical comparison contradicts the proposed compliance.")
            if res.numeric_outcome == "satisfied" and raw.status == "Non-compliant":
                notes.append("Numerical constraint is satisfied; review other grounds for non-compliance.")
            if res.numeric_outcome != "not_applicable" and raw.status == "Compliant" and re.search(r"\b(?:option|optional|available on request|excluded|not included|up to|typical|tbd|tbc)\b", chunk.section + " " + chunk.text, re.I):
                notes.append("Supplier context contains an option, qualifier or exclusion; configuration requires review.")
            if res.numeric_outcome == "undetermined" and raw.status == "Compliant":
                notes.append("Numerical constraint unresolved: " + res.numeric_detail)
            # Relax exact-number matching only for a simple scalar bound,
            # explicitly quoted offer, and matching parameter words. Other
            # existing evidence and review gates still apply.
            parameter = set(tokens(req.parameter))
            bound_supported = (
                res.numeric_outcome == "satisfied" and check.mode == "bound"
                and bool(parameter) and parameter.issubset(set(tokens(raw.evidence_quote)))
                and numbers_in(raw.evidence_quote) == numbers_in(raw.offered_value)
                and not re.search(r"\b(?:option|optional|available|excluded|not included|up to|typical|on request|tbd|tbc)\b", chunk.section + " " + chunk.text, re.I)
                and not req.extraction_note and not chunk.pinned
                and chunk.kind == "text" and not chunk.is_form
            )
            required_numbers = numbers_in(req.required_value or req.clause_text)
            missing_required = required_numbers - quote_numbers
            if raw.status == "Compliant" and missing_required and not bound_supported:
                notes.append(f"evidence does not explicitly cover all required numbers: {sorted(missing_required)}")
        if raw.status == "Compliant" and raw.confidence < 0.6:
            notes.append(f"low confidence ({raw.confidence:.2f}) for a Compliant verdict")

    if notes:
        res.verifier_note = "; ".join(notes)
        if raw.status in ASSERTIVE:
            res.status = "Needs human review"
            res.verifier_note = f"Downgraded from {raw.status}: " + res.verifier_note
    return res
