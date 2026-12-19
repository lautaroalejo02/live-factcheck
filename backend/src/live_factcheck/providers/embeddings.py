"""Claim embedders for the contradiction ledger.

`EMBEDDING_PROVIDER` picks one:

- `hashing` (default): a lexical baseline so the ledger runs with no model
  download and no key. It is not a semantic encoder: two sentences are close
  only when they share words.
- `perplexity`: Perplexity's embeddings API. Semantic and multilingual, one
  HTTP call per claim, uses `PERPLEXITY_API_KEY`.
- `local`: a multilingual sentence model run on this machine through
  `fastembed` (ONNX, CPU). No key. Optional extra: `pip install -e ".[local]"`.
  The package is imported only when this provider is selected.

Perplexity, confirmed against https://docs.perplexity.ai/api-reference/embeddings-post
and https://docs.perplexity.ai/docs/embeddings/quickstart.md (checked 2026-12-18):

POST {PERPLEXITY_BASE_URL}/v1/embeddings  (default https://api.perplexity.ai/v1/embeddings)
Auth: Authorization: Bearer $PERPLEXITY_API_KEY
Body: {"model", "input": str | [str], "input_type": "query" | "document",
       "dimensions"?: int, "encoding_format"?: "base64_int8" | "base64_binary"}
      `input_type` is required for pplx-embed-v2 models. `float` is not an
      encoding option (400). Default encoding is base64_int8.
Response: {"object": "list", "model", "data": [{"object": "embedding", "index",
           "embedding": "<base64 of signed int8, one byte per dimension>"}],
           "usage": {"prompt_tokens", "total_tokens", "cost": {...}}}
Models: pplx-embed-v2-context-0.6b (1024 dims, recommended default),
        pplx-embed-v2-context-9b (2048 or 1024), pplx-embed-v1-0.6b (1024),
        pplx-embed-v1-4b (2560). v1 is phased out during 2027.
Price: pplx-embed-v2-context-0.6b is $0.02 per million input tokens.
The docs do not state which languages the models were trained on.

Every claim is both stored and searched, so every claim is embedded with the
same `input_type` (`query`: claims are one short sentence). Mixing query and
document vectors would put the two halves of a pair in different spaces.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import math
import threading
from typing import Any

import httpx

from live_factcheck.config import key_configured
from live_factcheck.normalize import normalize_claim
from live_factcheck.providers.base import EmbeddingProvider, ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.http import bearer, post_json

DEFAULT_BASE_URL = "https://api.perplexity.ai"
EMBEDDINGS_PATH = "/v1/embeddings"
DEFAULT_PERPLEXITY_MODEL = "pplx-embed-v2-context-0.6b"
PERPLEXITY_MODEL_DIMS = {
    "pplx-embed-v2-context-0.6b": 1024,
    "pplx-embed-v2-context-9b": 2048,
    "pplx-embed-v1-0.6b": 1024,
    "pplx-embed-v1-4b": 2560,
}
# One short claim. The call runs on the slow path after the fact card is sent.
EMBEDDING_TIMEOUT_S = 4.0

DEFAULT_LOCAL_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
LOCAL_MODEL_DIMS = {
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2": 384,
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": 768,
}

# Starting points, not calibrated values. Semantic encoders put unrelated
# sentences on the same topic well above zero, so the hashing threshold (0.20)
# would send almost every earlier claim to the judge. Calibrate with Track G.
PERPLEXITY_MIN_COSINE = 0.35
LOCAL_MIN_COSINE = 0.45


def embedding_space(embedder: EmbeddingProvider) -> str:
    """Stable id of the embedder's vector space. Stored next to every claim vector."""

    return embedder.space or f"{type(embedder).__name__}/{embedder.dim}"


