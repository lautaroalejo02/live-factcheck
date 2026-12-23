"""Which comparison a card's fact shows, and the (value, period) pairs a before/after may use.

A real run kept losing the before/after comparison: the model filled the said-versus-data
variant for a claim with no spoken figure ("compare.said 0 is not a figure in the quote"),
wrote periods the checker could not read ("4º trim. 2023"), and the evidence disagreed
between snippets about when the 5,7 % was measured. This module takes those decisions out
of the model's hands:

- `fact_variant`: by rule, before any model call. A spoken figure in the quote means
  said versus data (`compare`); a claim about a change or the absence of one ("no aumentó",
  "bajó", "se duplicó") without one means before/after; anything else is a single fact.
- `extract_candidates`: every (value, unit, period) pair written in the card's evidence,
  read by rule from each snippet: a number next to a period expression in the same
  sentence (quarters in their many spellings, months, semesters, years). Periods are
  compared on their normalized value (`Period`), shown in one display form
  (`display_period`). The model may only pick among these candidates and name the measure.
- Conflicts: one value given different periods by different snippets is not guessed at.
  The pair from a snippet on the primary source's domain wins, then the pair stated by the
  most snippets; the alternatives go to review and the before/after needs confirmation.
- `resolve_pair`: the baseline suits the claim. For a claim about the speaker's term
  ("durante nuestra gestión") with a known term start, the before value is the last period
  that starts at or before the term start; the after value has to end by the statement
  date. When no valid pair exists the card keeps its single fact and says why.
- `missing_period`: what a targeted search on the primary source's domain should look for
  when the evidence lacks one of the two values (analyze only; render never searches).

Nothing here writes a number or a period that is not in the evidence.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from live_factcheck.providers.primary_source import Period, fold, institution_named, period_matches
from live_factcheck.providers.source_priority import host_matches, host_of
from live_factcheck.statement_context import SPANISH_MONTHS, parse_statement_date

from factclip.cards import BeforeAfter, Card, ClipContext, Point, source_name
from factclip.period import term_start_date

Variant = Literal["said_vs_data", "before_after", "single"]

# ---------------------------------------------------------------- the variant

# A change, or its absence: "aumentó", "no aumentó", "bajó", "creció", "se duplicó", "cayó".
_CHANGE = re.compile(
    r"\b(?:aument\w*|sub(?:io|ieron|e|en|ido|iendo)|baj(?:o|aron|a|an|ado|ando)|crec\w*|cay(?:o|eron|endo)|cae|caen|"
    r"duplic\w*|triplic\w*|multiplic\w*|reduj\w*|reduc\w*|disminu\w*|increment\w*|descend\w*|ascend\w*|"
    r"empeor\w*|mejor(?:o|aron|ado)|retroced\w*|se mantuvo|se mantiene|se estanc\w*|bajamos|subimos|bajaron|"
    r"perforo|se dispar\w*|se desplom\w*)\b"
)
# A figure the speaker said: digits that are not a year, or a number word with a unit after it.
_DIGITS = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)*")
_SPOKEN_UNIT = re.compile(r"\b(?:por ciento|puntos?|mil|millones|veces)\b")


def spoken_figure(quote: str) -> str | None:
    """The first figure the speaker said for a measure, or None. Years and a lone article are not figures."""

    from factclip.videocopy import spoken_numbers  # the number-word reader lives with the copy checks

    folded = fold(quote)
    for match in _DIGITS.finditer(folded):
        token = match.group(0)
        if re.fullmatch(r"(?:19|20)\d\d", token):
            continue
        return token
    for written, _value in spoken_numbers(quote):
        at = folded.find(fold(written))
        if at >= 0 and _SPOKEN_UNIT.match(folded[at + len(fold(written)):].lstrip()):
            return written
    return None


def fact_variant(card: Card) -> Variant:
    """Said versus data when the quote has a spoken figure; before/after when it claims a change
    (or that something did not change) without one; otherwise a single fact."""

    if spoken_figure(card.quote) is not None:
        return "said_vs_data"
    if _CHANGE.search(fold(f"{card.quote} {card.claim}")):
        return "before_after"
    return "single"


# ---------------------------------------------------------------- periods

_ORDINAL_DISPLAY = {1: "1.er", 2: "2.º", 3: "3.er", 4: "4.º"}
_ORDINAL_WORDS = {1: "primer", 2: "segundo", 3: "tercer", 4: "cuarto"}
_MONTH_NAMES = {number: name for name, number in SPANISH_MONTHS.items()}


def display_period(period: Period) -> str:
    """The one display form: `3.er trim. 2023`, `2.º sem. 2024`, `diciembre 2023`, `2024`."""

    if period.quarter:
        return f"{_ORDINAL_DISPLAY[period.quarter]} trim. {period.year}"
    if period.semester:
        return f"{_ORDINAL_DISPLAY[period.semester]} sem. {period.year}"
    if period.month:
        return f"{_MONTH_NAMES[period.month]} {period.year}"
    return str(period.year)


def long_period(period: Period) -> str:
    """For a search query: `cuarto trimestre de 2023`, `diciembre de 2023`."""

    if period.quarter:
        return f"{_ORDINAL_WORDS[period.quarter]} trimestre de {period.year}"
    if period.semester:
        return f"{_ORDINAL_WORDS[period.semester]} semestre de {period.year}"
    if period.month:
        return f"{_MONTH_NAMES[period.month]} de {period.year}"
    return str(period.year)


def bounds(period: Period) -> tuple[date, date]:
    """First and last day of a period."""

    if period.quarter:
        first, last = 3 * period.quarter - 2, 3 * period.quarter
    elif period.semester:
        first, last = 6 * period.semester - 5, 6 * period.semester
    elif period.month:
        first = last = period.month
    else:
        first, last = 1, 12
    return date(period.year, first, 1), date(period.year, last, calendar.monthrange(period.year, last)[1])


def contains(outer: Period, inner: Period) -> bool:
    (a, b), (c, d) = bounds(outer), bounds(inner)
    return a <= c and d <= b and outer != inner


def same_kind(period: Period, year: int) -> Period:
    """`period`'s quarter, semester or month in another year ("y el de 2025" after "tercer trimestre de 2023")."""

    return Period(year, quarter=period.quarter, month=period.month, semester=period.semester)


