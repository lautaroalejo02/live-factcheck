import pytest
from pydantic import ValidationError

from live_factcheck.protocol import AlertCard, TranscriptDelta, parse_client_message


def test_parse_replay_and_reject_unknown_field() -> None:
    message = parse_client_message({"type": "replay.start", "fixture": "sample_debate", "pace": "instant"})
    assert message.type == "replay.start"
    assert message.fixture == "sample_debate"
    with pytest.raises(ValidationError):
        parse_client_message({"type": "replay.start", "speed": 2})


def test_alert_roundtrip_keeps_lane() -> None:
    card = AlertCard(
        session_id="s",
        alert_id="alert_1",
        lane="contradiction",
        kind="possible_contradiction",
        speaker_id="speaker_1",
        speaker_label="Senator A",
        utterance_id="u7",
        quote="The unemployment rate is fifteen percent and rising.",
        start_ms=1,
        end_ms=2,
        label="possible_contradiction",
        verdict="possible_contradiction",
        confidence=0.86,
        explanation="conflict",
        related_quote="The unemployment rate is two percent, the lowest in history.",
    )
    dumped = card.model_dump(mode="json")
    assert AlertCard.model_validate(dumped).lane == "contradiction"


def test_transcript_delta_requires_text() -> None:
    with pytest.raises(ValidationError):
        TranscriptDelta.model_validate({"type": "transcript.delta", "session_id": "s"})
