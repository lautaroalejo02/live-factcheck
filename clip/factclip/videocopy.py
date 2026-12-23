"""The last step of analyze: short on-screen copy for every card, written for video.

The fact-check explanation is written for a side panel (220-400 characters,
citation markers like "[2]"). The "Al dato" video (design/TIKTOK-V2.md) shows one
decisive fact in two large lines. One model call per clip (the configured chat
provider, `CHAT_PROVIDER`) rewrites, for each card, within the design's limits
(`factclip.editorial`):

- `explanation`: one fact, at most 9 words and 42 characters, two lines of at most
  21; no bracket citations (the source line names the publisher). The original
  goes to `pipeline_explanation`.
- `topic`: at most 4 words and 22 characters.
- `compare`: the two figures, only when the card's evidence text has both and each
  fits in 5 characters as shown.

and, for the clip, the hook question ("¿Entregaron 800 casas?": at most 7 words,
36 characters, three lines of 15). The hook kicker (who and when) comes from the
context the operator confirmed, never from the model.

The model may only rephrase. Every figure it writes is checked against the card's
evidence (its full explanation, claim, quote and source names/titles); a card
whose copy fails a check falls back to the original explanation cut at a sentence
boundary, and `copy_note` says why. Without a chat provider every card uses that
fallback. Nothing here marks a card reviewed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Protocol

from live_factcheck.providers.primary_source import Period, fold, parse_period, period_in, periods_in
from live_factcheck.providers.text_completion import AnthropicCompleter, ChatCompletionsCompleter, completer_for

from factclip import editorial
from factclip.cards import BeforeAfter, Card, CardsFile, ClipContext, Compare, ContextBeat
from factclip.datapoints import (
    MEASURE_LABELS,
    Candidate,
    before_after_from,
    display_period,
    extract_candidates,
    fact_variant,
    resolve_pair,
)
from factclip.editorial import (
    FACT_LINE_CHARS,
    FACT_MAX_CHARS,
    FACT_MAX_WORDS,
    HOOK_LINE_CHARS,
    HOOK_MAX_CHARS,
    HOOK_MAX_LINES,
    HOOK_MAX_WORDS,
    TOPIC_MAX_CHARS,
    TOPIC_MAX_WORDS,
    VALUE_MAX_CHARS,
    balanced_lines,
    parse_number,
)

COPY_LIMIT = FACT_MAX_CHARS

_CITATION = re.compile(r"\s*(?:\[\s*\d+(?:\s*[,;–-]\s*\d+)*\s*\]|【[^】]*】)")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
_RELATIVE_WORDS = {"mitad", "doble", "triple", "cuádruple"}
_SMALL = {
    "cero": 0, "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7,
    "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
    "dieciséis": 16, "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20,
    "veintiuno": 21, "veintiún": 21, "veintiuna": 21, "veintidós": 22, "veintidos": 22, "veintitrés": 23,
    "veintitres": 23, "veinticuatro": 24, "veinticinco": 25, "veintiséis": 26, "veintiseis": 26, "veintisiete": 27,
    "veintiocho": 28, "veintinueve": 29, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60,
    "setenta": 70, "ochenta": 80, "noventa": 90, "cien": 100, "ciento": 100,
}
for _stem, _value in (("doscient", 200), ("trescient", 300), ("cuatrocient", 400), ("quinient", 500),
                      ("seiscient", 600), ("setecient", 700), ("ochocient", 800), ("novecient", 900)):
    _SMALL[_stem + "os"] = _SMALL[_stem + "as"] = _value
_WORD = re.compile(r"[a-záéíóúüñ]+", re.IGNORECASE)
_ATTRIBUTION = re.compile(r"^(?:según|de acuerdo con|de acuerdo a)\b[^,]{1,60},\s*", re.IGNORECASE)
_TRAILING = {"a", "al", "con", "de", "del", "el", "en", "la", "las", "lo", "los", "por", "para", "que", "y", "o", "un", "una", "su", "sus", "se"}

COPY_SYSTEM = (
    "Escribís el texto en pantalla de un video vertical de chequeo (TikTok, Reels) a partir de chequeos que ya "
    "hizo el sistema. No agregás hechos: usás solo lo que dice cada tarjeta en su explicación y en sus fuentes. "
    "Escribí en español rioplatense, claro y directo, con palabras de todos los días, sin jerga forzada ni tono "
    "de indignación. Respondé con un solo objeto JSON, sin markdown ni preámbulo: "
    '{"hook_question":"...","cards":[{"id":"c1","explanation":"...","topic":"...","compare":null}]}. '
    "Los límites cuentan todos los caracteres visibles, con espacios y signos. "
    "Reglas para cada tarjeta. explanation: un solo dato decisivo que sostiene el veredicto, como máximo 9 "
    "palabras y 42 caracteres, que entre en dos renglones de hasta 21 caracteres cada uno, por ejemplo "
    "\"Se entregaron 320 casas.\"; conservá el alcance del dato (\"en la industria\") y su período con la "
    "misma precisión con que lo dicen la explicación o fuente_primaria.periodo: si dicen \"tercer trimestre de "
    "2025\", escribí \"3er trim. 2025\" o \"tercer trimestre de 2025\", nunca solo \"en 2025\"; si dicen "
    "un mes, el mes. Quien produjo el dato es fuente_primaria.productor (por ejemplo el INDEC): si nombrás el "
    "origen del dato, nombrá a ese productor (\"El INDEC midió 6,6%\"); nunca presentes como origen a un "
    "intermediario de la lista intermediarios (un verificador o un medio que solo lo reportó), y no escribas "
    "\"según Chequeado\" ni \"citado por\"; la pantalla muestra la fuente aparte; sin corchetes ni números de "
    "cita como [1]; no uses ninguna cifra, fecha o porcentaje que no esté escrito en la explicación o en las "
    "fuentes de esa misma tarjeta; no cambies el veredicto, no lo repitas como etiqueta y no agregues matices "
    "nuevos. Si un matiz imprescindible no entra, escribilo igual: una persona lo revisa. "
    "topic: el tema en hasta 4 palabras y 22 caracteres, por ejemplo \"Casas entregadas\" o \"Inflación de 2024\". "
    "Cada tarjeta trae \"variante\", que ya decidió el sistema; completá solo la que corresponde y dejá la otra "
    "en null. variante \"cifra_dicha\" (el orador dijo una cifra): compare, solo si la explicación o las fuentes "
    "traen la cifra del dato en la misma unidad, lugar, población y período que la que dijo el orador, y cada "
    "cifra escrita al estilo argentino (coma decimal) ocupa como máximo 5 caracteres: "
    '{"said":2,"data":4.8,"unit":"%","period":"2024","source":"nombre exacto de una de sus fuentes"}; '
    "said es la cifra que dijo el orador, tal como está en la cita; period en hasta 12 caracteres; si falta algo, "
    "null; before_after: null. "
    "variante \"antes_despues\" (la afirmación habla de un cambio, o de que algo no cambió, sin decir una cifra): "
    "compare: null, y before_after elige entre \"candidatos\", los pares de valor y período que el sistema leyó "
    "en la evidencia: "
    '{"before":"p1","after":"p3","label":"el desempleo"}; '
    "before y after son ids de candidatos del mismo indicador y la misma unidad que la afirmación (no mezcles, por "
    "ejemplo, la tasa de actividad con la de desocupación); after es el dato más reciente anterior a la "
    "declaración; before es el punto de partida que pide la afirmación (para \"durante nuestra gestión\", el "
    "último período al inicio del mandato o antes); label nombra el indicador en hasta 24 caracteres, sin cifras; "
    "nunca escribas valores ni períodos: solo ids; si ningún par sirve, null. "
    "variante \"un_dato\": compare y before_after en null. "
    "context: opcional, una sola línea corta que responde la objeción obvia o da un dato posterior a la "
    "declaración, siempre rotulada: "
    '{"label":"DESPUÉS","text":"8,3% (3.er trim. 2026)"}; '
    "label es DESPUÉS (dato posterior a la declaración, con su período), ANTES o CONTEXTO; text en hasta 30 "
    "caracteres, solo con cifras y fechas de la evidencia; nunca es la base del veredicto; si la evidencia no lo "
    "trae, null. "
    "headline: la afirmación de la tarjeta marcada como principal, en las palabras del orador: un recorte "
    "textual de su cita, de hasta 32 caracteres, sin comillas, por ejemplo \"No aumentó el desempleo\". Podés "
    "acortar, pero no cambiar palabras, ni el orden, ni el sentido: conservá cada negación. "
    "hook_question: la misma afirmación como pregunta de si es cierta, de hasta 9 palabras y 44 caracteres, "
    "que empiece con \"¿Es cierto que\" para que el veredicto la responda, por ejemplo \"¿Es cierto que no aumentó "
    "el desempleo?\"; nunca empieces con una negación (\"¿No aumentó...?\"); sin comillas y sin cifras que el "
    "orador no haya dicho. "
    "Juzgás la afirmación, nunca a la persona: no digas que miente."
)


# Added to the system prompt only when the clip has a statement date.
COPY_DATE_RULE = (
    " Las tarjetas se refieren a una declaración hecha en la fecha de \"contexto.fecha\". Si la explicación fecha "
    "un dato (mes y año, trimestre), dejá esa fecha en el texto. Un dato posterior a la fecha de la declaración "
    "se presenta como dato posterior, con su fecha, nunca como lo que se sabía cuando se dijo."
)


class ChatClient(Protocol):
    name: str

    def complete(self, system: str, user: str) -> Awaitable[str]: ...


@dataclass
class CopyReport:
    origin: str  # "model <name>" | "template (...)"
    model_cards: list[str] = field(default_factory=list)
    fallback_cards: dict[str, str] = field(default_factory=dict)
    hook: str = ""
    headline: str = ""
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- text checks


def strip_citations(text: str) -> str:
    return " ".join(_CITATION.sub("", text).split())


def _token_values(token: str) -> set[float]:
    """`4,8` -> 4.8, `200.000` -> 200000, `2.5` -> 2.5 (an English decimal is also accepted)."""

    values = set()
    value = parse_number(token)
    if value is not None:
        values.add(value)
    if token.count(".") == 1 and "," not in token:
        values.add(float(token))
    return values


def spoken_numbers(text: str) -> list[tuple[str, float]]:
    """Numbers written in Spanish words: `dos por ciento` -> 2, `doscientos mil` -> 200000,
    `cuatro coma ocho` -> 4.8. A lone `un`/`una`/`uno` is an article, not a figure."""

    words = [w.lower() for w in _WORD.findall(text)]
    found: list[tuple[str, float]] = []
    i = 0
    while i < len(words):
        percent_word = words[i] in {"ciento", "cien"} and i > 0 and words[i - 1] == "por"
        if percent_word or (words[i] not in _SMALL and words[i] not in {"mil", "millón", "millones"}):
            i += 1
            continue
        start, total, current = i, 0.0, 0.0
        while i < len(words):
            word = words[i]
            if word in _SMALL:
                current += _SMALL[word]
            elif word == "mil":
                total += max(current, 1) * 1000
                current = 0
            elif word in {"millón", "millones"}:
                total = (total + max(current, 1)) * 1_000_000
                current = 0
            elif word == "y" and i + 1 < len(words) and words[i + 1] in _SMALL:
                pass
            elif word == "coma" and i + 1 < len(words) and words[i + 1] in _SMALL:
                whole = total + current
                i += 1
                decimals = ""
                while i < len(words) and words[i] in _SMALL:
                    decimals += str(_SMALL[words[i]])
                    i += 1
                found.append((" ".join(words[start:i]), float(f"{int(whole)}.{decimals}")))
                total = current = -1
                break
            else:
                break
            i += 1
        if total < 0:
            continue
        run = words[start:i]
        if run and run not in (["un"], ["una"], ["uno"]):
            found.append((" ".join(run), total + current))
    return found


def figures(text: str) -> dict[float, str]:
    """Every figure in `text`, by value, with how it was written."""

    out: dict[float, str] = {}
    for token in _NUMBER.findall(text):
        for value in _token_values(token):
            out.setdefault(round(value, 6), token)
    for written, value in spoken_numbers(text):
        out.setdefault(round(value, 6), written)
    return out


def relative_words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text)} & _RELATIVE_WORDS


def evidence_text(card: Card) -> str:
    """Everything a card's copy may draw figures from."""

    parts = [card.pipeline_explanation or card.explanation, card.claim, card.quote]
    parts += [f"{source.name} {source.title}" for source in card.sources]
    if card.primary_source is not None:
        primary = card.primary_source
        parts.append(f"{primary.name} {primary.document} {primary.period} {primary.period_short} {primary.figure}")
    # "tercer trimestre de 2025" backs the short form "3er trim. 2025".
    parts += [period.short() for period in periods_in(" ".join(parts)) if period.precise]
    return " ".join(parts)


