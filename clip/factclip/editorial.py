"""On-screen copy for the motion design, from reviewed cards by template.

No model calls: every string here is either written by a person in `cards.json`
(`editorial`, `topic`, `compare`) or built from those fields with fixed Spanish
(Rioplatense) templates. Render calls these; `review` prints what they return so
the reviewer sees the exact copy before publishing.
"""

from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal

from factclip.cards import Card, CardsFile, Compare

DEFAULT_SERIES = "EN FOCO"
DEFAULT_CTA = "Seguinos para más chequeos"
FALLBACK_QUESTION = "¿Es cierto lo que dijo?"
NBSP = "\u00a0"
SHORT_UNITS = {"%", "‰", "pp", "p.p."}

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def format_number(value: float) -> str:
    """es-AR: `.` groups thousands, `,` marks decimals; at most two decimals."""

    if not math.isfinite(value):
        raise ValueError("number must be finite")
    negative = value < 0
    rounded = Decimal(repr(abs(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    whole = int(rounded)
    fraction = f"{rounded:.2f}".split(".")[1].rstrip("0")
    digits = f"{whole:,}".replace(",", ".")
    text = digits + ("," + fraction if fraction else "")
    return ("−" if negative else "") + text


def format_measure(value: float, unit: str) -> str:
    """A value with its unit when the unit is short enough to sit beside the digits."""

    unit = unit.strip()
    number = format_number(value)
    if unit in SHORT_UNITS or (unit and len(unit) <= 3):
        return f"{number}{NBSP}{unit}"
    return number


def _unit_suffix(unit: str) -> str:
    unit = unit.strip()
    if not unit:
        return ""
    return f"{NBSP}{unit}" if unit in SHORT_UNITS else f" {unit}"


def short_text(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",;:.") + "…"


def topic(card: Card) -> str:
    """The subject shown in the topic strip and the recap row."""

    return " ".join(card.topic.split()) or short_text(card.claim or card.quote, 40)


def lead_card(cards: CardsFile) -> Card | None:
    included = cards.included()
    return included[0] if included else None


def default_hook_question(card: Card | None) -> str:
    """`¿Posta 800 viviendas?` when the lead card has reviewed figures, else a neutral question."""

    if card is not None and card.compare is not None and card.compare.drawable():
        said = card.compare.said
        assert said is not None
        return f"¿Posta {format_number(said)}{_unit_suffix(card.compare.unit)}?"
    return FALLBACK_QUESTION


def hook_question(cards: CardsFile) -> str:
    return " ".join(cards.editorial.hook_question.split()) or default_hook_question(lead_card(cards))


def hook_kicker(cards: CardsFile) -> str:
    """Role and date line. Only what a person confirmed: the editorial field or the speaker's display name."""

    if cards.editorial.hook_kicker.strip():
        return " ".join(cards.editorial.hook_kicker.split()).upper()
    card = lead_card(cards)
    if card is None:
        return ""
    return cards.speakers.get(card.speaker_id, "").strip().upper()


def split_hook(question: str) -> tuple[str, str, str]:
    """Split the hook around its first figure: (before, figure, after). No figure: (question, "", "")."""

    match = re.search(r"\d+(?:[.,]\d+)*(?:\u00a0?%)?", question)
    if not match:
        return question, "", ""
    before = question[: match.start()].rstrip()
    after = question[match.end():].lstrip()
    return before, match.group(0), after


def series(cards: CardsFile) -> str:
    return " ".join(cards.editorial.series.split()).upper() or DEFAULT_SERIES


def cta(cards: CardsFile) -> str:
    return " ".join(cards.editorial.cta.split()) or DEFAULT_CTA


def recap_heading(count: int) -> str:
    if count == 0:
        return "Sin chequeos en este clip"
    return "1 chequeo" if count == 1 else f"{count} chequeos"


def _digits(text: str) -> set[str]:
    return {re.sub(r"\D", "", match) for match in _NUMBER.findall(text)}


def hook_problem(cards: CardsFile) -> str | None:
    """A written hook must not carry a figure the lead card does not back."""

    if not cards.editorial.hook or not cards.editorial.hook_question.strip():
        return None
    card = lead_card(cards)
    if card is None:
        return None
    backed = _digits(card.quote)
    if card.compare is not None and card.compare.said is not None:
        backed |= _digits(format_number(card.compare.said))
    loose = sorted(_digits(cards.editorial.hook_question) - backed)
    if loose:
        return f"editorial.hook_question has figures not in the lead card's quote or compare.said: {', '.join(loose)}"
    return None


def parse_number(token: str) -> float | None:
    """An es-AR number token (`800`, `4,8`, `200.000`, `1.234,5`); None when ambiguous."""

    if "." in token:
        groups = token.split(",")[0].split(".")
        if any(len(group) != 3 for group in groups[1:]):
            return None  # `2.5` could be an English decimal
    try:
        return float(token.replace(".", "").replace(",", "."))
    except ValueError:
        return None


def prefill_compare(quote: str) -> Compare | None:
    """What analyze can fill reliably: the single figure in the quote (and `%` when it follows).

    The data side is never filled: it must come from the evidence, read by a person.
    Returns None unless the quote has exactly one figure written in digits that is
    not a year.
    """

    matches = list(_NUMBER.finditer(quote))
    if len(matches) != 1:
        return None
    match = matches[0]
    value = parse_number(match.group(0))
    if value is None:
        return None
    rest = quote[match.end():].lstrip().lower()
    percent = rest.startswith("%") or rest.startswith("por ciento")
    if not percent and value.is_integer() and 1900 <= value <= 2100:
        return None
    return Compare(said=value, unit="%" if percent else "")
