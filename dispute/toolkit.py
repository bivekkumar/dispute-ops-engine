"""Small helpers that clean up text, amounts and dates.

AI models and documents write values in many ways. These functions turn them
into one standard form, using plain code so the result is always the same.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"[ \t]+")


def strip_or_none(value: Any) -> str | None:
    """Trim spaces. Return None if nothing is left."""
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def upper(value: Any) -> str | None:
    """Trim and convert to CAPITALS."""
    stripped = strip_or_none(value)
    return stripped.upper() if stripped is not None else None


def lower(value: Any) -> str | None:
    """Trim and convert to lower case."""
    stripped = strip_or_none(value)
    return stripped.lower() if stripped is not None else None


def clean_html(value: Any) -> str:
    """Turn an HTML email body into plain text."""
    text = _HTML_TAG_RE.sub(" ", str(value))
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


#: Largest amount accepted by default: ₹100 crore. A bigger "amount" is
#: almost always an identifier (a UTR, account or phone number) in the wrong
#: field, and is reported as unparsed instead of as a huge dispute.
MAX_AMOUNT = 1_000_000_000.0

# The patterns below recognise money written in Indian or Western style.
# One amount token: Indian (1,20,000) or Western (120,000) grouping, or plain
# digits; an optional decimal part; an optional Indian unit word. Not taken
# from the middle of another number ("12.5", "1,20") and not followed by more
# digits, so badly grouped text ("1,20,0000") gives no token at all.
_AMOUNT_RE = re.compile(
    r"(?<!\d)(?<!\d[.,])"
    r"(?P<int>\d{1,3}(?:,\d{2,3})+|\d+)(?P<dec>\.\d+)?(?!,?\d)"
    r"(?:\s*(?P<unit>lakhs?|lacs?|crores?|thousand|cr)\b\.?)?",
    re.IGNORECASE,
)
_UNITS = {"lakh": 100_000, "lac": 100_000, "crore": 10_000_000, "thousand": 1_000}
# Day-first dates and times inside an amount span ("45,000 on 12-03-2026").
_DATE_IN_AMOUNT_RE = re.compile(r"\b\d{1,4}[-/.]\d{1,2}[-/.]\d{2,4}\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_RUPEE_BEFORE_RE = re.compile(r"(?:₹|\brs\.?|\binr|\brupees?)\s*[-:.]?\s*$", re.IGNORECASE)
_RUPEE_AFTER_RE = re.compile(r"^\s*(?:inr|rupees?)\b", re.IGNORECASE)
_FOREIGN_BEFORE_RE = re.compile(
    r"(?:[€$£]|\beuros?|\beur|\busd|\bgbp|\bdollars?)\s*[-:.]?\s*$", re.IGNORECASE
)
_FOREIGN_AFTER_RE = re.compile(r"^\s*(?:euros?|eur|usd|gbp|dollars?)\b", re.IGNORECASE)
# Between the parts of "1 crore 20 lakh" / "1 lakh and 20,000".
_COMPOUND_GAP_RE = re.compile(r"^\s*(?:and|&|,)?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class _AmountToken:
    """One number found in a piece of text, with what we know about it."""
    start: int
    end: int
    amount: Decimal  # the unit already applied
    unit: int  # 1 when no unit word
    currency: str | None  # "inr", "foreign" or None (unmarked)
    attached: bool  # glued to a word ("A1234"), so an identifier, not an amount
    ambiguous: bool  # "Cr": crore or credit?


def _amount_tokens(text: str) -> list[_AmountToken]:
    """Find every number in the text and note its currency and unit (lakh, crore)."""
    out = []
    for m in _AMOUNT_RE.finditer(text):
        before, after = text[max(0, m.start() - 12) : m.start()], text[m.end() :]
        if _RUPEE_BEFORE_RE.search(before) or _RUPEE_AFTER_RE.match(after):
            currency = "inr"
        elif _FOREIGN_BEFORE_RE.search(before) or _FOREIGN_AFTER_RE.match(after):
            currency = "foreign"
        else:
            currency = None
        word = (m["unit"] or "").lower().rstrip("s")
        unit = _UNITS.get(word, 1)
        number = Decimal(m["int"].replace(",", "") + (m["dec"] or ""))
        out.append(
            _AmountToken(
                start=m.start(),
                end=m.end(),
                amount=number * unit,
                unit=unit,
                currency=currency,
                attached=currency is None and m.start() > 0 and text[m.start() - 1].isalpha(),
                ambiguous=word == "cr",
            )
        )
    return out


def clean_number(value: Any, *, max_value: float = MAX_AMOUNT) -> float | None:
    """Read a money amount from text. Return None if it is not clear.

    Examples: "Rs. 45,000/-" gives 45000.0, and "1.5 lakh" gives 150000.0.
    "Cr" alone is unclear (crore or credit), so it gives None.
    Negative or unrealistically large values also give None.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        if not math.isfinite(number) or number < 0 or number > max_value:
            return None
        return number
    # Remove dates first, so their digits are not mistaken for money.
    text = _DATE_IN_AMOUNT_RE.sub(" ", str(value))
    tokens = [t for t in _amount_tokens(text) if not t.attached]
    first = next((i for i, t in enumerate(tokens) if t.currency == "inr"), None)
    if first is None:
        first = next((i for i, t in enumerate(tokens) if t.currency is None), None)
    if first is None or tokens[first].ambiguous:
        return None
    # Add the parts of amounts such as "1 crore 20 lakh".
    total, last_unit = tokens[first].amount, tokens[first].unit
    # "1 crore 20 lakh", "1 lakh and 20,000": smaller parts directly after a unit.
    for prev, nxt in zip(tokens[first:], tokens[first + 1 :]):
        gap = text[prev.end : nxt.start]
        if last_unit == 1 or nxt.ambiguous or not _COMPOUND_GAP_RE.match(gap):
            break
        if nxt.unit >= last_unit or nxt.amount >= last_unit:
            break
        total += nxt.amount
        last_unit = nxt.unit
    number = float(total)
    return number if number <= max_value else None