def unbacked(text: str, evidence: str) -> list[str]:
    """Figures (digits or Spanish number words) and relative words (mitad, doble) in `text`
    that `evidence` does not contain, compared by value: `2 %` is backed by `dos por ciento`."""

    backed = figures(evidence)
    loose = []
    for token in _NUMBER.findall(text):
        if not any(round(value, 6) in backed for value in _token_values(token)):
            loose.append(token)
    for written, value in spoken_numbers(text):
        if round(value, 6) not in backed:
            loose.append(written)
    loose += sorted(relative_words(text) - relative_words(evidence))
    return loose


def fits_fact(text: str) -> bool:
    return (
        0 < len(text) <= FACT_MAX_CHARS
        and len(text.split()) <= FACT_MAX_WORDS
        and balanced_lines(text, 2, FACT_LINE_CHARS) is not None
    )


def fit_sentences(text: str, limit: int = COPY_LIMIT) -> tuple[str, bool]:
    """The longest run of whole sentences that fits the fact's limits; (text, cut mid-sentence).

    With the default limit the result also fits two lines of FACT_LINE_CHARS and
    FACT_MAX_WORDS words. A first sentence that does not fit is cut at a clause
    mark or a word, with an ellipsis."""

    def fits(candidate: str) -> bool:
        if limit != COPY_LIMIT:
            return len(candidate) <= limit
        return fits_fact(candidate)

    clean = strip_citations(text)
    if fits(clean):
        return clean, False
    sentences = [s for s in _SENTENCE_END.split(clean) if s]
    out = ""
    for sentence in sentences:
        candidate = f"{out} {sentence}".strip()
        if not fits(candidate):
            break
        out = candidate
    if out:
        return out, False
    first = sentences[0] if sentences else clean
    # The source line on screen carries the attribution: a leading "Según X," can go.
    bare = _ATTRIBUTION.sub("", first, count=1)
    if bare != first and bare:
        first = bare[0].upper() + bare[1:]
        if fits(first):
            return first, False
    words = first.split()
    best = ""
    for end in range(1, len(words) + 1):
        kept = words[:end]
        while len(kept) > 1 and kept[-1].lower().strip(",;:") in _TRAILING:
            kept = kept[:-1]
        candidate = " ".join(kept).rstrip(",;:.—-") + "…"
        if not fits(candidate):
            break
        best = candidate
    return best or (first[: limit - 1] + "…"), True


