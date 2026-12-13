"""Parsing free-text salaries and annualising them.

Adzuna gives numeric min/max without a period (usually annual, sometimes hourly); Jooble gives
text like '$153.2k - $269.2k', '₹3,00,000 - ₹6,00,000 a year' or '$25 an hour'.
"""

import re
from dataclasses import dataclass

from briefhound.schemas import SalaryPeriod

PERIOD_MULTIPLIER: dict[str, int] = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1}

_SYMBOLS = {"₹": "INR", "£": "GBP", "€": "EUR", "¥": "JPY", "R$": "BRL"}
_CODES = {"usd", "inr", "gbp", "eur", "cad", "aud", "nzd", "sgd", "chf", "zar", "brl", "mxn",
          "pln", "jpy", "aed"}  # fmt: skip
_DOLLAR_CURRENCIES = {"USD", "CAD", "AUD", "NZD", "SGD", "MXN"}

_PERIODS: list[tuple[str, SalaryPeriod]] = [
    (r"\b(per\s+hour|an\s+hour|hourly|/\s*h(ou)?r?\b|p/?h\b|ph\b)", "hour"),
    (r"\b(per\s+day|a\s+day|daily|/\s*day|p/?d\b)", "day"),
    (r"\b(per\s+week|a\s+week|weekly|/\s*w(ee)?k)", "week"),
    (r"\b(per\s+month|a\s+month|monthly|/\s*mo(nth)?|p\.?m\.?\b|pcm)", "month"),
    (r"\b(per\s+(year|annum)|a\s+year|annual(ly)?|yearly|/\s*y(ea)?r|p\.?a\.?\b|lpa|ctc)", "year"),
]

_NUMBER = re.compile(
    r"(\d+(?:[.,]\d+)*)\s*(k\b|thousand|mn\b|m\b|million|lpa|lakhs?|lacs?|l\b|cr\b|crores?)?",
    re.IGNORECASE,
)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "lpa": 1e5,
          "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5, "l": 1e5, "cr": 1e7,
          "crore": 1e7, "crores": 1e7}  # fmt: skip


@dataclass(frozen=True)
class ParsedSalary:
    minimum: float
    maximum: float
    currency: str
    period: SalaryPeriod | None


def _to_number(raw: str) -> float | None:
    raw = raw.strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
        # European thousands separators: "4.500" is four thousand five hundred.
        raw = raw.replace(".", "")
    elif re.fullmatch(r"\d+,\d{1,2}", raw):
        # A single ",dd" group is a decimal comma.
        raw = raw.replace(",", ".")
    else:
        # Thousands separators, including Indian grouping such as 1,20,000.
        raw = raw.replace(",", "")
    try:
        return float(raw)
    except ValueError:
        return None


def detect_currency(text: str, default: str) -> str:
    for symbol, code in _SYMBOLS.items():
        if symbol in text:
            return code
    lowered = text.lower()
    if re.search(r"\brs\.?\b|\blpa\b|\blakh", lowered):
        return "INR"
    for code in _CODES:
        if re.search(rf"\b{code}\b", lowered):
            return code.upper()
    if "$" in text:
        return default if default in _DOLLAR_CURRENCIES else "USD"
    return default


def detect_period(text: str) -> SalaryPeriod | None:
    lowered = text.lower()
    for pattern, period in _PERIODS:
        if re.search(pattern, lowered):
            return period
    return None


def parse_salary_text(text: str | None, default_currency: str) -> ParsedSalary | None:
    if not text or not re.search(r"\d", text):
        return None
    parts: list[tuple[float, float | None]] = []
    for match in _NUMBER.finditer(text):
        number = _to_number(match.group(1))
        if number:
            parts.append((number, _SCALE.get((match.group(2) or "").lower())))
    if not parts:
        return None
    # "5-8 LPA": a suffix on the upper end of a range applies to the lower end too.
    if len(parts) >= 2 and parts[0][1] is None and parts[1][1] is not None:
        parts[0] = (parts[0][0], parts[1][1])
    values = [number * (scale or 1) for number, scale in parts[:2]]
    low, high = min(values), max(values)
    period = detect_period(text)
    if re.search(r"\blpa\b|\bctc\b", text.lower()):
        period = "year"
    return ParsedSalary(low, high, detect_currency(text, default_currency), period)


def infer_period(amount_usd: float) -> SalaryPeriod:
    """Fallback when a salary has no stated period, using its USD-equivalent magnitude.

    Annual is the default (Adzuna reports annual figures). Only amounts that would be implausibly
    low as a yearly salary are read as hourly or monthly: an Indian salary of INR 1,000,000 is
    about USD 12,000 and must stay annual, while 'INR 25,000' (about USD 300) is a monthly wage.
    """
    if amount_usd < 100:
        return "hour"
    if amount_usd < 1_500:
        return "month"
    return "year"
