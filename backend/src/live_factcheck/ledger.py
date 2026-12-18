"""DuckDB claim cache and per-speaker ledger.

Embeddings are stored as JSON and ranked in Python. That keeps the scaffold
free of the DuckDB VSS extension. A semantic embedder can replace the hashing
embedder without a schema change; migrating the index to VSS is a later task.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from live_factcheck.normalize import claim_hash
from live_factcheck.protocol import SourceLink


def cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    return float(sum(a * b for a, b in zip(left, right, strict=True)))


@dataclass(frozen=True)
class CachedVerdict:
    normalized_claim: str
    verdict: str
    confidence: float
    explanation: str
    sources: list[SourceLink]
    escalated: bool


@dataclass(frozen=True)
class StoredClaim:
    claim_id: str
    session_id: str
    speaker_id: str
    normalized_claim: str
    verbatim_quote: str
    start_ms: int
    end_ms: int
    utterance_id: str
    embedding: list[float]


class Ledger:
    def __init__(self, path: str) -> None:
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._con = duckdb.connect(path)
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def _init_schema(self) -> None:
        self._con.execute(
            """
            CREATE TABLE IF NOT EXISTS claim_cache (
              claim_hash VARCHAR PRIMARY KEY,
              normalized_claim VARCHAR NOT NULL,
              verdict VARCHAR NOT NULL,
              confidence DOUBLE NOT NULL,
              explanation VARCHAR NOT NULL,
              sources_json VARCHAR NOT NULL,
              escalated BOOLEAN NOT NULL,
              created_at TIMESTAMP NOT NULL
            )
            """
        )
        self._con.execute(
            """
            CREATE TABLE IF NOT EXISTS speaker_claims (
              claim_id VARCHAR PRIMARY KEY,
              session_id VARCHAR NOT NULL,
              speaker_id VARCHAR NOT NULL,
              normalized_claim VARCHAR NOT NULL,
              verbatim_quote VARCHAR NOT NULL,
              start_ms INTEGER NOT NULL,
              end_ms INTEGER NOT NULL,
              utterance_id VARCHAR NOT NULL,
              embedding_json VARCHAR NOT NULL,
              created_at TIMESTAMP NOT NULL
            )
            """
        )
        self._con.execute(
            """
            CREATE TABLE IF NOT EXISTS speaker_aliases (
              session_id VARCHAR NOT NULL,
              from_speaker_id VARCHAR NOT NULL,
              into_speaker_id VARCHAR NOT NULL,
              PRIMARY KEY (session_id, from_speaker_id)
            )
            """
        )

    def resolve_speaker(self, session_id: str, speaker_id: str) -> str:
        seen: set[str] = set()
        with self._lock:
            while speaker_id not in seen:
                seen.add(speaker_id)
                row = self._con.execute(
                    """
                    SELECT into_speaker_id FROM speaker_aliases
                    WHERE session_id = ? AND from_speaker_id = ?
                    """,
                    [session_id, speaker_id],
                ).fetchone()
                if row is None:
                    return speaker_id
                speaker_id = str(row[0])
        return speaker_id

    def get_cached(self, normalized_claim: str) -> CachedVerdict | None:
        digest = claim_hash(normalized_claim)
        with self._lock:
            row = self._con.execute(
                """
                SELECT normalized_claim, verdict, confidence, explanation, sources_json, escalated
                FROM claim_cache WHERE claim_hash = ?
                """,
                [digest],
            ).fetchone()
        if row is None:
            return None
        sources = [SourceLink.model_validate(item) for item in json.loads(row[4])]
        return CachedVerdict(
            normalized_claim=str(row[0]),
            verdict=str(row[1]),
            confidence=float(row[2]),
            explanation=str(row[3]),
            sources=sources,
            escalated=bool(row[5]),
        )

    def put_cache(self, verdict: CachedVerdict) -> None:
        now = datetime.now(timezone.utc)
        sources = json.dumps([item.model_dump() for item in verdict.sources])
        with self._lock:
            self._con.execute(
                """
                INSERT INTO claim_cache (
                  claim_hash, normalized_claim, verdict, confidence, explanation,
                  sources_json, escalated, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (claim_hash) DO UPDATE SET
                  verdict = excluded.verdict,
                  confidence = excluded.confidence,
                  explanation = excluded.explanation,
                  sources_json = excluded.sources_json,
                  escalated = excluded.escalated
                """,
                [
                    claim_hash(verdict.normalized_claim),
                    verdict.normalized_claim,
                    verdict.verdict,
                    verdict.confidence,
                    verdict.explanation,
                    sources,
                    verdict.escalated,
                    now,
                ],
            )

    def add_claim(self, claim: StoredClaim) -> None:
        speaker_id = self.resolve_speaker(claim.session_id, claim.speaker_id)
        now = datetime.now(timezone.utc)
        with self._lock:
            self._con.execute(
                """
                INSERT INTO speaker_claims (
                  claim_id, session_id, speaker_id, normalized_claim, verbatim_quote,
                  start_ms, end_ms, utterance_id, embedding_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (claim_id) DO NOTHING
                """,
                [
                    claim.claim_id,
                    claim.session_id,
                    speaker_id,
                    claim.normalized_claim,
                    claim.verbatim_quote,
                    claim.start_ms,
                    claim.end_ms,
                    claim.utterance_id,
                    json.dumps(claim.embedding),
                    now,
                ],
            )

    def claims_for_speaker(self, session_id: str, speaker_id: str) -> list[StoredClaim]:
        canonical = self.resolve_speaker(session_id, speaker_id)
        with self._lock:
            rows = self._con.execute(
                """
                SELECT claim_id, session_id, speaker_id, normalized_claim, verbatim_quote,
                       start_ms, end_ms, utterance_id, embedding_json
                FROM speaker_claims
                WHERE session_id = ? AND speaker_id = ?
                ORDER BY start_ms
                """,
                [session_id, canonical],
            ).fetchall()
        return [_row_to_claim(row) for row in rows]

    def nearest(
        self,
        session_id: str,
        speaker_id: str,
        embedding: list[float],
        *,
        exclude_claim_id: str,
        limit: int = 5,
        min_cosine: float = 0.20,
    ) -> list[tuple[float, StoredClaim]]:
        scored: list[tuple[float, StoredClaim]] = []
        for claim in self.claims_for_speaker(session_id, speaker_id):
            if claim.claim_id == exclude_claim_id:
                continue
            score = cosine(embedding, claim.embedding)
            if score >= min_cosine:
                scored.append((score, claim))
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored[:limit]

    def merge_speaker(self, session_id: str, from_speaker_id: str, to_speaker_id: str) -> list[str]:
        """Point `from_speaker_id` at the canonical id and rewrite stored rows.

        Returns claim ids whose speaker changed.
        """

        canonical = self.resolve_speaker(session_id, to_speaker_id)
        source = self.resolve_speaker(session_id, from_speaker_id)
        with self._lock:
            rows = self._con.execute(
                """
                SELECT claim_id FROM speaker_claims
                WHERE session_id = ? AND speaker_id IN (?, ?)
                """,
                [session_id, source, from_speaker_id],
            ).fetchall()
            moved = [str(row[0]) for row in rows]
            if source != canonical:
                self._con.execute(
                    """
                    UPDATE speaker_claims
                    SET speaker_id = ?
                    WHERE session_id = ? AND speaker_id IN (?, ?)
                    """,
                    [canonical, session_id, source, from_speaker_id],
                )
            self._con.execute(
                """
                INSERT INTO speaker_aliases (session_id, from_speaker_id, into_speaker_id)
                VALUES (?, ?, ?)
                ON CONFLICT (session_id, from_speaker_id) DO UPDATE SET
                  into_speaker_id = excluded.into_speaker_id
                """,
                [session_id, from_speaker_id, canonical],
            )
            if source != from_speaker_id and source != canonical:
                self._con.execute(
                    """
                    INSERT INTO speaker_aliases (session_id, from_speaker_id, into_speaker_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT (session_id, from_speaker_id) DO UPDATE SET
                      into_speaker_id = excluded.into_speaker_id
                    """,
                    [session_id, source, canonical],
                )
        if source == canonical:
            return []
        return moved

    def get_claim(self, claim_id: str) -> StoredClaim | None:
        with self._lock:
            row = self._con.execute(
                """
                SELECT claim_id, session_id, speaker_id, normalized_claim, verbatim_quote,
                       start_ms, end_ms, utterance_id, embedding_json
                FROM speaker_claims WHERE claim_id = ?
                """,
                [claim_id],
            ).fetchone()
        if row is None:
            return None
        return _row_to_claim(row)


def _row_to_claim(row: tuple) -> StoredClaim:
    return StoredClaim(
        claim_id=str(row[0]),
        session_id=str(row[1]),
        speaker_id=str(row[2]),
        normalized_claim=str(row[3]),
        verbatim_quote=str(row[4]),
        start_ms=int(row[5]),
        end_ms=int(row[6]),
        utterance_id=str(row[7]),
        embedding=[float(value) for value in json.loads(row[8])],
    )
