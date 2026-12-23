"""Readable JSON for files people edit by hand.

Like `json.dumps(indent=2)`, except a small object whose values are all scalars
(a word, a source) stays on one line, so a transcript does not take six lines per word.
"""

from __future__ import annotations

import json
from typing import Any

_INLINE_MAX_KEYS = 5


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def pretty_json(value: Any, indent: int = 0) -> str:
    pad = "  " * indent
    inner = "  " * (indent + 1)
    if isinstance(value, dict):
        if not value:
            return "{}"
        if len(value) <= _INLINE_MAX_KEYS and all(_scalar(item) for item in value.values()) and indent > 1:
            return json.dumps(value, ensure_ascii=False)
        items = [f"{inner}{json.dumps(key, ensure_ascii=False)}: {pretty_json(item, indent + 1)}" for key, item in value.items()]
        return "{\n" + ",\n".join(items) + "\n" + pad + "}"
    if isinstance(value, list):
        if not value:
            return "[]"
        if all(_scalar(item) for item in value):
            return json.dumps(value, ensure_ascii=False)
        items = [f"{inner}{pretty_json(item, indent + 1)}" for item in value]
        return "[\n" + ",\n".join(items) + "\n" + pad + "]"
    return json.dumps(value, ensure_ascii=False)
