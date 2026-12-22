"""The last step of analyze: short on-screen copy for every card, written for video.

The fact-check explanation is written for a side panel (220-400 characters,
citation markers like "[2]"). A phone screen holds about 140 characters for the
few seconds a finding is up. One model call per clip (the configured chat
provider, `CHAT_PROVIDER`) rewrites, for each card:

- `explanation`: at most about 140 characters, the decisive fact, the source named
  in words, no bracket citations. The original goes to `pipeline_explanation`.
- `topic`: 2 to 4 words.
- `compare`: the two figures, only when the card's evidence text has both.

and, for the clip, the hook question ("¿No aumentó el desempleo?"). The hook
kicker (who and when) comes from the context the operator confirmed, never from
the model.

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

from factclip.cards import Card, CardsFile, Compare
from factclip.editorial import parse_number

COPY_LIMIT = 140  # what the model is asked for
COPY_HARD_LIMIT = 160  # above this the model copy is rejected
HOOK_LIMIT = 60
TOPIC_MAX_WORDS = 4

_CITATION = re.compile(r"\s*(?:\[\s*\d+(?:\s*[,;–-]\s*\d+)*\s*\]|【[^】]*】)")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
_NUMBER_WORD = re.compile(
    r"\b(?:dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|trece|catorce|quince|veinte|veinti\w+|"
    r"treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|cien|ciento|doscient\w+|trescient\w+|"
    r"cuatrocient\w+|quinient\w+|seiscient\w+|setecient\w+|ochocient\w+|novecient\w+|mil|millón|millones|"
    r"mitad|doble|triple)\b",
    re.IGNORECASE,
)

COPY_SYSTEM = (
    "Escribís el texto en pantalla de un video vertical de chequeo (TikTok, Reels) a partir de chequeos que ya "
    "hizo el sistema. No agregás hechos: usás solo lo que dice cada tarjeta en su explicación y en sus fuentes. "
    "Escribí en español rioplatense, claro y directo, con voseo si hace falta, sin jerga de redacción. "
    "Respondé con un solo objeto JSON, sin markdown ni preámbulo: "
    '{"hook_question":"...","cards":[{"id":"c1","explanation":"...","topic":"...","compare":null}]}. '
    "Reglas para cada tarjeta. explanation: como máximo 140 caracteres; decí el dato decisivo que sostiene el "
    "veredicto y nombrá la fuente con palabras (por ejemplo \"según el INDEC\"); sin corchetes ni números de cita "
    "como [1]; no uses ninguna cifra, fecha o porcentaje que no esté escrito en la explicación o en las fuentes de "
    "esa misma tarjeta; no cambies el veredicto, no lo repitas como etiqueta y no agregues matices nuevos. "
    "topic: de 2 a 4 palabras con el tema, por ejemplo \"Desempleo\" o \"Inflación de 2024\". "
    "compare: solo si la explicación o las fuentes de la tarjeta traen las dos cifras, la que dijo el orador y la "
    "del dato, en la misma unidad, lugar y período: "
    '{"said":2,"data":4.8,"unit":"%","period":"2024","source":"nombre exacto de una de sus fuentes"}; '
    "si falta algo, null. "
    "hook_question: la afirmación de la tarjeta marcada como principal, como una pregunta corta de hasta 45 "
    "caracteres con signos de apertura y cierre, por ejemplo \"¿No aumentó el desempleo?\". Es una pregunta "
    "editorial, no una cita: sin comillas y sin cifras que el orador no haya dicho."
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
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- text checks


def strip_citations(text: str) -> str:
    return " ".join(_CITATION.sub("", text).split())


def digit_groups(text: str) -> set[str]:
    """Figures as digit strings: `4,8` and `4.8` -> `48`, `200.000` -> `200000`."""

    return {re.sub(r"\D", "", match) for match in _NUMBER.findall(text)}


def number_words(text: str) -> set[str]:
    return {word.lower() for word in _NUMBER_WORD.findall(text)}


def evidence_text(card: Card) -> str:
    """Everything a card's copy may draw figures from."""

    parts = [card.pipeline_explanation or card.explanation, card.claim, card.quote]
    parts += [f"{source.name} {source.title}" for source in card.sources]
    return " ".join(parts)


