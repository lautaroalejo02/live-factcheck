"""ElevenLabs Scribe v3 Live event parser and streaming skeleton.

Socket:
  wss://api.elevenlabs.io/v1/speech-to-text/realtime
    ?model_id=scribe_v3_live&audio_format=pcm_16000&diarize=true
    &infer_speaker_names=true&language_code=es
Header: xi-api-key: $ELEVENLABS_API_KEY

`language_code` defaults to `es` (Argentine / Rioplatense demo). Scribe still
covers other languages: set `ELEVENLABS_LANGUAGE` to another code, or leave it
empty to omit the parameter. Empty does not disable multilingual models; it
stops pinning the session to Spanish.

Client audio message (sent by Track A, not by this scaffold):
  {"message_type": "input_audio_chunk", "audio_base_64": "...", "commit": false, "sample_rate": 16000}

With diarize=true, `committed_transcript` is not delayed, and a `diarized_transcript`
follows it with the same `segment_index`. This parser ignores committed text so a
segment is not emitted twice, and it emits partials as non-final updates.
`speakers_merged` uses from_speaker_id -> to_speaker_id. Apply merges in order;
speaker ids are never reused.

Diarization cannot be combined with filter_background_audio. infer_speaker_names
requires diarize and cannot be combined with entity_redaction.
"""

from live_factcheck.config import key_configured
from live_factcheck.providers.base import AsrEvent, AsrSpeakerMerge, AsrSpeakerNames, AsrUtterance, ProviderNotConfigured


def parse_elevenlabs_event(event: dict[str, object]) -> AsrEvent | None:
    message_type = event.get("message_type")
    if message_type == "partial_transcript":
        return _utterance_from_words(event, utterance_id="partial-current", is_final=False)
    if message_type == "diarized_transcript":
        segment = event.get("segment_index")
        utterance_id = f"segment-{segment}" if isinstance(segment, int) else "segment-unknown"
        return _utterance_from_words(event, utterance_id=utterance_id, is_final=True)
    if message_type == "speakers_merged":
        source = event.get("from_speaker_id")
        target = event.get("to_speaker_id")
        if not isinstance(source, str) or not isinstance(target, str):
            return None
        return AsrSpeakerMerge(from_speaker_id=source, to_speaker_id=target)
    if message_type == "speaker_names":
        names = event.get("speaker_names")
        if not isinstance(names, dict):
            return None
        clean = {str(key): str(value) for key, value in names.items() if isinstance(value, str)}
        return AsrSpeakerNames(names=clean)
    return None


def _utterance_from_words(event: dict[str, object], *, utterance_id: str, is_final: bool) -> AsrUtterance | None:
    text = event.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    words = event.get("words")
    speaker_id = "unknown"
    start_ms = 0
    end_ms = 0
    saw_start = False
    if isinstance(words, list):
        for word in words:
            if not isinstance(word, dict):
                continue
            raw_speaker = word.get("speaker_id")
            if isinstance(raw_speaker, str) and speaker_id == "unknown":
                speaker_id = raw_speaker
            # Scribe word times are seconds, matching batch transcription.
            start = word.get("start")
            end = word.get("end")
            if isinstance(start, (int, float)) and not saw_start:
                start_ms = _seconds_to_ms(start)
                saw_start = True
            if isinstance(end, (int, float)):
                end_ms = _seconds_to_ms(end)
    if end_ms < start_ms:
        end_ms = start_ms
    label = _label(speaker_id)
    return AsrUtterance(
        utterance_id=utterance_id,
        speaker_id=speaker_id,
        speaker_label=label,
        start_ms=start_ms,
        end_ms=end_ms,
        text=text.strip(),
        is_final=is_final,
    )


def _seconds_to_ms(value: float) -> int:
    return max(0, int(float(value) * 1000))


def _label(speaker_id: str) -> str:
    if speaker_id == "unknown":
        return "Desconocido"
    if speaker_id.startswith("speaker_"):
        suffix = speaker_id.removeprefix("speaker_")
        if suffix.isdigit():
            return f"Hablante {int(suffix) + 1}"
    return speaker_id


class ElevenLabsScribeProvider:
    """Live socket owner. Track A implements `stream` without changing the parser."""

    def __init__(self, api_key: str, model: str = "scribe_v3_live", language_code: str = "es") -> None:
        self.api_key = api_key
        self.model = model
        self.language_code = language_code

    def websocket_url(self) -> str:
        params = [
            f"model_id={self.model}",
            "audio_format=pcm_16000",
            "diarize=true",
            "infer_speaker_names=true",
        ]
        if self.language_code.strip():
            params.append(f"language_code={self.language_code.strip()}")
        return "wss://api.elevenlabs.io/v1/speech-to-text/realtime?" + "&".join(params)

    def input_audio_message(self, pcm_base64: str, *, commit: bool = False) -> dict[str, object]:
        return {
            "message_type": "input_audio_chunk",
            "audio_base_64": pcm_base64,
            "commit": commit,
            "sample_rate": 16000,
        }

    async def stream(self, audio: object) -> object:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("elevenlabs-scribe", "ELEVENLABS_API_KEY")
        raise NotImplementedError("Scribe v3 Live socket IO is a Track A task. Parse events with parse_elevenlabs_event.")
        yield audio  # pragma: no cover