def containing(day: date, kind: Period) -> Period:
    """The period of `kind`'s granularity that contains `day`."""

    if kind.quarter:
        return Period(day.year, quarter=(day.month - 1) // 3 + 1)
    if kind.semester:
        return Period(day.year, semester=1 if day.month <= 6 else 2)
    if kind.month:
        return Period(day.year, month=day.month)
    return Period(day.year)


# ---------------------------------------------------------------- measures

# Indicator words, longest first so "tasa de actividad" wins over "actividad". Matched folded.
MEASURES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("desocupacion", ("tasa de desocupacion", "tasa de desempleo", "desocupacion", "desempleo", "desocupados", "desempleados")),
    ("pbi", ("actividad economica", "producto bruto", "pbi", "emae")),
    ("actividad", ("tasa de actividad",)),
    ("empleo", ("tasa de empleo", "empleo registrado", "empleo")),
    ("inflacion", ("inflacion", "precios al consumidor", "ipc")),
    ("pobreza", ("pobreza", "pobres")),
    ("indigencia", ("indigencia", "indigentes")),
    ("salario", ("salario real", "salarios", "salario")),
    ("exportaciones", ("exportaciones",)),
    ("importaciones", ("importaciones",)),
    ("reservas", ("reservas",)),
    ("deuda", ("deuda publica", "deuda")),
    ("informalidad", ("informalidad", "trabajo no registrado")),
)
MEASURE_LABELS = {
    "desocupacion": "el desempleo", "pbi": "la actividad", "actividad": "la tasa de actividad", "empleo": "el empleo",
    "inflacion": "la inflación", "pobreza": "la pobreza", "indigencia": "la indigencia", "salario": "el salario",
    "exportaciones": "las exportaciones", "importaciones": "las importaciones", "reservas": "las reservas",
    "deuda": "la deuda", "informalidad": "la informalidad",
}
MEASURE_QUERIES = {
    "desocupacion": "tasa de desocupación", "pbi": "actividad económica", "actividad": "tasa de actividad",
    "empleo": "tasa de empleo", "inflacion": "inflación", "pobreza": "pobreza", "indigencia": "indigencia",
    "salario": "salario real", "exportaciones": "exportaciones", "importaciones": "importaciones", "reservas": "reservas",
    "deuda": "deuda pública", "informalidad": "informalidad laboral",
}


