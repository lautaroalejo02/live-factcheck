"""Source priority for the fact-check lane: which search results to trust first.

Perplexity Fast Search returns whatever ranks well on the open web. For
Argentine politics that is often a news article quoting a statistic, not the
statistic. This module holds the curated list of domains to prefer, the match
rules, and the re-ranking that runs on the search results before the evidence
judge and the card see them.

Tiers, best first (`TIERS`):

- `official`: Argentine government, central bank, official statistics,
  Congress, the official gazette.
- `international`: multilateral bodies that publish comparable statistics.
- `fact_checker`: Chequeado, AFP Factual, LatamChequea.
- `government_statement`: the government's own communication: press releases,
  news and speeches (`casarosada.gob.ar`, and paths such as
  `argentina.gob.ar/noticias/...` or a ministry's `/prensa/` pages on the
  executive hosts in `GOVERNMENT_PRESS_HOSTS`). It is what the claimant says
  about itself, not independent evidence: ranked below fact-checkers, never
  authoritative, and tagged for the judge as such. Statistics and legal sources
  (INDEC, BCRA, Boletín Oficial, datos.gob.ar, Infoleg...) stay `official`
  whatever their path.
- `media`: reference outlets. Ranked above unlisted domains, below all of the
  above, and never tagged for the judge.

An operator list (`SOURCE_PRIORITY_DOMAINS`) replaces the defaults. A custom
entry that is not tiered (`domain:tier`) and is not a known default gets the
`priority` tier: ranked after fact-checkers and before media.

Matching is on the URL's host, never on a substring: a host matches a listed
domain when it is equal to it or ends with `.` plus it. So `www.indec.gob.ar`
and `https://INDEC.gob.ar:443/x` match `indec.gob.ar`, while
`notindec.gob.ar.example.com`, `indec.gob.ar.evil.test`, `evilindec.gob.ar` and
`https://indec.gob.ar@evil.test/` do not. When several listed domains match, the
longest (most specific) wins. A blocked domain always wins over a priority one.

Perplexity's `search_domain_filter` takes the same bare-domain form, see
`providers/perplexity_search.py`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from live_factcheck.providers.prompts import SOURCE_TIER_TAGS

logger = logging.getLogger(__name__)

TIERS: tuple[str, ...] = ("official", "international", "fact_checker", "priority", "government_statement", "media")
# Tiers that count as "authoritative": a result from one of them satisfies the
# policy, and only they are sent in the second search's allowlist. `media` is
# ranked above unlisted domains but is not enough to skip the second search.
AUTHORITATIVE_TIERS: frozenset[str] = frozenset({"official", "international", "fact_checker", "priority"})

# Curated defaults. Every domain was resolved in DNS (and, where the site answers
# automated requests, fetched) on 2026-12-18. Order inside a tier is the order
# the second search lists them.
DEFAULT_PRIORITY_DOMAINS: dict[str, tuple[str, ...]] = {
    "official": (
        "indec.gob.ar",  # national statistics institute
        "bcra.gob.ar",  # central bank
        "argentina.gob.ar",  # national portal; ministries (economía, trabajo, capital humano) live here
        "boletinoficial.gob.ar",  # official gazette
        "datos.gob.ar",  # open data portal
        "infoleg.gob.ar",  # legislation database
        "saij.gob.ar",  # legal information system
        "presupuestoabierto.gob.ar",  # national budget
        "economia.gob.ar",  # Ministerio de Economía (legacy host)
        "trabajo.gob.ar",  # labor secretariat (legacy host)
        "arca.gob.ar",  # tax and customs agency
        "afip.gob.ar",  # former tax agency, still linked
        "anses.gob.ar",  # social security
        "hcdn.gob.ar",  # Cámara de Diputados
        "diputados.gob.ar",
        "senado.gob.ar",  # Senado
        "congreso.gob.ar",
        "opc.gob.ar",  # Congress budget office
        "csjn.gov.ar",  # Corte Suprema
    ),
    "international": (
        "worldbank.org",
        "imf.org",
        "cepal.org",
        "oecd.org",
        "un.org",
        "ilo.org",
        "who.int",
        "fao.org",
        "unicef.org",
        "undp.org",
        "unesco.org",
        "iadb.org",
    ),
    "fact_checker": (
        "chequeado.com",
        "factual.afp.com",
        "latamchequea.com",
    ),
    "government_statement": (
        "casarosada.gob.ar",  # presidency: speeches, announcements, press
    ),
    "media": (
        "lanacion.com.ar",
        "clarin.com",
        "infobae.com",
        "ambito.com",
        "cronista.com",
        "pagina12.com.ar",
        "perfil.com",
        "eldiarioar.com",
        "reuters.com",
        "apnews.com",
        "bbc.com",
    ),
}

# Executive-branch hosts whose press, news and speech pages are the government's own
# statements. A URL on one of these hosts (or a subdomain) whose path has one of the
# segments below is `government_statement`; the rest of the host keeps its tier.
# Statistical and legal hosts (indec, bcra, boletinoficial, datos, infoleg, ...) are
# deliberately absent: their releases are the data.
GOVERNMENT_PRESS_HOSTS: tuple[str, ...] = (
    "argentina.gob.ar",
    "economia.gob.ar",
    "trabajo.gob.ar",
    "anses.gob.ar",
    "arca.gob.ar",
    "afip.gob.ar",
)
GOVERNMENT_PRESS_SEGMENTS: frozenset[str] = frozenset(
    {"noticias", "noticia", "prensa", "discursos", "discurso", "comunicados", "comunicado", "gacetillas", "gacetilla", "anuncios"}
)

# Perplexity documents at most 200 entries in `search_domain_filter`.
MAX_DOMAIN_FILTER_ENTRIES = 200

_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


@dataclass(frozen=True)
class PriorityDomain:
    domain: str
    tier: str


def _ascii_host(host: str) -> str:
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def host_of(url: str) -> str | None:
    """Lowercase ASCII host of `url`, without port, userinfo, or a trailing dot. None if it has none."""

    text = url.strip()
    if not text:
        return None
    if "://" not in text and not text.startswith("//"):
        text = f"//{text}"
    try:
        host = urlsplit(text).hostname
    except ValueError:
        return None
    if not host:
        return None
    return _ascii_host(host.rstrip(".").lower()) or None


def path_segments(url: str) -> list[str]:
    """Lowercase, non-empty path segments of `url` (no query or fragment)."""

    text = url.strip()
    if "://" not in text and not text.startswith("//"):
        text = f"//{text}"
    try:
        path = urlsplit(text).path
    except ValueError:
        return []
    return [segment for segment in path.lower().split("/") if segment]


def is_government_press(url: str) -> bool:
    """True for a press, news or speech page on an executive-branch host (see `GOVERNMENT_PRESS_HOSTS`)."""

    host = host_of(url)
    if host is None or not any(host_matches(host, domain) for domain in GOVERNMENT_PRESS_HOSTS):
        return False
    return any(segment in GOVERNMENT_PRESS_SEGMENTS for segment in path_segments(url))


def normalize_domain(value: str) -> str | None:
    """Reduce an operator entry (`https://www.INDEC.gob.ar/x`) to a bare domain, or None if invalid."""

    host = host_of(value)
    if host is None:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host if _DOMAIN_RE.match(host) else None


def host_matches(host: str, domain: str) -> bool:
    """True when `host` is `domain` or one of its subdomains. A plain suffix is not enough."""

    return host == domain or host.endswith(f".{domain}")


def _split_entries(raw: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,\n;]", raw) if part.strip()]


def parse_blocked_domains(raw: str) -> tuple[list[str], list[str]]:
    """`(domains, rejected entries)`. Duplicates are dropped, order is kept."""

    domains: list[str] = []
    rejected: list[str] = []
    for entry in _split_entries(raw):
        domain = normalize_domain(entry)
        if domain is None:
            rejected.append(entry)
        elif domain not in domains:
            domains.append(domain)
    return domains, rejected


def default_priority_domains() -> list[PriorityDomain]:
    return [PriorityDomain(domain, tier) for tier in TIERS if tier in DEFAULT_PRIORITY_DOMAINS for domain in DEFAULT_PRIORITY_DOMAINS[tier]]


def parse_priority_domains(raw: str) -> tuple[list[PriorityDomain], list[str]]:
    """Parse `SOURCE_PRIORITY_DOMAINS`: `domain` or `domain:tier`, comma or newline separated.

    A bare entry keeps its default tier when it is one of the curated domains
    and is `priority` otherwise. An unknown tier name rejects the entry.
    Returns `(entries in the order given, rejected entries)`.
    """

    known = {item.domain: item.tier for item in default_priority_domains()}
    entries: list[PriorityDomain] = []
    rejected: list[str] = []
    seen: set[str] = set()
    for entry in _split_entries(raw):
        name, _, tier_text = entry.rpartition(":") if _is_tier_suffix(entry) else (entry, "", "")
        tier_name = tier_text.strip().lower()
        domain = normalize_domain(name)
        if domain is None or (tier_name and tier_name not in TIERS):
            rejected.append(entry)
            continue
        if domain in seen:
            continue
        seen.add(domain)
        entries.append(PriorityDomain(domain, tier_name or known.get(domain, "priority")))
    return entries, rejected


def _is_tier_suffix(entry: str) -> bool:
    """`indec.gob.ar:official` carries a tier. `host:8080` and `https://host` do not."""

    _, sep, tail = entry.rpartition(":")
    return bool(sep) and not tail.strip().isdigit() and "/" not in tail


class SourcePolicy:
    """Tier lookup, blocklist, re-ranking and the second-search allowlist."""

    def __init__(
        self,
        priority: Sequence[PriorityDomain] | None = None,
        blocked: Iterable[str] = (),
    ) -> None:
        entries = default_priority_domains() if priority is None else list(priority)
        self.blocked: tuple[str, ...] = tuple(blocked)
        self.priority: tuple[PriorityDomain, ...] = tuple(entries)
        self._tier_by_domain = {entry.domain: entry.tier for entry in entries}
        # Longest domain first, so the most specific entry wins a lookup.
        self._lookup = sorted(self._tier_by_domain.items(), key=lambda item: len(item[0]), reverse=True)

    @classmethod
    def from_settings(cls, settings: object) -> "SourcePolicy":
        raw_priority = str(getattr(settings, "source_priority_domains", "") or "")
        raw_blocked = str(getattr(settings, "source_blocked_domains", "") or "")
        priority: list[PriorityDomain] | None = None
        if raw_priority.strip():
            priority, rejected = parse_priority_domains(raw_priority)
            if rejected:
                logger.warning("SOURCE_PRIORITY_DOMAINS: ignored %d invalid entries", len(rejected))
        blocked, rejected_blocked = parse_blocked_domains(raw_blocked)
        if rejected_blocked:
            logger.warning("SOURCE_BLOCKED_DOMAINS: ignored %d invalid entries", len(rejected_blocked))
        return cls(priority, blocked)

    # -- lookup

    def is_blocked(self, url: str) -> bool:
        host = host_of(url)
        return host is not None and any(host_matches(host, domain) for domain in self.blocked)

    def tier_of(self, url: str) -> str | None:
        """Tier of the best matching listed domain, or None. A blocked host has no tier.

        A government press, news or speech path (`is_government_press`) is
        `government_statement` before any host entry is consulted, so
        `argentina.gob.ar/noticias/...` is not `official` while
        `argentina.gob.ar/economia/ipc` is.
        """

        host = host_of(url)
        if host is None or any(host_matches(host, domain) for domain in self.blocked):
            return None
        if is_government_press(url):
            return "government_statement"
        for domain, tier in self._lookup:
            if host_matches(host, domain):
                return tier
        return None

    def tier_rank(self, tier: str | None) -> int:
        return TIERS.index(tier) if tier in TIERS else len(TIERS)

    # -- results

    def rank_results(self, results: Iterable[object], *, limit: int | None = None) -> list[dict[str, object]]:
        """Drop blocked and duplicate-URL results, then order by tier. Ties keep the vendor's order."""

        kept: list[tuple[int, int, dict[str, object]]] = []
        seen: set[str] = set()
        for index, item in enumerate(results):
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if isinstance(url, str) and url:
                if url in seen or self.is_blocked(url):
                    continue
                seen.add(url)
                rank = self.tier_rank(self.tier_of(url))
            else:
                rank = len(TIERS)
            kept.append((rank, index, item))
        kept.sort(key=lambda row: (row[0], row[1]))
        ranked = [item for _, _, item in kept]
        return ranked if limit is None else ranked[: max(0, limit)]

    def has_authoritative(self, results: Iterable[object]) -> bool:
        for item in results:
            url = item.get("url") if isinstance(item, dict) else None
            if isinstance(url, str) and self.tier_of(url) in AUTHORITATIVE_TIERS:
                return True
        return False

    # -- request filters

    def allowlist(self) -> list[str]:
        """Authoritative domains minus blocked ones, best tier first, capped at Perplexity's limit."""

        ordered = sorted(
            (entry for entry in self.priority if entry.tier in AUTHORITATIVE_TIERS),
            key=lambda entry: self.tier_rank(entry.tier),
        )
        domains = [
            entry.domain
            for entry in ordered
            if not any(host_matches(entry.domain, blocked) for blocked in self.blocked)
        ]
        return domains[:MAX_DOMAIN_FILTER_ENTRIES]

    def denylist(self) -> list[str]:
        """Blocked domains in Perplexity's `-domain` form."""

        return [f"-{domain}" for domain in self.blocked[:MAX_DOMAIN_FILTER_ENTRIES]]

    # -- judge input

    def tag_for(self, url: str) -> str | None:
        """Spanish label the evidence judge sees next to a snippet, or None for untagged tiers."""

        tier = self.tier_of(url)
        return SOURCE_TIER_TAGS.get(tier) if tier is not None else None
