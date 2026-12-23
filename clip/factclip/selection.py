"""Which cards a short video shows, and who is speaking. Part of analyze; no model calls.

A 45 s clip has room for about three findings. The pipeline can return more,
and some are general statements of doctrine ("abrir la economía baja los
precios") that are hard to show as a finding and dilute the point. `rank_cards`
orders the cards and sets `include: false` on the weaker ones, with the reason
in `selection`, so the reviewer can turn any of them back on in `cards.json`.

Ranking, strongest first:
- a card matched to a published fact-check (`external`);
- a non-supported verdict (refuted, misleading before uncertain before supported);
- a specific claim: a figure, a date or period, a named institution;
- a generic or doctrinal statement goes last.
Ties keep the clip order. A card whose verdict never went through escalation
(its explanation is the fast lane's placeholder) is never included by default,
and neither is a card whose confidence is below `min_confidence` (0.75 unless
`--min-confidence` says otherwise): a low-confidence verdict is a poor thing to
publish as a finding. Both reasons are written to `selection`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from factclip.cards import Card, CardsFile, ClipContext

CARDS_PER_45S = 3
# A card below this confidence is not included by default. The reviewer can still set include: true.
VIDEO_MIN_CONFIDENCE = 0.75

_DIGIT = re.compile(r"\d")
_NUMBER_WORDS = re.compile(
    r"\b(?:dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|quince|veinte|treinta|cuarenta|"
    r"cincuenta|sesenta|setenta|ochenta|noventa|cien|ciento|doscient\w+|trescient\w+|cuatrocient\w+|"
    r"quinient\w+|seiscient\w+|setecient\w+|ochocient\w+|novecient\w+|mil|millón|millones|"
    r"por ciento|puntos?|mitad|doble|triple)\b",
    re.IGNORECASE,
)
_DATED = re.compile(
    r"\b(?:19\d\d|20\d\d|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|"
    r"noviembre|diciembre|año pasado|este año|último año|últimos? \w+ (?:años|meses)|interanual|mensual|"
    r"trimestre|semestre|desde (?:que|el|la|hace)|hace \w+ (?:años|meses)|en (?:mi|nuestro) gobierno|"
    r"cuando asumimos|durante (?:el|la|mi|nuestro))\b",
    re.IGNORECASE,
)
_UNITS = re.compile(r"%|\b(?:pesos|dólares|usd|toneladas|empleos|puestos|viviendas|hogares|personas|"
                    r"jubilados|inflación|desempleo|pobreza|reservas|déficit|superávit|pbi|salario)\b", re.IGNORECASE)
# Doctrine reads as a general law: what something "permite", "genera", always does.
_DOCTRINE = re.compile(
    r"\b(?:permite|permiten|genera|generan|produce|producen|provoca|provocan|hace que|lleva a|llevan a|"
    r"siempre|nunca|cualquier|todo país|todos los países|en general|por definición|es la causa|"
    r"son la causa|es el camino|la única forma|la única manera|el mercado|la libertad|"
    r"de mejor calidad|a menor precio|más barato|más baratos)\b",
    re.IGNORECASE,
)
_VERDICT_WEIGHT = {"refuted": 3.0, "misleading": 3.0, "uncertain": 1.0, "supported": 0.0}


def max_cards_for(duration_ms: int, per_45s: float = CARDS_PER_45S) -> int:
    """About three findings per 45 seconds of clip, at least one."""

    return max(1, round(per_45s * duration_ms / 45_000))


@dataclass
class Assessment:
    score: float
    reasons: list[str]
    generic: bool
    placeholder: bool


def assess(card: Card) -> Assessment:
    text = f"{card.quote} {card.claim}"
    reasons: list[str] = []
    score = _VERDICT_WEIGHT.get(card.verdict, 0.0)
    reasons.append(card.verdict)
    figure = bool(_DIGIT.search(text) or _NUMBER_WORDS.search(text))
    dated = bool(_DATED.search(text))
    measured = bool(_UNITS.search(text))
    if figure:
        score += 2
        reasons.append("has a figure")
    if dated:
        score += 1
        reasons.append("dated")
    if measured:
        score += 0.5
        reasons.append("names a measured quantity")
    generic = not figure and not dated and bool(_DOCTRINE.search(text) or not measured)
    if generic:
        score -= 3
        reasons.append("generic or doctrinal statement")
    if card.external is not None:
        score += 5
        reasons.append(f"matches {card.external.publisher}'s check")
    placeholder = card.escalated is False
    if placeholder:
        score -= 10
        reasons.append("not escalated: the explanation is the fast lane's placeholder")
    if card.confidence is not None:
        score += card.confidence / 10  # tie-break only
    return Assessment(score, reasons, generic, placeholder)


def low_confidence(card: Card, min_confidence: float) -> bool:
    """True when the card has a confidence and it is below the minimum. No confidence (a hand-made card) passes."""

    return card.confidence is not None and card.confidence < min_confidence


def rank_cards(
    cards: CardsFile,
    max_cards: int | None = None,
    min_confidence: float = VIDEO_MIN_CONFIDENCE,
) -> list[str]:
    """Mutates `cards`: sets `include` and `selection` on every card. Returns the included ids."""

    limit = max_cards if max_cards is not None else max_cards_for(cards.video.duration_ms)
    limit = max(0, limit)
    assessed = [(card, assess(card)) for card in cards.cards]
    # A card that cannot be included for its own sake must not make the others look generic.
    has_specific = any(
        not a.generic and not a.placeholder and not low_confidence(card, min_confidence) for card, a in assessed
    )
    order = sorted(range(len(assessed)), key=lambda i: (-assessed[i][1].score, assessed[i][0].start_ms))
    included: list[str] = []
    for rank, index in enumerate(order, start=1):
        card, a = assessed[index]
        why = ", ".join(a.reasons)
        if a.placeholder:
            card.include, card.selection = False, f"dropped: {why}. Re-run analyze with escalation available."
        elif low_confidence(card, min_confidence):
            card.include, card.selection = False, (
                f"dropped: confidence {card.confidence:.2f} is below the {min_confidence:.2f} minimum for video "
                f"inclusion (--min-confidence); rank {rank} ({why}). Set include: true to keep it after checking the evidence."
            )
        elif a.generic and has_specific:
            card.include, card.selection = False, (
                f"dropped: rank {rank} ({why}); a short video shows the specific claims. Set include: true to keep it."
            )
        elif len(included) >= limit:
            card.include, card.selection = False, (
                f"dropped: rank {rank} ({why}); over the limit of {limit} finding(s) for this clip length. "
                "Set include: true to keep it."
            )
        else:
            card.include, card.selection = True, f"included: rank {rank} ({why})"
            included.append(card.id)
    return included


def main_speaker(cards: CardsFile) -> str:
    """The speaker id with the most cards, then the most speech. "" when there is no transcript."""

    counts: dict[str, float] = {}
    for turn in cards.transcript:
        counts[turn.speaker_id] = counts.get(turn.speaker_id, 0) + (turn.end_ms - turn.start_ms) / 1e7
    for card in cards.cards:
        counts[card.speaker_id] = counts.get(card.speaker_id, 0) + 1
    return max(counts, key=lambda key: counts[key]) if counts else ""


def apply_context(cards: CardsFile, context: ClipContext) -> None:
    """Mutates `cards`: stores the context and names the main speaker. Writes the hook kicker."""

    cards.context = context
    if context.speaker.strip():
        speaker_id = main_speaker(cards)
        if speaker_id:
            cards.speakers[speaker_id] = context.speaker.strip()
    kicker = hook_kicker_for(context)
    if kicker:
        cards.editorial.hook_kicker = kicker


def format_date(value: str) -> str:
    """`2025-03-01` -> `1/3/2025` (es-AR); anything else as given."""

    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value.strip())
    if not match:
        return value.strip()
    year, month, day = match.groups()
    return f"{int(day)}/{int(month)}/{year}"


def hook_kicker_for(context: ClipContext) -> str:
    """`Javier Pérez, ministro · Cadena nacional · 1/3/2025` from the confirmed fields only."""

    who = context.speaker.strip()
    if who and context.speaker_role.strip():
        who = f"{who}, {context.speaker_role.strip()}"
    elif not who:
        who = context.speaker_role.strip()
    parts = [part for part in (who, context.event.strip(), format_date(context.date)) if part]
    return " · ".join(parts)


def context_from_item(
    item,
    *,
    speaker: str | None,
    speaker_short: str | None = None,
    role: str | None,
    date: str | None,
    event: str | None,
    country: str | None = None,
    term_start: str | None = None,
    note: str | None = None,
) -> ClipContext:
    """CLI values win (an empty string clears one); with a queue item, unset ones default from it.

    From the item: its speaker, `said_on` as the date, and its `context` sentence: a short one
    (40 characters or less) is the event, a longer one is the free-text note.
    """

    def pick(value: str | None, fallback: str) -> str:
        return value if value is not None else fallback

    item_event = item_note = ""
    # A scouted item keeps the context scout was given (role, country, term start, ...).
    scouted = dict(item.scout.context) if item is not None and getattr(item, "scout", None) is not None else {}
    if item is not None and item.context:
        if len(item.context) <= 40:
            item_event = item.context
        else:
            item_note = item.context
    if scouted:
        item_event = scouted.get("event", item_event)
        item_note = scouted.get("note", item_note)
    return ClipContext(
        speaker=pick(speaker, item.speaker if item is not None else ""),
        speaker_short=pick(speaker_short, scouted.get("speaker_short", "")),
        speaker_role=pick(role, scouted.get("speaker_role", "")),
        date=pick(date, item.said_on if item is not None else ""),
        event=pick(event, item_event),
        country=pick(country, scouted.get("country", "")),
        term_start=pick(term_start, scouted.get("term_start", "")),
        note=pick(note, item_note),
    )