def intermediary_named(text: str, card: Card) -> str | None:
    """The intermediary `text` credits when the card knows the producer of the data, or None."""

    primary = card.primary_source
    if primary is None or not primary.name.strip():
        return None
    folded = fold(text)
    for source in card.intermediaries:
        name = fold(source.name)
        if len(name) >= 3 and fold(primary.name) != name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", folded):
            return source.name
    if re.search(r"\bcitad[oa] por\b", folded):
        return "citado por"
    return None


def reference_period(card: Card) -> Period | None:
    """The most precise period the evidence gives the decisive fact: the primary source's, else the
    first precise one in the full explanation."""

    primary = card.primary_source
    if primary is not None and primary.period.strip():
        period = parse_period(primary.period)
        if period is not None:
            return period
    for period in periods_in(card.pipeline_explanation or card.explanation):
        if period.precise:
            return period
    return None


def period_too_vague(text: str, card: Card) -> str | None:
    """The year alone where the evidence gives a quarter, a month or a semester ("en 2025" for the
    third quarter), or None. A fact with no date at all is fine: the source line carries it."""

    period = reference_period(card)
    if period is None or not period.precise:
        return None
    written = periods_in(text)
    if not any(p.year == period.year for p in written) or period_in(text, period):
        return None
    if any(p.precise and p.year == period.year for p in written):
        return None  # a precise period of the same year: the figure-check and review cover a mismatch
    return f"period less precise than the evidence ({period.year} where it says {period.short()})"


