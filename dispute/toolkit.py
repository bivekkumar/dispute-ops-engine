"""String tidying."""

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
    """Trim, and treat an empty result as absent — a field that survived
    extraction as ``"  "`` carries no more information than a missing one."""
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def upper(value: Any) -> str | None:
    stripped = strip_or_none(value)
    return stripped.upper() if stripped is not None else None


def lower(value: Any) -> str | None:
    stripped = strip_or_none(value)
    return stripped.lower() if stripped is not None else None


def clean_html(value: Any) -> str:
    """Strip tags and collapse runs of spaces, keeping line structure."""
    text = _HTML_TAG_RE.sub(" ", str(value))
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


#: Largest amount accepted by default: ₹100 crore. A bigger "amount" is
#: almost always an identifier (a UTR, account or phone number) in the wrong
#: field, and is reported as unparsed instead of as a huge dispute.
MAX_AMOUNT = 1_000_000_000.0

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
    start: int
    end: int
    amount: Decimal  # the unit already applied
    unit: int  # 1 when no unit word
    currency: str | None  # "inr", "foreign" or None (unmarked)
    attached: bool  # glued to a word ("A1234"), so an identifier, not an amount
    ambiguous: bool  # "Cr": crore or credit?


def _amount_tokens(text: str) -> list[_AmountToken]:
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
    """The amount in a currency text span, as a float; ``None`` when there is
    no unambiguous, plausible amount (the caller then keeps the model's own
    value, and the raw text is stored either way).

    - Grouping and decimals: ``'₹ 1,20,000.50'`` → ``120000.5``,
      ``'Rs. 45,000/-'`` → ``45000.0``.
    - Indian units: ``'1.5 lakh'`` → ``150000.0``, ``'2 crore'`` → ``20000000.0``,
      ``'1 crore 20 lakh'`` → ``12000000.0``. ``'Cr'`` alone is ``None``: in a
      statement it means credit, not crore.
    - One amount only, never digits joined across numbers: a range
      ``'45,000 - 50,000'`` gives its first value ``45000.0``; a date or a
      time inside the span is ignored.
    - Rupees first: ``'Euro-1639/-(Rs.182601.58 /-)'`` → ``182601.58``. An
      amount marked only in another currency is ``None``.
    - Never negative: a hyphen is a separator (``'/-'``, ``'-500'`` → ``500.0``);
      a negative or non-finite *number* is ``None``. Above ``max_value``
      (default ₹100 crore) is ``None``.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        number = float(value)
        if not math.isfinite(number) or number < 0 or number > max_value:
            return None
        return number
    text = _DATE_IN_AMOUNT_RE.sub(" ", str(value))
    tokens = [t for t in _amount_tokens(text) if not t.attached]
    first = next((i for i, t in enumerate(tokens) if t.currency == "inr"), None)
    if first is None:
        first = next((i for i, t in enumerate(tokens) if t.currency is None), None)
    if first is None or tokens[first].ambiguous:
        return None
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
    """The one whole number in a text span, as a non-negative int; ``None``
    when there isn't exactly one (the caller then keeps the model's value).

    - ``'Layer 2'``, ``'2nd layer'``, ``'Layer : 3'`` → ``2``, ``2``, ``3``.
    - Never negative: a hyphen is a separator, so ``'Layer-2'`` and
      ``'Layer -2'`` → ``2``; a negative *number* is ``None``.
    - Never digits joined across numbers: ``'Layer 1-2'``, ``'1 to 2'`` → ``None``.
    - Not a whole number: ``'2.5'`` → ``None``; ``'Layer II'`` → ``None``.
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
    """The one date written in ``text``, read day-first; ``None`` when there
    is none, it is impossible, or two different dates are present."""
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
    """Reformat a date string, e.g. ``'12/03/2026'`` → ``'2026-03-12'``.

    With no ``input_fmt`` (the default), any common Indian way of writing a
    date is read, always **day-first**:

    - ``12-03-2026``, ``12/03/2026``, ``12.03.2026``, ``12/03/26`` (→ 2026);
    - ``22 October 2026``, ``22-Oct-26``, ``22nd Oct, 2026``, ``Oct 22, 2026``;
    - ``2026-03-12`` (year first is never ambiguous);
    - a time next to the date is ignored (``12/03/2026 14:35:22``).

    With ``input_fmt`` (``'DD-MM-YYYY'`` style), only that exact format is read.

    Returns ``None`` for an unparseable or impossible date (``31-02-2026``),
    or when the text holds two different dates (a range), rather than
    raising: one bad date is a dropped field, not a failed run.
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
    out = spec
    for token, code in _TOKEN_MAP.items():
        out = out.replace(token, code)
    return out


def _text(value: Any, *, case_sensitive: bool) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text if case_sensitive else text.casefold()


def _candidates(values: Iterable[str], *, case_sensitive: bool) -> list[str]:
    return [v if case_sensitive else v.casefold() for v in values]


def is_present(value: Any) -> bool:
    """True when there is a real value here — ``None`` and whitespace are not."""
    return value is not None and str(value).strip() != ""


def in_list(value: Any, values: Iterable[str], *, case_sensitive: bool = False) -> bool:
    text = _text(value, case_sensitive=case_sensitive)
    return text is not None and text in _candidates(values, case_sensitive=case_sensitive)


def has_prefix(value: Any, prefixes: Iterable[str], *, case_sensitive: bool = False) -> bool:
    text = _text(value, case_sensitive=case_sensitive)
    return text is not None and text.startswith(
        tuple(_candidates(prefixes, case_sensitive=case_sensitive))
    )


def has_suffix(value: Any, suffixes: Iterable[str], *, case_sensitive: bool = False) -> bool:
    text = _text(value, case_sensitive=case_sensitive)
    return text is not None and text.endswith(
        tuple(_candidates(suffixes, case_sensitive=case_sensitive))
    )


def contains_any(value: Any, needles: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """Literal substring test — not a regex. Use :func:`search_any` for patterns."""
    text = _text(value, case_sensitive=case_sensitive)
    if text is None:
        return False
    return any(needle in text for needle in _candidates(needles, case_sensitive=case_sensitive))


def fullmatch_any(value: Any, patterns: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """True when the value matches one of ``patterns`` **in its entirety**.

    This is the one to use for format validation ("is this a well-formed UTR"),
    because a partial match would accept a UTR with garbage appended.
    """
    if value is None:
        return False
    flags = 0 if case_sensitive else re.IGNORECASE
    return any(re.fullmatch(p, str(value), flags) for p in patterns)


def search_any(value: Any, patterns: Iterable[str], *, case_sensitive: bool = False) -> bool:
    """True when one of ``patterns`` matches **anywhere inside** the value.

    This is the one to use for spotting something within free text ("does this
    sender line mention a postmaster"), never for format validation.
    """
    if value is None:
        return False
    flags = 0 if case_sensitive else re.IGNORECASE
    return any(re.search(p, str(value), flags) for p in patterns)
