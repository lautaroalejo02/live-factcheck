"""WebSocket JSON contract.

Field names are the wire format. The extension mirrors them in
`extension/src/protocol.ts`. A change to either file updates both, plus
ARCHITECTURE.md.
"""

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from live_factcheck.taxonomy import ClarityLabel, FallacyLabel, NoiseReason, VerdictLabel


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceLink(_Strict):
    title: str
    url: str


class SessionStart(_Strict):
    type: Literal["session.start"] = "session.start"
    session_id: str | None = None
    mode: Literal["live", "replay"] = "live"
    sample_rate_hz: Literal[16000] = 16000
    channels: Literal[1] = 1
    encoding: Literal["pcm_s16le"] = "pcm_s16le"


class AudioChunk(_Strict):
    type: Literal["audio.chunk"] = "audio.chunk"
    session_id: str | None = None
    seq: int = Field(ge=0)
    timestamp_ms: int = Field(ge=0)
    pcm_base64: str


class SessionStop(_Strict):
    type: Literal["session.stop"] = "session.stop"
    session_id: str | None = None


class ReplayStart(_Strict):
    type: Literal["replay.start"] = "replay.start"
    session_id: str | None = None
    fixture: str = "sample_debate"
    pace: Literal["instant", "realtime"] = "instant"


ClientMessage = Annotated[
    Union[SessionStart, AudioChunk, SessionStop, ReplayStart],
    Field(discriminator="type"),
]
_CLIENT = TypeAdapter(ClientMessage)


class SessionStatus(_Strict):
    type: Literal["session.status"] = "session.status"
    session_id: str | None = None
    state: Literal["idle", "listening", "replaying", "stopped", "error"]
    detail: str = ""


class ErrorMessage(_Strict):
    type: Literal["error"] = "error"
    session_id: str | None = None
    code: str
    message: str


class TranscriptDelta(_Strict):
    type: Literal["transcript.delta"] = "transcript.delta"
    session_id: str
    utterance_id: str
    speaker_id: str
    speaker_label: str
    start_ms: int
    end_ms: int
    text: str
    is_final: bool
    revision: int = 1


class SpeakerMergeEntry(_Strict):
    from_speaker_id: str
    to_speaker_id: str
    to_speaker_label: str | None = None


class SpeakersMerged(_Strict):
    type: Literal["speakers.merged"] = "speakers.merged"
    session_id: str
    merges: list[SpeakerMergeEntry]
    affected_utterance_ids: list[str] = Field(default_factory=list)


class SpeakersRenamed(_Strict):
    type: Literal["speakers.renamed"] = "speakers.renamed"
    session_id: str
    names: dict[str, str]


class AlertCard(_Strict):
    type: Literal["alert.card"] = "alert.card"
    session_id: str
    alert_id: str
    lane: Literal["fact_check", "rhetoric", "contradiction"]
    kind: Literal["fact_check", "fallacy", "dodged_question", "possible_contradiction"]
    speaker_id: str
    speaker_label: str
    utterance_id: str
    quote: str
    start_ms: int
    end_ms: int
    label: str
    verdict: str
    confidence: float = Field(ge=0, le=1)
    explanation: str
    sources: list[SourceLink] = Field(default_factory=list)
    escalated: bool = False
    standalone_claim: str | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    related_quote: str | None = None
    related_start_ms: int | None = None
    related_end_ms: int | None = None
    related_speaker_id: str | None = None
    related_utterance_id: str | None = None


class AudioAck(_Strict):
    type: Literal["audio.ack"] = "audio.ack"
    session_id: str
    seq: int
    accepted_bytes: int


ServerMessage = (
    SessionStatus
    | ErrorMessage
    | TranscriptDelta
    | SpeakersMerged
    | SpeakersRenamed
    | AlertCard
    | AudioAck
)


def parse_client_message(payload: object) -> ClientMessage:
    return _CLIENT.validate_python(payload)


def dump_message(message: ServerMessage) -> dict[str, object]:
    return message.model_dump(mode="json", exclude_none=True)


# Re-exported so provider modules can annotate decisions without a second enum.
__all__ = [
    "AlertCard",
    "AudioAck",
    "AudioChunk",
    "ClarityLabel",
    "ClientMessage",
    "ErrorMessage",
    "FallacyLabel",
    "NoiseReason",
    "ReplayStart",
    "ServerMessage",
    "SessionStart",
    "SessionStatus",
    "SessionStop",
    "SourceLink",
    "SpeakerMergeEntry",
    "SpeakersMerged",
    "SpeakersRenamed",
    "TranscriptDelta",
    "VerdictLabel",
    "dump_message",
    "parse_client_message",
]
