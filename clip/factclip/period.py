"""Period checks for a card: does the evidence belong to the period the speaker meant?

The fact-check pipeline cannot verify this for itself: a search for "aumentó la cantidad de
personas que buscan trabajo" returns whatever matches, including a report about another
government. The prompts tell the judge to treat evidence from another period as no evidence
(`providers/prompts.py`), but a model can still slip, so analyze also records what it can
see and the review printout flags every included card whose period could not be confirmed.

Nothing here changes a verdict, a card's `include`, or any text. It only fills
`Card.evidence_dates` (from the search results the verdict was judged on) and
`Card.period_flags` (the reasons a reviewer should look again).
"""

from __future__ import annotations

import calendar
import re
from datetime import date

from live_factcheck.statement_context import SPANISH_MONTHS, parse_statement_date

from factclip.cards import Card

UNDATED = "undated"

_HEADER = re.compile(r"^\[\d+\] ")
_HEADER_DATE = re.compile(r"\[(\d{4}-\d{2}-\d{2})[^\]]*\]\s*$")

_MONTHS = "|".join(SPANISH_MONTHS)
_QUARTER_NAMES = {"primer": 1, "segundo": 2, "tercer": 3, "cuarto": 4}
_QUARTER_WORDS = re.compile(
    r"\b(primer|segundo|tercer|cuarto|[1-4]\s*(?:er|do|to|º|°)?)\s*trimestre\s+(?:de|del)?\s*(\d{4})\b", re.IGNORECASE
)
_QUARTER_CODE = re.compile(r"\b[TQ]([1-4])\s*(?:de\s+)?(\d{4})\b")
_MONTH_YEAR = re.compile(rf"\b({_MONTHS})\s+(?:de|del)?\s*(\d{{4}})\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(20\d\d)\b")
_MONTH_YEAR_DATE = re.compile(rf"^({_MONTHS})\s+(?:de|del)?\s*(\d{{4}})$", re.IGNORECASE)
_YEAR_ONLY = re.compile(r"^(\d{4})$")

# A claim that still points at "the speaker's term" or "today" instead of naming who and when.
_UNRESOLVED = re.compile(
    r"\b(?:el|la) hablante\b|\b(?:esa|esta|nuestra|mi) gestión\b|\b(?:este|nuestro|mi) gobierno\b|"
    r"\bhoy\b|\bactualmente\b|\bel año pasado\b|\beste año\b|\bel mes pasado\b",
    re.IGNORECASE,
)


def evidence_dates(evidence: str) -> list[str]:
    """One entry per snippet in rendered evidence: its ISO date, or `undated`. Empty: no snippets."""

    entries: list[str] = []
    for line in evidence.splitlines():
        if not _HEADER.match(line):
            continue
        match = _HEADER_DATE.search(line)
        entries.append(match.group(1) if match else UNDATED)
    return entries


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def periods_after(text: str, statement: date) -> list[str]:
    """Quarters and months in `text` that had not ended on the statement date, and later years.

    A figure cannot describe a period that was still running. A bare year equal to the
    statement's year is left alone ("en 2026" can be a plan or a partial year).
    """

    found: list[str] = []

    def note(label: str, ends: date) -> None:
        if ends > statement:
            found.append(f"{label} (ends {ends.isoformat()})")

    for match in _QUARTER_WORDS.finditer(text):
        token = match.group(1).lower().strip()
        quarter = _QUARTER_NAMES.get(token) or int(token[0])
        note(match.group(0), _month_end(int(match.group(2)), quarter * 3))
    for match in _QUARTER_CODE.finditer(text):
        note(match.group(0), _month_end(int(match.group(2)), int(match.group(1)) * 3))
    for match in _MONTH_YEAR.finditer(text):
        note(match.group(0), _month_end(int(match.group(2)), SPANISH_MONTHS[match.group(1).lower()]))
    for match in _YEAR.finditer(text):
        if int(match.group(1)) > statement.year:
            found.append(f"{match.group(1)} (after the statement year)")
    return list(dict.fromkeys(found))


def term_start_date(text: str) -> date | None:
    """When a term began, if the free text says: a date, `diciembre de 2023`, or a bare year (Jan 1)."""

    value = text.strip()
    parsed = parse_statement_date(value)
    if parsed is not None:
        return parsed
    month = _MONTH_YEAR_DATE.match(value)
    if month:
        return date(int(month.group(2)), SPANISH_MONTHS[month.group(1).lower()], 1)
    year = _YEAR_ONLY.match(value)
    return date(int(year.group(1)), 1, 1) if year else None


def period_flags(card: Card, statement_date: date | None, *, term_start: str = "") -> list[str]:
    """Why this card's period could not be confirmed. Empty when nothing looks off.

    Without a `statement_date` there is nothing to compare against; the caller reports that
    once for the whole clip instead of once per card.
    """

    flags: list[str] = []
    unresolved = sorted({m.group(0).lower() for m in _UNRESOLVED.finditer(card.claim)})
    if unresolved:
        flags.append(
            f"the claim still has an unresolved reference ({', '.join(unresolved)}), so the search did not know "
            "whose term or which period was meant"
        )
    if statement_date is None:
        return flags
    shown = statement_date.isoformat()
    if not card.evidence_dates:
        flags.append("the evidence dates were not recorded for this card (cached verdict, mock lanes or an older file)")
    else:
        dated = [parse_statement_date(value) for value in card.evidence_dates if value != UNDATED]
        known = [value for value in dated if value is not None]
        if not known:
            flags.append("no source carries a date, so the period of the evidence cannot be confirmed")
        else:
            later = [value for value in known if value > statement_date]
            if later and len(later) == len(known):
                flags.append(f"every dated source is later than the statement ({shown}): latest {max(later).isoformat()}")
            elif later:
                flags.append(f"{len(later)} source(s) dated after the statement ({shown}); check they are cited as later context")
            start = term_start_date(term_start) if term_start else None
            if start is not None and all(value < start for value in known):
                flags.append(
                    f"every dated source ({min(known).isoformat()} to {max(known).isoformat()}) predates the term "
                    f"start ({term_start}); it may describe another government"
                )
            if len(known) < len(card.evidence_dates):
                flags.append(f"{len(card.evidence_dates) - len(known)} of {len(card.evidence_dates)} source(s) have no date")
    text = " ".join(part for part in (card.claim, card.pipeline_explanation or card.explanation, card.explanation) if part)
    for item in periods_after(text, statement_date):
        flags.append(f"mentions {item}, after the statement date {shown}")
    return flags
