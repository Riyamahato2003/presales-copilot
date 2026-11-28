"""Conservative, deterministic numerical checks.

Only explicit bounds, coverage ranges, and absolute tolerances are supported.
Results assess numbers, not equipment identity, scope, or technical compliance.
No external dependencies or provider calls.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

# SI prefixes are case sensitive. Do not casefold unit tokens.
UNITS = {
    "nm": ("length", "1e-9"), "um": ("length", "1e-6"),
    "mm": ("length", "1e-3"), "cm": ("length", "1e-2"),
    "m": ("length", "1"), "inch": ("length", "0.0254"),
    "inches": ("length", "0.0254"), '"': ("length", "0.0254"),
    "Å": ("length", "1e-10"),
    "Pa": ("pressure", "1"), "kPa": ("pressure", "1000"),
    "mbar": ("pressure", "100"), "bar": ("pressure", "100000"),
    "W": ("power", "1"), "mW": ("power", "0.001"),
    "kW": ("power", "1000"), "MW": ("power", "1000000"),
    "V": ("voltage", "1"), "mV": ("voltage", "0.001"),
    "kV": ("voltage", "1000"),
    "N": ("force", "1"), "kN": ("force", "1000"),
    "Hz": ("frequency", "1"), "kHz": ("frequency", "1000"),
    "MHz": ("frequency", "1000000"),
    "rpm": ("rpm", "1"),
    "mm/s": ("speed", "0.001"), "m/s": ("speed", "1"),
    "Å/s": ("speed", "1e-10"), "nm/s": ("speed", "1e-9"),
    "L/min": ("flow", "1"), "l/min": ("flow", "1"),
    "L": ("volume", "1"), "mL": ("volume", "0.001"), "cc": ("volume", "0.001"),
    "s": ("time", "1"), "sec": ("time", "1"),
    "min": ("time", "60"), "h": ("time", "3600"), "hr": ("time", "3600"),
    "hours": ("time", "3600"), "hour": ("time", "3600"),
    "months": ("calendar_month", "1"), "month": ("calendar_month", "1"),
    "years": ("calendar_month", "12"), "year": ("calendar_month", "12"),
    "%": ("percent", "1"), "°": ("angle", "1"), "°C": ("temperature_c", "1"),
}
UNIT = "(?:" + "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True)) + r")(?![\w/])"
# Treat thousands commas/spaces only as part of a well-formed grouped number.
NUMBER = r"[+-]?(?:(?:\d{1,3}(?:[ ,]\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d{1,2})?"
Q = rf"(?P<n>{NUMBER})\s*(?P<u>{UNIT})"
QTY = re.compile(Q)
SINGLE = re.compile(rf"^\s*{Q}\s*$")
BOUND = re.compile(rf"(?P<op>(?i:at least|at most|not less than|not more than|no less than|no more than|minimum(?:\s+of)?|maximum(?:\s+of)?|less than|greater than|more than)|<=|>=|≤|≥|<|>)\s*[:=]?\s*{Q}")
RANGE = re.compile(rf"(?P<a>{NUMBER})\s*(?P<ua>{UNIT})?\s*(?:\bto\b|[-–—])\s*(?P<b>{NUMBER})\s*(?P<ub>{UNIT})")
TOL = re.compile(rf"±\s*{Q}")
SUPER = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
LOWER = {"at least", "not less than", "no less than", "minimum", "minimum of", ">=", "≥", "greater than", "more than", ">"}
STRICT = {"less than", "greater than", "more than", "<", ">"}


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    dimension: str


@dataclass(frozen=True)
class Check:
    outcome: str
    detail: str
    mode: str = ""


def prepare(text: str) -> str:
    text = text.replace("µ", "u").replace("μ", "u").replace("−", "-").replace("º", "°")
    text = text.replace("”", '"').replace("″", '"').replace("\u00a0", " ").replace("\u202f", " ")
    # Convert scientific multiplication syntax without flattening exponent signs.
    text = re.sub(r"([xX×*])\s*10\s*\^?\s*([⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+)", lambda m: "e" + m[2].translate(SUPER), text)
    text = re.sub(r"[xX×*]\s*10\s*\^?\s*([+-]?\d{1,2})(?!\d)", r"e\1", text)
    text = re.sub(r"\s+e(?=[+-]?\d)", "e", text)
    return text.strip()


def quantity(n: str, u: str) -> Quantity:
    dimension, factor = UNITS[u]
    value = Decimal(n.replace(",", "").replace(" ", ""))
    if not value.is_finite() or abs(value.adjusted()) > 30:
        raise ValueError("Numeric magnitude outside supported range")
    return Quantity(value * Decimal(factor), dimension)


def scalar(text: str):
    m = SINGLE.fullmatch(text)
    return quantity(m["n"], m["u"]) if m else None


def interval(text: str):
    m = RANGE.fullmatch(text)
    if not m:
        return None
    a, b = quantity(m["a"], m["ua"] or m["ub"]), quantity(m["b"], m["ub"])
    if a.dimension != b.dimension or a.value > b.value:
        return None
    return a, b


def compare(clause: str, offered: str, quote: str) -> Check:
    """Read constraint from the actual clause, not an LLM's inferred bound."""
    c, o, q = map(prepare, (clause, offered, quote))
    if max(len(c), len(o), len(q)) > 4000:
        return Check("undetermined", "Expression exceeds numerical review limit.")
    bounds, ranges, tolerances = list(BOUND.finditer(c)), list(RANGE.finditer(c)), list(TOL.finditer(c))
    if not (bounds or ranges or tolerances):
        if re.search(r"\d", c) and re.search(r"\b(?:minimum|maximum|at least|at most|less than|more than|greater than|range)\b|[<>≤≥±]", c, re.I):
            return Check("undetermined", "Explicit constraint uses unsupported or incomplete numerical syntax.")
        return Check("not_applicable", "No supported explicit numeric constraint.")
    # Don't apply a one-number rule to a compound or conditional requirement.
    if re.search(r"\b(?:or|and|unless|except|either|depending|when|during|after|before|at\s+\d)\b", c, re.I):
        return Check("undetermined", "Compound or conditional constraint needs review.")
    if len(bounds) + len(ranges) + len(tolerances) != 1:
        return Check("undetermined", "Multiple or overlapping constraints need review.")
    m = (bounds or ranges or tolerances)[0]
    remainder = c[:m.start()] + c[m.end():]
    if re.search(r"\d|±|\b(?:not|optional|excluded|except|approx(?:imately)?|nominal)\b", remainder, re.I):
        return Check("undetermined", "Additional numerical context needs review.")
    # The offered expression must occur in the quoted excerpt as a complete
    # value, not as a substring of another number or unit.
    if not o or not re.search(r"(?<![\w.+-])" + re.escape(o) + r"(?![\w/])", q):
        return Check("undetermined", "Offered expression is not literally grounded in the quote.")
    if re.search(r"\b(?:optional|excluded|not|without|approx(?:imately)?|typical|up to|depending|on request|tbc|tbd)\b", q, re.I):
        return Check("undetermined", "Evidence has a qualifier or exclusion.")
    try:
        if ranges:
            if not re.search(r"\b(?:cover|coverage|range|adjustable|operating)\b", c, re.I):
                return Check("undetermined", "Interval coverage intent is not explicit.")
            if re.search(r"\b(?:allowed|permitted|within|must not|limit)\b", c, re.I):
                return Check("undetermined", "Permitted interval is not necessarily a capability range.")
            required = interval(m[0])
            actual = interval(o)
            if not required or not actual or required[0].dimension != actual[0].dimension:
                return Check("undetermined", "Both compatible interval endpoints are required.")
            ok = actual[0].value <= required[0].value and actual[1].value >= required[1].value
            return Check("satisfied" if ok else "violated", "Offered interval " + ("covers" if ok else "does not cover") + " both required endpoints; configuration and operating conditions still need review.")
        if tolerances:
            # Only absolute tolerance with explicit ± on each side.
            om = TOL.fullmatch(o)
            if not om:
                return Check("undetermined", "Explicit offered absolute tolerance required.")
            a, b = quantity(m["n"], m["u"]), quantity(om["n"], om["u"])
            if a.dimension != b.dimension or min(a.value, b.value) < 0:
                return Check("undetermined", "Tolerance dimensions or signs are incompatible.")
            ok = b.value <= a.value
            return Check("satisfied" if ok else "violated", "Offered absolute tolerance " + ("is within" if ok else "exceeds") + " the required tolerance.")
        a, b = quantity(m["n"], m["u"]), scalar(o)
        if b is None or a.dimension != b.dimension:
            return Check("undetermined", "A compatible, explicitly stated scalar value is required.")
        op = m["op"].lower()
        # A quoted min/max is a bound, not necessarily a measured or offered
        # point. Keep it unresolved rather than interpreting it as an exact value.
        if re.search(r"\b(?:minimum|maximum|at least|at most|less than|greater than|more than)\b|[<>≤≥]", q, re.I):
            return Check("undetermined", "Supplier states a bound rather than a scalar; review semantics.")
        if op in LOWER:
            ok = b.value > a.value if op in STRICT else b.value >= a.value
        else:
            ok = b.value < a.value if op in STRICT else b.value <= a.value
        return Check("satisfied" if ok else "violated", "Converted scalar " + ("satisfies" if ok else "violates") + " the explicit " + op + " bound; parameter and configuration must still be verified.", "bound")
    except (InvalidOperation, ValueError, KeyError, OverflowError):
        return Check("undetermined", "Unsupported numerical expression; review source.")
