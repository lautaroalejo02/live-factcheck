"""Transcripts for a clip: load, segment words into turns, locate quotes in time.

Three input shapes are accepted by `load_transcript`:

1. The clip transcript format this tool writes (`"format": "factclip-transcript@1"`),
   also the format to write by hand: `turns`, each with optional `words`.
2. A flat word list (`{"words": [{"text", "start_ms", "end_ms", "speaker_id"}]}`),
   segmented into turns by `words_to_turns`.
3. A raw ElevenLabs batch response (`words` with `start`/`end` in seconds and a
   `type`), parsed by the backend's batch parser, then segmented.

A hand-written turn may omit `words`. Word times are then spread over the turn in
proportion to word length, which is good enough for captions and quote timing.
A turn may carry `gold`: the mock-provider answers used by replay fixtures, so
the whole tool can run with mock providers and no key.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from factclip.jsonfmt import pretty_json
from live_factcheck.providers.elevenlabs_batch import BatchTranscript, parse_batch_transcript
from live_factcheck.providers.mock import UtteranceGold

TRANSCRIPT_FORMAT = "factclip-transcript@1"

# Segmentation defaults. A new turn starts on a speaker change, after a pause of at
# least `max_gap_ms`, at a sentence end once the turn is `sentence_split_ms` long,
# and in any case before it passes `max_turn_ms`.
MAX_GAP_MS = 1200
SENTENCE_SPLIT_MS = 8000
MAX_TURN_MS = 30000
_SENTENCE_END = re.compile(r"[.!?…]['\")»]*$")


class Word(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    speaker_id: str | None = None


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    utterance_id: str
    speaker_id: str = "speaker_0"
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    text: str = ""
    words: list[Word] = Field(default_factory=list)
    gold: UtteranceGold | None = None

    @model_validator(mode="after")
    def _fill(self) -> "Turn":
        if self.end_ms < self.start_ms:
            raise ValueError(f"turn {self.utterance_id}: end_ms is before start_ms")
        if not self.text.strip() and self.words:
            self.text = " ".join(word.text.strip() for word in self.words if word.text.strip())
        if not self.text.strip():
            raise ValueError(f"turn {self.utterance_id}: empty text")
        if not self.words:
            self.words = spread_words(self.text, self.start_ms, self.end_ms, self.speaker_id)
        return self


class Transcript(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: str = TRANSCRIPT_FORMAT
    language: str = "es"
    duration_ms: int | None = None
    source: str = ""
    speakers: dict[str, str] = Field(default_factory=dict)
    turns: list[Turn]

    def has_gold(self) -> bool:
        return any(turn.gold is not None for turn in self.turns)


def spread_words(text: str, start_ms: int, end_ms: int, speaker_id: str | None = None) -> list[Word]:
    """Split `text` on whitespace and give each token a share of the span by length."""

    tokens = text.split()
    if not tokens:
        return []
    span = max(0, end_ms - start_ms)
    weights = [len(token) + 1 for token in tokens]
    total = sum(weights)
    words: list[Word] = []
    cursor = 0
    for token, weight in zip(tokens, weights):
        begin = start_ms + round(span * cursor / total)
        cursor += weight
        finish = start_ms + round(span * cursor / total)
        words.append(Word(text=token, start_ms=begin, end_ms=finish, speaker_id=speaker_id))
    return words


def words_to_turns(
    words: list[Word],
    *,
    max_gap_ms: int = MAX_GAP_MS,
    sentence_split_ms: int = SENTENCE_SPLIT_MS,
    max_turn_ms: int = MAX_TURN_MS,
) -> list[Turn]:
    """Group timed words into turns. Words without text are skipped."""

    turns: list[Turn] = []
    current: list[Word] = []

    def flush() -> None:
        if not current:
            return
        speaker = current[0].speaker_id or "speaker_0"
        turns.append(
            Turn(
                utterance_id=f"t{len(turns) + 1}",
                speaker_id=speaker,
                start_ms=current[0].start_ms,
                end_ms=max(word.end_ms for word in current),
                text=" ".join(word.text.strip() for word in current),
                words=[word.model_copy(update={"text": word.text.strip(), "speaker_id": speaker}) for word in current],
            )
        )
        current.clear()

    for word in words:
        if not word.text.strip():
            continue
        if current:
            last = current[-1]
            duration = last.end_ms - current[0].start_ms
            if (
                (word.speaker_id or "speaker_0") != (current[0].speaker_id or "speaker_0")
                or word.start_ms - last.end_ms >= max_gap_ms
                or (duration >= sentence_split_ms and _SENTENCE_END.search(last.text.strip()))
                or word.end_ms - current[0].start_ms > max_turn_ms
            ):
                flush()
        current.append(word)
    flush()
    return turns


def words_from_batch(batch: BatchTranscript) -> list[Word]:
    """Keep spoken words with times. Spacing tokens and audio events are dropped."""

    words: list[Word] = []
    for item in batch.words:
        if item.kind != "word" or item.start_ms is None or not item.text.strip():
            continue
        end = item.end_ms if item.end_ms is not None and item.end_ms >= item.start_ms else item.start_ms
        words.append(Word(text=item.text.strip(), start_ms=item.start_ms, end_ms=end, speaker_id=item.speaker_id))
    return words


def transcript_from_batch(batch: BatchTranscript, *, source: str = "", language: str = "es") -> Transcript:
    turns = words_to_turns(words_from_batch(batch))
    speakers = {turn.speaker_id: "" for turn in turns}
    return Transcript(
        language=batch.language_code or language,
        duration_ms=batch.duration_ms,
        source=source,
        speakers=speakers,
        turns=turns,
    )


def transcript_from_data(data: dict[str, Any], *, source: str = "") -> Transcript:
    """Accept any of the three shapes described in the module docstring."""

    if "turns" in data:
        return Transcript.model_validate(data)
    words = data.get("words")
    if not isinstance(words, list):
        raise ValueError("transcript JSON needs `turns` or `words`")
    vendor = "language_probability" in data or any(isinstance(item, dict) and "start" in item for item in words)
    if vendor:
        return transcript_from_batch(parse_batch_transcript(data), source=source)
    parsed = [Word.model_validate(item) for item in words]
    turns = words_to_turns(parsed)
    return Transcript(
        language=str(data.get("language", "es")),
        duration_ms=data.get("duration_ms"),
        source=source,
        speakers={turn.speaker_id: "" for turn in turns},
        turns=turns,
    )


def load_transcript(path: str | Path) -> Transcript:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("transcript JSON must be an object")
    return transcript_from_data(raw, source=str(path))


def _collapse(text: str) -> tuple[str, list[int]]:
    """Whitespace-collapsed text and, for each kept character, its index in `text`."""

    chars: list[str] = []
    index: list[int] = []
    previous_space = True
    for position, char in enumerate(text):
        if char.isspace():
            if previous_space:
                continue
            chars.append(" ")
            index.append(position)
            previous_space = True
        else:
            chars.append(char)
            index.append(position)
            previous_space = False
    return "".join(chars), index


def word_offsets(turn: Turn) -> list[tuple[int, int]]:
    """Character span of each word inside `turn.text`, found left to right."""

    spans: list[tuple[int, int]] = []
    cursor = 0
    for word in turn.words:
        token = word.text.strip()
        found = turn.text.find(token, cursor) if token else -1
        if found < 0:
            spans.append((cursor, cursor))
            continue
        spans.append((found, found + len(token)))
        cursor = found + len(token)
    return spans


def locate_quote(turn: Turn, quote: str) -> tuple[int, int]:
    """Time range of `quote` inside the turn, from its words. Falls back to the whole turn."""

    collapsed, index = _collapse(turn.text)
    needle = " ".join(quote.split())
    found = collapsed.find(needle) if needle else -1
    if found < 0:
        return turn.start_ms, turn.end_ms
    first = index[found]
    last = index[found + len(needle) - 1] + 1
    hits = [
        word
        for word, (begin, end) in zip(turn.words, word_offsets(turn))
        if end > begin and begin < last and end > first
    ]
    if not hits:
        return turn.start_ms, turn.end_ms
    return hits[0].start_ms, max(word.end_ms for word in hits)


def save_transcript(transcript: Transcript, path: str | Path) -> None:
    Path(path).write_text(pretty_json(transcript.model_dump(mode="json", exclude_none=True)) + "\n", encoding="utf-8")
