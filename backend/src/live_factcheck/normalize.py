"""Claim keys and verbatim-quote matching."""

import hashlib
import re

_NON_ALNUM = re.compile(r"[^a-z0-9\s]+")
_WS = re.compile(r"\s+")


def collapse_ws(text: str) -> str:
    return _WS.sub(" ", text).strip()


def normalize_claim(text: str) -> str:
    """Stable cache and ledger key. Case and punctuation do not matter."""

    lowered = collapse_ws(text).lower()
    cleaned = _NON_ALNUM.sub(" ", lowered)
    return collapse_ws(cleaned)


def claim_hash(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