def check_explanation(text: str, card: Card) -> str | None:
    """Why the model's explanation cannot be used, or None."""

    if not text:
        return "empty explanation"
    if len(text) > FACT_MAX_CHARS:
        return f"explanation is {len(text)} characters (limit {FACT_MAX_CHARS})"
    if len(text.split()) > FACT_MAX_WORDS:
        return f"explanation is {len(text.split())} words (limit {FACT_MAX_WORDS})"
    if balanced_lines(text, 2, FACT_LINE_CHARS) is None:
        return f"explanation does not fit two lines of {FACT_LINE_CHARS} characters"
    loose = unbacked(text, evidence_text(card))
    if loose:
        return f"figures not in the card's evidence: {', '.join(loose)}"
    via = intermediary_named(text, card)
    if via:
        return f"credits the intermediary ({via}) where {card.primary_source.name} produced the data"  # type: ignore[union-attr]
    return period_too_vague(text, card)


def check_topic(text: str, card: Card) -> str | None:
    words = text.split()
    if not 1 <= len(words) <= TOPIC_MAX_WORDS or len(text) > TOPIC_MAX_CHARS:
        return f"topic {text!r} is over {TOPIC_MAX_WORDS} words or {TOPIC_MAX_CHARS} characters"
    loose = unbacked(text, evidence_text(card))
    if loose:
        return f"topic has figures not in the evidence: {', '.join(loose)}"
    return None


