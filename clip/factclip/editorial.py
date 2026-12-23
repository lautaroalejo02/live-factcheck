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
    """The card the video is about: the one matched to a published check, else the first included."""

    included = cards.included()
    if cards.reference and cards.reference.matched_card:
        matched = next((c for c in included if c.id == cards.reference.matched_card), None)
        if matched is not None:
            return matched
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
    """The optional extra label under the identity strip (`editorial.series`, e.g. EJEMPLO FICTICIO)."""

    series = " ".join(cards.editorial.series.split())
    return series.upper() if series else ""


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

    ba = before_after(card)
    if ba is not None:
        # Two labelled values and the source line ("Fuente: INDEC (EPH)") are read together.
        credit = credit_line(card) or ""
        return len(ba["before"]["period"].split()) + len(ba["after"]["period"].split()) + 2 + len(credit.split())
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
    notes.extend(amendment_problems(cards))
    flag = " ".join(cards.editorial.series.split())
    if flag:
        over("editorial.series (label)", flag, FLAG_MAX_CHARS)
    for card in included:
        over(f"{card.id} topic", topic(card), TOPIC_MAX_CHARS, TOPIC_MAX_WORDS)
        if card.excerpt.strip():
            over(f"{card.id} excerpt", card.excerpt, TOPIC_MAX_CHARS, TOPIC_MAX_WORDS)
        shown = pair(card)
        if before_after(card) is not None:
            pass
        elif shown is None:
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
            over(f"{card.id} source line", credit_line(card) or "", CREDIT_MAX_CHARS)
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


# ---------------------------------------------------------------- amendments (design/TIKTOK-V2.md)
#
# A2 identity strip, A3 claim headline and positive question, A4 before/after fact,
# A5 context line, A7 disclosure. Every string is a template or reviewed copy.

STRIP_MAX_CHARS = 24  # "MILEI · 1 MAR 2026" fits with room; longer lines shorten by rule
EVENT_MAX_CHARS = 32  # the optional second line; omitted (never cut) when longer
HEADLINE_MAX_CHARS = 32  # inside the quotation marks
HEADLINE_MIN_CHARS = 8
HEADLINE_MAX_SKIPPED = 5  # words of the quote a headline may skip inside its span
QUESTION_MAX_CHARS = 44
QUESTION_MAX_WORDS = 9
QUESTION_PREFIXES = ("¿es cierto que ", "¿es verdad que ")
PERIOD_LABEL_MAX_CHARS = 16
BA_VALUE_MAX_CHARS = 6
CONTEXT_MAX_CHARS = 40
DISCLOSURE = "Chequeo asistido por IA, revisado por una persona"
SOURCES_NOTE = "Fuentes en el primer comentario"
MONTHS = ("ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC")
NEGATIONS = {"no", "nunca", "ni", "tampoco", "jamás", "jamas", "nadie", "nada", "ningún", "ningun", "ninguno",
             "ninguna", "sin"}
_LEADING_CONNECTORS = {"que", "y", "e", "pero", "porque", "además", "ademas", "o", "pues", "entonces"}


def fold(text: str) -> str:
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    """Lowercase, accent-free words (digits kept), punctuation dropped."""

    return re.findall(r"[a-zñ0-9]+(?:[.,][0-9]+)*", fold(text))


# ---- identity strip (A2)


def short_name(cards: CardsFile) -> str:
    """The name on the strip: `context.speaker_short`, else the last word of the speaker's name."""

    context = cards.context
    if context.speaker_short.strip():
        return " ".join(context.speaker_short.split()).upper()
    name = context.speaker.strip()
    if not name:
        card = lead_card(cards)
        name = cards.speakers.get(card.speaker_id, "").strip() if card is not None else ""
    words = name.split()
    return words[-1].upper() if words else ""


def date_variants(value: str) -> list[str]:
    """The statement date from longest to shortest: `1 MAR 2026`, `MAR 2026`, `2026`."""

    value = " ".join(value.split())
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
    if match:
        year, month, day = (int(part) for part in match.groups())
        if 1 <= month <= 12:
            return [f"{day} {MONTHS[month - 1]} {year}", f"{MONTHS[month - 1]} {year}", str(year)]
    if not value:
        return []
    out = [value.upper()]
    year = re.search(r"\b(19|20)\d\d\b", value)
    if year and year.group(0) != value:
        out.append(year.group(0))
    return out