# Every run of digits, with any grouping or decimal part attached to it.
_INT_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*")
_GROUPED_INT_RE = re.compile(r"\d{1,3}(?:,\d{2,3})+|\d+")


def clean_int(value: Any) -> int | None:
    """Read one whole number from text, such as 2 from "Layer 2".

    Returns None if there is no number or more than one.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        if not math.isfinite(number) or number < 0 or not number.is_integer():
            return None
        return int(number)
    tokens = _INT_TOKEN_RE.findall(str(value))
    if len(tokens) != 1 or not _GROUPED_INT_RE.fullmatch(tokens[0]):
        return None
    return int(tokens[0].replace(",", ""))


# Date helpers start here. Dates are read the Indian way: day first.
_TOKEN_MAP = {"YYYY": "%Y", "MM": "%m", "DD": "%d"}

_MONTHS = {
    name: number
    for number, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for name in names
}
_MONTH = r"(?P<mon>" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?"
_YEAR = r"(?P<y>\d{4}|\d{2})(?!\d)"
_SEP = r"[\s\-/.,]*"
_DAY = r"(?P<d>\d{1,2})(?:st|nd|rd|th)?"
# Tried in order on the text; every match found counts (see `_day_first`).
_DATE_PATTERNS = [
    # 2026-03-12: year first, the one numeric order that is never day-first.
    re.compile(r"(?<!\d)(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})(?!\d)"),
    # 12-03-2026, 12/03/2026, 12.03.2026, 12/03/26: day first (India).
    re.compile(r"(?<![\d.])(?P<d>\d{1,2})[-/.](?P<m>\d{1,2})[-/.]" + _YEAR),
    # 22 October 2026, 22-Oct-26, 22nd Oct, 2026
    re.compile(r"(?<!\d)" + _DAY + _SEP + _MONTH + _SEP + _YEAR, re.IGNORECASE),
    # October 22, 2026
    re.compile(r"\b" + _MONTH + r"\s+" + _DAY + r",?\s+" + _YEAR, re.IGNORECASE),
]


def _day_first(text: str) -> date | None:
    """Find the single date written in the text. Return None if unclear."""
    found: set[date] = set()
    taken: list[tuple[int, int]] = []
    for pattern in _DATE_PATTERNS:
        for m in pattern.finditer(text):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue
            year = int(m["y"])
            if len(m["y"]) == 2:
                year += 2000
            month = _MONTHS[m["mon"].lower()] if "mon" in m.groupdict() else int(m["m"])
            try:
                found.add(date(year, month, int(m["d"])))
            except ValueError:
                continue  # impossible ("31-02", a dotted time "14.35.22"): not a date
            taken.append((m.start(), m.end()))
    if len(found) != 1:
        return None
    (parsed,) = found
    return parsed if 1900 <= parsed.year <= 2100 else None


def clean_date(
    value: Any,
    *,
    input_fmt: str | None = None,
    output_fmt: str = "YYYY-MM-DD",
) -> str | None:
    """Convert a date in any common format to YYYY-MM-DD.

    Example: "12/03/2026" gives "2026-03-12" (12 March).
    Impossible dates, or two different dates, give None.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if input_fmt is None:
        parsed = _day_first(text)
        if parsed is None:
            return None
    else:
        try:
            parsed = datetime.strptime(text, _strptime_format(input_fmt)).date()
        except ValueError:
            return None
    return parsed.strftime(_strptime_format(output_fmt))


