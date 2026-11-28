"""Local review signals across a single supplier document.

These are bounded lexical heuristics, not proof of contradiction or contract
scope. A signal may require review; absence of a signal is not a clearance.
Different product alternatives are deliberately never pooled.
"""
from __future__ import annotations

import re
from .models import Chunk, EvidenceSignal, MatchResult, Requirement
from .numeric import QTY, compare, prepare
from .textutil import normalize, tokens

MAX_SIGNALS = 12
MAX_LINES = 12000
MAX_LINE = 1200
QUALIFIERS = {
    "exclusion": re.compile(r"\b(?:not included|not supplied|not provided|not available|not supported|excluded|exclusions?|out of scope|by others|customer scope|customer responsibility|supplied by (?:the )?customer|without)\b", re.I),
    "optional": re.compile(r"\b(?:option(?:al|s)?|accessor(?:y|ies) available|on request|additional cost|sold separately|separately ordered|available separately)\b", re.I),
    "conditional": re.compile(r"\b(?:tbc|tbd|to be confirmed|subject to|depending on|configuration dependent|depending upon|if required|typical|up to)\b", re.I),
}
SCOPE = re.compile(r"\b(?:warrant(?:y|ies)|guarantee|installation|commissioning|training|calibration certificate|acceptance test|delivery|lead time|spare parts|after.sales service|maintenance contract|scope of supply|included|supplied with|shall supply|must supply)\b", re.I)
GENERIC = {"system", "equipment", "feature", "requirement", "specification", "value", "minimum", "maximum", "required", "optional", "included", "supply"}


def parameter_words(req: Requirement) -> set[str]:
    return {w for w in tokens(req.parameter) if w not in GENERIC and not w.isdigit()}


def relevant(words: set[str], line: str) -> bool:
    if not words:
        return False
    return words.issubset(set(tokens(line)))


def signal(kind: str, chunk: Chunk, line: str, detail: str) -> EvidenceSignal:
    return EvidenceSignal(kind=kind, chunk_id=chunk.id, source_file=chunk.source_file,
                          locator=chunk.locator or (f"PDF page {chunk.page}" if chunk.kind in {"text","ocr","pdf_table"} else "Document-level reference"),
                          excerpt=line[:280], detail=detail)


def scan(req: Requirement, chunks: list[Chunk]) -> tuple[list[EvidenceSignal], bool]:
    """Search local excerpts beyond the top-k model context. Report scan limits."""
    words = parameter_words(req)
    flags: list[EvidenceSignal] = []
    numeric: dict[str, EvidenceSignal] = {}
    seen: set[tuple[str,str,str,str]] = set()
    processed = 0
    limited = not bool(words)

    def add(flag: EvidenceSignal):
        nonlocal limited
        key = (flag.kind, flag.source_file, flag.locator, normalize(flag.excerpt))
        if key in seen:
            return
        seen.add(key)
        if len(flags) >= MAX_SIGNALS:
            limited = True
            return
        flags.append(flag)

    for chunk in chunks:
        if chunk.is_form:
            continue
        section = chunk.section
        # Only carry contextual markers from an actual section label. Table rows
        # and OCR are candidates for review, never independent proof.
        for line in chunk.text.splitlines():
            processed += 1
            if processed > MAX_LINES:
                limited = True
                break
            if len(line) > MAX_LINE:
                limited = True
                continue
            if not relevant(words, line):
                continue
            for kind, pattern in QUALIFIERS.items():
                if pattern.search(line) or pattern.search(section):
                    add(signal(kind, chunk, line, "Relevant text or its section contains a " + kind + " marker; verify the offered configuration."))
            # Restrict cross-excerpt arithmetic to one explicit quantity on
            # the relevant line. Never infer identity of model/configuration.
            if chunk.kind not in {"text", "docx", "xlsx"}:
                continue
            prepared = prepare(line)
            quantities = list(QTY.finditer(prepared))
            if len(quantities) != 1 or any(pattern.search(line + " " + section) for pattern in QUALIFIERS.values()):
                continue
            check = compare(req.clause_text, quantities[0][0], prepared)
            if check.mode == "bound" and check.outcome in {"satisfied", "violated"}:
                numeric.setdefault(check.outcome, signal("numeric_candidate", chunk, line, check.detail))
        if processed > MAX_LINES:
            break
    if {"satisfied", "violated"}.issubset(numeric):
        for outcome in ("satisfied", "violated"):
            item = numeric[outcome]
            add(item.model_copy(update={"kind": "potential_conflict", "detail": "Relevant candidate " + outcome + " the numeric bound; different configurations or conditions may explain this."}))
    return flags, limited


def apply_review(req: Requirement, result: MatchResult, flags: list[EvidenceSignal],
                 limited: bool, *, retrieved_count: int) -> MatchResult:
    """Never upgrade a verdict. Report scope and uncertainty independently."""
    result.evidence_signals = flags
    result.evidence_scan_limited = limited
    result.evidence_retrieved_count = retrieved_count
    reasons = []
    if result.status == "Not found":
        result.coverage_state = "not_found_in_retrieved_evidence"
        result.coverage_note = "No evidence established in the retrieved excerpts. This does not prove absence from the product or the complete document."
    elif not result.evidence_chunk_id or not result.evidence_quote:
        result.coverage_state = "unverified"
        result.coverage_note = "No specific supporting quotation was supplied."
    else:
        result.coverage_state = "candidate_evidence"
        result.coverage_note = "Source candidate supplied; reviewer must verify relevance, scope and configuration."
    scope_needed = req.category in {"warranty", "commercial", "testing"} or bool(SCOPE.search(req.parameter + " " + req.clause_text))
    result.commitment_state = "requires_offer_confirmation" if scope_needed else "not_assessed"
    if scope_needed:
        if result.status == "Compliant":
            reasons.append("Requirement involves a supplier commitment; document capability alone does not confirm contract scope.")
    if flags:
        result.coverage_note += " Potential exclusions, qualifiers or conflicting candidates were found by a local scan."
        if result.status in {"Compliant", "Not found", "Non-compliant"}:
            reasons.append("Relevant scope or conflict signals require human review.")
    if limited:
        result.coverage_note += " Local evidence scan was limited."
        if result.status == "Compliant":
            reasons.append("Evidence scan reached its limits; review remaining source material.")
    if reasons:
        previous = result.status
        result.status = "Needs human review"
        result.verifier_note = "; ".join(filter(None, [result.verifier_note, "Downgraded from " + previous + ": " + " ".join(reasons)]))
    return result