def identity_line(cards: CardsFile) -> str:
    """`MILEI · 1 MAR 2026`, always within STRIP_MAX_CHARS: shorten the date, then the name. Never dropped."""

    name = short_name(cards)
    dates = date_variants(cards.context.date)
    if name and dates:
        for date in dates:
            line = f"{name} · {date}"
            if visible(line) <= STRIP_MAX_CHARS:
                return line
        date = dates[-1]
        room = max(4, STRIP_MAX_CHARS - len(date) - 3)
        return f"{name[: room - 1].rstrip()}. · {date}" if len(name) > room else f"{name} · {date}"
    if name:
        return name if len(name) <= STRIP_MAX_CHARS else name[: STRIP_MAX_CHARS - 1].rstrip() + "."
    if dates:
        return next((d for d in dates if len(d) <= STRIP_MAX_CHARS), dates[-1][:STRIP_MAX_CHARS])
    return ""


def event_line(cards: CardsFile) -> str:
    event = " ".join(cards.context.event.split())
    return event if event and visible(event) <= EVENT_MAX_CHARS else ""


def identity_problems(cards: CardsFile) -> list[str]:
    notes = []
    if not short_name(cards):
        notes.append("identity strip has no speaker name: pass --speaker (or set context.speaker_short)")
    if not date_variants(cards.context.date):
        notes.append("identity strip has no date: pass --date YYYY-MM-DD so viewers see when it was said")
    event = " ".join(cards.context.event.split())
    if event and not event_line(cards):
        notes.append(f"the event ({event!r}) is over {EVENT_MAX_CHARS} characters; the strip shows no second line")
    return notes


# ---- the claim headline (A3)


def check_headline(text: str, quote: str) -> str | None:
    """Why `text` cannot be the claim headline for `quote`, or None.

    The headline may shorten the quote but not change it: its words must appear in the
    quote in the same order (accents and case aside), it may skip at most
    HEADLINE_MAX_SKIPPED words inside the span it covers, and it must keep every negation
    of that span (and not start right after one), so the polarity cannot flip."""

    text = " ".join(text.split()).strip("«»\"“” ")
    if not text:
        return "empty headline"
    if visible(text) > HEADLINE_MAX_CHARS:
        return f"headline is {visible(text)} characters (limit {HEADLINE_MAX_CHARS})"
    if visible(text) < HEADLINE_MIN_CHARS:
        return f"headline is under {HEADLINE_MIN_CHARS} characters"
    head, said = tokens(text), tokens(quote)
    if not head:
        return "headline has no words"
    matched: list[int] = []
    j = len(said) - 1
    for token in reversed(head):
        while j >= 0 and said[j] != token:
            j -= 1
        if j < 0:
            return f"headline word {token!r} is not in the quote (in that order)"
        matched.append(j)
        j -= 1
    matched.reverse()
    first, last = matched[0], matched[-1]
    skipped = (last - first + 1) - len(matched)
    if skipped > HEADLINE_MAX_SKIPPED:
        return f"headline skips {skipped} words of the quote (limit {HEADLINE_MAX_SKIPPED})"
    span = said[first:last + 1]
    if sum(t in NEGATIONS for t in span) != sum(t in NEGATIONS for t in head):
        return "headline drops or adds a negation of the quote"
    if first > 0 and said[first - 1] in NEGATIONS and head[0] not in NEGATIONS:
        return f"headline starts right after a negation ({said[first - 1]!r}) it leaves out"
    return None


def template_headline(card: Card) -> str:
    """A verbatim headline from the quote by rule: the clause closest to the claim, from its last
    negation, without a leading connector, within HEADLINE_MAX_CHARS. "" when none passes."""

    quote = " ".join(card.quote.split())
    clauses = [c.strip() for c in re.split(r"[,;:]|\s(?=sino\b)", quote) if c.strip()]
    claim_words = {t for t in tokens(card.claim or quote) if len(t) > 3}
    candidates: list[tuple[int, int, str]] = []
    for clause in clauses:
        words = clause.split()
        negs = [i for i, w in enumerate(words) if fold(w).strip(".,;:¿?¡!\"«»") in NEGATIONS]
        if negs:
            words = words[negs[-1]:]
        while len(words) > 1 and fold(words[0]).strip(".,;:¿?¡!") in _LEADING_CONNECTORS:
            words = words[1:]
        text = " ".join(words).strip(" .,;:¿?¡!\"«»")
        while visible(text) > HEADLINE_MAX_CHARS and len(words) > 2:
            words = words[:-1]
            text = " ".join(words).strip(" .,;:¿?¡!\"«»")
        if not text:
            continue
        text = text[0].upper() + text[1:]
        if check_headline(text, quote) is None:
            overlap = len(set(tokens(text)) & claim_words)
            candidates.append((-overlap, visible(text), text))
    return min(candidates)[2] if candidates else ""