def _measure_spans(folded: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    taken: list[tuple[int, int]] = []
    aliases = sorted(((alias, key) for key, names in MEASURES for alias in names), key=lambda item: -len(item[0]))
    for alias, key in aliases:
        for match in re.finditer(rf"(?<![\w]){re.escape(alias)}(?![\w])", folded):
            if any(a < match.end() and match.start() < b for a, b in taken):
                continue
            taken.append((match.start(), match.end()))
            spans.append((match.start(), match.end(), key))
    return sorted(spans)


def measure_of(text: str) -> str:
    """The first indicator `text` names ("desocupacion"), or ""."""

    spans = _measure_spans(fold(text))
    return spans[0][2] if spans else ""


def claim_measure(card: Card) -> str:
    return measure_of(card.quote) or measure_of(card.claim)


# ---------------------------------------------------------------- snippets and candidates


@dataclass(frozen=True)
class Snippet:
    n: int  # the evidence number ([n]); 0 for the explanation
    text: str
    url: str = ""
    origin: str = "verdict"  # verdict | followup | explanation


@dataclass
class Candidate:
    id: str
    value: float
    unit: str  # "%", "millones", "mil" or ""
    period: Period
    measure: str  # a MEASURES key, or "" when the sentence names none
    written: str  # the number as the evidence wrote it ("5,7")
    snippets: list[int] = field(default_factory=list)
    primary: bool = False  # stated by a snippet on the primary source's domain

    @property
    def sources(self) -> int:
        """How many evidence snippets state this pair (the explanation is not a source)."""

        return len([n for n in self.snippets if n > 0])

    def describe(self) -> str:
        where = ", ".join(f"[{n}]" if n else "explicación" for n in self.snippets)
        return f"{self.written}{' ' + self.unit if self.unit else ''} ({display_period(self.period)}; {where})"


@dataclass
class Conflict:
    value: float
    unit: str
    measure: str
    chosen: Period
    alternatives: list[tuple[Period, list[int]]]
    reason: str

    def describe(self) -> str:
        others = "; ".join(
            f"{display_period(p)} in {', '.join(f'[{n}]' if n else 'the explanation' for n in where)}"
            for p, where in self.alternatives
        )
        return (f"{_value_text(self.value)}{' ' + self.unit if self.unit else ''} is dated differently by the evidence "
                f"({others}); kept {display_period(self.chosen)}: {self.reason}")


_VALUE = re.compile(
    r"(?<![\w.,\[])(\d+(?:[.,]\d+)*)(?![\w\]])\s*(%|por ciento|puntos porcentuales|puntos|p\.p\.|millones|mil(?!\w))?"
)
# "y el de 2025", "al del 2025": a year that repeats the granularity of the period before it.
_SAME_KIND = re.compile(r"(?:\by|\ba|\bal|\bhasta|\bcontra|\bfrente al?)\s+(?:el\s+|del\s+)?(?:de\s+|del\s+)?$")
_SENTENCE = re.compile(r"(?<=[.;!?])\s+|\n+")
PAIR_DISTANCE = 90  # characters between a number and the period it is paired with


def _parse_value(token: str) -> float | None:
    if "," in token:
        whole, _, decimals = token.rpartition(",")
        if "," in whole or not all(len(g) == 3 for g in whole.split(".")[1:]):
            return None
        return float(whole.replace(".", "") + "." + decimals)
    if "." in token:
        groups = token.split(".")
        if len(groups) == 2 and len(groups[1]) != 3:
            return float(token)  # an English decimal ("6.6")
        if all(len(g) == 3 for g in groups[1:]):
            return float(token.replace(".", ""))
        return None
    return float(token)


def _value_text(value: float) -> str:
    return (f"{value:.6f}".rstrip("0").rstrip(".")).replace(".", ",")


def _unit(word: str | None) -> str | None:
    """The unit of a figure; None for a change in points, which is never a level to compare."""

    if not word:
        return ""
    if word in {"%", "por ciento"}:
        return "%"
    if word.startswith("punto") or word == "p.p.":
        return None
    return word


def pairs_in(text: str) -> list[tuple[float, str, Period, str, str]]:
    """(value, unit, period, measure, written) for every number next to a period in `text`.

    Within a sentence, numbers that all come before (or all after) the same count of periods
    pair in order ("de 5,7 % a 6,6 % entre el tercer trimestre de 2023 y el de 2025");
    otherwise each period goes to its closest number, one to one, within PAIR_DISTANCE."""

    folded = fold(text)
    periods = period_matches(text)
    # A bare year after a precise period inherits its granularity ("y el de 2025").
    resolved: list[tuple[int, int, Period]] = []
    for start, end, period in sorted(periods):
        if not period.precise and resolved and resolved[-1][2].precise and _SAME_KIND.search(folded[resolved[-1][1]:start]) \
                and start - resolved[-1][1] <= 20:
            period = same_kind(resolved[-1][2], period.year)
        resolved.append((start, end, period))
    masked = list(folded)
    for start, end, _ in resolved:
        masked[start:end] = "§" * (end - start)
    masked_text = "".join(masked)
    out: list[tuple[float, str, Period, str, str]] = []
    cursor = 0
    last_measure = ""  # a sentence that names no measure continues the previous one's
    for chunk in _SENTENCE.split(masked_text):
        begin = masked_text.find(chunk, cursor)
        if begin < 0:
            continue
        stop = begin + len(chunk)
        cursor = stop
        values = []
        for match in _VALUE.finditer(chunk):
            token = match.group(1)
            unit = _unit(match.group(2))
            if unit is None:
                continue
            if not match.group(2) and re.fullmatch(r"(?:19|20)\d\d", token):
                continue
            value = _parse_value(token)
            if value is None:
                continue
            values.append((begin + match.start(), begin + match.end(), value, unit, token))
        spans = [(s, e, p) for s, e, p in resolved if begin <= s and e <= stop]
        measures = _measure_spans(folded[begin:stop])
        inherited = last_measure
        if measures:
            last_measure = measures[-1][2]
        if not values or not spans:
            continue
        pairs: list[tuple[int, int]] = []
        if len(values) == len(spans) >= 2 and (values[-1][1] <= spans[0][0] or spans[-1][1] <= values[0][0]):
            pairs = [(i, i) for i in range(len(values))]
        else:
            distances = []
            for i, (vs, ve, *_rest) in enumerate(values):
                for j, (ps, pe, _p) in enumerate(spans):
                    gap = ps - ve if ps >= ve else vs - pe
                    if gap <= PAIR_DISTANCE:
                        # A period right after its figure ("6,6 % en el tercer trimestre") reads first.
                        distances.append((gap + (0 if ps >= ve else 5), i, j))
            used_v: set[int] = set()
            used_p: set[int] = set()
            for _gap, i, j in sorted(distances):
                if i in used_v or j in used_p:
                    continue
                used_v.add(i)
                used_p.add(j)
                pairs.append((i, j))
        for i, j in pairs:
            vs, ve, value, unit, token = values[i]
            local = vs - begin
            before = [key for s, e, key in measures if e <= local]
            after = [key for s, e, key in measures if s >= local and s - local <= 40]
            measure = before[-1] if before else (after[0] if after else inherited)
            out.append((value, unit, spans[j][2], measure, token))
    return out


def snippets_for(card: Card) -> list[Snippet]:
    """The card's recorded evidence snippets, plus its full explanation (number 0)."""

    out = [Snippet(n=s.n, text=f"{s.title}. {s.text}", url=s.url, origin=s.origin) for s in card.evidence]
    explanation = card.pipeline_explanation or card.explanation
    if explanation.strip():
        out.append(Snippet(n=0, text=explanation, origin="explanation"))
    return out


def primary_domains(card: Card) -> tuple[str, ...]:
    primary = card.primary_source
    if primary is None or not primary.name.strip():
        return ()
    institution = institution_named(primary.name)
    return institution.domains if institution is not None else ()


def on_domains(url: str, domains: tuple[str, ...]) -> bool:
    host = host_of(url) if url else None
    return host is not None and any(host_matches(host, domain) for domain in domains)


def extract_candidates(card: Card) -> tuple[list[Candidate], list[Conflict]]:
    """Every (value, period) pair in the card's evidence, merged across snippets, with conflicts resolved."""

    domains = primary_domains(card)
    merged: dict[tuple, Candidate] = {}
    for snippet in snippets_for(card):
        primary = on_domains(snippet.url, domains)
        for value, unit, period, measure, written in pairs_in(snippet.text):
            key = (round(value, 6), unit, period, measure)
            candidate = merged.get(key)
            if candidate is None:
                candidate = merged[key] = Candidate(id="", value=value, unit=unit, period=period, measure=measure, written=written)
            if snippet.n not in candidate.snippets:
                candidate.snippets.append(snippet.n)
            candidate.primary = candidate.primary or primary
    items = list(merged.values())
    items = _absorb_unlabelled(items)
    items = _absorb_coarser(items)
    items, conflicts = _resolve_conflicts(items, card)
    items.sort(key=lambda c: (c.measure, c.unit, bounds(c.period)[0], c.value))
    for index, candidate in enumerate(items, start=1):
        candidate.id = f"p{index}"
    return items, conflicts


def _merge_into(target: Candidate, other: Candidate) -> None:
    for n in other.snippets:
        if n not in target.snippets:
            target.snippets.append(n)
    target.primary = target.primary or other.primary


def _absorb_unlabelled(items: list[Candidate]) -> list[Candidate]:
    """A pair whose sentence names no measure joins the one labelled pair with the same value and period."""

    keep = []
    for item in items:
        if not item.measure:
            twins = [o for o in items if o.measure and o.value == item.value and o.unit == item.unit and o.period == item.period]
            if len(twins) == 1:
                _merge_into(twins[0], item)
                continue
        keep.append(item)
    return keep


def _absorb_coarser(items: list[Candidate]) -> list[Candidate]:
    """"5,7 % en 2023" agrees with "5,7 % en el cuarto trimestre de 2023": keep the precise one."""

    keep = []
    for item in items:
        finer = [o for o in items if o is not item and o.value == item.value and o.unit == item.unit
                 and o.measure == item.measure and contains(item.period, o.period)]
        if len(finer) == 1:
            _merge_into(finer[0], item)
            continue
        keep.append(item)
    return keep


def _resolve_conflicts(items: list[Candidate], card: Card) -> tuple[list[Candidate], list[Conflict]]:
    """One value, two periods in different snippets: prefer the primary domain, then the most sources."""

    groups: dict[tuple, list[Candidate]] = {}
    for item in items:
        groups.setdefault((round(item.value, 6), item.unit, item.measure), []).append(item)
    keep: list[Candidate] = []
    conflicts: list[Conflict] = []
    for (value, unit, measure), group in groups.items():
        if len(group) == 1:
            keep.extend(group)
            continue
        # One snippet that writes the value for both periods ("5,7 % en el tercero y 5,7 % en el cuarto")
        # states two real measurements, not a disagreement.
        shared = set(group[0].snippets)
        for other in group[1:]:
            shared &= set(other.snippets)
        if shared:
            keep.extend(group)
            continue
        primaries = [c for c in group if c.primary]
        if len({c.period for c in primaries}) == 1:
            chosen, reason = primaries[0], "stated on the primary source's domain"
        else:
            pool = primaries or group
            ranked = sorted(pool, key=lambda c: (-c.sources, min(n for n in c.snippets if n > 0) if c.sources else 99))
            if len(ranked) > 1 and ranked[0].sources == ranked[1].sources:
                chosen = ranked[0]
                reason = (f"a tie ({ranked[0].sources} source(s) each); kept the one in the higher-ranked snippet. "
                          "Open the primary document and confirm")
            else:
                chosen = ranked[0]
                reason = f"stated by the most sources ({chosen.sources})"
        conflicts.append(Conflict(value=value, unit=unit, measure=measure, chosen=chosen.period,
                                  alternatives=[(c.period, list(c.snippets)) for c in group], reason=reason))
        keep.append(chosen)
    return keep, conflicts


# ---------------------------------------------------------------- the pair

# The claim is about the speaker's own term: "durante nuestra gestión", "desde que asumimos".
_TERM = re.compile(
    r"\b(?:nuestr[oa]s?|mi|esta|este)\s+(?:gestion|gobierno|mandato|administracion)\b|\bdesde que (?:asumi|asumimos|llegamos|llegue)\b|"
    r"\b(?:la|su) gestion de\b|\bdurante (?:la|su) gestion\b|\bdurante (?:el|su) gobierno\b"
)


def term_claim(card: Card) -> bool:
    return bool(_TERM.search(fold(f"{card.quote} {card.claim}")))


@dataclass
class PairResult:
    candidates: list[Candidate]
    conflicts: list[Conflict]
    before: Candidate | None = None
    after: Candidate | None = None
    baseline: str = ""  # which baseline and why, for review
    notes: list[str] = field(default_factory=list)
    problem: str | None = None  # why no before/after, when there is none


def _group(candidates: list[Candidate], measure: str, unit: str | None = None) -> list[Candidate]:
    return [c for c in candidates if c.measure == measure and (unit is None or c.unit == unit)]


def resolve_pair(
    card: Card,
    context: ClipContext,
    choice: dict | None = None,
    extracted: tuple[list[Candidate], list[Conflict]] | None = None,
) -> PairResult:
    """The before and after values for `card`, from its candidates.

    `choice` is the model's pick (`{"before": "p2", "after": "p4", "label": ...}`); without it the
    measure the claim names decides. The baseline rule and the statement date always apply."""

    candidates, conflicts = extracted or extract_candidates(card)
    result = PairResult(candidates=candidates, conflicts=conflicts)
    by_id = {c.id: c for c in candidates}
    statement = parse_statement_date(context.date)
    term_start = term_start_date(context.term_start) if context.term_start.strip() else None
    picked_after: Candidate | None = None
    picked_before: Candidate | None = None
    if isinstance(choice, dict):
        for side in ("before", "after"):
            raw = choice.get(side)
            if raw in (None, ""):
                continue
            candidate = by_id.get(str(raw).strip())
            if candidate is None:
                result.notes.append(f"the model's {side} {raw!r} is not one of the candidates; ignored")
            elif side == "before":
                picked_before = candidate
            else:
                picked_after = candidate
    measure = (picked_after or picked_before).measure if (picked_after or picked_before) else claim_measure(card)
    if not measure:
        measures = {c.measure for c in candidates if c.measure}
        if len(measures) == 1:
            measure = measures.pop()
    unit = (picked_after or picked_before).unit if (picked_after or picked_before) else None
    pool = _group(candidates, measure, unit)
    if unit is None:
        units = {c.unit for c in pool}
        if len(units) > 1:
            unit = "%" if "%" in units else sorted(units)[0]
            pool = [c for c in pool if c.unit == unit]
    if not candidates:
        result.problem = "the evidence has no value written next to a period"
        return result
    if len({c.period for c in pool}) < 2:
        name = MEASURE_LABELS.get(measure, measure or "the measure")
        shown = ", ".join(c.describe() for c in pool) or "none"
        result.problem = f"the evidence gives {name} for fewer than two periods ({shown})"
        return result

    # ---- after: the model's pick when it ends by the statement date, else the latest that does.
    def ended(c: Candidate) -> bool:
        return statement is None or bounds(c.period)[1] <= statement

    after = picked_after if picked_after is not None and picked_after in pool and ended(picked_after) else None
    if picked_after is not None and after is None:
        result.notes.append(f"the model's after {picked_after.describe()} "
                            + ("ends after the statement date; that is later data" if not ended(picked_after)
                               else "is another measure or unit"))
    if after is None:
        finished = [c for c in pool if ended(c)]
        if not finished:
            result.problem = "every period of the measure in the evidence ends after the statement date"
            return result
        after = max(finished, key=lambda c: bounds(c.period)[1])
    earlier = [c for c in pool if bounds(c.period)[1] < bounds(after.period)[0]]

    # ---- before: the baseline the claim calls for.
    if term_claim(card) and term_start is not None:
        eligible = [c for c in earlier if bounds(c.period)[0] <= term_start]
        if not eligible:
            result.problem = (f"the claim is about the term that began {context.term_start}, and the evidence has no value "
                              f"of the measure for a period starting by then (earliest: "
                              f"{min(pool, key=lambda c: bounds(c.period)[0]).describe()})")
            return result
        before = max(eligible, key=lambda c: bounds(c.period)[0])
        result.baseline = (f"{display_period(before.period)}: the last period in the evidence that starts at or before "
                           f"the term start ({context.term_start}), because the claim is about the speaker's term")
        if picked_before is not None and picked_before is not before:
            result.notes.append(f"the model's before {picked_before.describe()} replaced by the term baseline")
    elif picked_before is not None and picked_before in earlier:
        before = picked_before
        result.baseline = f"{display_period(before.period)}: the model's choice" + (
            "; no term start is known" if term_claim(card) else "")
    else:
        if not earlier:
            result.problem = f"no value of the measure before {display_period(after.period)} in the evidence"
            return result
        before = min(earlier, key=lambda c: bounds(c.period)[0])
        result.baseline = f"{display_period(before.period)}: the earliest period of the measure in the evidence" + (
            " (the claim is about a term, but no term start is known: pass --term-start)" if term_claim(card) else "")
    result.before, result.after = before, after
    return result


def before_after_from(result: PairResult, card: Card, label: str = "") -> BeforeAfter | None:
    """The drawable before/after for a resolved pair, or None."""

    if result.before is None or result.after is None:
        return None
    primary = card.primary_source.name.strip() if card.primary_source is not None else ""
    source = primary or _snippet_source(card, result.after)
    if not source:
        return None
    measure = result.after.measure or result.before.measure
    picked = [result.before, result.after]
    alternatives = [c.describe() for c in result.conflicts
                    if any(c.value == p.value and c.unit == p.unit and c.chosen == p.period for p in picked)]
    return BeforeAfter(
        before=Point(period=display_period(result.before.period), value=result.before.value),
        after=Point(period=display_period(result.after.period), value=result.after.value),
        unit=result.after.unit,
        label=(label or MEASURE_LABELS.get(measure, ""))[:24],
        source=source,
        needs_confirmation=bool(alternatives),
        baseline=result.baseline,
        alternatives=alternatives,
    )


def _snippet_source(card: Card, candidate: Candidate) -> str:
    names = {s.name for s in card.sources}
    for snippet in card.evidence:
        if snippet.n in candidate.snippets and snippet.url:
            name = source_name(snippet.url, snippet.title)
            if name in names:
                return name
    return card.sources[0].name if card.sources else ""


# ---------------------------------------------------------------- the targeted follow-up


def missing_period(card: Card, context: ClipContext) -> tuple[Period, str] | None:
    """The period whose figure a primary-domain search should look for, and the query; None
    when the evidence already has both values, or nothing says what is missing."""

    if fact_variant(card) != "before_after" or not primary_domains(card):
        return None
    result = resolve_pair(card, context)
    if result.before is not None and result.after is not None:
        return None
    measure = claim_measure(card) or next((c.measure for c in result.candidates if c.measure), "")
    pool = _group(result.candidates, measure)
    primary = card.primary_source
    assert primary is not None
    reference = None
    if primary.period.strip():
        from live_factcheck.providers.primary_source import parse_period

        reference = parse_period(primary.period)
    kind = reference if reference is not None and reference.precise else (pool[-1].period if pool else None)
    if kind is None:
        return None
    wanted: Period | None = None
    term_start = term_start_date(context.term_start) if context.term_start.strip() else None
    if term_claim(card) and term_start is not None:
        baseline = containing(term_start, kind)
        if not any(bounds(c.period)[0] <= term_start for c in pool):
            wanted = baseline
    if wanted is None and reference is not None and reference.precise and not any(c.period == reference for c in pool):
        wanted = reference
    if wanted is None:
        return None
    parts = [primary.name.strip(), primary.program.strip(), MEASURE_QUERIES.get(measure, ""), long_period(wanted)]
    return wanted, " ".join(p for p in parts if p)
