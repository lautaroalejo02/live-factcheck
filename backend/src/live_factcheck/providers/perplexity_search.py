"""Perplexity Fast Search skeleton.

POST https://api.perplexity.ai/search
Auth: Authorization: Bearer $PERPLEXITY_API_KEY
Body: {"query": "...", "search_type": "fast", "max_results": 5}

Fast Search is billed per successful request (published list price $1 per 1,000
requests) and returns the same result shape as standard web search. It does not
return a verdict. Pair it with JevEvidenceJudge. Confirm the result JSON against
the current Search API docs before relying on field names; `parse_results`
accepts the common `results[]` shape with `title` and `url`.
"""

from live_factcheck.config import key_configured
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import ProviderNotConfigured


def build_fast_search_request(query: str, *, max_results: int = 5) -> dict[str, object]:
    return {"query": query, "search_type": "fast", "max_results": max_results}


def parse_search_results(payload: dict[str, object]) -> list[SourceLink]:
    raw = payload.get("results")
    if not isinstance(raw, list):
        return []
    sources: list[SourceLink] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        title = item.get("title") or url
        if isinstance(url, str) and isinstance(title, str) and url:
            sources.append(SourceLink(title=title, url=url))
    return sources


def render_snippets(payload: dict[str, object]) -> str:
    raw = payload.get("results")
    if not isinstance(raw, list):
        return ""
    lines: list[str] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or ""
        url = item.get("url") or ""
        snippet = item.get("snippet") or item.get("text") or ""
        lines.append(f"- {title} ({url}) {snippet}".strip())
    return "\n".join(lines)


class PerplexityFastSearch:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    async def search(self, query: str) -> dict[str, object]:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-fast", "PERPLEXITY_API_KEY")
        raise NotImplementedError("Perplexity Fast HTTP is a Track C task. POST build_fast_search_request.")
