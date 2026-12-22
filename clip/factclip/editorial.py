"""On-screen copy for the motion design, from reviewed cards by template.

No model calls: every string here is either written by a person in `cards.json`
(`editorial`, `topic`, `compare`, `label`, `period`, `excerpt`) or built from those
fields with fixed Spanish (Rioplatense) templates. Render calls these; `review`
prints what they return so the reviewer sees the exact copy before publishing.
The limits follow design/TIKTOK-V2.md ("Editorial limits").
"""

from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal

from factclip.cards import Card, CardsFile, Compare

FALLBACK_QUESTION = "¿Es cierto lo que dijo?"
NBSP = "\u00a0"
NNBSP = "\u202f"  # narrow no-break space: a figure and its % at display size
SHORT_UNITS = {"%", "‰", "pp", "p.p."}

# Copy limits from design/TIKTOK-V2.md ("Editorial limits"). Visible characters, spaces and
# punctuation included. Analyze writes copy within them; review and render warn past them.
HOOK_MAX_WORDS = 7
HOOK_MAX_CHARS = 36
HOOK_LINE_CHARS = 15
HOOK_MAX_LINES = 3
CAPTION_MAX_WORDS = 3
CAPTION_MAX_CHARS = 15
TOPIC_MAX_WORDS = 4
TOPIC_MAX_CHARS = 22
FACT_MAX_WORDS = 9
FACT_MAX_CHARS = 42
FACT_LINE_CHARS = 21
VALUE_MAX_CHARS = 5
UNIT_MAX_CHARS = 18
PUBLISHER_MAX_CHARS = 24
PERIOD_MAX_CHARS = 12
CREDIT_MAX_CHARS = 46
FLAG_MAX_CHARS = 18

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*(?:[\u00a0\u202f ]?%)?")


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


def visible(text: str) -> int:
    """Visible characters (a no-break space counts like a space)."""

    return len(" ".join(text.split()))


def topic(card: Card) -> str:
    """The subject line over the full verdict."""

    return " ".join(card.topic.split()) or short_text(card.claim or card.quote, TOPIC_MAX_CHARS)


def subject(card: Card, delayed: bool = False) -> str:
    """The subject, or the identifying excerpt when the finding comes after other speech."""

    if delayed and card.excerpt.strip():
        return " ".join(card.excerpt.split())
    return topic(card)


def lead_card(cards: CardsFile) -> Card | None:
    included = cards.included()
    return included[0] if included else None


def default_hook_question(card: Card | None) -> str:
    """`¿De verdad 800 casas?` when the lead card has reviewed figures, else a neutral question."""

    if card is not None and card.compare is not None and card.compare.drawable():
        said = card.compare.said
        assert said is not None
        return f"¿De verdad {format_number(said)}{_unit_suffix(card.compare.unit)}?"
    return FALLBACK_QUESTION


def hook_question(cards: CardsFile) -> str:
    return " ".join(cards.editorial.hook_question.split()) or default_hook_question(lead_card(cards))


def hook_kicker(cards: CardsFile) -> str:
    """Confirmed speaker/date line: the editorial field or the speaker's display name."""

    if cards.editorial.hook_kicker.strip():
        return " ".join(cards.editorial.hook_kicker.split())
    card = lead_card(cards)
    if card is None:
        return ""
    return cards.speakers.get(card.speaker_id, "").strip()


def flag_text(cards: CardsFile) -> str:
    """The optional top-left label: the series, else a short confirmed speaker line. Unknown: none."""

    series = " ".join(cards.editorial.series.split())
    if series:
        return series.upper()
    kicker = hook_kicker(cards)
    return kicker.upper() if kicker and visible(kicker) <= FLAG_MAX_CHARS else ""


def split_hook(question: str) -> tuple[str, str, str]:
    """Split the hook around its first figure: (before, figure, after). No figure: (question, "", "").

    An opening "¿" alone stays with the figure, closing punctuation alone too."""

    match = _FIGURE.search(question)
    if not match:
        return question, "", ""
    before = question[: match.start()].rstrip()
    figure = match.group(0).replace(" ", NNBSP).replace(NBSP, NNBSP)
    after = question[match.end():].lstrip()
    if before in {"", "¿"}:
        figure, before = before + figure, ""
    if after and not re.search(r"\w", after):
        figure, after = figure + after, ""
    return before, figure, after