def unit(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        return vector
    return [value / norm for value in vector]


class HashingEmbedder(EmbeddingProvider):
    def __init__(self, dim: int = 64) -> None:
        self.dim = dim
        self.space = f"hashing/{dim}"

    async def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        tokens = normalize_claim(text).split()
        grams = tokens + [f"{left}_{right}" for left, right in zip(tokens, tokens[1:], strict=False)]
        for gram in grams:
            digest = hashlib.sha256(gram.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]


def embeddings_url(base_url: str) -> str:
    return f"{base_url.rstrip('/')}{EMBEDDINGS_PATH}"


def decode_int8(encoded: str) -> list[float]:
    """base64 of signed int8 bytes -> floats. Raises ValueError on bad base64."""

    raw = base64.b64decode(encoded, validate=True)
    return [float(byte - 256 if byte > 127 else byte) for byte in raw]


class PerplexityEmbedder(EmbeddingProvider):
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_PERPLEXITY_MODEL,
        *,
        base_url: str = DEFAULT_BASE_URL,
        dimensions: int | None = None,
        min_cosine: float = PERPLEXITY_MIN_COSINE,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = EMBEDDING_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model.strip() or DEFAULT_PERPLEXITY_MODEL
        self.dimensions = dimensions
        self.dim = dimensions or PERPLEXITY_MODEL_DIMS.get(self.model, 1024)
        self.space = f"perplexity/{self.model}/{self.dim}"
        self.min_cosine = min_cosine
        self.url = embeddings_url(base_url)
        self.client = client
        self.timeout_s = timeout_s

    def build_request(self, text: str) -> dict[str, object]:
        body: dict[str, object] = {
            "model": self.model,
            "input": text,
            "encoding_format": "base64_int8",
        }
        if self.model.startswith("pplx-embed-v2"):
            body["input_type"] = "query"
        if self.dimensions:
            body["dimensions"] = self.dimensions
        return body

    def parse_response(self, payload: dict[str, Any]) -> list[float]:
        """The first item's vector, as a unit vector of `dim` floats.

        Accepts the documented base64 int8 string and, defensively, a plain list of
        numbers. Anything else, or a vector of the wrong length, is ProviderUnavailable:
        a wrong-length vector must never reach the ledger.
        """

        data = payload.get("data")
        if not isinstance(data, list) or not data:
            raise ProviderUnavailable("perplexity-embeddings", "response has no data")
        items = [item for item in data if isinstance(item, dict)]
        item = next((entry for entry in items if entry.get("index") == 0), items[0] if items else None)
        if item is None:
            raise ProviderUnavailable("perplexity-embeddings", "response has no embedding")
        raw = item.get("embedding")
        if isinstance(raw, str):
            try:
                vector = decode_int8(raw)
            except (binascii.Error, ValueError):
                raise ProviderUnavailable("perplexity-embeddings", "embedding is not base64") from None
        elif isinstance(raw, list) and all(isinstance(value, (int, float)) for value in raw):
            vector = [float(value) for value in raw]
        else:
            raise ProviderUnavailable("perplexity-embeddings", "response has no embedding")
        if len(vector) != self.dim:
            raise ProviderUnavailable(
                "perplexity-embeddings", f"expected {self.dim} dimensions, got {len(vector)}"
            )
        if not any(vector):
            raise ProviderUnavailable("perplexity-embeddings", "embedding is all zeros")
        return unit(vector)

    async def embed(self, text: str) -> list[float]:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("perplexity-embeddings", "PERPLEXITY_API_KEY")
        payload = await post_json(
            "perplexity-embeddings",
            self.url,
            headers=bearer(self.api_key),
            body=self.build_request(text),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        return self.parse_response(payload)


class LocalEmbedder(EmbeddingProvider):
    """A multilingual sentence-transformers model through fastembed, on the CPU.

    The model (about 220 MB for the default) downloads on first use into
    `cache_dir` or fastembed's default cache; later runs are offline. Inference
    runs in a worker thread so the event loop keeps serving the socket.
    `model_factory` is for tests: it replaces `fastembed.TextEmbedding`.
    """

    def __init__(
        self,
        model: str = DEFAULT_LOCAL_MODEL,
        *,
        cache_dir: str | None = None,
        min_cosine: float = LOCAL_MIN_COSINE,
        model_factory: Any = None,
    ) -> None:
        self.model = model.strip() or DEFAULT_LOCAL_MODEL
        self.cache_dir = cache_dir or None
        self.dim = LOCAL_MODEL_DIMS.get(self.model, 0)
        self.space = f"local/{self.model}/{self.dim}" if self.dim else ""
        self.min_cosine = min_cosine
        self._factory = model_factory
        self._model: Any = None
        self._load_lock = threading.Lock()

    def _load(self) -> Any:
        with self._load_lock:
            if self._model is not None:
                return self._model
            factory = self._factory
            if factory is None:
                try:
                    from fastembed import TextEmbedding  # noqa: PLC0415 - optional extra
                except ImportError:
                    raise ProviderUnavailable(
                        "local-embeddings", 'fastembed is not installed (pip install -e ".[local]")'
                    ) from None
                factory = TextEmbedding
            try:
                self._model = factory(model_name=self.model, cache_dir=self.cache_dir)
            except Exception as exc:  # noqa: BLE001 - a download or ONNX failure degrades the lane
                raise ProviderUnavailable("local-embeddings", f"model failed to load ({type(exc).__name__})") from None
            return self._model

    def _embed_sync(self, text: str) -> list[float]:
        model = self._load()
        try:
            vector = [float(value) for value in next(iter(model.embed([text])))]
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable("local-embeddings", f"inference failed ({type(exc).__name__})") from None
        if not self.dim:
            self.dim = len(vector)
            self.space = f"local/{self.model}/{self.dim}"
        if len(vector) != self.dim:
            raise ProviderUnavailable("local-embeddings", f"expected {self.dim} dimensions, got {len(vector)}")
        return unit(vector)

    async def embed(self, text: str) -> list[float]:
        return await asyncio.to_thread(self._embed_sync, text)
