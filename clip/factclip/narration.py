"""A short narration script for an optional voice track (amendment A10).

Two or three sentences in plain Rioplatense Spanish, written by template from the
reviewed copy (the headline, the fact and the context line), never by a model. A
person records it (`render --voice FILE` mixes the take over the fact and context
beats and ducks the source there). factclip never synthesizes a voice.

The script judges the statement, not the person.
"""

from __future__ import annotations

from pathlib import Path

from factclip import editorial
from factclip.cards import CardsFile

WORDS_PER_S = 2.6  # an unhurried reading pace


def _name(cards: CardsFile) -> str:
    short = editorial.short_name(cards)
    if not short:
        return ""
    full = cards.context.speaker.strip()
    for word in full.split():
        if word.upper() == short:
            return word
    return short.title()


def script(cards: CardsFile) -> str:
    card = editorial.lead_card(cards)
    if card is None:
        return ""
    sentences = []
    name = _name(cards) or "La persona"
    text = editorial.headline(cards)
    word = card.word.lower()
    if text:
        sentences.append(f"{name} dijo que {text[0].lower() + text[1:]}. Eso es {word}.")
    else:
        sentences.append(f"Lo que dijo {name} es {word}.")
    who = editorial.with_article(editorial.producer(card)) or "los datos"
    ba = editorial.before_after(card)
    pair = editorial.pair(card)
    if ba is not None:
        label = " ".join((card.before_after.label if card.before_after else "").split()) or "el dato"
        sentences.append(
            f"Según {who}, {label} pasó de {editorial.spoken_value(ba['before']['value'])} en "
            f"{editorial.spoken_period(ba['before']['period'])} a {editorial.spoken_value(ba['after']['value'])} "
            f"en {editorial.spoken_period(ba['after']['period'])}."
        )
    elif pair is not None:
        sentences.append(f"Según {who}, el dato es {editorial.spoken_value(pair['data'])}, no "
                         f"{editorial.spoken_value(pair['said'])}.")
    else:
        fact = " ".join(card.explanation.split()).rstrip(".")
        sentences.append(f"Según {who}: {fact}.")
    if card.context_beat is not None and card.context_beat.text.strip():
        lead = {"DESPUÉS": "Como dato posterior", "ANTES": "Antes", "CONTEXTO": "Para tener en cuenta"}[card.context_beat.label]
        sentences.append(f"{lead}: {editorial.spoken_value(' '.join(card.context_beat.text.split()))}.")
    return " ".join(sentences)


def seconds(text: str) -> float:
    return len(text.split()) / WORDS_PER_S


def write(cards: CardsFile, path: Path, room_s: float | None = None) -> Path:
    text = script(cards)
    lines = [text, "", f"(about {seconds(text):.0f} s read aloud"
             + (f"; the fact, context and final card leave {room_s:.0f} s" if room_s is not None else "") + ")",
             "Record it and pass it with: factclip render VIDEO cards.json --voice take.m4a",
             "Read only what the screen shows. No synthetic voices."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
