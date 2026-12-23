"""Primary source resolution: who produced the decisive fact, and the link to their document.

A fact-check explanation often reads "según el INDEC, citado por Chequeado". The
search ranked Chequeado's article first, so a naive "Fuente:" line would credit the
intermediary. This step runs AFTER the verdict, on the slow path only (the clip tool;
the live socket never calls it and its wire protocol has no field for it):

1. Parse the rendered evidence the verdict was judged on (`render_snippets` output:
   numbered snippets with URL, title, date, tier tag) into `EvidenceItem`s.
2. Identify the originating institution, document, period and decisive figure. With a
   chat model (`TextCompleter`, reasoning off) the reply is strict JSON and is validated
   against the snippets: the institution must be mentioned in them (or own one of their
   URLs), the figure and the period must be written in them, and the document title must
   be copied from them; anything else is dropped. An intermediary (fact-checker, media)
   or the government's own press is never accepted as the producer. Without a model, or
   when its reply is unusable, a rule-based fallback reads the explanation for a known
   institution (`INSTITUTIONS`, built on the official and international tiers of
   `source_priority.py`) and falls back to the best official result in the evidence.
3. Look for the primary document: first among the evidence items on the institution's
   domains, then with ONE targeted Fast Search restricted to those domains
   (`search_domain_filter`). A result is kept only when its host really is one of those
   domains, it is not a government press page, and its snippet contains the decisive
   figure (`verified`) or at least the period (link kept, `verified` false).
4. Name the intermediaries (`cited_via`): the evidence items off the primary domain
   that mention the institution or carry the figure, best tier first.

Nothing here invents a URL or a title: `url` and a found `document` come from a search
result on the primary domain; otherwise the institution is still named, marked as cited
via the intermediaries, whose URLs are kept.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date as Date
from typing import Literal

from pydantic import BaseModel, Field

from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.prompts import PRIMARY_SOURCE_SYSTEM, SOURCE_TIER_TAGS
from live_factcheck.providers.source_priority import SourcePolicy, host_matches, host_of, is_government_press
from live_factcheck.statement_context import SPANISH_MONTHS, parse_statement_date

logger = logging.getLogger(__name__)

# Tiers whose pages can be a primary source. The rest only ever report a figure.
PRIMARY_TIERS = frozenset({"official", "international"})


# ---------------------------------------------------------------- institutions


@dataclass(frozen=True)
class Institution:
    name: str  # short name for the source line
    domains: tuple[str, ...]  # where its own documents live; the targeted search's allowlist
    aliases: tuple[str, ...]  # how text names it (matched folded, on word boundaries)


# Producers of data, documents and rules. Domains are the official and international
# tiers of `source_priority.DEFAULT_PRIORITY_DOMAINS`; `argentina.gob.ar` hosts many
# ministries, so it is listed only for the ones whose documents live there.
INSTITUTIONS: tuple[Institution, ...] = (
    Institution("INDEC", ("indec.gob.ar",), ("indec", "instituto nacional de estadistica y censos")),
    Institution("BCRA", ("bcra.gob.ar",), ("bcra", "banco central de la republica argentina", "banco central")),
    Institution("Boletín Oficial", ("boletinoficial.gob.ar",), ("boletin oficial",)),
    Institution("Ministerio de Economía", ("economia.gob.ar", "argentina.gob.ar"), ("ministerio de economia",)),
    Institution(
        "Secretaría de Trabajo",
        ("trabajo.gob.ar", "argentina.gob.ar"),
        ("secretaria de trabajo", "ministerio de trabajo", "sipa", "sistema integrado previsional argentino"),
    ),
    Institution("ANSES", ("anses.gob.ar",), ("anses",)),
    Institution("ARCA", ("arca.gob.ar", "afip.gob.ar"), ("arca", "afip")),
    Institution("OPC", ("opc.gob.ar",), ("oficina de presupuesto del congreso", "opc")),
    Institution("Presupuesto Abierto", ("presupuestoabierto.gob.ar",), ("presupuesto abierto",)),
    Institution("datos.gob.ar", ("datos.gob.ar",), ("datos.gob.ar", "datos argentina")),
    Institution("Infoleg", ("infoleg.gob.ar",), ("infoleg",)),
    Institution("Diputados", ("hcdn.gob.ar", "diputados.gob.ar"), ("camara de diputados", "hcdn")),
    Institution("Senado", ("senado.gob.ar",), ("senado de la nacion", "senado")),
    Institution("Corte Suprema", ("csjn.gov.ar",), ("corte suprema", "csjn")),
    Institution("Banco Mundial", ("worldbank.org", "bancomundial.org"), ("banco mundial", "world bank")),
    Institution("FMI", ("imf.org",), ("fmi", "fondo monetario internacional", "imf")),
    Institution("CEPAL", ("cepal.org",), ("cepal", "comision economica para america latina")),
    Institution("OCDE", ("oecd.org",), ("ocde", "oecd")),
    Institution("OIT", ("ilo.org",), ("oit", "organizacion internacional del trabajo")),
    Institution("OMS", ("who.int",), ("oms", "organizacion mundial de la salud")),
    Institution("FAO", ("fao.org",), ("fao",)),
    Institution("UNICEF", ("unicef.org",), ("unicef",)),
    Institution("PNUD", ("undp.org",), ("pnud", "undp")),
    Institution("UNESCO", ("unesco.org",), ("unesco",)),
    Institution("BID", ("iadb.org",), ("bid", "banco interamericano de desarrollo")),
)

# Names that only ever relay a figure: never accepted as the producer.
INTERMEDIARY_NAMES: frozenset[str] = frozenset(
    {
        "chequeado", "afp factual", "afp", "latamchequea", "la nacion", "clarin", "infobae", "ambito",
        "el cronista", "cronista", "pagina 12", "pagina12", "perfil", "eldiarioar", "el diario ar", "reuters",
        "ap", "associated press", "bbc", "bbc mundo",
        # the claimant's own communication
        "casa rosada", "presidencia", "gobierno", "gobierno nacional", "oficina del presidente", "vocero presidencial",
    }
)

# Short labels for well-known statistical products, shown in the source line ("INDEC (EPH, ...)").
PROGRAMS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("EPH", ("encuesta permanente de hogares", "eph")),
    ("IPC", ("indice de precios al consumidor", "ipc")),
    ("EMAE", ("estimador mensual de actividad economica", "emae")),
    ("SIPA", ("sipa",)),
    ("Censo 2022", ("censo 2022", "censo nacional de poblacion")),
    ("CBT", ("canasta basica total",)),
)


def fold(text: str) -> str:
    """Lowercase, accents stripped, whitespace collapsed: for matching names in prose."""

    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.lower().split())


def _mentions(folded_text: str, alias: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(alias)}(?![\w])", folded_text) is not None


def institution_named(name: str) -> Institution | None:
    """The known institution `name` refers to (by name or alias), or None."""

    folded = fold(name)
    for institution in INSTITUTIONS:
        if folded == fold(institution.name) or folded in institution.aliases:
            return institution
    for institution in INSTITUTIONS:
        if any(_mentions(folded, alias) for alias in institution.aliases if len(alias) > 3):
            return institution
    return None


def institution_of_url(url: str) -> Institution | None:
    host = host_of(url)
    if host is None:
        return None
    best: tuple[int, Institution] | None = None
    for institution in INSTITUTIONS:
        for domain in institution.domains:
            # argentina.gob.ar hosts several ministries; it never decides the institution by itself.
            if domain == "argentina.gob.ar":
                continue
            if host_matches(host, domain) and (best is None or len(domain) > best[0]):
                best = (len(domain), institution)
    return best[1] if best else None


def is_intermediary_name(name: str) -> bool:
    return fold(name).removeprefix("el ").removeprefix("la ") in INTERMEDIARY_NAMES


def program_label(*texts: str) -> str:
    folded = fold(" ".join(texts))
    for label, aliases in PROGRAMS:
        if any(_mentions(folded, alias) for alias in aliases):
            return label
    return ""


# ---------------------------------------------------------------- figures and periods

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _token_values(token: str) -> set[float]:
    """`6,6` -> 6.6, `1.234,5` -> 1234.5, `200.000` -> 200000 and 200.0, `6.6` -> 6.6."""

    values: set[float] = set()
    if "," in token:
        whole, _, decimals = token.rpartition(",")
        groups = whole.split(".")
        if "," not in whole and all(len(group) == 3 for group in groups[1:]) and decimals.isdigit():
            values.add(float(whole.replace(".", "") + "." + decimals))
    elif "." in token:
        groups = token.split(".")
        if all(len(group) == 3 for group in groups[1:]):
            values.add(float(token.replace(".", "")))
        if len(groups) == 2:
            values.add(float(token))  # an English decimal
    else:
        values.add(float(token))
    return {round(value, 6) for value in values}


def figure_values(text: str) -> set[float]:
    """Values of every number in `text`, years (1900-2100 integers) excluded."""

    out: set[float] = set()
    for token in _NUMBER.findall(text):
        for value in _token_values(token):
            if value.is_integer() and 1900 <= value <= 2100 and "," not in token:
                continue
            out.add(value)
    return out


def figure_in(text: str, figure: str) -> bool:
    """True when every number of `figure` (years aside) is written in `text`, compared by value."""

    wanted = figure_values(figure)
    return bool(wanted) and wanted <= figure_values(text)


@dataclass(frozen=True)
class Period:
    year: int
    quarter: int | None = None
    month: int | None = None
    semester: int | None = None

    def short(self) -> str:
        """Short Spanish form for the source line: `3er trim. 2025`, `junio 2026`, `1er sem. 2025`, `2025`."""

        ordinals = {1: "1er", 2: "2do", 3: "3er", 4: "4to"}
        if self.quarter:
            return f"{ordinals[self.quarter]} trim. {self.year}"
        if self.month:
            name = next(name for name, number in SPANISH_MONTHS.items() if number == self.month)
            return f"{name} {self.year}"
        if self.semester:
            return f"{ordinals[self.semester]} sem. {self.year}"
        return str(self.year)

    @property
    def precise(self) -> bool:
        return bool(self.quarter or self.month or self.semester)


_ORDINAL_WORDS = {
    "primer": 1, "primero": 1, "1er": 1, "1ro": 1, "1": 1, "i": 1,
    "segundo": 2, "2do": 2, "2": 2, "ii": 2,
    "tercer": 3, "tercero": 3, "3er": 3, "3ro": 3, "3": 3, "iii": 3,
    "cuarto": 4, "4to": 4, "4": 4, "iv": 4,
}
# "3er", "3ro", "3.er", "3º" (folded to "3o"), "3.º", "3°", "III", "tercer".
_ORD = r"(primer|primero|segundo|tercer|tercero|cuarto|[1-4](?:\.?\s?(?:er|ro|do|to|o)(?![a-z]))?|i{1,3}|iv)\s*[°º.]?"
_YEAR_RE = r"((?:19|20)\d\d)"
_QUARTER = re.compile(rf"\b{_ORD}\s*trim(?:estre|\.)?\s*(?:de\s+|del\s+(?:ano\s+)?)?{_YEAR_RE}\b")
_QUARTER_CODE = re.compile(rf"\b(?:t([1-4])|([1-4])t)\s*(?:de\s+)?{_YEAR_RE}\b")
_SEMESTER = re.compile(rf"\b{_ORD}\s*sem(?:estre|\.)?\s*(?:de\s+|del\s+(?:ano\s+)?)?{_YEAR_RE}\b")
_MONTH = re.compile(rf"\b({'|'.join(SPANISH_MONTHS)})\s*(?:de\s+|del\s+)?{_YEAR_RE}\b")
_YEAR_ALONE = re.compile(rf"\b{_YEAR_RE}\b")


def _ordinal(token: str) -> int | None:
    token = token.strip()
    if token[:1].isdigit():
        return int(token[0])
    return _ORDINAL_WORDS.get(token)


def period_matches(text: str) -> list[tuple[int, int, Period]]:
    """Every period written in `text` with its span in `fold(text)`, most precise forms first
    (quarters, months, semesters, then years). A year inside a precise period is not repeated."""

    folded = fold(text)
    found: list[tuple[int, int, Period]] = []
    for match in _QUARTER.finditer(folded):
        number = _ordinal(match.group(1))
        if number:
            found.append((match.start(), match.end(), Period(int(match.group(2)), quarter=number)))
    for match in _QUARTER_CODE.finditer(folded):
        found.append((match.start(), match.end(), Period(int(match.group(3)), quarter=int(match.group(1) or match.group(2)))))
    for match in _MONTH.finditer(folded):
        found.append((match.start(), match.end(), Period(int(match.group(2)), month=SPANISH_MONTHS[match.group(1)])))
    for match in _SEMESTER.finditer(folded):
        number = _ordinal(match.group(1))
        if number in (1, 2):
            found.append((match.start(), match.end(), Period(int(match.group(2)), semester=number)))
    precise = [(start, end) for start, end, _ in found]
    for match in _YEAR_ALONE.finditer(folded):
        if not any(start <= match.start() and match.end() <= end for start, end in precise):
            found.append((match.start(), match.end(), Period(int(match.group(1)))))
    return found


def periods_in(text: str) -> list[Period]:
    """Every period written in `text`, most precise forms first (quarters, months, semesters, then years).

    Each precise period also lists its year, as before: callers compare years against it."""

    found = [period for _, _, period in period_matches(text)]
    found += [Period(period.year) for period in found if period.precise]
    return found


def parse_period(text: str) -> Period | None:
    """The most precise period written in `text`, or None."""

    found = periods_in(text)
    return found[0] if found else None


def period_in(text: str, period: Period) -> bool:
    """True when `text` writes `period` at the same precision (a quarter needs the same quarter and year)."""

    for candidate in periods_in(text):
        if candidate == period:
            return True
    return False


# ---------------------------------------------------------------- evidence


@dataclass
class EvidenceItem:
    index: int
    title: str
    url: str
    date: str
    snippet: str
    tier: str | None = None

    @property
    def text(self) -> str:
        return f"{self.title} {self.snippet}"


_HEADER = re.compile(r"^\[(\d+)\] (.*)$")
_HEADER_DATE = re.compile(r"\s\[([^\[\]]*)\]\s*$")
_HEADER_URL = re.compile(r"^(.*?)\s*\(([^()\s]*)\)\s*$")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}")


def parse_evidence(evidence: str, policy: SourcePolicy | None = None) -> list[EvidenceItem]:
    """The snippets of `render_snippets` output, back as items. The leading tier note is skipped."""

    items: list[EvidenceItem] = []
    current: EvidenceItem | None = None
    body: list[str] = []
    tags = sorted(SOURCE_TIER_TAGS.values(), key=len, reverse=True)

    def close() -> None:
        if current is not None:
            current.snippet = "\n".join(body).strip()
            items.append(current)

    for line in evidence.splitlines():
        header = _HEADER.match(line)
        if header is None:
            if current is not None:
                body.append(line)
            continue
        close()
        body = []
        rest = header.group(2)
        for tag in tags:
            if rest.startswith(f"{tag} · "):
                rest = rest[len(tag) + 3 :]
                break
        date = ""
        dated = _HEADER_DATE.search(rest)
        if dated is not None and _ISO.search(dated.group(1)):
            date = _ISO.search(dated.group(1)).group(0)  # type: ignore[union-attr]
            rest = rest[: dated.start()]
        title, url = rest.strip(), ""
        linked = _HEADER_URL.match(rest)
        if linked is not None:
            title, url = linked.group(1).strip(), linked.group(2).strip()
        tier = policy.tier_of(url) if policy is not None and url else None
        current = EvidenceItem(index=int(header.group(1)), title=title, url=url, date=date, snippet="", tier=tier)
    close()
    return items


def items_from_links(links: Sequence[SourceLink], policy: SourcePolicy | None = None) -> list[EvidenceItem]:
    """Title-only items, for a card whose snippets were not recorded (a cached verdict, mock lanes)."""

    return [
        EvidenceItem(index=i, title=link.title, url=link.url, date="", snippet="", tier=policy.tier_of(link.url) if policy else None)
        for i, link in enumerate(links, start=1)
    ]


# ---------------------------------------------------------------- the result


class PrimarySource(BaseModel):
    """Who produced the decisive fact of a verdict, and whether their own document backs it."""

    # Institution that produced the data or document ("INDEC"). Empty: none identified.
    name: str = ""
    # Title of the primary document: a search result's title when `url` is set, else copied
    # verbatim from the evidence, else empty. Never written by a model alone.
    document: str = ""
    # Short label of the statistical product when recognised ("EPH").
    program: str = ""
    # Period of the decisive figure as the evidence states it ("tercer trimestre de 2025"),
    # and its short form for the source line ("3er trim. 2025").
    period: str = ""
    period_short: str = ""
    # The decisive figure, as written in the evidence ("6,6%").
    figure: str = ""
    # A page on the institution's own domain, from the evidence or the targeted search.
    url: str = ""
    # True only when the decisive figure was found in a snippet from that page.
    verified: bool = False
    # The primary page's date as the search gave it, and whether it is after the statement.
    date: str = ""
    after_statement: bool = False
    # Who reported it: evidence items off the primary domain, best tier first.
    cited_via: list[SourceLink] = Field(default_factory=list)
    method: Literal["model", "rules", "none"] = "none"
    searched: bool = False
    notes: list[str] = Field(default_factory=list)

    @property
    def status(self) -> str:
        if not self.name:
            return "none"
        if self.verified:
            return "verified"
        if self.url:
            return "primary_link_unverified"
        return "cited_via_intermediary"


@dataclass
class Identification:
    name: str
    institution: Institution | None
    document: str = ""
    period: Period | None = None
    period_text: str = ""
    figure: str = ""
    method: Literal["model", "rules"] = "rules"
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- identification


def _evidence_text(items: Sequence[EvidenceItem]) -> str:
    return "\n".join(item.text for item in items)


def institution_in_evidence(name: str, institution: Institution | None, items: Sequence[EvidenceItem]) -> bool:
    folded = fold(_evidence_text(items))
    if institution is not None:
        if any(_mentions(folded, alias) for alias in institution.aliases):
            return True
        return any(institution_of_url(item.url) is institution for item in items)
    return bool(fold(name)) and fold(name) in folded


def _copied(value: str, items: Sequence[EvidenceItem]) -> bool:
    folded = fold(value).strip(" .\"'“”")
    return len(folded) >= 4 and folded in fold(_evidence_text(items))


def parse_identification_reply(text: str) -> dict[str, object] | None:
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


def validate_identification(raw: dict[str, object], items: Sequence[EvidenceItem]) -> tuple[Identification | None, list[str]]:
    """Check a model reply against the snippets. Returns (identification or None, notes on what was dropped)."""

    notes: list[str] = []

    def text(key: str) -> str:
        value = raw.get(key)
        return " ".join(value.split()) if isinstance(value, str) else ""

    name = text("institution")
    if not name:
        return None, ["model named no institution"]
    if "http" in name.lower() or "/" in name:
        return None, [f"model institution {name!r} looks like a URL"]
    if is_intermediary_name(name):
        return None, [f"model named {name!r}, an intermediary, as the producer"]
    institution = institution_named(name)
    if not institution_in_evidence(name, institution, items):
        return None, [f"model institution {name!r} is not mentioned in the evidence"]
    ident = Identification(name=institution.name if institution else name, institution=institution, method="model")
    figure = text("figure")
    if figure:
        if figure_in(_evidence_text(items), figure):
            ident.figure = figure
        else:
            notes.append(f"model figure {figure!r} is not in the evidence; dropped")
    period_text = text("period")
    if period_text:
        period = parse_period(period_text)
        if period is not None and period_in(_evidence_text(items), period):
            ident.period, ident.period_text = period, period_text
        else:
            notes.append(f"model period {period_text!r} is not in the evidence at that precision; dropped")
    document = text("document")
    if document:
        if "http" in document.lower():
            notes.append("model document looks like a URL; dropped")
        elif _copied(document, items):
            ident.document = document
        else:
            notes.append(f"model document title {document!r} is not written in the evidence; dropped")
    ident.notes = notes
    return ident, notes


_FIGURE = re.compile(r"\d+(?:[.,]\d+)*(?:\s?%)?")
_CHANGE = re.compile(r"\bde\s+\d+(?:[.,]\d+)*\s?%?\s+(?:a|al)\s+(\d+(?:[.,]\d+)*(?:\s?%)?)")
_SEGUN = re.compile(r"\b(?:segun|de acuerdo con|de acuerdo a|datos (?:del|de la|de)|informe (?:del|de la|de))\s+(?:el |la |los )?")


def identify_by_rules(explanation: str, items: Sequence[EvidenceItem]) -> Identification | None:
    """Fallback: a known institution named in the explanation (an attribution first), else the best
    official or international result of the evidence. Figure and period from the explanation, kept
    only when the snippets also carry them."""

    folded = fold(explanation)
    hits: list[tuple[int, int, Institution]] = []
    for institution in INSTITUTIONS:
        for alias in institution.aliases:
            for match in re.finditer(rf"(?<![\w.]){re.escape(alias)}(?![\w])", folded):
                attributed = any(m.end() == match.start() for m in _SEGUN.finditer(folded))
                hits.append((0 if attributed else 1, match.start(), institution))
    hits.sort(key=lambda hit: (hit[0], hit[1]))
    chosen: Institution | None = None
    for _, _, institution in hits:
        if institution_in_evidence(institution.name, institution, items):
            chosen = institution
            break
    if chosen is None:
        for item in items:
            if item.tier in PRIMARY_TIERS and not is_government_press(item.url):
                chosen = institution_of_url(item.url)
                if chosen is not None:
                    break
    if chosen is None:
        return None
    evidence = _evidence_text(items)
    ident = Identification(name=chosen.name, institution=chosen, method="rules")
    # "pasó de 5,7% a 6,6%": the decisive figure is where it ended, so a change's end value
    # comes first; otherwise the explanation's figures in order.
    candidates = [m.group(1) for m in _CHANGE.finditer(explanation)]
    candidates += [m.group(0) for m in _FIGURE.finditer(explanation)]
    for candidate in candidates:
        if figure_values(candidate) and figure_in(evidence, candidate):
            ident.figure = candidate.replace(" ", "")
            break
    for period in periods_in(explanation):
        if period_in(evidence, period):
            ident.period, ident.period_text = period, period.short()
            break
    return ident


# ---------------------------------------------------------------- matching a primary page


def _match(item_text: str, ident: Identification) -> Literal["figure", "period", ""]:
    """`figure` when the snippet has the decisive figure (and, if it states periods, one in the
    figure's year); `period` when it only states the precise period; else empty."""

    if ident.figure and figure_in(item_text, ident.figure):
        stated = periods_in(item_text)
        if ident.period is None or not stated or any(p.year == ident.period.year for p in stated):
            return "figure"
    if ident.period is not None and ident.period.precise and period_in(item_text, ident.period):
        return "period"
    return ""


def on_primary_domain(url: str, institution: Institution, policy: SourcePolicy) -> bool:
    host = host_of(url)
    if host is None or policy.is_blocked(url) or is_government_press(url):
        return False
    return any(host_matches(host, domain) for domain in institution.domains)


def search_query(ident: Identification) -> str:
    parts = [ident.name, ident.document, ident.period_text, ident.figure]
    seen: list[str] = []
    for part in parts:
        if part and fold(part) not in {fold(p) for p in seen}:
            seen.append(part)
    return " ".join(seen)[:300]


# ---------------------------------------------------------------- the resolver


class PrimarySourceResolver:
    """Identification, then the primary-document lookup, for one verdict at a time.

    `search` is anything with `async search(query, *, domain_filter, timeout_s) -> payload`
    (`PerplexityFastSearch`); None skips the lookup. `completer` is a `TextCompleter`;
    None uses the rules only.
    """

    def __init__(
        self,
        *,
        search: object | None = None,
        completer: object | None = None,
        policy: SourcePolicy | None = None,
        search_timeout_s: float = 5.0,
    ) -> None:
        self.search = search
        self.completer = completer
        self.policy = policy or SourcePolicy()
        self.search_timeout_s = search_timeout_s

    @classmethod
    def from_settings(cls, settings: object) -> "PrimarySourceResolver":
        from live_factcheck.providers.perplexity_search import PerplexityFastSearch
        from live_factcheck.providers.text_completion import completer_for

        key = str(getattr(settings, "perplexity_api_key", "") or "").strip()
        search = (
            PerplexityFastSearch(
                key,
                base_url=settings.perplexity_base_url,  # type: ignore[attr-defined]
                max_results=settings.perplexity_search_max_results,  # type: ignore[attr-defined]
                country=settings.perplexity_search_country,  # type: ignore[attr-defined]
            )
            if key
            else None
        )
        completer = completer_for(settings, str(getattr(settings, "primary_source_model", "") or ""))
        return cls(
            search=search,
            completer=completer,
            policy=SourcePolicy.from_settings(settings),
            search_timeout_s=float(getattr(settings, "primary_source_search_timeout_s", 5.0)),
        )

    async def identify(self, claim: str, explanation: str, items: Sequence[EvidenceItem], statement_date: Date | None) -> Identification | None:
        notes: list[str] = []
        if self.completer is not None and items:
            try:
                reply = await self.completer.complete(PRIMARY_SOURCE_SYSTEM, identification_request(claim, explanation, items, statement_date))  # type: ignore[attr-defined]
            except Exception as exc:  # a vendor failure falls back to the rules, never loses the card
                notes.append(f"model call failed ({type(exc).__name__}); rules used")
            else:
                raw = parse_identification_reply(reply)
                if raw is None:
                    notes.append("model reply was not JSON; rules used")
                else:
                    ident, why = validate_identification(raw, items)
                    if ident is not None:
                        return ident
                    notes.extend(why)
                    notes.append("rules used")
        ident = identify_by_rules(explanation, items)
        if ident is not None:
            ident.notes = notes + ident.notes
        return ident

    async def resolve(
        self,
        *,
        claim: str,
        explanation: str,
        evidence: str = "",
        sources: Sequence[SourceLink] = (),
        statement_date: Date | None = None,
    ) -> PrimarySource:
        items = parse_evidence(evidence, self.policy) if evidence.strip() else []
        known = {item.url for item in items}
        items += [item for item in items_from_links(sources, self.policy) if item.url not in known]
        ident = await self.identify(claim, explanation, items, statement_date)
        if ident is None:
            return PrimarySource(
                method="none",
                cited_via=_links(_intermediaries(items, None, None)[:2]),
                notes=["no producer of the data could be identified in the evidence"],
            )
        result = PrimarySource(
            name=ident.name,
            document=ident.document,
            period=ident.period_text,
            period_short=ident.period.short() if ident.period else "",
            figure=ident.figure,
            method=ident.method,
            notes=list(ident.notes),
        )
        institution = ident.institution
        found: tuple[EvidenceItem, str] | None = None
        if institution is not None:
            found = self._best(items, ident, institution)
            if (found is None or found[1] != "figure") and self.search is not None and (ident.figure or ident.period):
                searched = await self._search(ident, institution)
                result.searched = searched is not None
                if searched:
                    better = self._best(searched, ident, institution)
                    if better is not None and (found is None or better[1] == "figure"):
                        found = better
        elif ident.name:
            result.notes.append("institution not in the known list; its own domain was not searched")
        if found is not None:
            item, level = found
            result.url = item.url
            result.verified = level == "figure"
            result.document = item.title or result.document
            result.date = item.date
            if statement_date is not None and item.date:
                published = parse_statement_date(item.date)
                result.after_statement = published is not None and published > statement_date
            if not result.verified:
                result.notes.append("primary page matches the period, but its snippet does not show the figure")
        elif institution is not None:
            if not ident.figure and not ident.period:
                result.notes.append("no figure or period to look for on the primary domain")
            else:
                result.notes.append("primary document not found on " + ", ".join(institution.domains))
        result.program = program_label(result.document) or program_label(
            *(item.text for item in items if ident.figure and figure_in(item.text, ident.figure))
        )
        result.cited_via = _links(_intermediaries(items, ident, institution))
        if not result.url and not result.cited_via:
            result.cited_via = _links(_intermediaries(items, None, institution)[:1])
        return result

    def _best(self, items: Sequence[EvidenceItem], ident: Identification, institution: Institution) -> tuple[EvidenceItem, str] | None:
        best: tuple[EvidenceItem, str] | None = None
        for item in items:
            if not on_primary_domain(item.url, institution, self.policy):
                continue
            level = _match(item.text, ident)
            if level == "figure":
                return item, level
            if level == "period" and best is None:
                best = (item, level)
        return best

    async def _search(self, ident: Identification, institution: Institution) -> list[EvidenceItem] | None:
        return await self.search_domains(search_query(ident), institution)

    async def search_domains(self, query: str, institution: Institution) -> list[EvidenceItem] | None:
        """ONE Fast Search restricted to `institution`'s domains. None when it cannot run.

        Also used by the clip tool's follow-up for a missing before/after value (analysis time only)."""

        if self.search is None:
            return None
        allow = [domain for domain in institution.domains if not any(host_matches(domain, b) for b in self.policy.blocked)]
        if not allow:
            return None
        try:
            payload = await asyncio.wait_for(
                self.search.search(query[:300], domain_filter=allow, timeout_s=self.search_timeout_s),  # type: ignore[union-attr]
                timeout=self.search_timeout_s,
            )
        except (ProviderUnavailable, ProviderNotConfigured, TimeoutError) as exc:
            logger.info("primary-source search skipped: %s", type(exc).__name__)
            return None
        raw = payload.get("results") if isinstance(payload, dict) else None
        out: list[EvidenceItem] = []
        for index, entry in enumerate(raw if isinstance(raw, list) else [], start=1):
            if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
                continue
            date = entry.get("date") or entry.get("last_updated") or ""
            out.append(
                EvidenceItem(
                    index=index,
                    title=str(entry.get("title") or ""),
                    url=entry["url"],
                    date=date if isinstance(date, str) else "",
                    snippet=str(entry.get("snippet") or ""),
                    tier=self.policy.tier_of(entry["url"]),
                )
            )
        return out


def _intermediaries(items: Sequence[EvidenceItem], ident: Identification | None, institution: Institution | None) -> list[EvidenceItem]:
    """Evidence items off the primary domain that report the fact, best tier first."""

    policy_rank = {tier: rank for rank, tier in enumerate(("official", "international", "fact_checker", "priority", "government_statement", "media"))}
    kept: list[EvidenceItem] = []
    for item in items:
        if not item.url or (institution is not None and any(host_matches(host_of(item.url) or "", d) for d in institution.domains)):
            continue
        if ident is not None:
            folded = fold(item.text)
            names_it = institution is not None and any(_mentions(folded, alias) for alias in institution.aliases)
            names_it = names_it or (institution is None and fold(ident.name) in folded)
            carries = bool(ident.figure) and figure_in(item.text, ident.figure)
            if not (names_it or carries):
                continue
        kept.append(item)
    kept.sort(key=lambda item: policy_rank.get(item.tier or "", 99))
    return kept


def _links(items: Sequence[EvidenceItem]) -> list[SourceLink]:
    seen: set[str] = set()
    out: list[SourceLink] = []
    for item in items:
        if item.url in seen:
            continue
        seen.add(item.url)
        out.append(SourceLink(title=item.title or item.url, url=item.url))
    return out


def identification_request(claim: str, explanation: str, items: Sequence[EvidenceItem], statement_date: Date | None) -> str:
    payload: dict[str, object] = {
        "afirmacion": claim,
        "explicacion": explanation,
        "fragmentos": [
            {
                "n": item.index,
                "titulo": item.title,
                "sitio": host_of(item.url) or "",
                "tipo": SOURCE_TIER_TAGS.get(item.tier or "", ""),
                "fecha": item.date,
                "texto": item.snippet,
            }
            for item in items
        ],
    }
    if statement_date is not None:
        payload["fecha_de_la_declaracion"] = statement_date.isoformat()
    return json.dumps(payload, ensure_ascii=False, indent=1)
