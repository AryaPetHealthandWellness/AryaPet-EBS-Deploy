"""Turns a lab value and a normal range into a verdict an owner can read:
low / normal / high, and for an abnormal value, slightly or markedly. Positive/negative
tests (urine dipstick, infection tests) get normal / abnormal instead.

Pure functions, no database: the API picks the range (the report's own printed range
first, else a published one for the species) and this module does the comparing.

Severity rule: a value is "slightly" out when it sits within 20% of the boundary it
crossed (creatinine 1.6 against a 1.4 upper limit), and "markedly" out beyond that
(1.8). It is a reading aid for owners, not a clinical grading, and is worth a vet's
review before the app leans on it.
"""

import re
from dataclasses import dataclass

SLIGHT_LIMIT = 0.20

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_RANGE_RE = re.compile(rf"(?P<low>{_NUMBER})\s*(?:-{{1,2}}|–|—|−|to)\s*(?P<high>{_NUMBER})", re.I)
_UPPER_RE = re.compile(rf"^\s*(?:<|≤|<=|up to)\s*(?P<v>{_NUMBER})", re.I)
_LOWER_RE = re.compile(rf"^\s*(?:>|≥|>=)\s*(?P<v>{_NUMBER})", re.I)
_VALUE_RE = re.compile(rf"^\s*(?P<v>{_NUMBER})\s*$")


def _float(text: str) -> float:
    return float(text.replace(",", ""))


def parse_range(text: str) -> tuple[float | None, float | None] | None:
    """(low, high) from a printed range: "12.0 - 18.0" -> (12, 18), "< 0.6" -> (None,
    0.6), "> 5" -> (5, None). None when there is no number to compare against."""
    if not text:
        return None
    if match := _RANGE_RE.search(text):
        low, high = _float(match["low"]), _float(match["high"])
        return (low, high) if low <= high else None
    if match := _UPPER_RE.search(text):
        return None, _float(match["v"])
    if match := _LOWER_RE.search(text):
        return _float(match["v"]), None
    return None


def parse_value(text: str) -> float | None:
    """A plain reading ("9.8", "1,250"). Censored values such as "<0.1" and words such
    as "Trace" give None: there's no single number to place against a range."""
    match = _VALUE_RE.match(text or "")
    return _float(match["v"]) if match else None


# ── Units ─────────────────────────────────────────────────────────────────

_UNIT_ALIASES = {
    # Cell counts: per microlitre and per litre spellings of the same quantity.
    "x10^3/µl": "x10^9/l", "10^3/µl": "x10^9/l", "k/µl": "x10^9/l", "thou/µl": "x10^9/l",
    "x10^3/cmm": "x10^9/l", "10^9/l": "x10^9/l", "x10^9/l": "x10^9/l",
    "x10^6/µl": "x10^12/l", "10^6/µl": "x10^12/l", "m/µl": "x10^12/l", "mill/µl": "x10^12/l",
    "mill/cmm": "x10^12/l", "10^12/l": "x10^12/l", "x10^12/l": "x10^12/l",
    "iu/l": "u/l", "u/l": "u/l",
    "mg%": "mg/dl", "gm/dl": "g/dl", "gm%": "g/dl", "g%": "g/dl",
    "sec": "s", "secs": "s", "seconds": "s", "mmhg": "mmhg",
}
# Monovalent ions read the same in mEq/L and mmol/L; calcium and magnesium don't.
_MEQ_IS_MMOL = {"Sodium", "Potassium", "Chloride", "Bicarbonate", "Anion Gap"}
# (from unit, to unit) -> multiply by. Any parameter.
_FACTORS = {("g/l", "g/dl"): 0.1, ("g/dl", "g/l"): 10.0, ("l/l", "%"): 100.0, ("%", "l/l"): 0.01}
# Conventional -> SI for one analyte (standard clinical-chemistry factors); the reverse
# direction is derived. Lets a report in mg/dL use a range published in mmol/L and back.
_ANALYTE_FACTORS = {
    "Glucose": ("mg/dl", "mmol/l", 0.0555),
    "Creatinine": ("mg/dl", "µmol/l", 88.42),
    "Blood Urea Nitrogen": ("mg/dl", "mmol/l", 0.357),
    "Blood Urea": ("mg/dl", "mmol/l", 0.1665),
    "Cholesterol": ("mg/dl", "mmol/l", 0.02586),
    "Triglycerides": ("mg/dl", "mmol/l", 0.01129),
    "Calcium": ("mg/dl", "mmol/l", 0.2495),
    "Phosphorus": ("mg/dl", "mmol/l", 0.3229),
    "Magnesium": ("mg/dl", "mmol/l", 0.4114),
    "Total Bilirubin": ("mg/dl", "µmol/l", 17.1),
    "Direct Bilirubin": ("mg/dl", "µmol/l", 17.1),
    "Indirect Bilirubin": ("mg/dl", "µmol/l", 17.1),
    "Uric Acid": ("mg/dl", "µmol/l", 59.48),
    "Thyroxine": ("µg/dl", "nmol/l", 12.87),
    "Free Thyroxine": ("ng/dl", "pmol/l", 12.87),
    "Cortisol": ("µg/dl", "nmol/l", 27.59),
    "Iron": ("µg/dl", "µmol/l", 0.1791),
    "Total Iron Binding Capacity": ("µg/dl", "µmol/l", 0.1791),
    "Fibrinogen": ("mg/dl", "g/l", 0.01),
    "Lactate": ("mg/dl", "mmol/l", 0.111),
    "Ammonia": ("µg/dl", "µmol/l", 0.587),
}


