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
"""

import httpx

from live_factcheck.config import key_configured
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.http import SEARCH_TIMEOUT_S, bearer, post_json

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
) -> dict[str, object]:
    body: dict[str, object] = {"query": query, "search_type": "fast", "max_results": max(1, min(20, max_results))}
    if country and country.strip():
        body["country"] = country.strip().upper()
    if max_tokens_per_page:
        body["max_tokens_per_page"] = max_tokens_per_page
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


def render_snippets(payload: dict[str, object]) -> str:
    raw = payload.get("results")
    if not isinstance(raw, list):
        return ""
    lines: list[str] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        url = str(item.get("url") or "")
        date = item.get("date") or item.get("last_updated") or ""
        snippet = str(item.get("snippet") or item.get("text") or "").strip()
        if len(snippet) > SNIPPET_CHAR_LIMIT:
            snippet = snippet[:SNIPPET_CHAR_LIMIT].rstrip() + "…"
        dated = f" [{date}]" if isinstance(date, str) and date else ""
        lines.append(f"[{index}] {title} ({url}){dated}\n{snippet}".strip())
    return "\n\n".join(lines)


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

    async def search(self, query: str) -> dict[str, object]:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-fast", "PERPLEXITY_API_KEY")
        payload = await post_json(
            "perplexity-fast",
            self.url,
            headers=bearer(self.api_key),
            body=build_fast_search_request(query, max_results=self.max_results, country=self.country),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        if not isinstance(payload.get("results"), list):
            raise ProviderUnavailable("perplexity-fast", "response has no results array")
        return payload
