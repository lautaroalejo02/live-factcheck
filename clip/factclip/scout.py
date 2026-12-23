"""`factclip scout`: find the checkable moments in a long local video or audio file.

Pipeline (see clip/README.md "Scout"):

1. Transcribe the whole file once. The default is the local transcriber (Whisper with the
   language forced, free); the transcript is cached in `<video>-scout/transcript.json` with
   the file's size and modification time and the engine, so a rerun costs nothing.
2. Split the words into sentences (sentence punctuation, a pause, or 60 words).
3. Rule pass, free: `score_sentence` scores each sentence on figures, percentages, money,
   dates, named measures (inflación, pobreza, desempleo, ...), comparatives, superlatives
   ("récord", "nunca"), claims about results, and a change in a named measure stated as
   past fact ("no aumentó el desempleo"), more so with a claimed scope ("durante nuestra
   gestión"); minus questions, hypotheticals, ceremony (thanks, greetings) and reported
   speech. Sentences at or above `MIN_RULE_SCORE` with at least one substantive signal are
   candidates. Each candidate whose text looks language-mixed gets `language_warning`.
4. Near-duplicates (the same claim said twice) are grouped under the best-scored one.
   Candidates that match an item of the Chequeado queue (the same overlap test as
   `reference.attach_reference`) are marked and ranked up: they have an independent check.
5. API pass, optional and capped (`--cap`, default 25): the top candidates go through the
   existing triage and claim extraction to confirm they are checkable and to write the
   standalone claim. At most `cap` triage calls plus `cap` extraction calls. No search and
   no verdict unless `--check K` (K small): then the top K confirmed claims get the
   fast check and the escalation. Results are cached in `candidates.json` and reused on a
   rerun with the same provider configuration.
6. Each candidate gets a suggested clip window aligned to sentence boundaries (15 to 30 s),
   a transcript of that window (times shifted to the window) and the exact `factclip run`
   command that produces the video from it, with `--transcript` so the run needs no
   speech-to-text.

Outputs in `<video>-scout/`: `candidates.json` (schema `factclip-scout@1`, documented in
the README), `candidates.md`, `transcript.json`, `windows/<id>.transcript.json`.
Nothing is downloaded. The tool never calls a vendor with `--no-api` or `--dry-run`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shlex
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from factclip.cards import ClipContext
from factclip.jsonfmt import pretty_json
from factclip.language import language_warning
from factclip.reference import MATCH_THRESHOLD, overlap
from factclip.transcript import Transcript, Word, load_transcript, save_transcript, transcript_from_batch, words_to_turns

SCOUT_FORMAT = "factclip-scout@1"
RULES_VERSION = 2
DEFAULT_CAP = 25
MAX_CHECK = 5
MIN_RULE_SCORE = 3.0
WINDOW_MIN_MS = 15_000
WINDOW_MAX_MS = 30_000
LEAD_MS = 400
TAIL_MS = 600
# One short sentence before the candidate gives claim extraction its referent ("eso", "ese número").
LEAD_SENTENCE_MAX_MS = 8_000
LEAD_SENTENCE_GAP_MS = 2_500
SENTENCE_GAP_MS = 900
SENTENCE_MAX_WORDS = 60
DUPLICATE_OVERLAP = 0.6
QUEUE_BOOST = 4.0
API_CONCURRENCY = 4

_SENTENCE_END = re.compile(r"[.!?…]['\")»”]*$")


# --- sentences ------------------------------------------------------------------------


@dataclass
class Sentence:
    index: int
    start_ms: int
    end_ms: int
    text: str
    speaker_id: str = "speaker_0"
    words: list[Word] = field(default_factory=list)


def sentences_from_transcript(
    transcript: Transcript, *, gap_ms: int = SENTENCE_GAP_MS, max_words: int = SENTENCE_MAX_WORDS
) -> list[Sentence]:
    """Words of every turn, in time order, cut at sentence punctuation, a pause, a speaker change or `max_words`."""

    words = [
        word.model_copy(update={"speaker_id": word.speaker_id or turn.speaker_id})
        for turn in transcript.turns for word in turn.words if word.text.strip()
    ]
    words.sort(key=lambda word: word.start_ms)
    sentences: list[Sentence] = []
    current: list[Word] = []

    def flush() -> None:
        if current:
            sentences.append(Sentence(
                index=len(sentences), start_ms=current[0].start_ms, end_ms=max(w.end_ms for w in current),
                text=" ".join(w.text.strip() for w in current), speaker_id=current[0].speaker_id or "speaker_0",
                words=list(current),
            ))
            current.clear()

    for word in words:
        if current:
            last = current[-1]
            if (
                word.start_ms - last.end_ms >= gap_ms
                or (word.speaker_id or "") != (current[0].speaker_id or "")
                or len(current) >= max_words
            ):
                flush()
        current.append(word)
        if _SENTENCE_END.search(word.text.strip()):
            flush()
    flush()
    return sentences


# --- rule pass ------------------------------------------------------------------------


def fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


_NUMBER_WORDS = (
    "cero un uno una dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis "
    "diecisiete dieciocho diecinueve veinte veinti veintiun veintiuno veintidos veintitres veinticuatro veinticinco "
    "veintiseis veintisiete veintiocho veintinueve treinta cuarenta cincuenta sesenta setenta ochenta noventa cien "
    "ciento doscientos doscientas trescientos trescientas cuatrocientos cuatrocientas quinientos quinientas "
    "seiscientos seiscientas setecientos setecientas ochocientos ochocientas novecientos novecientas mil millon "
    "millones billon billones"
).split()
_NUMBER_SET = set(_NUMBER_WORDS)
_ARTICLE_NUMBERS = {"un", "uno", "una"}
_DIGIT_FIGURE = re.compile(
    r"(?<![\w])(\d+(?:[.,]\d+)*(?:\s+(?:mil\s+millones|millones|millón|millon|mil|billones|billón))?)\s*(%|por\s*ciento)?",
    re.IGNORECASE,
)
_MAGNITUDES = {"mil", "millon", "millones", "billon", "billones"}
_YEAR = re.compile(r"(?<!\d)(19[3-9]\d|20[0-4]\d)(?!\d|\s*%|\s*por\s*ciento)")
_PERCENT = re.compile(r"%|\bpor\s*ciento\b|\bpuntos? porcentuales?\b")
_MONEY = re.compile(r"\$|\b(?:usd|u\$s|dolares|pesos|euros|millones de|mil millones)\b")
_DATE = re.compile(
    r"\b(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre|"
    r"trimestre|semestre|interanual|anual|mensual|ano pasado|este ano|ultimos? \w+ (?:anos|meses)|"
    r"hace \w+ (?:anos|meses)|desde (?:que|el|la|hace)|cuando asumimos|cuando llegamos|en (?:mi|nuestro) gobierno|"
    r"(?:durante|en) (?:nuestra|mi|esta) (?:gestion|presidencia)|durante (?:nuestro|mi|este) (?:gobierno|mandato))\b"
)
# A claimed scope for a change: whose term or which period ("durante nuestra gestión", "desde que
# asumimos", "en 2025"). It turns "bajó el desempleo" into a claim about a checkable period.
_SCOPE = re.compile(
    r"\b(?:(?:durante|en) (?:nuestra|mi|esta|la) (?:gestion|presidencia|administracion)|"
    r"(?:durante|en) (?:nuestro|mi|este|el) (?:gobierno|mandato)|"
    r"desde que (?:asumimos|asumi|llegamos|llegue|gobernamos|empezamos|estamos)|cuando (?:asumimos|asumi|llegamos|llegue)|"
    r"(?:en|durante) (?:estos|los ultimos) (?:\w+ )?(?:anos|meses)|(?:este|el) ano pasado|este ano|"
    r"(?:en|durante|desde) (?:el )?(?:ano )?(?:19[5-9]\d|20[0-4]\d)|desde diciembre|(?:\w+ )?anos de gestion)\b"
)
# A change stated as a past fact (past or perfect tense). Present tense ("suben los salarios") is
# how doctrine is phrased, so it does not count. "bajo" without its accent is also the preposition
# ("bajo la pobreza"): it counts only after the measure ("el desempleo bajo").
_DIRECTION = re.compile(
    r"^(?:bajo|bajaron|bajamos|subio|subieron|subimos|crecio|crecieron|crecimos|cayo|cayeron|aumento|aumentaron|"
    r"aumentamos|disminuyo|disminuyeron|disminuimos|redujo|redujeron|redujimos|mejoro|mejoraron|mejoramos|empeoro|"
    r"empeoraron|duplico|duplicaron|duplicamos|triplico|triplicaron|triplicamos|perforo|desplomo|recupero|"
    r"recuperaron|recuperamos|bajado|subido|crecido|caido|aumentado|disminuido|reducido|mejorado|empeorado|"
    r"duplicado|triplicado|recuperado)$"
)
# Named measures -> topic label (viewer-facing words, Spanish).
_MEASURES: list[tuple[str, str]] = [
    (r"inflacion|precios?|ipc", "inflación"),
    (r"pobreza|pobres", "pobreza"),
    (r"indigencia", "indigencia"),
    (r"desempleo|desocupacion|desocupados", "desempleo"),
    (r"empleos?|puestos de trabajo|trabajo registrado|trabajadores registrados", "empleo"),
    (r"salarios?|sueldos?|salario real|poder adquisitivo", "salarios"),
    (r"jubilacion(?:es)?|jubilados|haber minimo", "jubilaciones"),
    (r"deuda", "deuda"),
    (r"deficit|superavit|equilibrio fiscal|gasto publico", "cuentas públicas"),
    (r"reservas", "reservas"),
    (r"pbi|producto bruto|crecimiento|recesion|actividad economica", "actividad"),
    (r"exportaciones|importaciones|balanza comercial", "comercio exterior"),
    (r"recaudacion|impuestos?|retenciones", "impuestos"),
    (r"inversion(?:es)?", "inversión"),
    (r"tarifas?|subsidios?", "tarifas"),
    (r"dolar|tipo de cambio|brecha|cepo", "dólar"),
    (r"riesgo pais", "riesgo país"),
    (r"homicidios|delitos?|inseguridad|secuestros", "seguridad"),
    (r"escuelas|educacion|universidad(?:es)?|alumnos", "educación"),
    (r"hospitales|salud|vacunas", "salud"),
    (r"viviendas", "vivienda"),
    (r"rutas|obra publica|kilometros", "obra pública"),
    (r"emision|tasas? de interes|plazo fijo", "política monetaria"),
    (r"consumo|ventas", "consumo"),
    (r"industria|industrial", "industria"),
]
_MEASURE_RES = [(re.compile(rf"\b(?:{pattern})\b"), label) for pattern, label in _MEASURES]
# Measures a change can be claimed about: the topic words plus work itself.
_TREND_MEASURES = [pattern for pattern, _ in _MEASURES] + [r"trabajo|trabajan|ocupacion|ocupados|desocupacion"]
_TREND_MEASURE_RE = re.compile(rf"\b(?:{'|'.join(_TREND_MEASURES)})\b")
TREND_DISTANCE = 6  # words between the measure and the verb
_COMPARATIVE = re.compile(
    r"\b(?:bajo|bajamos|bajaron|subio|subimos|subieron|crecio|crecimos|crecieron|cayo|cayeron|aumento|aumentamos|"
    r"aumentaron|redujo|redujimos|se redujo|disminuyo|duplico|duplicamos|triplico|se duplico|se triplico|mitad|"
    r"doble|triple|mas que|menos que|mayor que|menor que|paso de|pasamos de|veces mas|respecto|comparado|"
    r"frente a|del? \S+ al? \S+)\b"
)
_SUPERLATIVE = re.compile(
    r"\b(?:record|nunca|jamas|historico|historica|por primera vez|el mas|la mas|los mas|las mas|mas bajo|mas baja|"
    r"mas alto|mas alta|el mejor|la mejor|el peor|la peor|ningun|ninguna|el unico|la unica|primer pais)\b"
)
_RESULT = re.compile(
    r"\b(?:logramos|conseguimos|hicimos|construimos|inauguramos|creamos|generamos|recibimos|dejamos|bajamos|"
    r"recuperamos|terminamos|entregamos|duplicamos|sacamos|pagamos|eliminamos|redujimos|aumentamos)\b"
)
_HYPOTHETICAL = re.compile(
    r"\b(?:si fuera|si fuese|si me preguntan|imaginen|imaginemos|supongamos|haria|harian|podria|podriamos|ojala|"
    r"que pasaria|si ganamos|vamos a|seria|serian|habria|habrian|estaria|estarian|tendria|tendrian|tendriamos|"
    r"hubiera|hubieran|hubiese|hubiesen)\b"
    # "si el progreso técnico generara ...": si + an imperfect subjunctive within five words
    r"|\bsi (?:\w+ ){0,4}?(?!para\b|cara\b|clara\b)\w{2,}(?:aran?|ieran?|asen?|iesen?)\b"
)
_CEREMONY = re.compile(
    r"\b(?:gracias|buenas tardes|buenas noches|buenos dias|saludar|saludo|viva|bienvenidos|aplausos|"
    r"querido|queridos|querida|queridas|companeros|companeras)\b"
)
_REPORTED = re.compile(r"\b(?:dicen que|dijo que|como dijo|segun ellos|algunos dicen|les van a decir)\b")
_OPINION = re.compile(r"\b(?:creo que|me parece|siento que|pienso que|estoy convencid[oa])\b")

# Weights of the rule pass. Each signal counts once per sentence, except extra figures.
WEIGHTS: dict[str, float] = {
    "percentage": 3.0,
    "figure": 2.0,
    "extra_figure": 0.5,  # per figure after the first, at most two
    "money": 1.0,
    "date": 1.0,
    "measure": 2.0,
    "comparative": 1.5,
    "superlative": 1.5,
    "result": 1.0,
    "trend": 2.5,  # a named measure next to a past change ("no aumentó el desempleo", "la pobreza bajó")
    "scoped_trend": 2.0,  # ... and a claimed scope ("durante nuestra gestión", "desde que asumimos", "en 2025")
    "question": -3.0,
    "hypothetical": -3.0,
    "ceremony": -2.0,  # only when the sentence has no figure
    "reported": -1.5,
    "opinion": -1.0,
    "short": -1.5,  # fewer than 6 words
}


@dataclass
class RuleScore:
    score: float
    reasons: list[str]
    figures: list[str]
    topics: list[str]
    substantive: bool


def figures_in(text: str) -> list[str]:
    """Figures as said: digit figures ("5,7%", "3.400") and runs of Spanish number words ("cinco coma siete por ciento").

    Years (1930-2049 written alone) are dates, not figures, and are left out.
    """

    found: list[str] = []
    for match in _DIGIT_FIGURE.finditer(text):
        value, percent = match.group(1), match.group(2)
        if not percent and _YEAR.fullmatch(value):
            continue
        found.append(value + ("%" if percent else ""))
    words = re.findall(r"[\wáéíóúüñÁÉÍÓÚÜÑ%]+", text)
    folded = [fold(word) for word in words]
    index = 0
    while index < len(folded):
        if folded[index] not in _NUMBER_SET:
            index += 1
            continue
        begin = index
        while index < len(folded) and (
            folded[index] in _NUMBER_SET
            or (folded[index] in {"y", "coma"} and index + 1 < len(folded) and folded[index + 1] in _NUMBER_SET)
        ):
            index += 1
        run = words[begin:index]
        runs = [fold(word) for word in run]
        if index + 1 < len(folded) and folded[index] == "por" and folded[index + 1] == "ciento":
            run = run + ["por", "ciento"]
            index += 2
        after_digit = begin > 0 and folded[begin - 1][:1].isdigit()
        if len(runs) == 1 and runs[0] in _ARTICLE_NUMBERS and len(run) == 1:
            continue  # "un", "una": an article
        if after_digit and all(word in _MAGNITUDES for word in runs):
            continue  # "3.400 millones": already part of the digit figure
        found.append(" ".join(run))
    return found


_TOKEN = re.compile(r"[\wáéíóúüñÁÉÍÓÚÜÑ]+")


def trend_claim(text: str) -> tuple[str, bool] | None:
    """A named measure within TREND_DISTANCE words of a past change, as ("no aumento ... desempleo", negated)."""

    raw = [token.lower() for token in _TOKEN.findall(text)]
    folded = [fold(token) for token in raw]
    joined, starts, offset = "", [], 0
    for token in folded:
        starts.append(offset)
        joined += token + " "
        offset += len(token) + 1
    measures = [sum(1 for start in starts if start <= m.start()) - 1 for m in _TREND_MEASURE_RE.finditer(joined)]
    if not measures:
        return None
    for index, token in enumerate(folded):
        if not _DIRECTION.match(token):
            continue
        near = [m for m in measures if abs(m - index) <= TREND_DISTANCE]
        if token == "bajo" and raw[index] == "bajo":
            near = [m for m in near if m < index]  # unaccented: only "<measure> bajo", never "bajo la ..."
        if not near:
            continue
        negated = index > 0 and folded[index - 1] in {"no", "nunca", "jamas"} or (
            index > 1 and folded[index - 2] == "no" and folded[index - 1] in {"se", "ha", "han", "hemos", "solo"})
        first, last = min(near[0], index), max(near[0], index)
        return " ".join(raw[first:last + 1]), negated
    return None


def score_sentence(text: str) -> RuleScore:
    """The free rule pass: a score, the reasons, the figures and topics it names. See WEIGHTS."""

    folded = fold(text)
    reasons: list[str] = []
    score = 0.0
    figures = figures_in(text)
    topics: list[str] = []
    for pattern, label in _MEASURE_RES:
        if pattern.search(folded) and label not in topics:
            topics.append(label)

    def add(key: str, reason: str, times: float = 1.0) -> None:
        nonlocal score
        score += WEIGHTS[key] * times
        reasons.append(reason)

    percent = bool(_PERCENT.search(folded))
    if percent:
        add("percentage", "percentage")
    if figures:
        add("figure", f"figure: {', '.join(figures[:3])}")
        if len(figures) > 1:
            add("extra_figure", f"{len(figures)} figures", min(2, len(figures) - 1))
    if _MONEY.search(folded):
        add("money", "money")
    years = _YEAR.findall(text)
    if years or _DATE.search(folded):
        add("date", "date or period" + (f" ({', '.join(years[:2])})" if years else ""))
    if topics:
        add("measure", f"topic: {', '.join(topics[:3])}")
    comparative = _COMPARATIVE.search(folded)
    if comparative:
        add("comparative", f"comparison ({comparative.group(0)})")
    superlative = _SUPERLATIVE.search(folded)
    if superlative:
        add("superlative", f"superlative ({superlative.group(0)})")
    result = _RESULT.search(folded)
    if result:
        add("result", f"claims a result ({result.group(0)})")
    question = text.strip().endswith("?") or text.strip().startswith("¿")
    trend = None if question else trend_claim(text)  # a question claims nothing
    if trend:
        span, negated = trend
        add("trend", f"change in a measure{' (negated)' if negated else ''}: {span}")
        scope = _SCOPE.search(folded)
        if scope:
            add("scoped_trend", f"claimed scope ({scope.group(0)})")
    if question:
        add("question", "question")
    hypothetical = _HYPOTHETICAL.search(folded)
    if hypothetical:
        add("hypothetical", f"hypothetical or promise ({hypothetical.group(0)})")
    if not figures and _CEREMONY.search(folded):
        add("ceremony", "ceremony (thanks, greetings)")
    if _REPORTED.search(folded):
        add("reported", "reported speech")
    if _OPINION.search(folded):
        add("opinion", "opinion")
    if len(text.split()) < 6:
        add("short", "short")
    substantive = bool(figures or percent or topics or superlative or comparative or trend)
    return RuleScore(round(score, 2), reasons, figures, topics, substantive)


# --- output schema --------------------------------------------------------------------


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScoutClaim(_Model):
    quote: str
    standalone_claim: str


class ScoutSource(_Model):
    title: str = ""
    url: str


class ScoutCheck(_Model):
    verdict: str
    confidence: float
    explanation: str
    escalated: bool = False
    sources: list[ScoutSource] = Field(default_factory=list)


class QueueMatch(_Model):
    id: str
    statement: str
    speaker: str = ""
    rating_label: str = ""
    url: str = ""
    overlap: float


class Occurrence(_Model):
    start_ms: int
    end_ms: int
    text: str


class Window(_Model):
    start_ms: int
    end_ms: int
    sentences: int
    note: str = ""


Status = Literal["rules_only", "confirmed", "not_checkable", "rejected", "error"]


class Candidate(_Model):
    id: str
    rank: int = 0
    start_ms: int
    end_ms: int
    text: str
    context_before: str = ""
    score: float
    reasons: list[str] = Field(default_factory=list)
    figures: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    # Non-empty when the sentence still looks language-mixed (factclip.language): read it first.
    language_warning: str = ""
    status: Status = "rules_only"
    status_note: str = ""
    numerical_or_temporal: bool | None = None
    standalone_claim: str = ""
    claims: list[ScoutClaim] = Field(default_factory=list)
    check: ScoutCheck | None = None
    queue_match: QueueMatch | None = None
    duplicates: list[Occurrence] = Field(default_factory=list)
    window: Window
    window_transcript: str = ""
    run_command: str = ""


class ApiSummary(_Model):
    mode: Literal["none", "live"] = "none"
    reason: str = ""
    config: str = ""
    cap: int = DEFAULT_CAP
    check: int = 0
    calls: dict[str, int] = Field(default_factory=dict)
    reused: int = 0


class ScoutFile(_Model):
    format: Literal["factclip-scout@1"] = SCOUT_FORMAT
    video: str
    duration_ms: int
    generated_at: str
    transcript: str
    asr: str
    context: ClipContext = Field(default_factory=ClipContext)
    rules_version: int = RULES_VERSION
    min_score: float = MIN_RULE_SCORE
    sentences: int = 0
    api: ApiSummary = Field(default_factory=ApiSummary)
    candidates: list[Candidate] = Field(default_factory=list)


def load_scout(path: str | Path) -> ScoutFile:
    return ScoutFile.model_validate_json(Path(path).read_text(encoding="utf-8"))


# --- candidates, groups, windows ------------------------------------------------------


def ms_label(ms: int) -> str:
    total = ms // 1000
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    tenth = (ms % 1000) // 100
    return (f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}") + f".{tenth}"


def candidate_id(start_ms: int, taken: set[str]) -> str:
    total = start_ms // 1000
    base = f"c{total // 60}m{total % 60:02d}"
    name, suffix = base, 1
    while name in taken:
        suffix += 1
        name = f"{base}-{suffix}"
    taken.add(name)
    return name


def suggest_window(sentences: list[Sentence], index: int, duration_ms: int, *,
                   min_ms: int = WINDOW_MIN_MS, max_ms: int = WINDOW_MAX_MS) -> Window:
    """Sentence-aligned window around sentence `index`: one short lead sentence when it is close,
    then following sentences until 15 s, preceding ones if still short, never over 30 s."""

    first = last = index
    note = ""
    target = sentences[index]
    if target.end_ms - target.start_ms > max_ms:
        note = "the sentence alone is longer than 30 s; trim it by hand"
    if index > 0:
        before = sentences[index - 1]
        if (before.end_ms - before.start_ms <= LEAD_SENTENCE_MAX_MS and target.start_ms - before.end_ms <= LEAD_SENTENCE_GAP_MS
                and target.end_ms - before.start_ms <= max_ms):
            first = index - 1

    def span(a: int, b: int) -> int:
        return sentences[b].end_ms - sentences[a].start_ms

    while span(first, last) < min_ms and last + 1 < len(sentences) and span(first, last + 1) <= max_ms:
        last += 1
    while span(first, last) < min_ms and first > 0 and span(first - 1, last) <= max_ms:
        first -= 1
    lower = sentences[first - 1].end_ms if first > 0 else 0
    upper = sentences[last + 1].start_ms if last + 1 < len(sentences) else max(duration_ms, sentences[last].end_ms)
    start = max(lower, sentences[first].start_ms - LEAD_MS, 0)
    end = min(upper, sentences[last].end_ms + TAIL_MS)
    start, end = start // 100 * 100, -(-end // 100) * 100
    if end - start < min_ms and not note:
        note = "shorter than 15 s: the speech around it is too short or too far apart"
    return Window(start_ms=start, end_ms=end, sentences=last - first + 1, note=note)


def window_transcript(transcript: Transcript, window: Window, *, source: str, speaker: str = "") -> Transcript:
    """The words inside the window, times shifted so the window starts at 0 (what `--start` trims to)."""

    words = [
        word.model_copy(update={
            "start_ms": max(0, word.start_ms - window.start_ms),
            "end_ms": max(0, min(word.end_ms, window.end_ms) - window.start_ms),
            "speaker_id": word.speaker_id or turn.speaker_id,
        })
        for turn in transcript.turns for word in turn.words
        if word.start_ms >= window.start_ms and word.end_ms <= window.end_ms + 200 and word.text.strip()
    ]
    turns = words_to_turns(sorted(words, key=lambda word: word.start_ms))
    speakers = {turn.speaker_id: (speaker if turn.speaker_id == "speaker_0" else transcript.speakers.get(turn.speaker_id, ""))
                for turn in turns}
    return Transcript(language=transcript.language, duration_ms=window.end_ms - window.start_ms,
                      source=source, speakers=speakers, turns=turns)


def similar(a: str, b: str) -> float:
    return max(overlap(a, b), overlap(b, a))


def group_duplicates(candidates: list[Candidate]) -> list[Candidate]:
    """Best-scored first; a later candidate that says the same thing becomes a duplicate of it."""

    kept: list[Candidate] = []
    for candidate in sorted(candidates, key=lambda c: (-c.score, c.start_ms)):
        twin = None
        for other in kept:
            same_figures = bool(candidate.figures) and set(candidate.figures) == set(other.figures)
            score = similar(candidate.text, other.text)
            if score >= DUPLICATE_OVERLAP or (same_figures and score >= 0.4):
                twin = other
                break
        if twin is None:
            kept.append(candidate)
        else:
            twin.duplicates.append(Occurrence(start_ms=candidate.start_ms, end_ms=candidate.end_ms, text=candidate.text))
    return kept


def _surname(name: str) -> str:
    parts = fold(name).split()
    return parts[-1] if parts else ""


def match_queue(candidates: list[Candidate], queue_items: list[Any], speaker: str = "") -> int:
    """Mutates candidates: `queue_match` for the best Chequeado item over MATCH_THRESHOLD. Returns the matches.

    When both the scout speaker and the item's speaker are known, their surnames must agree.
    """

    count = 0
    for candidate in candidates:
        best, best_item = 0.0, None
        for item in queue_items:
            if getattr(item, "origin", "chequeado") != "chequeado" or not item.statement:
                continue
            if speaker and item.speaker and _surname(speaker) and _surname(speaker) not in fold(item.speaker):
                continue
            score = overlap(item.statement, candidate.text)
            if score > best:
                best, best_item = score, item
        if best_item is not None and best >= MATCH_THRESHOLD:
            candidate.queue_match = QueueMatch(
                id=best_item.id, statement=best_item.statement, speaker=best_item.speaker,
                rating_label=best_item.rating_label, url=best_item.article_url, overlap=round(best, 2),
            )
            candidate.reasons.append(f"matches Chequeado check {best_item.id} ({best:.0%} overlap)")
            count += 1
    return count


def rule_candidates(sentences: list[Sentence], *, min_score: float = MIN_RULE_SCORE) -> list[tuple[Sentence, RuleScore]]:
    found = []
    for sentence in sentences:
        rules = score_sentence(sentence.text)
        if rules.substantive and rules.score >= min_score:
            found.append((sentence, rules))
    return found


# --- transcript cache -----------------------------------------------------------------


def scout_dir(video: Path) -> Path:
    return video.with_name(f"{video.stem}-scout")


def file_signature(path: Path) -> dict[str, Any]:
    stat = path.stat()
    return {"path": str(path.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


async def cached_transcript(video: Path, workdir: Path, settings: Any, asr: str, *, refresh: bool = False,
                            transcriber: Any = None, log=print) -> tuple[Transcript, str, bool]:
    """(transcript, asr description, from cache). Transcribes the whole file once; reruns read the cache."""

    from live_factcheck.providers.local_asr import describe_file_asr, file_transcriber_for

    from factclip.media import extract_audio

    path, meta_path = workdir / "transcript.json", workdir / "transcript.meta.json"
    signature = file_signature(video)
    described = describe_file_asr(settings, asr)
    if path.exists() and meta_path.exists() and not refresh:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("source") != signature:
            log("the video changed since the cached transcript; transcribing again")
        elif str(meta.get("asr", "")) != described:
            log(f"the cached transcript was made with {meta.get('asr') or 'another engine'}; transcribing again with {described}")
        else:
            return load_transcript(path), str(meta.get("asr", "")), True
    log(f"transcribing the whole file with {described} (once; cached in {path})")
    started = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory(prefix="factclip-scout-") as tmp:
        audio = extract_audio(video, Path(tmp) / "audio.wav")
        engine = transcriber or file_transcriber_for(settings, asr)
        batch = await engine.transcribe(audio)
    transcript = transcript_from_batch(batch, source=str(video), language=settings.elevenlabs_language or "es")
    seconds = (datetime.now(timezone.utc) - started).total_seconds()
    workdir.mkdir(parents=True, exist_ok=True)
    save_transcript(transcript, path)
    meta_path.write_text(pretty_json({"source": signature, "asr": described, "seconds": round(seconds, 1),
                                      "created_at": started.replace(microsecond=0).isoformat()}) + "\n", encoding="utf-8")
    log(f"transcribed in {seconds:.1f} s")
    return transcript, described, False


# --- API pass -------------------------------------------------------------------------


@dataclass
class ApiPlan:
    triage: int
    extract: int
    check: int
    lines: list[str]

    @property
    def total_max(self) -> int:
        return self.triage + self.extract + self.check * 4


def api_config(settings: Any) -> str:
    """What decides the API answers; cached answers are reused only under the same configuration."""

    return (f"triage={settings.triage_provider}/{getattr(settings, 'decider_model', '')}; "
            f"chat={settings.chat_provider}/{settings.rewrite_model or 'passthrough'}")


def plan_api(settings: Any, candidates: int, cap: int, check: int, reused: int = 0) -> ApiPlan:
    sent = max(0, min(cap, candidates) - reused)
    extract_model = settings.rewrite_model.strip()
    extract = sent if extract_model else 0
    check = min(check, MAX_CHECK)
    lines = [
        f"up to {sent} triage call(s) ({settings.triage_provider}), one per candidate"
        + (f"; {reused} answer(s) reused from the last run" if reused else ""),
        (f"up to {extract} claim-extraction call(s) ({settings.chat_provider} {extract_model}), only for candidates triage confirms"
         if extract_model else "claim extraction: no REWRITE_MODEL set, the sentence is kept as the claim (no call)"),
    ]
    if check:
        lines.append(f"--check {check}: up to {check} fact check(s), each 1-2 searches + 1 evidence judgment + 1 escalation "
                     f"(up to {check * 4} calls)")
    return ApiPlan(triage=sent, extract=extract, check=check, lines=lines)


async def confirm_candidates(candidates: list[Candidate], *, services: Any, speaker: str, context: Any,
                             check: int = 0, concurrency: int = API_CONCURRENCY) -> dict[str, int]:
    """Mutates candidates: triage, then claim extraction for the checkable ones, then optional checks.

    Returns the number of calls made per lane. A lane failure marks that candidate `error`
    and the others carry on.
    """

    from live_factcheck.pipeline import select_claims
    from live_factcheck.providers.base import (
        EscalationRequest, FactCheckRequest, ProviderNotConfigured, ProviderUnavailable, RewriteRequest, TriageRequest,
    )
    from live_factcheck.providers.factory import PassthroughRewriter

    calls = {"triage": 0, "extract": 0, "check": 0}
    gate = asyncio.Semaphore(max(1, concurrency))
    errors = (ProviderUnavailable, ProviderNotConfigured, TimeoutError)
    decisions: dict[str, Any] = {}

    async def one(candidate: Candidate) -> None:
        window = f"{candidate.context_before} {candidate.text}".strip()
        async with gate:
            try:
                calls["triage"] += 1
                decision = await services.triage.triage(TriageRequest(
                    utterance_id=candidate.id, speaker_id="speaker_0", speaker_label=speaker or "speaker_0",
                    text=candidate.text, window_text=window,
                ))
                decisions[candidate.id] = decision
                candidate.numerical_or_temporal = decision.numerical_or_temporal
                if decision.noise:
                    candidate.status, candidate.status_note = "rejected", f"noise gate: {decision.noise_reason}"
                    return
                if decision.is_question:
                    candidate.status, candidate.status_note = "rejected", "triage: a question"
                    return
                if not decision.contains_verifiable_claim:
                    candidate.status, candidate.status_note = "not_checkable", "triage: no verifiable claim"
                    return
                items = []
                if not isinstance(services.rewriter, PassthroughRewriter):
                    calls["extract"] += 1
                    items = await services.rewriter.extract(RewriteRequest(
                        utterance_id=candidate.id, text=candidate.text, window_text=window, max_claims=2, context=context,
                    ))
                claims = select_claims(items, candidate.text, claim_span=decision.claim_span, max_claims=2)
                candidate.claims = [ScoutClaim(quote=c.quote, standalone_claim=c.standalone_claim) for c in claims]
                candidate.standalone_claim = claims[0].standalone_claim if claims else candidate.text
                candidate.status = "confirmed"
                candidate.status_note = "triage: verifiable claim" + ("" if items else "; no extraction model, the sentence stands as the claim")
            except errors as exc:
                candidate.status, candidate.status_note = "error", str(exc)[:200]

    await asyncio.gather(*(one(candidate) for candidate in candidates))
    confirmed = [c for c in candidates if c.status == "confirmed"][: min(check, MAX_CHECK)]

    async def verify(candidate: Candidate) -> None:
        decision = decisions.get(candidate.id)
        numeric = bool(decision.numerical_or_temporal) if decision is not None else True
        async with gate:
            try:
                calls["check"] += 1
                fast = await services.factchecker.check(FactCheckRequest(
                    utterance_id=candidate.id, claim=candidate.standalone_claim, numerical_or_temporal=numeric, context=context,
                ))
                final = await services.escalator.escalate(EscalationRequest(
                    utterance_id=candidate.id, claim=candidate.standalone_claim, fast=fast,
                    numerical_or_temporal=numeric, context=context,
                ))
                candidate.check = ScoutCheck(
                    verdict=final.verdict, confidence=round(final.confidence, 3), explanation=final.explanation,
                    escalated=True, sources=[ScoutSource(title=s.title, url=s.url) for s in (final.sources or fast.sources)],
                )
            except errors as exc:
                candidate.status_note += f"; check failed: {str(exc)[:160]}"

    await asyncio.gather(*(verify(candidate) for candidate in confirmed))
    return calls


# --- run command, ranking, writing ----------------------------------------------------


CONTEXT_FLAGS = (
    ("speaker", "--speaker"), ("speaker_short", "--speaker-short"), ("speaker_role", "--speaker-role"),
    ("date", "--date"), ("event", "--event"), ("country", "--country"), ("term_start", "--term-start"),
    ("note", "--context"),
)


def seconds_arg(ms: int) -> str:
    return f"{ms / 1000:.1f}"


def run_command(video: Path, candidate: Candidate, context: ClipContext, transcript_path: Path | None,
                *, program: str = "factclip") -> str:
    parts = [program, "run", str(video.resolve()),
             "--start", seconds_arg(candidate.window.start_ms), "--end", seconds_arg(candidate.window.end_ms),
             "--workdir", str(video.resolve().with_name(f"{video.stem}-factclip-{candidate.id}"))]
    if transcript_path is not None:
        parts += ["--transcript", str(transcript_path.resolve())]
    for name, flag in CONTEXT_FLAGS:
        value = getattr(context, name, "")
        if value and value.strip():
            parts += [flag, value]
    return shlex.join(parts)


_STATUS_ORDER = {"confirmed": 0, "rules_only": 1, "error": 1, "not_checkable": 2, "rejected": 3}


def rank(candidates: list[Candidate]) -> list[Candidate]:
    def key(c: Candidate) -> tuple:
        boost = QUEUE_BOOST if c.queue_match else 0.0
        return (_STATUS_ORDER.get(c.status, 1), -(c.score + boost), c.start_ms)

    ordered = sorted(candidates, key=key)
    for position, candidate in enumerate(ordered, start=1):
        candidate.rank = position
    return ordered


def write_markdown(scout: ScoutFile, path: Path) -> None:
    lines = [
        f"# Scout: {Path(scout.video).name}",
        "",
        f"{ms_label(scout.duration_ms)} of speech, {scout.sentences} sentences, {len(scout.candidates)} candidates. "
        f"Transcript: {scout.asr}. API: {scout.api.mode}"
        + (f" ({scout.api.reason})" if scout.api.reason else "")
        + (f", calls {', '.join(f'{k} {v}' for k, v in scout.api.calls.items() if v)}" if any(scout.api.calls.values()) else "")
        + ".",
        "",
        "Status: **confirmed** = triage found a verifiable claim; **rules_only** = not sent to the API; "
        "not_checkable / rejected = triage said no (kept for reference). Times are in the source file.",
        "",
    ]
    mixed = [c.id for c in scout.candidates if c.language_warning]
    if mixed:
        lines += [f"**⚠ {len(mixed)} candidate(s) look language-mixed** (the transcript may have drifted out of "
                  f"Spanish; listen before running them): {', '.join(mixed)}.", ""]
    for c in scout.candidates:
        head = f"## {c.rank}. [{c.id}] {ms_label(c.start_ms)}–{ms_label(c.end_ms)} · score {c.score:g} · {c.status}"
        if c.queue_match:
            head += f" · Chequeado: {c.queue_match.rating_label or 'checked'}"
        lines += [head, "", f"> «{c.text}»", ""]
        if c.language_warning:
            lines.append(f"- **⚠ Language:** {c.language_warning}")
        if c.standalone_claim and c.standalone_claim != c.text:
            lines.append(f"- **Claim:** {c.standalone_claim}")
        lines.append(f"- **Why:** {'; '.join(c.reasons) or 'n/a'}")
        if c.status_note:
            lines.append(f"- **API:** {c.status_note}")
        if c.check:
            lines.append(f"- **Preliminary check:** {c.check.verdict} ({c.check.confidence:.2f}): {c.check.explanation}")
            for source in c.check.sources[:3]:
                lines.append(f"  - {source.title or source.url}: {source.url}")
        if c.queue_match:
            m = c.queue_match
            lines.append(f"- **Chequeado ({m.id}, {m.overlap:.0%} overlap):** «{m.statement}» {m.url}")
        w = c.window
        lines.append(f"- **Clip window:** {ms_label(w.start_ms)}–{ms_label(w.end_ms)} ({(w.end_ms - w.start_ms) / 1000:.1f} s, "
                     f"{w.sentences} sentence(s))" + (f" ⚠ {w.note}" if w.note else ""))
        for dup in c.duplicates:
            lines.append(f"- **Also said at** {ms_label(dup.start_ms)}: «{dup.text}»")
        lines += ["", "```bash", c.run_command, "```", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def save_scout(scout: ScoutFile, workdir: Path) -> tuple[Path, Path]:
    workdir.mkdir(parents=True, exist_ok=True)
    json_path, md_path = workdir / "candidates.json", workdir / "candidates.md"
    json_path.write_text(pretty_json(scout.model_dump(mode="json")) + "\n", encoding="utf-8")
    write_markdown(scout, md_path)
    return json_path, md_path


# --- orchestration --------------------------------------------------------------------


@dataclass
class ScoutOptions:
    cap: int = DEFAULT_CAP
    check: int = 0
    api: bool = True
    dry_run: bool = False
    min_score: float = MIN_RULE_SCORE
    queue_path: str = ""
    program: str = "factclip"
    limit: int = 0  # 0: keep every candidate in the files


def build_candidates(transcript: Transcript, sentences: list[Sentence], *, video: Path, workdir: Path,
                     duration_ms: int, context: ClipContext, min_score: float) -> list[Candidate]:
    taken: set[str] = set()
    candidates = []
    for sentence, rules in rule_candidates(sentences, min_score=min_score):
        before = " ".join(s.text for s in sentences[max(0, sentence.index - 2): sentence.index])
        candidates.append(Candidate(
            id=candidate_id(sentence.start_ms, taken), start_ms=sentence.start_ms, end_ms=sentence.end_ms,
            text=sentence.text, context_before=before, score=rules.score, reasons=rules.reasons,
            figures=rules.figures, topics=rules.topics, language_warning=language_warning(sentence.text),
            window=suggest_window(sentences, sentence.index, duration_ms),
        ))
    return candidates


def finish_windows(candidates: list[Candidate], transcript: Transcript, *, video: Path, workdir: Path,
                   context: ClipContext, program: str, write: bool = True) -> None:
    windows = workdir / "windows"
    if write:
        windows.mkdir(parents=True, exist_ok=True)
    for candidate in candidates:
        path = windows / f"{candidate.id}.transcript.json"
        part = window_transcript(
            transcript, candidate.window,
            source=f"{video.name} {seconds_arg(candidate.window.start_ms)}-{seconds_arg(candidate.window.end_ms)} s (factclip scout)",
            speaker=context.speaker,
        )
        if part.turns:
            if write:
                save_transcript(part, path)
            candidate.window_transcript = str(path.resolve())
        candidate.run_command = run_command(video, candidate, context, path if part.turns else None, program=program)


def reuse_api(candidates: list[Candidate], previous: ScoutFile | None, config: str) -> int:
    """Copy API answers from the last run for the same sentence under the same configuration."""

    if previous is None or previous.api.mode != "live" or previous.api.config != config:
        return 0
    known = {(c.start_ms, c.text): c for c in previous.candidates if c.status in {"confirmed", "not_checkable", "rejected"}}
    reused = 0
    for candidate in candidates:
        old = known.get((candidate.start_ms, candidate.text))
        if old is None:
            continue
        candidate.status, candidate.status_note = old.status, old.status_note + " (cached)"
        candidate.standalone_claim, candidate.claims = old.standalone_claim, old.claims
        candidate.numerical_or_temporal, candidate.check = old.numerical_or_temporal, old.check
        reused += 1
    return reused


def queue_item_id(video: Path, candidate: Candidate) -> str:
    digest = hashlib.sha1(f"{video.resolve()}|{candidate.start_ms}".encode()).hexdigest()[:8]
    return f"sct-{digest}"


def add_to_queue(scout: ScoutFile, ids: list[str], queue_path: str | Path, *, status: str = "clip_saved") -> list[str]:
    """Add chosen candidates to the queue. A candidate that matches a Chequeado item fills that item
    (clip, start, end) instead of creating a new one. Returns one line per change."""

    from factclip.discover import write_markdown as write_queue_markdown
    from factclip.queue import STATUS_ORDER, QueueItem, ScoutRef, load_queue, now_iso, save_queue

    queue_path = Path(queue_path)
    queue = load_queue(queue_path)
    by_id = {c.id: c for c in scout.candidates}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise KeyError(f"no candidate {', '.join(missing)} in this scout run; see candidates.md for the ids")
    video = Path(scout.video)
    stamp = now_iso()
    done: list[str] = []
    for cid in ids:
        c = by_id[cid]
        ref = ScoutRef(
            candidates=str((scout_dir(video) / "candidates.json").resolve()), candidate_id=c.id,
            claim=c.standalone_claim, score=c.score, transcript=c.window_transcript, run_command=c.run_command,
            context={k: v for k, v in scout.context.model_dump().items() if isinstance(v, str) and v.strip()},
        )
        start, end = seconds_arg(c.window.start_ms), seconds_arg(c.window.end_ms)
        known = {item.id: item for item in queue.items}
        if c.queue_match and c.queue_match.id in known:
            item = known[c.queue_match.id]
            item.clip_path, item.start, item.end, item.scout = str(video.resolve()), start, end, ref
            if STATUS_ORDER.index(status) > STATUS_ORDER.index(item.status):
                item.status = status  # type: ignore[assignment]
            note = f"scouted at {ms_label(c.start_ms)} in {video.name}"
            item.notes = f"{item.notes} {note}".strip() if note not in item.notes else item.notes
            item.updated_at = stamp
            done.append(f"{c.id} -> {item.id} (Chequeado item: clip {start}-{end} s, status {item.status})")
            continue
        qid = queue_item_id(video, c)
        item = known.get(qid) or QueueItem(id=qid, article_url="", article_title="", first_seen=stamp)
        context = scout.context
        item = item.model_copy(update={
            "origin": "scout", "status": status, "check_type": "scout", "statement": c.text,
            "speaker": context.speaker, "context": context.event, "said_on": context.date,
            "topics": c.topics, "score": int(round(c.score * 10)), "score_reasons": c.reasons,
            "clip_path": str(video.resolve()), "start": start, "end": end, "scout": ref, "updated_at": stamp,
        })
        if qid in known:
            queue.items[[i.id for i in queue.items].index(qid)] = item
        else:
            queue.items.append(item)
        done.append(f"{c.id} -> {qid} (scouted item, status {status})")
    queue.updated_at = stamp
    save_queue(queue, queue_path)
    write_queue_markdown(queue, queue_path.with_suffix(".md"))
    return done


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ScoutStopped(Exception):
    """A dry run stopped before something that would cost money."""


async def run_scout(
    video: Path,
    *,
    settings: Any,
    context: ClipContext,
    options: ScoutOptions,
    asr: str = "local",
    workdir: Path | None = None,
    transcript: Transcript | None = None,
    transcript_label: str = "",
    refresh: bool = False,
    services: Any = None,
    transcriber: Any = None,
    log=print,
) -> ScoutFile:
    """Transcribe (or read the cache), rule pass, optional capped API pass, windows, files.

    `services` (triage, rewriter, factchecker, escalator) is built from the settings when the
    API pass runs and none is given; tests pass fakes. Raises ScoutStopped on a dry run that
    would need paid speech-to-text.
    """

    from factclip.media import MediaError, probe, probe_audio

    workdir = workdir or scout_dir(video)
    try:
        duration_ms = probe(video).duration_ms
    except MediaError:
        duration_ms = probe_audio(video).duration_ms
    if transcript is not None:
        asr_used = f"transcript file ({transcript_label or transcript.source or 'given'})"
    else:
        cached = (workdir / "transcript.json").exists() and (workdir / "transcript.meta.json").exists()
        if options.dry_run and asr != "local" and not cached:
            raise ScoutStopped(
                f"dry run: transcribing {ms_label(duration_ms)} with ElevenLabs batch is paid; "
                "run without --dry-run to do it, or use --asr local (free)"
            )
        transcript, asr_used, from_cache = await cached_transcript(
            video, workdir, settings, asr, refresh=refresh, transcriber=transcriber, log=log)
        if from_cache:
            log(f"using the cached transcript {workdir / 'transcript.json'} ({asr_used}); --retranscribe redoes it")
    sentences = sentences_from_transcript(transcript)
    candidates = build_candidates(transcript, sentences, video=video, workdir=workdir, duration_ms=duration_ms,
                                  context=context, min_score=options.min_score)
    found = len(candidates)
    candidates = group_duplicates(candidates)
    log(f"rule pass: {len(sentences)} sentences, {found} over the score floor {options.min_score:g}, "
        f"{len(candidates)} after grouping repeats")
    if options.queue_path and Path(options.queue_path).exists():
        from factclip.queue import load_queue

        matched = match_queue(candidates, load_queue(options.queue_path).items, context.speaker)
        log(f"queue: {matched} candidate(s) match a Chequeado check in {options.queue_path}")
    candidates = rank(candidates)

    summary = ApiSummary(cap=options.cap, check=min(options.check, MAX_CHECK))
    if not options.api:
        summary.reason = "--no-api: rules only"
    elif getattr(settings, "triage_provider", "mock") == "mock" and services is None:
        summary.reason = "TRIAGE_PROVIDER=mock: no live lanes configured, rules only"
    else:
        config = api_config(settings)
        previous = None
        if (workdir / "candidates.json").exists():
            try:
                previous = load_scout(workdir / "candidates.json")
            except ValueError:
                previous = None
        top = candidates[: max(0, options.cap)]
        reused = reuse_api(top, previous, config)
        plan = plan_api(settings, len(candidates), options.cap, options.check, reused)
        log("API plan (before any call):")
        for line in plan.lines:
            log(f"  - {line}")
        log(f"  at most {plan.total_max} call(s) in all")
        summary.config, summary.reused = config, reused
        if options.dry_run:
            summary.reason = "--dry-run: no call made"
        else:
            if services is None:
                from live_factcheck.providers.factory import build_live_lanes
                from live_factcheck.session import services_from_lanes

                services = services_from_lanes(build_live_lanes(settings))
            fresh = [c for c in top if c.status == "rules_only"]
            summary.mode = "live"
            summary.calls = await confirm_candidates(
                fresh, services=services, speaker=context.speaker, context=context.statement_context(),
                check=options.check,
            )
            log("API calls made: " + ", ".join(f"{k} {v}" for k, v in summary.calls.items()))
        candidates = rank(candidates)

    dry = summary.reason == "--dry-run: no call made"
    finish_windows(candidates, transcript, video=video, workdir=workdir, context=context, program=options.program,
                   write=not dry)
    scout = ScoutFile(
        video=str(video.resolve()), duration_ms=duration_ms, generated_at=now_iso(),
        transcript=str((workdir / "transcript.json").resolve()) if transcript_label == "" else transcript_label,
        asr=asr_used, context=context, min_score=options.min_score, sentences=len(sentences), api=summary,
        candidates=candidates if not options.limit else candidates[: options.limit],
    )
    if dry:
        return scout  # a dry run writes nothing, so the last real run stays the cache
    save_scout(scout, workdir)
    return scout