def normalize_unit(unit: str) -> str:
    u = (unit or "").strip().lower().replace(" ", "")
    for old, new in (("μ", "µ"), ("mcl", "µl"), ("ul", "µl"), ("µµl", "µl"), ("³", "^3"), ("⁶", "^6"),
                     ("⁹", "^9"), ("×", "x"), ("*", "^"), ("cu.mm", "cmm"), ("mm3", "cmm"),
                     ("umol", "µmol"), ("ug/", "µg/")):
        u = u.replace(old, new)
    return _UNIT_ALIASES.get(u, u)


def unit_factor(from_unit: str, to_unit: str, parameter: str = "") -> float | None:
    """What to multiply a value in from_unit by to express it in to_unit, or None when
    the two can't be compared."""
    a, b = normalize_unit(from_unit), normalize_unit(to_unit)
    if a == b:
        return 1.0
    if parameter in _MEQ_IS_MMOL and {a, b} == {"meq/l", "mmol/l"}:
        return 1.0
    if parameter == "Magnesium" and {a, b} == {"meq/l", "mmol/l"}:
        return 0.5 if a == "meq/l" else 2.0
    if parameter in _ANALYTE_FACTORS:
        conventional, si, factor = _ANALYTE_FACTORS[parameter]
        if (a, b) == (conventional, si):
            return factor
        if (a, b) == (si, conventional):
            return 1 / factor
    return _FACTORS.get((a, b))


# ── Verdict ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Verdict:
    status: str  # "low" | "normal" | "high"
    severity: str | None  # "slightly" | "markedly" for low/high; None when normal or unclear


def judge(value: float, low: float | None, high: float | None) -> Verdict:
    if low is not None and value < low:
        return Verdict("low", _severity(low - value, low, high))
    if high is not None and value > high:
        return Verdict("high", _severity(value - high, high, low))
    return Verdict("normal", None)


def _severity(excess: float, bound: float, other: float | None) -> str | None:
    # Measure against the boundary crossed; for a zero boundary ("0 - 8"), use the
    # range's width instead. A 0-0 range gives nothing to measure against.
    scale = abs(bound) or (abs(other - bound) if other is not None else 0.0)
    if not scale:
        return None
    return "slightly" if excess <= SLIGHT_LIMIT * scale else "markedly"


# ── Positive / negative results ──────────────────────────────────────────

_NEGATIVE = {"negative", "neg", "-ve", "not detected", "non reactive", "non-reactive", "nonreactive",
             "absent", "nil", "none", "none seen", "not seen", "normal", "-"}
_TRACE = {"trace", "tr", "±", "+/-", "+-"}
_POSITIVE = {"positive", "pos", "+ve", "detected", "reactive", "present", "seen", "small", "moderate",
             "large", "weak positive", "weakly positive"}
_PLUSES_RE = re.compile(r"^(?:\+{1,4}|[1-4]\s*\+)$")


def classify_result(text: str) -> str | None:
    """"negative", "trace" or "positive" for a worded result ("Neg", "Not detected",
    "2+"), or None when it isn't one we recognise."""
    t = " ".join((text or "").strip().lower().rstrip(".").split())
    if t in _NEGATIVE:
        return "negative"
    if t in _TRACE:
        return "trace"
    if t in _POSITIVE or _PLUSES_RE.match(t):
        return "positive"
    return None


def judge_result(result: str, expected: set[str]) -> Verdict:
    """normal when the result is one a healthy animal gives, abnormal otherwise."""
    return Verdict("normal" if result in expected else "abnormal", None)
