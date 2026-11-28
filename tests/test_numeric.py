"""Unit conversion and review-boundary regressions; synthetic inputs only."""
import pytest
from copilot.numeric import compare
from copilot.models import Chunk, RawMatch, Requirement
from copilot.verify import verify


@pytest.mark.parametrize("clause,offer,quote,expected", [
    ("Travel minimum 25 mm", "110 mm", "Travel: 110 mm", "satisfied"),
    ("Travel minimum 25 mm", "2 cm", "Travel: 2 cm", "violated"),
    ("Power at least 8 kW", "8000 W", "Power: 8000 W", "satisfied"),
    ("Power at least 8 kW", "8000 mW", "Power: 8000 mW", "violated"),
    ("Pressure ≤ 1 × 10⁻⁷ mbar", "5e-8 mbar", "Pressure: 5e-8 mbar", "satisfied"),
    ("Pressure <= 1 x 10^-7 mbar", "5e-7 mbar", "Pressure: 5e-7 mbar", "violated"),
    ("Pressure < 1e-7 mbar", "1e-7 mbar", "Pressure: 1e-7 mbar", "violated"),
    ("Length at least 1 inch", "25.4 mm", "Length: 25.4 mm", "satisfied"),
    ("Operating range 2 to 8 mm", "1–10 mm", "Operating range: 1–10 mm", "satisfied"),
    ("Operating range 2 to 8 mm", "3–10 mm", "Operating range: 3–10 mm", "violated"),
    ("Operating range 2 to 8 mm", "10 mm", "Maximum: 10 mm", "undetermined"),
    ("Permitted range 2 to 8 mm", "1–10 mm", "Range: 1–10 mm", "undetermined"),
    ("Accuracy ± 0.1 mm", "± 50 um", "Accuracy: ± 50 um", "satisfied"),
    ("Accuracy ± 0.1 mm", "± 0.2 mm", "Accuracy: ± 0.2 mm", "violated"),
    ("Travel minimum 25 mm", "110 mm", "Optional travel: 110 mm", "undetermined"),
    ("Travel minimum 25 mm", "110 mm", "Travel up to 110 mm", "undetermined"),
    ("Travel minimum 25 mm", "110 mm", "Travel: 1110 mm", "undetermined"),
    ("Travel minimum 25 mm and speed 80 mm/s", "110 mm", "Travel: 110 mm", "undetermined"),
    ("Power at least 8 kW", "8 V", "Power: 8 V", "undetermined"),
    ("Travel minimum 25 mm", "110 mm", "Travel: -110 mm", "undetermined"),
])
def test_numeric(clause, offer, quote, expected):
    assert compare(clause, offer, quote).outcome == expected


def verified(clause, offer, quote, text=None, **updates):
    req = Requirement(req_id="R-1", clause_ref="A", clause_text=clause,
                      parameter="Travel", required_value="25 mm", category="technical",
                      priority="mandatory")
    chunk = Chunk(id="c", text=text or quote, source_file="sample.pdf", page=1, **updates)
    raw = RawMatch(status="Compliant", offered_value=offer, evidence_chunk_id="c",
                   evidence_quote=quote, reasoning="model proposal", confidence=.95)
    return verify(raw, req, {"c": chunk}, "sample")


def test_verifier_allows_grounded_simple_bound_but_not_ocr():
    match = verified("Travel minimum 25 mm", "110 mm", "Travel: 110 mm")
    assert match.numeric_outcome == "satisfied"
    assert match.status == "Compliant"
    assert verified("Travel minimum 25 mm", "110 mm", "Travel: 110 mm", kind="ocr").status == "Needs human review"


def test_verifier_vetoes_false_numeric_proposal():
    match = verified("Travel minimum 25 mm", "2 cm", "Travel: 2 cm")
    assert match.numeric_outcome == "violated"
    assert match.status == "Needs human review"


def test_unit_case_not_lost_in_numeric_quote():
    match = verified("Power minimum 8 kW", "8 MW", "Power: 8 MW", text="Power: 8 mW")
    assert match.numeric_outcome == "undetermined"
    assert match.status == "Needs human review"


def test_parameter_mismatch_does_not_relax_existing_gate():
    match = verified("Travel minimum 25 mm", "110 mm", "Height: 110 mm")
    assert match.numeric_outcome == "satisfied"
    assert match.status == "Needs human review"


def test_optional_section_never_relaxes_existing_gate():
    match = verified("Travel minimum 25 mm", "110 mm", "Travel: 110 mm", section="Optional accessories")
    assert match.status == "Needs human review"

def test_unsupported_unit_is_not_silently_accepted():
    assert compare("Force minimum 40 g", "40 g", "Force: 40 g").outcome == "undetermined"


def test_exact_number_does_not_override_optional_context():
    match = verified("Travel minimum 25 mm", "25 mm", "Travel: 25 mm", section="Optional accessories")
    assert match.status == "Needs human review"


def test_numeric_quote_cannot_hide_a_sign():
    match = verified("Travel minimum 25 mm", "25 mm", "25 mm", text="Travel: -25 mm")
    assert match.numeric_outcome == "undetermined"
    assert match.status == "Needs human review"
