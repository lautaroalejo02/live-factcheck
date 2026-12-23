"""Local speech-to-text for files: NVIDIA Parakeet TDT 0.6B v3 on Apple Silicon (MLX). No API, no cost.

Used by the offline clip tool (`clip/`) when `FILE_ASR_PROVIDER=local` or `--asr local`,
in place of ElevenLabs batch Scribe. It returns the same `BatchTranscript` as
`elevenlabs_batch.py`, so the clip tool groups words into turns exactly as before.

Engine: `parakeet-mlx` (https://github.com/senstella/parakeet-mlx, Apache-2.0), model
`mlx-community/parakeet-tdt-0.6b-v3` (weights CC-BY-4.0, NVIDIA; 25 European languages
including Spanish). Install with the backend extra `asr-local`:

    uv pip install -p backend/.venv/bin/python -e "backend[asr-local]"

The package and the model are imported only when this provider is selected. The model
(one 2.51 GB safetensors file) downloads from Hugging Face on first use into the
Hugging Face cache (`~/.cache/huggingface/hub` unless `HF_HOME` or `LOCAL_ASR_CACHE_DIR`
says otherwise). MLX needs an Apple Silicon Mac.

Measured on an Apple M6 / 32 GB (22 Dec 2026, synthetic Spanish speech from macOS `say`;
see clip/README.md "Local transcription"): a 28-minute file in 19.6 s (about 86x real time),
peak memory footprint about 6.4 GB with 120 s chunks; every figure and percentage read
back correctly ("2,4%", "211%", "5,7%", "3.400 millones").

Output shape: Parakeet emits subword tokens with start and duration in seconds. A token
whose text starts with a space begins a new word; the others (word pieces, punctuation,
"%", the decimal comma) attach to the word before. `merge_tokens` does that and is
covered by tests that do not need the model.

Speakers: Parakeet does no diarization. Every word gets `speaker_0`, so the clip tool
sees one speaker; a pause of 1.2 s or more still starts a new turn. With several
speakers (an interview, a debate) the turns are not split by who speaks and the cards
name one speaker: use ElevenLabs (`--asr elevenlabs`) when that matters.

Language: the model detects the language itself; it takes no language parameter. The
transcript is labeled with `ELEVENLABS_LANGUAGE` (default `es`).
"""

from __future__ import annotations

import asyncio
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.elevenlabs_batch import BatchTranscript, BatchWord

PROVIDER_NAME = "parakeet-mlx"
DEFAULT_LOCAL_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
# Long files are decoded in chunks with an overlap, merged by the library. 120 s keeps
# the peak memory near 6 GB on a 28-minute file; the whole file at once would grow with length.
DEFAULT_CHUNK_S = 120.0
DEFAULT_OVERLAP_S = 15.0
SPEAKER_ID = "speaker_0"
INSTALL_HINT = 'the asr-local extra: uv pip install -p backend/.venv/bin/python -e "backend[asr-local]"'


@dataclass(frozen=True)
class Token:
    """One decoded subword: its text (a leading space starts a word) and times in seconds."""

    text: str
    start: float
    end: float


def merge_tokens(tokens: Iterable[Token], speaker_id: str = SPEAKER_ID) -> list[BatchWord]:
    """Subword tokens -> timed words. A token starting with whitespace opens a new word."""

    words: list[BatchWord] = []
    text, start, end = "", 0.0, 0.0

    def flush() -> None:
        if text.strip():
            words.append(
                BatchWord(
                    text=text.strip(),
                    kind="word",
                    start_ms=max(0, round(start * 1000)),
                    end_ms=max(0, round(max(end, start) * 1000)),
                    speaker_id=speaker_id,
                )
            )

    for token in tokens:
        if not token.text:
            continue
        if not text or token.text[0].isspace():
            flush()
            text, start, end = token.text, token.start, token.end
        else:
            text += token.text
            end = max(end, token.end)
    flush()
    return words


def tokens_from_result(result: Any) -> list[Token]:
    """Read `AlignedResult.sentences[].tokens[]` (text, start, end or duration) defensively."""

    tokens: list[Token] = []
    for sentence in getattr(result, "sentences", None) or []:
        for token in getattr(sentence, "tokens", None) or []:
            text = getattr(token, "text", None)
            start = getattr(token, "start", None)
            if not isinstance(text, str) or not isinstance(start, (int, float)):
                continue
            end = getattr(token, "end", None)
            if not isinstance(end, (int, float)):
                end = float(start) + float(getattr(token, "duration", 0.0) or 0.0)
            tokens.append(Token(text, float(start), float(end)))
    tokens.sort(key=lambda token: token.start)
    return tokens


