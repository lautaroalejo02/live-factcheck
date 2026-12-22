"""A deliberately slow HTTP client for one site: robots.txt, disk cache, hard rate limit.

Used by `factclip discover` to read Chequeado. Rules it enforces:

- A generic User-Agent that names the tool, not a browser and not another crawler.
- robots.txt is read first and obeyed, including `*` and `$` patterns, which the
  standard library's `urllib.robotparser` does not understand. A disallowed URL
  raises `Disallowed`; nothing tries to get around it.
- URLs with a query string are never requested (Chequeado's robots.txt disallows
  `/*?*`, and this client refuses them for any site).
- At most `max_requests` network requests per run, at least `min_interval_s` apart.
  Cache hits do not count.
- Every response body is cached on disk with its fetch time. A fresh cache entry
  is used instead of the network.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

USER_AGENT = "factclip/0.1 (offline fact-check video tool; low-rate, cached)"
ROBOTS_TTL_S = 24 * 3600


class FetchError(RuntimeError):
    pass


class Disallowed(FetchError):
    pass


class BudgetExceeded(FetchError):
    pass


# --- robots.txt ------------------------------------------------------------------


@dataclass
class RobotsGroup:
    agents: list[str]
    rules: list[tuple[bool, str]] = field(default_factory=list)  # (allow, pattern)


def parse_robots(text: str) -> list[RobotsGroup]:
    groups: list[RobotsGroup] = []
    current: RobotsGroup | None = None
    last_was_agent = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if current is None or not last_was_agent:
                current = RobotsGroup(agents=[])
                groups.append(current)
            current.agents.append(value.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if current is None:
            continue
        if key in {"allow", "disallow"} and value:
            current.rules.append((key == "allow", value))
    return groups


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    regex = "".join(".*" if char == "*" else re.escape(char) for char in body)
    return re.compile(regex + ("$" if anchored else ""))


def robots_allows(groups: list[RobotsGroup], agent: str, path: str) -> bool:
    """Google's rules: the most specific agent group; the longest matching rule wins; allow wins ties."""

    agent = agent.lower()
    specific = [group for group in groups if any(name != "*" and name in agent for name in group.agents)]
    chosen = specific or [group for group in groups if "*" in group.agents]
    best: tuple[int, bool] | None = None
    for group in chosen:
        for allow, pattern in group.rules:
            if _pattern_regex(pattern).match(path):
                key = (len(pattern), allow)
                if best is None or key > best:
                    best = key
    return True if best is None else best[1]


# --- the client ------------------------------------------------------------------


Transport = Callable[[str, dict[str, str]], tuple[int, str]]


def httpx_transport(timeout_s: float = 20.0) -> Transport:
    def get(url: str, headers: dict[str, str]) -> tuple[int, str]:
        response = httpx.get(url, headers=headers, timeout=timeout_s, follow_redirects=False)
        return response.status_code, response.text

    return get


class PoliteClient:
    def __init__(
        self,
        base_url: str,
        cache_dir: Path,
        *,
        max_requests: int = 6,
        min_interval_s: float = 1.5,
        transport: Transport | None = None,
        offline: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = lambda message: None,
    ) -> None:
        self.base = base_url.rstrip("/")
        self.host = urlsplit(self.base).hostname or ""
        self.cache_dir = Path(cache_dir)
        self.max_requests = max_requests
        self.min_interval_s = max(1.0, min_interval_s)
        self.transport = transport or httpx_transport()
        self.offline = offline
        self.clock = clock
        self.sleep = sleep
        self.log = log
        self.requests_made = 0
        self.cache_hits = 0
        self._last_request: float | None = None
        self._robots: list[RobotsGroup] | None = None

    def _cache_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode()).hexdigest()[:24]
        return self.cache_dir / f"{digest}.json"

    def cached(self, url: str, ttl_s: float | None) -> str | None:
        """A cached body if present and fresh. Does not touch the network."""

        return self._read_cache(url, ttl_s)

    def _read_cache(self, url: str, ttl_s: float | None) -> str | None:
        path = self._cache_path(url)
        if not path.exists():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        age = time.time() - float(entry.get("fetched_at", 0))
        if self.offline or ttl_s is None or age <= ttl_s:
            return entry.get("body")
        return None

    def _write_cache(self, url: str, body: str) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        entry = {"url": url, "fetched_at": time.time(), "body": body}
        self._cache_path(url).write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")

    def _network(self, url: str) -> str:
        if self.offline:
            raise FetchError(f"offline and not cached: {url}")
        if self.requests_made >= self.max_requests:
            raise BudgetExceeded(f"request budget of {self.max_requests} used up; not fetching {url}")
        if self._last_request is not None:
            wait = self.min_interval_s - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self.requests_made += 1
        self.log(f"GET {url}")
        try:
            status, body = self.transport(url, {"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9"})
        finally:
            self._last_request = self.clock()
        if status != 200:
            raise FetchError(f"{url} answered HTTP {status}")
        return body

    def robots(self) -> list[RobotsGroup]:
        if self._robots is None:
            url = f"{self.base}/robots.txt"
            body = self._read_cache(url, ROBOTS_TTL_S)
            if body is None:
                body = self._network(url)
                self._write_cache(url, body)
            else:
                self.cache_hits += 1
            self._robots = parse_robots(body)
        return self._robots

    def check(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.hostname != self.host or parts.scheme != "https":
            raise Disallowed(f"{url} is not on https://{self.host}")
        if parts.query or "?" in url:
            raise Disallowed(f"{url} has a query string; this client never requests those")
        if not robots_allows(self.robots(), USER_AGENT, parts.path or "/"):
            raise Disallowed(f"robots.txt disallows {parts.path} for generic agents")

    def get(self, url: str, *, ttl_s: float | None) -> str:
        """Body of `url`, from a fresh cache entry or the network. `ttl_s=None` means any cached copy will do."""

        self.check(url)
        cached = self._read_cache(url, ttl_s)
        if cached is not None:
            self.cache_hits += 1
            return cached
        body = self._network(url)
        self._write_cache(url, body)
        return body

    def budget_left(self) -> int:
        return max(0, self.max_requests - self.requests_made)
