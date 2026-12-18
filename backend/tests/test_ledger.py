from live_factcheck.ledger import CachedVerdict, Ledger, StoredClaim, cosine
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.embeddings import HashingEmbedder


def test_cache_roundtrip_and_speaker_remap() -> None:
    ledger = Ledger(":memory:")
    ledger.put_cache(
        CachedVerdict(
            normalized_claim="the unemployment rate is two percent",
            verdict="refuted",
            confidence=0.9,
            explanation="official series disagrees",
            sources=[SourceLink(title="BLS", url="https://www.bls.gov/cps/")],
            escalated=True,
        )
    )
    cached = ledger.get_cached("the unemployment rate is two percent")
    assert cached is not None
    assert cached.verdict == "refuted"
    assert cached.escalated is True
    assert cached.sources[0].url == "https://www.bls.gov/cps/"

    embedder = HashingEmbedder()
    import asyncio

    left = asyncio.run(embedder.embed("the unemployment rate is two percent and the lowest in history"))
    right = asyncio.run(embedder.embed("the unemployment rate is fifteen percent and rising"))
    other = asyncio.run(embedder.embed("the orchestra tuned for several minutes before the concert"))
    assert cosine(left, right) > cosine(left, other)
    assert cosine(left, right) >= 0.2

    ledger.add_claim(
        StoredClaim(
            claim_id="c1",
            session_id="s",
            speaker_id="speaker_1",
            normalized_claim="the unemployment rate is two percent and the lowest in history",
            verbatim_quote="The unemployment rate is two percent, the lowest in history.",
            start_ms=1,
            end_ms=2,
            utterance_id="u2",
            embedding=left,
        )
    )
    ledger.add_claim(
        StoredClaim(
            claim_id="c2",
            session_id="s",
            speaker_id="speaker_3",
            normalized_claim="the unemployment rate is fifteen percent and rising",
            verbatim_quote="The unemployment rate is fifteen percent and rising.",
            start_ms=3,
            end_ms=4,
            utterance_id="u7",
            embedding=right,
        )
    )
    assert ledger.nearest("s", "speaker_3", right, exclude_claim_id="c2") == []
    moved = ledger.merge_speaker("s", "speaker_3", "speaker_1")
    assert moved == ["c2"]
    neighbors = ledger.nearest("s", "speaker_1", right, exclude_claim_id="c2")
    assert [claim.claim_id for _score, claim in neighbors] == ["c1"]
    assert ledger.resolve_speaker("s", "speaker_3") == "speaker_1"
    ledger.close()