def balanced_lines(text: str, count: int, width: int) -> list[str] | None:
    """Split `text` at word boundaries into at most `count` lines of at most `width`
    characters, as even as possible. None when it does not fit."""

    words = text.split()
    if not words:
        return []
    best: tuple[int, list[str]] | None = None

    def search(start: int, left: int, lines: list[str]) -> None:
        nonlocal best
        if start == len(words):
            score = max(len(line) for line in lines)
            # Prefer fewer lines when equally wide; then the longer line last (reads as a build).
            key = (score, len(lines))
            if best is None or key < (best[0], len(best[1])):
                best = (score, list(lines))
            return
        if left == 0:
            return
        for end in range(start + 1, len(words) + 1):
            line = " ".join(words[start:end])
            if len(line) > width:
                break
            search(end, left - 1, lines + [line])

    search(0, count, [])
    return best[1] if best else None


def hook_lines(question: str) -> list[dict[str, str]]:
    """The hook's three slots (top, middle, bottom), each {"text", "role"}; empty slots have "".

    With a figure: the words before it, the figure (accent, large), the words after.
    Without: the question balanced over up to three lines, the key phrase in the middle."""

    before, figure, after = split_hook(question)
    if figure:
        return [{"text": before, "role": "pre"}, {"text": figure, "role": "figure"}, {"text": after, "role": "post"}]
    # The fewest lines that fit, so a short question is not chopped into three.
    lines = next((found for count in range(1, HOOK_MAX_LINES + 1) if (found := balanced_lines(question, count, HOOK_LINE_CHARS))), None)
    lines = lines or balanced_lines(question, HOOK_MAX_LINES, 99) or [question]
    if len(lines) == 1:
        slots = ["", lines[0], ""]
    elif len(lines) == 2:
        slots = [lines[0], lines[1], ""]
    else:
        slots = lines[:3]
    return [{"text": slots[0], "role": "pre"}, {"text": slots[1], "role": "key"}, {"text": slots[2], "role": "post"}]


def cover_lines(question: str) -> list[str]:
    """Two lines for the cover: the opening words, then the figure and the rest (accent)."""

    before, figure, after = split_hook(question)
    if figure and before:
        return [before, f"{figure} {after}".strip()]
    lines = balanced_lines(question, 2, 99) or [question]
    return lines if len(lines) == 2 else ["", lines[0]]


def compare_source_ok(card: Card) -> bool:
    if card.compare is None:
        return False
    names = {source.name.strip().lower() for source in card.sources}
    if card.primary_source is not None and card.primary_source.name.strip():
        names.add(card.primary_source.name.strip().lower())
    return card.compare.source.strip().lower() in names


def value_text(value: float, unit: str) -> str:
    """A figure as shown in the comparison: es-AR digits, a symbol unit attached."""

    unit = unit.strip()
    text = format_number(value)
    return f"{text}{NNBSP}{unit}" if unit in SHORT_UNITS else text


def pair(card: Card) -> dict[str, str] | None:
    """The comparison beat ("CASAS / Dijo 800 / El dato 320"), or None for the prose fact.

    Only reviewed, drawable figures whose source is one of the card's sources, and
    never for an uncertain verdict (there is no confirmed figure to show)."""

    compare = card.compare
    if card.verdict == "uncertain" or compare is None or not compare.drawable() or not compare_source_ok(card):
        return None
    assert compare.said is not None and compare.data is not None
    unit = compare.unit.strip()
    qualifier = " ".join(compare.data_label.split())
    if unit in SHORT_UNITS:
        line = qualifier or topic(card)
    else:
        line = f"{unit} {qualifier}".strip()
    return {"unit": line.upper(), "said": value_text(compare.said, unit), "data": value_text(compare.data, unit)}


def fact_lines(text: str) -> list[str]:
    """The single decisive fact over two lines of at most FACT_LINE_CHARS, balanced.

    When it does not fit, the most even two-line split (render warns)."""

    text = " ".join(text.split())
    lines = balanced_lines(text, 2, FACT_LINE_CHARS)
    if lines is None:
        lines = balanced_lines(text, 2, 10_000) or [text]
    return lines


def evidence_words(card: Card) -> int:
    """Words a viewer reads in the evidence state (for the reading budget)."""

    shown = pair(card)
    if shown is not None:
        return len(shown["unit"].split()) + 5  # Dijo, figure, El dato, figure
    return len(card.explanation.split())