def unbacked(text: str, evidence: str) -> list[str]:
    """Figures and number words in `text` that `evidence` does not contain."""

    loose = sorted(digit_groups(text) - digit_groups(evidence))
    loose += sorted(number_words(text) - number_words(evidence))
    return loose


def fit_sentences(text: str, limit: int = COPY_LIMIT) -> tuple[str, bool]:
    """The longest run of whole sentences within `limit`; (text, cut mid-sentence)."""

    clean = strip_citations(text)
    if len(clean) <= limit:
        return clean, False
    sentences = [s for s in _SENTENCE_END.split(clean) if s]
    out = ""
    for sentence in sentences:
        candidate = f"{out} {sentence}".strip()
        if len(candidate) > limit:
            break
        out = candidate
    if out:
        return out, False
    first = sentences[0] if sentences else clean
    cut = first[: limit - 1]
    for mark in ("; ", ", ", " — ", " - "):
        index = cut.rfind(mark)
        if index >= limit // 2:
            return cut[:index].rstrip(",;:—- ") + "…", True
    return cut.rsplit(" ", 1)[0].rstrip(",;:.") + "…", True


def check_explanation(text: str, card: Card) -> str | None:
    """Why the model's explanation cannot be used, or None."""

    if not text:
        return "empty explanation"
    if len(text) > COPY_HARD_LIMIT:
        return f"explanation is {len(text)} characters"
    loose = unbacked(text, evidence_text(card))
    if loose:
        return f"figures not in the card's evidence: {', '.join(loose)}"
    return None


def check_topic(text: str, card: Card) -> str | None:
    words = text.split()
    if not 1 <= len(words) <= TOPIC_MAX_WORDS or len(text) > 36:
        return f"topic {text!r} is not 2-4 short words"
    loose = unbacked(text, evidence_text(card))
    if loose:
        return f"topic has figures not in the evidence: {', '.join(loose)}"
    return None


def _values(text: str) -> list[float]:
    values = []
    for token in _NUMBER.findall(text):
        value = parse_number(token)
        if value is None and token.count(".") == 1 and "," not in token:
            try:
                value = float(token)  # `4.8` as a decimal
            except ValueError:
                value = None
        if value is not None:
            values.append(value)
    return values


def _has_value(text: str, value: float) -> bool:
    return any(abs(found - value) < 1e-9 for found in _values(text))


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
    loose = unbacked(compare.period, evidence_text(card))
    if loose:
        return None, f"compare.period has figures not in the evidence: {', '.join(loose)}"
    return compare, None


def check_hook(text: str, lead: Card) -> str | None:
    if not text:
        return "empty hook"
    if len(text) > HOOK_LIMIT:
        return f"hook is {len(text)} characters"
    spoken = f"{lead.quote}"
    loose = sorted(digit_groups(text) - digit_groups(spoken)) + sorted(number_words(text) - number_words(spoken))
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


def copy_request(cards: CardsFile, lead_id: str) -> str:
    items = []
    for card in cards.cards:
        items.append(
            {
                "id": card.id,
                "principal": card.id == lead_id,
                "veredicto": card.verdict,
                "cita": card.quote,
                "afirmacion": card.claim,
                "explicacion": card.pipeline_explanation or card.explanation,
                "fuentes": [{"nombre": s.name, "titulo": s.title} for s in card.sources],
            }
        )
    context = cards.context
    who = {"orador": context.speaker, "cargo": context.speaker_role, "fecha": context.date, "evento": context.event}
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


