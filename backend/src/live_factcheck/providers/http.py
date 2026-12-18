"""Shared JSON-over-HTTPS transport for live lane providers.

Every live adapter posts JSON and reads JSON. This module turns every transport
failure (timeout, connection error, non-2xx status, body that is not a JSON
object) into `ProviderUnavailable`, which the pipeline catches per lane. No
other exception type escapes, so a vendor hiccup never kills the WebSocket.

Error messages carry the HTTP status and the vendor's short error text. They
never carry request headers. The caller passes its secret so it can be scrubbed
from any vendor text that might echo it back.

Clients: a provider may be handed an `httpx.AsyncClient` (tests pass one built
on `httpx.MockTransport`). Otherwise it uses `shared_client()`, one pooled
client per running event loop, so repeated calls reuse TLS connections.
`override_transport` swaps the transport of that shared client in tests.
"""

from __future__ import annotations

import asyncio
import json
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

from live_factcheck.providers.base import ProviderUnavailable

SEARCH_TIMEOUT_S = 5.0
TRIAGE_TIMEOUT_S = 6.0
EVIDENCE_TIMEOUT_S = 8.0
REWRITE_TIMEOUT_S = 12.0
ESCALATION_TIMEOUT_S = 45.0

_ERROR_TEXT_LIMIT = 200

# One retry on HTTP 429, after the vendor's Retry-After (seconds) capped at this many seconds.
RATE_LIMIT_RETRIES = 1
RATE_LIMIT_MAX_WAIT_S = 2.0
RATE_LIMIT_DEFAULT_WAIT_S = 0.5

_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = weakref.WeakKeyDictionary()
_transport_override: httpx.AsyncBaseTransport | None = None


def shared_client() -> httpx.AsyncClient:
    """One pooled client per running loop. Tests can swap its transport."""

    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(transport=_transport_override) if _transport_override else httpx.AsyncClient()
        _clients[loop] = client
    return client


@contextmanager
def override_transport(transport: httpx.AsyncBaseTransport) -> Iterator[None]:
    """Route every provider that has no injected client through `transport`."""

    global _transport_override
    previous = _transport_override
    _transport_override = transport
    _clients.clear()
    try:
        yield
    finally:
        _transport_override = previous
        _clients.clear()


def _retry_delay_s(response: httpx.Response) -> float:
    raw = response.headers.get("retry-after", "")
    try:
        wait = float(raw)
    except ValueError:
        wait = RATE_LIMIT_DEFAULT_WAIT_S
    return max(0.0, min(RATE_LIMIT_MAX_WAIT_S, wait))


def _redact(text: str, secret: str | None) -> str:
    if secret and secret.strip():
        text = text.replace(secret.strip(), "[redacted]")
    return text


def _vendor_error_text(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return ""
    if not isinstance(payload, dict):
        return ""
    error = payload.get("error")
    if isinstance(error, dict):
        parts = [str(error.get(key)) for key in ("type", "code", "message") if error.get(key)]
        return ": ".join(parts)
    if isinstance(error, str):
        return error
    detail = payload.get("detail") or payload.get("message")
    return detail if isinstance(detail, str) else ""


async def post_json(
    provider: str,
    url: str,
    *,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout_s: float,
    client: httpx.AsyncClient | None = None,
    secret: str | None = None,
) -> dict[str, Any]:
    """POST `body` as JSON and return the decoded object, or raise ProviderUnavailable."""

    http = client or shared_client()
    attempt = 0
    while True:
        try:
            response = await http.post(url, json=body, headers=headers, timeout=httpx.Timeout(timeout_s))
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(provider, f"timed out after {timeout_s:g}s ({type(exc).__name__})") from None
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(provider, f"transport error ({type(exc).__name__})") from None
        if response.status_code != 429 or attempt >= RATE_LIMIT_RETRIES:
            break
        # A rate-limited request is not billed and usually clears within a second.
        attempt += 1
        await asyncio.sleep(_retry_delay_s(response))

    if response.status_code < 200 or response.status_code >= 300:
        detail = f"HTTP {response.status_code}"
        vendor = _redact(_vendor_error_text(response), secret)[:_ERROR_TEXT_LIMIT]
        if vendor:
            detail = f"{detail} {vendor}"
        raise ProviderUnavailable(provider, detail)

    try:
        payload = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        raise ProviderUnavailable(provider, "response body is not JSON") from None
    if not isinstance(payload, dict):
        raise ProviderUnavailable(provider, "response body is not a JSON object")
    return payload


def bearer(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key.strip()}", "Content-Type": "application/json"}