def _has_value(text: str, value: float) -> bool:
    return round(value, 6) in figures(text)


def parse_compare(raw: object, card: Card) -> tuple[Compare | None, str | None]:
    """A drawable Compare backed by the evidence, or (None, reason)."""

    if raw in (None, "", {}):
        return None, None
    if not isinstance(raw, dict):
        return None, "compare is not an object"
    try:
        said = float(raw.get("said"))  # type: ignore[arg-type]
        data = float(raw.get("data"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None, "compare needs two numbers"
    names = {source.name.lower(): source.name for source in card.sources}
    if card.primary_source is not None and card.primary_source.name.strip():
        names[card.primary_source.name.strip().lower()] = card.primary_source.name.strip()
    source = names.get(str(raw.get("source") or "").strip().lower())
    if source is None:
        return None, "compare.source is not one of the card's sources"
    said_text = f"{card.quote} {card.claim}"
    data_text = " ".join([card.pipeline_explanation or card.explanation] + [s.title for s in card.sources])
    if not _has_value(said_text, said):
        return None, f"compare.said {said:g} is not a figure in the quote"
    if not _has_value(data_text, data):
        return None, f"compare.data {data:g} is not a figure in the explanation or sources"
    compare = Compare(
        said=said, data=data, unit=str(raw.get("unit") or "").strip(), period=str(raw.get("period") or "").strip(),
        source=source,
    )
    problem = compare.problem()
    if problem:
        return None, f"compare {problem}"
    for value in (said, data):
        shown = editorial.value_text(value, compare.unit)
        if len(shown) > VALUE_MAX_CHARS:
            return None, f"compare figure {shown!r} is over {VALUE_MAX_CHARS} characters on screen"
    if len(compare.period) > editorial.PERIOD_MAX_CHARS:
        return None, f"compare.period is over {editorial.PERIOD_MAX_CHARS} characters"
    loose = unbacked(compare.period, evidence_text(card))
    if loose:
        return None, f"compare.period has figures not in the evidence: {', '.join(loose)}"
    return compare, None


def check_hook(text: str, lead: Card) -> str | None:
    """The question alternative (`editorial.hook_style: question`): a positive "¿Es cierto que …?"
    the verdict word answers, never opening on a negation, with figures the speaker said."""

    if not text:
        return "empty hook"
    problem = editorial.question_problem(text, model=True)
    if problem:
        return problem
    loose = unbacked(text, lead.quote)
    if loose:
        return f"hook has figures the speaker did not say: {', '.join(loose)}"
    return None


def tidy_hook(text: str) -> str:
    text = " ".join(text.split()).strip("\"“”«» ")
    if not text:
        return ""
    if not text.startswith("¿"):
        text = "¿" + text
    if not text.endswith("?"):
        text = text.rstrip(".") + "?"
    return text


# ---------------------------------------------------------------- the step


def copy_system(cards: CardsFile) -> str:
    return COPY_SYSTEM + (COPY_DATE_RULE if cards.context.date.strip() else "")


VARIANT_NAMES = {"said_vs_data": "cifra_dicha", "before_after": "antes_despues", "single": "un_dato"}


def candidates_payload(candidates: list[Candidate]) -> list[dict]:
    """The before/after candidates as the model sees them: ids to choose, nothing to copy."""

    return [
        {
            "id": c.id,
            "valor": editorial.value_text(c.value, c.unit),
            "periodo": display_period(c.period),
            "indicador": MEASURE_LABELS.get(c.measure, ""),
            "fuentes": len(c.snippets),
        }
        for c in candidates
    ]


def copy_request(cards: CardsFile, lead_id: str, extracted: dict[str, tuple] | None = None) -> str:
    items = []
    for card in cards.cards:
        variant = card.fact_variant or fact_variant(card)
        items.append(
            {
                "id": card.id,
                "principal": card.id == lead_id,
                "veredicto": card.verdict,
                "cita": card.quote,
                "afirmacion": card.claim,
                "explicacion": card.pipeline_explanation or card.explanation,
                "fuentes": [{"nombre": s.name, "titulo": s.title} for s in card.sources],
                "variante": VARIANT_NAMES.get(variant, "un_dato"),
            }
        )
        if variant == "before_after":
            candidates = (extracted or {}).get(card.id) or extract_candidates(card)
            items[-1]["candidatos"] = candidates_payload(candidates[0])
        primary = card.primary_source
        if primary is not None and primary.name.strip():
            items[-1]["fuente_primaria"] = {
                k: v
                for k, v in {"productor": primary.name, "documento": primary.document, "periodo": primary.period}.items()
                if v
            }
            items[-1]["intermediarios"] = [s.name for s in card.intermediaries]
    context = cards.context
    who = {
        "orador": context.speaker,
        "cargo": context.speaker_role,
        "fecha": context.date,
        "evento": context.event,
        "pais": context.country,
        "inicio_del_mandato": context.term_start,
        "nota": context.note,
    }
    return json.dumps({"contexto": {k: v for k, v in who.items() if v}, "tarjetas": items}, ensure_ascii=False, indent=1)


def parse_reply(text: str) -> dict | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _fallback(card: Card, reason: str) -> None:
    text, mid = fit_sentences(card.pipeline_explanation)
    card.explanation = text
    note = f"template: {reason}"
    if mid:
        note += "; cut mid-sentence, check it keeps the qualifier"
    card.copy_note = note


COPY_ATTEMPTS = 2


def apply_before_after(card: Card, context: ClipContext, choice: object, extracted: tuple, method: str) -> str:
    """Sets `card.before_after` from the candidates (or leaves the single fact). Returns the note."""

    label = ""
    if isinstance(choice, dict):
        label = " ".join(str(choice.get("label") or "").split())
        if label and (unbacked(label, evidence_text(card)) or len(label) > 24):
            label = ""
    result = resolve_pair(card, context, choice if isinstance(choice, dict) else None, extracted)
    ba = before_after_from(result, card, label) if result.problem is None else None
    problem = result.problem
    if ba is not None:
        ba.method = method
        shown = editorial.value_text
        for point in (ba.before, ba.after):
            if len(shown(point.value, ba.unit)) > editorial.BA_VALUE_MAX_CHARS:
                problem = f"value {shown(point.value, ba.unit)!r} is over {editorial.BA_VALUE_MAX_CHARS} characters on screen"
        if ba.problem():
            problem = ba.problem()
    if ba is None or problem:
        card.before_after = None
        extra = "; ".join(result.notes)
        return f"before/after not possible ({problem or 'no source to credit'}); single fact shown" + (f"; {extra}" if extra else "")
    card.before_after = ba
    parts = [f"before/after by {method}: {ba.before.period} {shown(ba.before.value, ba.unit)} -> "
             f"{ba.after.period} {shown(ba.after.value, ba.unit)}; baseline {ba.baseline}"]
    parts += result.notes
    if ba.needs_confirmation:
        parts.append("CONFIRM the period: " + " | ".join(ba.alternatives))
    return "; ".join(parts)


async def write_video_copy(cards: CardsFile, chat: ChatClient | None) -> CopyReport:
    """Mutates `cards`: short explanation, topic, the fact's comparison per card; the hook question.
    Never raises for the model.

    The comparison variant is decided by rule first (`datapoints.fact_variant`), and a
    before/after is built only from the (value, period) candidates read from the evidence."""

    for card in cards.cards:
        if not card.pipeline_explanation:
            card.pipeline_explanation = card.explanation
        card.fact_variant = fact_variant(card)
    extracted = {card.id: extract_candidates(card) for card in cards.cards if card.fact_variant == "before_after"}
    included = cards.included()
    lead = included[0] if included else (min(cards.cards, key=lambda c: c.start_ms) if cards.cards else None)
    if not cards.cards:
        return CopyReport(origin="none (no cards)")
    payload: dict | None = None
    reason = "no chat provider configured (CHAT_PROVIDER key and ESCALATION_MODEL)"
    if chat is not None:
        # Models occasionally answer in prose or get cut off; one more try is cheap next to
        # falling back to truncated copy for the whole clip.
        for _attempt in range(COPY_ATTEMPTS):
            try:
                reply = await chat.complete(copy_system(cards), copy_request(cards, lead.id if lead else "", extracted))
            except Exception as exc:  # a vendor failure must not lose the analysis
                reason = f"chat call failed ({type(exc).__name__}: {str(exc)[:120]})"
                continue
            payload = parse_reply(reply)
            if payload is not None:
                break
            reason = "the model reply was not JSON"
    if payload is None:
        report = CopyReport(origin=f"template ({reason})")
        for card in cards.cards:
            _fallback(card, reason)
            report.fallback_cards[card.id] = reason
            if card.id in extracted:
                card.copy_note += "; " + apply_before_after(card, cards.context, None, extracted[card.id], "rules")
        if lead is not None:
            cards.editorial.headline = editorial.template_headline(lead)
        if chat is not None:
            report.warnings.append(f"video copy: {reason}; every card uses its explanation cut to fit")
        report.warnings.extend(confirmation_warnings(cards))
        return report

    report = CopyReport(origin=f"model {chat.name}")  # type: ignore[union-attr]
    entries = payload.get("cards") if isinstance(payload.get("cards"), list) else []
    by_id = {str(entry.get("id")): entry for entry in entries if isinstance(entry, dict)}
    for card in cards.cards:
        entry = by_id.get(card.id)
        if entry is None:
            _fallback(card, "the model skipped this card")
            report.fallback_cards[card.id] = "skipped"
            if card.id in extracted:
                card.copy_note += "; " + apply_before_after(card, cards.context, None, extracted[card.id], "rules")
            continue
        notes: list[str] = []
        text = strip_citations(str(entry.get("explanation") or ""))
        problem = check_explanation(text, card)
        if problem:
            _fallback(card, f"model copy rejected, {problem}")
            report.fallback_cards[card.id] = problem
        else:
            card.explanation = text
            report.model_cards.append(card.id)
            notes.append("model")
        topic = " ".join(str(entry.get("topic") or "").split())
        if topic:
            topic_problem = check_topic(topic, card)
            if topic_problem:
                notes.append(f"topic rejected ({topic_problem})")
            else:
                card.topic = topic
        notes.append(f"variant {card.fact_variant} (by rule)")
        if card.fact_variant == "said_vs_data":
            compare, compare_problem = parse_compare(entry.get("compare"), card)
            if compare is not None:
                card.compare = compare
                notes.append("compare from the evidence")
            elif compare_problem:
                notes.append(f"compare rejected ({compare_problem})")
        elif entry.get("compare") not in (None, "", {}):
            notes.append("compare ignored: the quote has no spoken figure")
        if card.fact_variant == "before_after":
            choice = entry.get("before_after")
            method = "model" if isinstance(choice, dict) and (choice.get("before") or choice.get("after")) else "rules"
            notes.append(apply_before_after(card, cards.context, choice, extracted[card.id], method))
        elif entry.get("before_after") not in (None, "", {}):
            notes.append(f"before/after ignored: the variant is {card.fact_variant}")
        context_beat, context_problem = parse_context(entry.get("context"), card, cards.context.date)
        if context_beat is not None:
            card.context_beat = context_beat
            notes.append("context line from the evidence")
        elif context_problem:
            notes.append(f"context line rejected ({context_problem})")
        if not problem:
            card.copy_note = "; ".join(notes)
        elif len(notes) > 0:
            card.copy_note += "; " + "; ".join(notes)
    if lead is not None:
        hook = tidy_hook(str(payload.get("hook_question") or ""))
        hook_problem = check_hook(hook, lead)
        if hook_problem:
            report.warnings.append(f"video copy: hook question not used ({hook_problem})")
        else:
            cards.editorial.hook_question = hook
            report.hook = hook
        headline = tidy_headline(str(payload.get("headline") or ""))
        headline_problem = editorial.check_headline(headline, lead.quote) if headline else "no headline"
        if headline_problem:
            fallback = editorial.template_headline(lead)
            cards.editorial.headline = fallback
            report.warnings.append(f"video copy: headline not used ({headline_problem}); "
                                   + (f"template \"{fallback}\"" if fallback else "no template passed either; write editorial.headline"))
        else:
            cards.editorial.headline = headline
            report.headline = headline
    report.warnings.extend(confirmation_warnings(cards))
    return report


def confirmation_warnings(cards: CardsFile) -> list[str]:
    return [
        f"{card.id}: before/after needs confirmation: the evidence dates a value differently in different snippets; "
        "see before_after.alternatives"
        for card in cards.cards
        if card.include and card.before_after is not None and card.before_after.needs_confirmation
    ]


def tidy_headline(text: str) -> str:
    text = " ".join(text.split()).strip("\"“”«»' ").rstrip(".")
    return text[:1].upper() + text[1:] if text else ""


# ---------------------------------------------------------------- chat clients

# The clients live in the backend (`providers/text_completion.py`), shared with the
# primary-source step. Reasoning is off on Perplexity: its reasoning tokens count against
# max_tokens, and a reasoning model returned empty content at "low".
_AnthropicChat = AnthropicCompleter
_CompletionsChat = ChatCompletionsCompleter


def chat_client_for(settings) -> ChatClient | None:
    """The configured chat provider with the escalation model (else the rewrite model), or None."""

    return completer_for(settings)


# ---------------------------------------------------------------- before/after and context (A4, A5)

_ORDINAL_SUFFIX = {1: "1.er", 2: "2.º", 3: "3.er", 4: "4.º"}


def normalize_period(label: str) -> str:
    """`3.er trim. 2023`, `3er trim. 2023`, `tercer trimestre de 2023` -> `3.er trim. 2023`; months and
    years as written. "" when no period can be read."""

    label = re.sub(r"(\d)\.?\s*[º°]", r"\1", label)  # "2.º" folds to "2o", which reads as no ordinal
    period = parse_period(re.sub(r"(\d)\.(er|o)\b", r"\1\2", label))
    if period is None:
        return ""
    if period.quarter:
        return f"{_ORDINAL_SUFFIX[period.quarter]} trim. {period.year}"
    if period.semester:
        return f"{_ORDINAL_SUFFIX[period.semester]} sem. {period.year}"
    if period.month:
        return period.short()
    return str(period.year)


def parse_before_after(raw: object, card: Card, context: ClipContext | None = None) -> tuple[BeforeAfter | None, str | None]:
    """A before/after from a pick among the candidates: ids (`{"before": "p1", "after": "p2"}`) or,
    for older replies and reviewer tools, values with their periods. A value is accepted only with
    the period the evidence attaches to that same value."""

    if raw in (None, "", {}):
        return None, None
    if not isinstance(raw, dict):
        return None, "before_after is not an object"
    extracted = extract_candidates(card)
    candidates = extracted[0]
    choice: dict = {"label": raw.get("label") or ""}
    for side in ("before", "after"):
        item = raw.get(side)
        if isinstance(item, str):
            choice[side] = item
            continue
        if not isinstance(item, dict):
            return None, f"before_after.{side} is missing"
        try:
            value = float(item.get("value"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None, f"before_after.{side}.value is not a number"
        same = [c for c in candidates if round(c.value, 6) == round(value, 6)]
        if not same:
            return None, f"before_after.{side}.value {value:g} is not a value next to a period in the evidence"
        label = str(item.get("period") or "")
        normalized = normalize_period(label)
        period = parse_period(re.sub(r"(\d)\.(er|º|°|o)\b", r"\1\2", normalized)) if normalized else None
        if period is None:
            return None, f"before_after.{side}: no period in {label!r}"
        match = [c for c in same if c.period == period]
        if not match:
            dated = ", ".join(display_period(c.period) for c in same)
            return None, f"before_after.{side}: the evidence gives {value:g} for {dated}, not {label!r}"
        choice[side] = match[0].id
    result = resolve_pair(card, context or ClipContext(), choice, extracted)
    if result.problem:
        return None, result.problem
    label = " ".join(str(raw.get("label") or "").split())
    if label and unbacked(label, evidence_text(card)):
        return None, f"before_after.label has figures not in the evidence: {', '.join(unbacked(label, evidence_text(card)))}"
    ba = before_after_from(result, card, label)
    if ba is None:
        return None, "before_after.source is not one of the card's sources"
    for point in (ba.before, ba.after):
        shown = editorial.value_text(point.value, ba.unit)
        if len(shown) > editorial.BA_VALUE_MAX_CHARS:
            return None, f"before_after value {shown!r} is over {editorial.BA_VALUE_MAX_CHARS} characters on screen"
    return ba, None


def parse_context(raw: object, card: Card, statement_date: str = "") -> tuple[ContextBeat | None, str | None]:
    if raw in (None, "", {}):
        return None, None
    if not isinstance(raw, dict):
        return None, "context is not an object"
    label = " ".join(str(raw.get("label") or "DESPUÉS").split()).upper()
    if label not in {"DESPUÉS", "ANTES", "CONTEXTO"}:
        return None, f"label {label!r} is not DESPUÉS, ANTES or CONTEXTO"
    text = strip_citations(str(raw.get("text") or ""))
    if not text:
        return None, None
    if editorial.visible(f"{label}: {text}") > editorial.CONTEXT_MAX_CHARS:
        return None, f"context line is over {editorial.CONTEXT_MAX_CHARS} characters"
    loose = unbacked(text, evidence_text(card))
    if loose:
        return None, f"figures not in the card's evidence: {', '.join(loose)}"
    if label == "DESPUÉS":
        periods = periods_in(text)
        if not periods:
            return None, "a later figure needs its period (\"8,3% (3.er trim. 2026)\")"
        year = re.match(r"(\d{4})", statement_date.strip())
        if year and max(p.year for p in periods) < int(year.group(1)):
            return None, "labelled DESPUÉS but its period is before the statement"
    return ContextBeat(label=label, text=text), None
