"""Who said it, when, and where: optional context for one session's statements.

Without it, a claim such as "durante nuestra gestión aumentó el empleo" cannot be
searched: the search does not know whose term, or which period, is meant, and
evidence about another government reads as support or refutation. With it, claim
extraction writes the subject and the date into each standalone claim, and the
evidence judge and the escalation step weigh evidence against the statement date.

The context is always optional. `None` or an empty context leaves every prompt and
request body exactly as it is without this module. Nothing here is on the wire
protocol: the offline clip tool passes it to `Pipeline(context=...)`, and the live
socket can set the same object later without a protocol change.

The values are free text typed by the operator. Nothing is inferred: a term start
the operator did not give is not guessed anywhere downstream.
"""

from __future__ import annotations

import re
from datetime import date

from pydantic import BaseModel, field_validator

SPANISH_MONTHS: dict[str, int] = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DMY = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_LONG = re.compile(r"(\d{1,2})\s+de\s+([a-záéíóú]+)\s+(?:de|del)\s+(\d{4})", re.IGNORECASE)


def parse_statement_date(text: str | None) -> date | None:
    """A calendar date from `2026-03-01`, `1/3/2026` (day first) or `1 de marzo de 2026`.

    Anything else (a bare year, a month, free prose, an impossible date) is None.
    """

    if not text:
        return None
    value = text.strip()
    for pattern, order in ((_ISO, "ymd"), (_DMY, "dmy"), (_LONG, "dmy_name")):
        match = pattern.match(value) if pattern is not _LONG else pattern.search(value)
        if match is None:
            continue
        try:
            if order == "ymd":
                return date(int(match[1]), int(match[2]), int(match[3]))
            if order == "dmy":
                return date(int(match[3]), int(match[2]), int(match[1]))
            month = SPANISH_MONTHS.get(match[2].lower())
            return date(int(match[3]), month, int(match[1])) if month else None
        except ValueError:
            return None
    return None


class StatementContext(BaseModel):
    """Optional facts about the speaker, as the operator confirmed them. Every field may be empty."""

    speaker: str = ""
    role: str = ""
    # When the statement was made. ISO (`2026-03-01`) is best; see `parse_statement_date`.
    date: str = ""
    event: str = ""
    country: str = ""
    # When the speaker's current term or government began, free text ("diciembre de 2023").
    # Used as given; the extraction prompt never invents one.
    term_start: str = ""
    # Free-text note, put in the prompts verbatim.
    note: str = ""

    @field_validator("*", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    def is_empty(self) -> bool:
        return not any(getattr(self, name) for name in type(self).model_fields)

    def date_on(self) -> date | None:
        return parse_statement_date(self.date)


def usable(context: StatementContext | None) -> StatementContext | None:
    """The context when it holds anything, else None. Callers branch on this."""

    return context if context is not None and not context.is_empty() else None