def headline(cards: CardsFile) -> str:
    written = " ".join(cards.editorial.headline.split()).strip("«»\"“” ")
    if written:
        return written
    card = lead_card(cards)
    return template_headline(card) if card is not None else ""


def claim_kicker(cards: CardsFile) -> str:
    name = short_name(cards)
    return f"{name}:" if name else ""


def headline_problem(cards: CardsFile) -> str | None:
    card = lead_card(cards)
    if card is None:
        return None
    text = headline(cards)
    if not text:
        return "no claim headline passes the verbatim check; write editorial.headline from the quote"
    problem = check_headline(text, card.quote)
    return f"editorial.headline: {problem}" if problem else None


# ---- the question alternative (A3)


def default_question(cards: CardsFile) -> str:
    text = headline(cards)
    if text:
        question = f"¿Es cierto que {text[0].lower() + text[1:]}?"
        if visible(question) <= QUESTION_MAX_CHARS:
            return question
    return default_hook_question(lead_card(cards))


def question_problem(text: str, *, model: bool = False) -> str | None:
    """A question must not open on a negation ("¿No aumentó…?" makes FALSO a double negative).
    From the model it must also ask whether the claim is true ("¿Es cierto que …?"), so the
    verdict word answers it."""

    text = " ".join(text.split())
    if not text.startswith("¿") or not text.endswith("?"):
        return "question needs ¿ and ?"
    first = tokens(text)[:1]
    if first and first[0] in NEGATIONS:
        return "question opens on a negation; ask \"¿Es cierto que …?\" so the verdict answers it"
    if visible(text) > QUESTION_MAX_CHARS or len(text.split()) > QUESTION_MAX_WORDS:
        return f"question is over {QUESTION_MAX_WORDS} words or {QUESTION_MAX_CHARS} characters"
    if model and not fold(text).startswith(tuple(fold(p) for p in QUESTION_PREFIXES)):
        return "question does not ask whether the claim is true (\"¿Es cierto que …?\")"
    return None


# The display face (Anton) draws « » as small low chevrons that read as "<<" and ">>" at
# video size; its typographic double quotes are full-height and unmistakable.
OPEN_QUOTE, CLOSE_QUOTE = "\u201c", "\u201d"


def opening(cards: CardsFile) -> dict[str, str]:
    """The opening and the claim bar: {"style", "kicker", "text"}."""

    if cards.editorial.hook_style == "question":
        written = " ".join(cards.editorial.hook_question.split())
        return {"style": "question", "kicker": "", "text": written or default_question(cards)}
    text = headline(cards)
    if not text:
        card = lead_card(cards)
        text = short_text(card.quote, HEADLINE_MAX_CHARS) if card is not None else ""
    return {"style": "claim", "kicker": claim_kicker(cards), "text": f"{OPEN_QUOTE}{text}{CLOSE_QUOTE}" if text else ""}


# ---- before/after (A4) and context (A5)


def before_after(card: Card) -> dict | None:
    """{"before": {"period", "value"}, "after": {...}} for the screen, or None when not drawable."""

    ba = card.before_after
    if ba is None or card.verdict == "uncertain" or ba.problem():
        return None
    names = {s.name.strip().lower() for s in card.sources}
    if card.primary_source is not None and card.primary_source.name.strip():
        names.add(card.primary_source.name.strip().lower())
    if ba.source.strip().lower() not in names:
        return None
    unit = ba.unit.strip()
    return {
        "before": {"period": " ".join(ba.before.period.split()), "value": value_text(ba.before.value, unit)},
        "after": {"period": " ".join(ba.after.period.split()), "value": value_text(ba.after.value, unit)},
    }


def before_after_problem(card: Card) -> str | None:
    ba = card.before_after
    if ba is None:
        return None
    problem = ba.problem()
    if problem:
        return f"{card.id} before_after {problem}; the card shows its explanation"
    if card.verdict == "uncertain":
        return f"{card.id} before_after is not drawn for an uncertain verdict"
    if before_after(card) is None:
        return f"{card.id} before_after.source is not one of the card's sources; the card shows its explanation"
    return None


def context_line(card: Card) -> str | None:
    beat = card.context_beat
    if beat is None or not beat.text.strip():
        return None
    return f"{beat.label}: {' '.join(beat.text.split())}"


def fact_kind(card: Card) -> str:
    if before_after(card) is not None:
        return "before_after"
    if pair(card) is not None:
        return "pair"
    return "text"


