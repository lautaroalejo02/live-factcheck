"""Offline hashing embedder and a remote-embedder skeleton.

The hashing embedder is a lexical baseline so the ledger runs with no model
download. It is not a semantic encoder. Track D replaces it.
"""

import hashlib
import math

from live_factcheck.config import key_configured
from live_factcheck.normalize import normalize_claim
from live_factcheck.providers.base import EmbeddingProvider, ProviderNotConfigured


class HashingEmbedder(EmbeddingProvider):
    def __init__(self, dim: int = 64) -> None:
        self.dim = dim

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


class RemoteEmbedder(EmbeddingProvider):
    """Skeleton for an OpenAI-compatible embeddings endpoint.

    Track D owns the HTTP call. `build_request` is the contract to implement.
    """

    def __init__(self, api_key: str, model: str, dim: int = 1536) -> None:
        self.api_key = api_key
        self.model = model
        self.dim = dim

    def build_request(self, text: str) -> dict[str, object]:
        return {"model": self.model, "input": text}

    async def embed(self, text: str) -> list[float]:
        if not key_configured(self.api_key) or not self.model.strip():
            raise ProviderNotConfigured("remote-embeddings", "EMBEDDING_API_KEY")
        raise NotImplementedError(
            "Remote embedding HTTP is a Track D task. Payload is RemoteEmbedder.build_request."
        )