def credit_kind(card: Card) -> str:
    """Which source line a card gets.

    `primary`: the producer of the data is known ("Fuente: INDEC (EPH, 3er trim. 2025)"),
    whether or not its document was found (review flags an unverified one). `via`: the
    primary-source step ran and found no producer, so the line credits the outlet honestly
    ("Según Chequeado"). `legacy`: the step did not run; the line names the first source.
    `none`: no source at all."""

    if not card.sources:
        return "none"
    primary = card.primary_source
    if primary is None:
        return "legacy"
    if primary.name.strip():
        return "primary"
    return "via" if card.intermediaries else "legacy"


def credit_parts(card: Card) -> tuple[str, str] | None:
    """(publisher, period) for the source line, or None when the card has no source."""

    kind = credit_kind(card)
    if kind == "none":
        return None
    period = " ".join(card.period.split())
    if kind == "primary":
        primary = card.primary_source
        assert primary is not None
        return primary.name.strip(), period or " ".join(primary.period_short.split())
    if kind == "via":
        return card.intermediaries[0].name, period
    publisher = card.compare.source.strip() if pair(card) is not None and card.compare else card.sources[0].name
    period = period or (" ".join(card.compare.period.split()) if card.compare else "")
    return publisher, period


def credit(card: Card) -> str | None:
    parts = credit_parts(card)
    if parts is None:
        return None
    publisher, period = parts
    kind = credit_kind(card)
    if kind == "primary":
        primary = card.primary_source
        program = " ".join(primary.program.split()) if primary else ""
        details = [f"{program}, {period}" if program and period else "", period, program]
        for detail in details:
            line = f"Fuente: {publisher} ({detail})"
            if detail and visible(line) <= CREDIT_MAX_CHARS:
                return line
        return f"Fuente: {publisher}"
    lead = "Según" if kind == "via" else "Fuente:"
    return f"{lead} {publisher}" + (f" · {period}" if period else "")


def copy_problems(cards: CardsFile) -> list[str]:
    """Every on-screen element past its limit, with the element and the limit. Not errors."""

    notes: list[str] = []

    def over(what: str, text: str, chars: int, words: int | None = None) -> None:
        n = visible(text)
        if n > chars:
            notes.append(f"{what} is {n} characters, limit {chars}: {text!r}")
        if words is not None and len(text.split()) > words:
            notes.append(f"{what} is {len(text.split())} words, limit {words}: {text!r}")

    included = cards.included()
    if cards.editorial.hook and included:
        question = hook_question(cards)
        over("hook question", question, HOOK_MAX_CHARS, HOOK_MAX_WORDS)
        before, figure, after = split_hook(question)
        if figure:
            for part in (before, after):
                if visible(part) > HOOK_LINE_CHARS:
                    notes.append(f"hook line {part!r} is {visible(part)} characters, limit {HOOK_LINE_CHARS} per line")
        elif balanced_lines(question, HOOK_MAX_LINES, HOOK_LINE_CHARS) is None:
            notes.append(f"hook question does not fit {HOOK_MAX_LINES} lines of {HOOK_LINE_CHARS} characters: {question!r}")
    flag = " ".join(cards.editorial.series.split())
    if flag:
        over("editorial.series (flag)", flag, FLAG_MAX_CHARS)
    for card in included:
        over(f"{card.id} topic", topic(card), TOPIC_MAX_CHARS, TOPIC_MAX_WORDS)
        if card.excerpt.strip():
            over(f"{card.id} excerpt", card.excerpt, TOPIC_MAX_CHARS, TOPIC_MAX_WORDS)
        shown = pair(card)
        if shown is None:
            over(f"{card.id} explanation", card.explanation, FACT_MAX_CHARS, FACT_MAX_WORDS)
            text = " ".join(card.explanation.split())
            if visible(text) <= FACT_MAX_CHARS and balanced_lines(text, 2, FACT_LINE_CHARS) is None:
                notes.append(f"{card.id} explanation does not fit two lines of {FACT_LINE_CHARS} characters: {text!r}")
        else:
            for key in ("said", "data"):
                over(f"{card.id} compare.{key} as shown", shown[key], VALUE_MAX_CHARS)
            over(f"{card.id} compare unit line", shown["unit"], UNIT_MAX_CHARS)
        parts = credit_parts(card)
        if parts is not None:
            publisher, period = parts
            over(f"{card.id} source name", publisher, PUBLISHER_MAX_CHARS)
            if credit_kind(card) != "primary":  # the primary line drops its details to fit
                over(f"{card.id} period", period, PERIOD_MAX_CHARS)
            over(f"{card.id} source line", credit(card) or "", CREDIT_MAX_CHARS)
    return notes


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