def credit_line(card: Card) -> str | None:
    """The source line. With a before/after comparison the periods are on the values, so the
    line names the producer and the program only ("Fuente: INDEC (EPH)")."""

    if fact_kind(card) == "before_after" and credit_kind(card) == "primary":
        primary = card.primary_source
        assert primary is not None
        program = " ".join(primary.program.split())
        line = f"Fuente: {primary.name.strip()}" + (f" ({program})" if program else "")
        return line if visible(line) <= CREDIT_MAX_CHARS else f"Fuente: {primary.name.strip()}"
    return credit(card)


def amendment_problems(cards: CardsFile) -> list[str]:
    """Copy checks for the amended design (identity, headline, question, before/after, context)."""

    notes = list(identity_problems(cards))
    if cards.editorial.hook and cards.included():
        if cards.editorial.hook_style == "claim":
            problem = headline_problem(cards)
            if problem:
                notes.append(problem)
        else:
            problem = question_problem(opening(cards)["text"])
            if problem:
                notes.append(f"editorial.hook_question: {problem}")
    for card in cards.included():
        problem = before_after_problem(card)
        if problem:
            notes.append(problem)
        shown = before_after(card)
        if shown:
            for side in ("before", "after"):
                if visible(shown[side]["period"]) > PERIOD_LABEL_MAX_CHARS:
                    notes.append(f"{card.id} before_after.{side}.period is over {PERIOD_LABEL_MAX_CHARS} characters")
                if visible(shown[side]["value"]) > BA_VALUE_MAX_CHARS:
                    notes.append(f"{card.id} before_after.{side} value {shown[side]['value']!r} is over {BA_VALUE_MAX_CHARS} characters")
        line = context_line(card)
        if line and visible(line) > CONTEXT_MAX_CHARS:
            notes.append(f"{card.id} context line is {visible(line)} characters, limit {CONTEXT_MAX_CHARS}: {line!r}")
    series = " ".join(cards.editorial.series_mark.split())
    if visible(series) > 12:
        notes.append(f"editorial.series_mark is over 12 characters: {series!r}")
    return notes


ARTICLES = {
    "INDEC": "el INDEC", "BCRA": "el BCRA", "FMI": "el FMI", "CEPAL": "la CEPAL", "Banco Mundial": "el Banco Mundial",
    "OCDE": "la OCDE", "ONU": "la ONU", "Ministerio de Economía": "el Ministerio de Economía", "Casa Rosada": "la Casa Rosada",
    "Boletín Oficial": "el Boletín Oficial", "Senado": "el Senado", "Corte Suprema": "la Corte Suprema",
}
_ORDINALS = {"1": "primer", "2": "segundo", "3": "tercer", "4": "cuarto"}


def with_article(name: str) -> str:
    """`INDEC` -> `el INDEC`; an unknown name as written."""

    return ARTICLES.get(name.strip(), name.strip())


def producer(card: Card) -> str:
    """Who produced the decisive fact, else the first source; "" without sources."""

    if card.primary_source is not None and card.primary_source.name.strip():
        return card.primary_source.name.strip()
    if card.before_after is not None and card.before_after.source.strip():
        return card.before_after.source.strip()
    return card.sources[0].name if card.sources else ""


def spoken_period(period: str) -> str:
    """`3.er trim. 2023` -> `el tercer trimestre de 2023`; other periods as `en ...`."""

    text = " ".join(period.split())
    match = re.fullmatch(r"([1-4])\s*(?:\.?\s*(?:er|ro|do|to|°|º))?\.?\s*trim(?:estre)?\.?\s*(?:de\s+)?(\d{4})", text, re.I)
    if match:
        return f"el {_ORDINALS[match.group(1)]} trimestre de {match.group(2)}"
    match = re.fullmatch(r"([12])\s*(?:\.?\s*(?:er|do|°|º))?\.?\s*sem(?:estre)?\.?\s*(?:de\s+)?(\d{4})", text, re.I)
    if match:
        return f"el {'primer' if match.group(1) == '1' else 'segundo'} semestre de {match.group(2)}"
    return text


def spoken_value(text: str) -> str:
    """For a narration script: "8,3 % (3.er trim. 2026)" -> "8,3 por ciento en el tercer trimestre de 2026"."""

    text = text.replace(NNBSP + "%", " por ciento").replace(NBSP + "%", " por ciento").replace("%", " por ciento")
    text = re.sub(r"\s*\(([^)]*)\)", lambda m: " en " + spoken_period(m.group(1)), text)
    return " ".join(text.split())