async def write_video_copy(cards: CardsFile, chat: ChatClient | None) -> CopyReport:
    """Mutates `cards`: short explanation, topic, compare per card; the hook question. Never raises for the model."""

    for card in cards.cards:
        if not card.pipeline_explanation:
            card.pipeline_explanation = card.explanation
    included = cards.included()
    lead = included[0] if included else (min(cards.cards, key=lambda c: c.start_ms) if cards.cards else None)
    if not cards.cards:
        return CopyReport(origin="none (no cards)")
    payload: dict | None = None
    reason = "no chat provider configured (CHAT_PROVIDER key and ESCALATION_MODEL)"
    if chat is not None:
        try:
            reply = await chat.complete(COPY_SYSTEM, copy_request(cards, lead.id if lead else ""))
        except Exception as exc:  # a vendor failure must not lose the analysis
            reason = f"chat call failed ({type(exc).__name__}: {str(exc)[:120]})"
        else:
            payload = parse_reply(reply)
            if payload is None:
                reason = "the model reply was not JSON"
    if payload is None:
        report = CopyReport(origin=f"template ({reason})")
        for card in cards.cards:
            _fallback(card, reason)
            report.fallback_cards[card.id] = reason
        if chat is not None:
            report.warnings.append(f"video copy: {reason}; every card uses its explanation cut to fit")
        return report

    report = CopyReport(origin=f"model {chat.name}")  # type: ignore[union-attr]
    entries = payload.get("cards") if isinstance(payload.get("cards"), list) else []
    by_id = {str(entry.get("id")): entry for entry in entries if isinstance(entry, dict)}
    for card in cards.cards:
        entry = by_id.get(card.id)
        if entry is None:
            _fallback(card, "the model skipped this card")
            report.fallback_cards[card.id] = "skipped"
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
        compare, compare_problem = parse_compare(entry.get("compare"), card)
        if compare is not None:
            card.compare = compare
            notes.append("compare from the evidence")
        elif compare_problem:
            notes.append(f"compare rejected ({compare_problem})")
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
    return report


# ---------------------------------------------------------------- chat clients


class _AnthropicChat:
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key, self.model, self.name = api_key, model, f"anthropic/{model}"

    async def complete(self, system: str, user: str) -> str:
        from live_factcheck.providers.anthropic_text import ANTHROPIC_URL, anthropic_headers, parse_anthropic_text
        from live_factcheck.providers.http import ESCALATION_TIMEOUT_S, post_json

        payload = await post_json(
            "anthropic-copy",
            ANTHROPIC_URL,
            headers=anthropic_headers(self.api_key),
            body={"model": self.model, "max_tokens": 2048, "system": system, "messages": [{"role": "user", "content": user}]},
            timeout_s=ESCALATION_TIMEOUT_S,
            secret=self.api_key,
        )
        return parse_anthropic_text("anthropic-copy", payload)


class _CompletionsChat:
    def __init__(self, provider: str, api_key: str, model: str, url: str, *, max_tokens: int | None, effort: str | None) -> None:
        self.provider, self.api_key, self.model, self.url = provider, api_key, model, url
        self.max_tokens, self.effort = max_tokens, effort
        self.name = f"{provider}/{model}"

    async def complete(self, system: str, user: str) -> str:
        from live_factcheck.providers.http import ESCALATION_TIMEOUT_S
        from live_factcheck.providers.openai_text import parse_chat_completion_text, post_chat

        body: dict[str, object] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        if self.effort:
            body["reasoning_effort"] = self.effort
        payload = await post_chat(
            f"{self.provider}-copy", self.url, self.api_key, body, timeout_s=ESCALATION_TIMEOUT_S, client=None
        )
        return parse_chat_completion_text(f"{self.provider}-copy", payload)


def chat_client_for(settings) -> ChatClient | None:
    """The configured chat provider with the escalation model (else the rewrite model), or None."""

    model = (settings.escalation_model or settings.rewrite_model or "").strip()
    if not model:
        return None
    if settings.chat_provider == "perplexity":
        from live_factcheck.providers.perplexity_chat import perplexity_chat_url

        key = settings.perplexity_api_key.strip()
        if not key:
            return None
        url = perplexity_chat_url(settings.perplexity_base_url, settings.perplexity_chat_path)
        return _CompletionsChat("perplexity", key, model, url, max_tokens=4096, effort="low")
    if settings.chat_provider == "openai":
        from live_factcheck.providers.openai_text import OPENAI_URL

        key = settings.openai_api_key.strip()
        return _CompletionsChat("openai", key, model, OPENAI_URL, max_tokens=None, effort=None) if key else None
    key = settings.anthropic_api_key.strip()
    return _AnthropicChat(key, model) if key else None