def transcript_from_tokens(tokens: list[Token], *, language: str = "es", text: str = "",
                           duration_ms: int | None = None) -> BatchTranscript:
    words = merge_tokens(tokens)
    if duration_ms is None and words:
        duration_ms = words[-1].end_ms
    return BatchTranscript(
        language_code=language or None,
        text=text or " ".join(word.text for word in words),
        duration_ms=duration_ms,
        words=words,
    )


def apple_silicon() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


class LocalFileTranscriber:
    """Same interface as `ElevenLabsBatchTranscriber`: `await transcribe(path) -> BatchTranscript`.

    The model loads on the first call and stays in memory for later calls on the same object.
    Decoding runs in a worker thread so the event loop stays free.
    """

    name = PROVIDER_NAME

    def __init__(
        self,
        model: str = DEFAULT_LOCAL_MODEL,
        language: str = "es",
        *,
        cache_dir: str = "",
        chunk_s: float = DEFAULT_CHUNK_S,
        overlap_s: float = DEFAULT_OVERLAP_S,
    ) -> None:
        self.model_id = model.strip() or DEFAULT_LOCAL_MODEL
        self.language = language
        self.cache_dir = cache_dir.strip()
        self.chunk_s = chunk_s
        self.overlap_s = overlap_s
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        if not apple_silicon():
            raise ProviderUnavailable(PROVIDER_NAME, "MLX runs only on Apple Silicon Macs; use --asr elevenlabs")
        try:
            from parakeet_mlx import from_pretrained  # optional dependency, imported only here
        except ImportError:
            raise ProviderNotConfigured(PROVIDER_NAME, INSTALL_HINT) from None
        try:
            self._model = from_pretrained(self.model_id, cache_dir=self.cache_dir or None)
        except Exception as exc:  # download or weight errors: report, do not leak a traceback
            raise ProviderUnavailable(PROVIDER_NAME, f"could not load {self.model_id} ({type(exc).__name__}: {exc})"[:300]) from None
        return self._model

    def _run(self, audio: Path) -> BatchTranscript:
        model = self._load()
        try:
            result = model.transcribe(str(audio), chunk_duration=self.chunk_s, overlap_duration=self.overlap_s)
        except Exception as exc:
            raise ProviderUnavailable(PROVIDER_NAME, f"transcription failed ({type(exc).__name__}: {exc})"[:300]) from None
        return transcript_from_tokens(tokens_from_result(result), language=self.language, text=getattr(result, "text", "") or "")

    async def transcribe(self, path: str | Path) -> BatchTranscript:
        audio = Path(path)
        if not audio.is_file():
            raise ProviderUnavailable(PROVIDER_NAME, f"audio file not found: {audio}")
        return await asyncio.to_thread(self._run, audio)


def file_transcriber_for(settings: Any, provider: str | None = None) -> Any:
    """FILE_ASR_PROVIDER (or the given override): `local` -> Parakeet, anything else -> ElevenLabs batch Scribe."""

    choice = (provider or getattr(settings, "file_asr_provider", "") or "elevenlabs").strip().lower()
    if choice == "local":
        return LocalFileTranscriber(
            settings.local_asr_model,
            settings.elevenlabs_language or "es",
            cache_dir=settings.local_asr_cache_dir,
        )
    if choice != "elevenlabs":
        raise ValueError(f"unknown file ASR provider {choice!r}; use local or elevenlabs")
    from live_factcheck.providers.elevenlabs_batch import ElevenLabsBatchTranscriber

    return ElevenLabsBatchTranscriber(
        settings.elevenlabs_api_key,
        settings.elevenlabs_batch_model,
        settings.elevenlabs_language,
    )


def describe_file_asr(settings: Any, provider: str | None = None) -> str:
    choice = (provider or getattr(settings, "file_asr_provider", "") or "elevenlabs").strip().lower()
    if choice == "local":
        return f"local {PROVIDER_NAME} ({settings.local_asr_model or DEFAULT_LOCAL_MODEL})"
    return f"elevenlabs batch ({settings.elevenlabs_batch_model})"