def _strptime_format(spec: str) -> str:
    """Convert "DD-MM-YYYY" style into the codes Python understands."""
    out = spec
    for token, code in _TOKEN_MAP.items():
        out = out.replace(token, code)
    return out


def _text(value: Any, *, case_sensitive: bool) -> str | None:
    """Prepare a value for comparison, ignoring capitals unless asked not to."""
    if value is None:
        return None
    text = str(value)
    return text if case_sensitive else text.casefold()


def _candidates(values: Iterable[str], *, case_sensitive: bool) -> list[str]:
    """Prepare a list of values for comparison in the same way."""
    return [v if case_sensitive else v.casefold() for v in values]


def is_present(value: Any) -> bool:
    """Return True if the value is not empty."""
    return value is not None and str(value).strip() != ""


def in_list(value: Any, values: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Return True if the value equals one of the listed values."""
    text = _text(value, case_sensitive=case_sensitive)
    return text is not None and text in _candidates(values, case_sensitive=case_sensitive)


def has_prefix(value: Any, prefixes: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Return True if the value starts with one of the prefixes."""
    text = _text(value, case_sensitive=case_sensitive)
    return text is not None and text.startswith(
        tuple(_candidates(prefixes, case_sensitive=case_sensitive))
    )


def has_suffix(value: Any, suffixes: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Return True if the value ends with one of the suffixes."""
    text = _text(value, case_sensitive=case_sensitive)
    return text is not None and text.endswith(
        tuple(_candidates(suffixes, case_sensitive=case_sensitive))
    )


def contains_any(value: Any, needles: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Return True if any of the words appears inside the value."""
    text = _text(value, case_sensitive=case_sensitive)
    if text is None:
        return False
    return any(needle in text for needle in _candidates(needles, case_sensitive=case_sensitive))


def fullmatch_any(value: Any, patterns: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Return True if the WHOLE value matches one of the patterns. Used to check formats."""
    if value is None:
        return False
    flags = 0 if case_sensitive else re.IGNORECASE
    return any(re.fullmatch(p, str(value), flags) for p in patterns)


def search_any(value: Any, patterns: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Return True if a pattern appears ANYWHERE in the value. Used to spot words in text."""
    if value is None:
        return False
    flags = 0 if case_sensitive else re.IGNORECASE
    return any(re.search(p, str(value), flags) for p in patterns)
