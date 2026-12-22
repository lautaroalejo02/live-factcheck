"""Perplexity Fast Search transport.

Confirmed against https://docs.perplexity.ai/api-reference/search-post and
https://docs.perplexity.ai/docs/search/fast-search (checked 2026-12-18):

POST {PERPLEXITY_BASE_URL}/search  (default https://api.perplexity.ai/search)
Auth: Authorization: Bearer $PERPLEXITY_API_KEY
Body: {"query": "...", "search_type": "fast", "max_results": 5,
       "country": "AR", "max_tokens_per_page": 512}
      `search_type` is web | fast | people. `max_results` is 1-20 for fast.
Response: {"id": "...", "results": [{"title", "url", "snippet", "date", "last_updated"}]}
      `title`, `url`, `snippet` are required on each result; dates may be null.

Fast Search is billed per successful request ($1 per 1,000; 429s are not
billed). It does not return a verdict. The fact checker pairs it with an
evidence judge (Decider, or Jev when configured).

Domain filter, confirmed against https://docs.perplexity.ai/api-reference/search-post
and https://docs.perplexity.ai/docs/search/filters/domain-filter.md (checked
2026-12-18):

- Parameter: `search_domain_filter`, an array of strings (each at most 253
  characters, at most 200 entries).
- Allowlist: a bare entry (`"nature.com"`) returns results only from the listed
  entries. Denylist: prefix an entry with `-` (`"-reddit.com"`) to return
  results from anywhere except it. Allow and deny entries may be mixed; the
  docs do not say how a conflict between two entries is resolved.
- Entries are written without protocol or `www`. A root domain matches its
  subdomains (`wikipedia.org` matches `en.wikipedia.org`). Paths and TLDs are
  allowed as entries; this code sends bare domains only.
- NOT stated in the docs: whether a leading `www.` or an uppercase letter is
  normalized, whether the filter shrinks the result count below `max_results`,
  and, beyond one summary line on the Fast Search page ("Restrict Fast Search
  results by date, language, and domain"), no `search_type: "fast"` example
  shows it. The reference schema does not restrict it to a search type. Hence
  the fact checker never relies on the filter alone: it drops blocked domains
  from the results itself and re-ranks by tier (`source_priority.py`), so a
  filter that is ignored or errors costs only the second search.

`PerplexityFastSearch.search` sends `search_domain_filter` only when asked, so
the default request body is the same as before the filter existed.
"""

from collections.abc import Sequence
from datetime import date as Date

import httpx

from live_factcheck.config import key_configured
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.http import SEARCH_TIMEOUT_S, bearer, post_json
from live_factcheck.providers.prompts import SOURCE_PRIORITY_NOTE
from live_factcheck.providers.source_priority import MAX_DOMAIN_FILTER_ENTRIES, SourcePolicy
from live_factcheck.statement_context import parse_statement_date

AFTER_STATEMENT_TAG = "POSTERIOR A LA DECLARACIÓN"

DEFAULT_BASE_URL = "https://api.perplexity.ai"
# Keeps each page's extracted text short so the evidence judge stays fast.
MAX_TOKENS_PER_PAGE = 512
# Hard cap per snippet in the judge's state, whatever the vendor returns.
SNIPPET_CHAR_LIMIT = 1200


def build_fast_search_request(
    query: str,
    *,
    max_results: int = 5,
    country: str | None = None,
    max_tokens_per_page: int | None = MAX_TOKENS_PER_PAGE,
    domain_filter: Sequence[str] | None = None,
) -> dict[str, object]:
    body: dict[str, object] = {"query": query, "search_type": "fast", "max_results": max(1, min(20, max_results))}
    if country and country.strip():
        body["country"] = country.strip().upper()
    if max_tokens_per_page:
        body["max_tokens_per_page"] = max_tokens_per_page
    if domain_filter:
        body["search_domain_filter"] = list(domain_filter)[:MAX_DOMAIN_FILTER_ENTRIES]
    return body


def parse_search_results(payload: dict[str, object]) -> list[SourceLink]:
    raw = payload.get("results")
    if not isinstance(raw, list):
        return []
    sources: list[SourceLink] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        title = item.get("title") or url
        if isinstance(url, str) and isinstance(title, str) and url and url not in seen:
            seen.add(url)
            sources.append(SourceLink(title=title, url=url))
    return sources


def render_snippets(
    payload: dict[str, object],
    policy: SourcePolicy | None = None,
    statement_date: Date | None = None,
) -> str:
    """Numbered snippets for the evidence judge and the escalator.

    With a `policy`, a snippet from an official source, an international body, or
    a fact-checker is tagged in Spanish (`FUENTE OFICIAL` and so on), and one
    note line explains how to weigh the tags. The note is added only when at
    least one snippet carries a tag, so a search that found none costs no tokens.

    With a `statement_date`, a snippet whose own ISO date is later than it carries
    `POSTERIOR A LA DECLARACIÓN` next to its date. Snippets without a parseable date
    are left as they are: nothing is guessed about them. Without a date the output
    is unchanged.
    """

    raw = payload.get("results")
    if not isinstance(raw, list):
        return ""
    lines: list[str] = []
    tagged = False
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        url = str(item.get("url") or "")
        tag = policy.tag_for(url) if policy is not None and url else None
        tagged = tagged or tag is not None
        date = item.get("date") or item.get("last_updated") or ""
        snippet = str(item.get("snippet") or item.get("text") or "").strip()
        if len(snippet) > SNIPPET_CHAR_LIMIT:
            snippet = snippet[:SNIPPET_CHAR_LIMIT].rstrip() + "…"
        dated = f" [{date}]" if isinstance(date, str) and date else ""
        if dated and statement_date is not None:
            published = parse_statement_date(date) if isinstance(date, str) else None
            if published is not None and published > statement_date:
                dated = f" [{date} · {AFTER_STATEMENT_TAG}]"
        label = f"{tag} · " if tag else ""
        lines.append(f"[{index}] {label}{title} ({url}){dated}\n{snippet}".strip())
    if tagged:
        lines.insert(0, SOURCE_PRIORITY_NOTE)
    return "\n\n".join(lines)


def merge_results(*payloads: dict[str, object]) -> list[object]:
    """Concatenate the `results` arrays of several payloads, in order. Ranking drops duplicate URLs."""

    merged: list[object] = []
    for payload in payloads:
        raw = payload.get("results")
        if isinstance(raw, list):
            merged.extend(raw)
    return merged


class PerplexityFastSearch:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        max_results: int = 5,
        country: str | None = "AR",
        client: httpx.AsyncClient | None = None,
        timeout_s: float = SEARCH_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.max_results = max_results
        self.country = country
        self.client = client
        self.timeout_s = timeout_s

    @property
    def url(self) -> str:
        return f"{self.base_url}/search"

    async def search(
        self,
        query: str,
        *,
        domain_filter: Sequence[str] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, object]:
        """One Fast Search. `domain_filter` is sent as `search_domain_filter` (allow, or `-deny` entries)."""

        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-fast", "PERPLEXITY_API_KEY")
        payload = await post_json(
            "perplexity-fast",
            self.url,
            headers=bearer(self.api_key),
            body=build_fast_search_request(
                query,
                max_results=self.max_results,
                country=self.country,
                domain_filter=domain_filter,
            ),
            timeout_s=self.timeout_s if timeout_s is None else timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        if not isinstance(payload.get("results"), list):
            raise ProviderUnavailable("perplexity-fast", "response has no results array")
        return payload
