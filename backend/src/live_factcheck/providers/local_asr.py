"""Local speech-to-text for files on Apple Silicon (MLX). No API, no cost.

Used by the offline clip tool (`clip/`) when `FILE_ASR_PROVIDER` is `local`, `whisper` or
`parakeet` (or `--asr ...`), in place of ElevenLabs batch Scribe. Every engine returns the
same `BatchTranscript` as `elevenlabs_batch.py`, so the clip tool groups words into turns
exactly as before. `local` means the engine in `LOCAL_ASR_ENGINE` (default `whisper`).

Engines (both optional, imported only when selected; install the backend extra `asr-local`:
`uv pip install -p backend/.venv/bin/python -e "backend[asr-local]"`):

- `whisper` (default): `mlx-whisper` (https://github.com/ml-explore/mlx-examples, MIT) with
  `mlx-community/whisper-large-v3-turbo` (`LOCAL_WHISPER_MODEL`, about 1.6 GB of weights),
  the language forced to `ELEVENLABS_LANGUAGE` (`es`), word timestamps on, and
  `condition_on_previous_text` off so one bad window does not carry into the next.
- `parakeet`: `parakeet-mlx` (https://github.com/senstella/parakeet-mlx, Apache-2.0) with
  `mlx-community/parakeet-tdt-0.6b-v3` (`LOCAL_ASR_MODEL`, 2.51 GB, CC-BY-4.0). About 2.5x
  faster, but it has no language parameter (checked in parakeet-mlx 0.8.2: `transcribe`
  takes chunking and a `DecodingConfig`; the only steering is beam-search word boosting).

Why Whisper is the default (measured 22 Dec 2026 on an Apple M6 / 32 GB, on a real
102-minute speech in Argentine Spanish with applause and chanting; see clip/README.md
"Local transcription"): Parakeet drifted into English (and once Italian) on long stretches,
translating rather than transcribing ("Fruit of this, the grand mayor of the empresas were
deficitarian"); 176 of 531 sentences had two or more English function words and about a
quarter of the words were missing. Whisper with the language forced had none (0 of 606) in
178 s for the whole file. Penalizing English words through Parakeet's beam booster removed
the English but made the beam skip a minute of speech; shorter chunks made the drift worse.

Output shape: Parakeet emits subword tokens with start and duration in seconds; a token
whose text starts with a space begins a new word (`merge_tokens`). Whisper gives words with
start and end (`words_from_whisper`). Both are covered by tests that do not need a model.
Whisper can loop on crowd noise ("tuiro, tuiro, tuiro, ..."): `collapse_loops` keeps one
copy of a 1-4 word unit repeated `LOOP_MIN_REPEATS` times or more in a row. Real chants in
the test speech repeated at most 7 times and are kept.

Speakers: no diarization. Every word gets `speaker_0`, so the clip tool sees one speaker; a
pause of 1.2 s or more still starts a new turn. With several speakers use ElevenLabs
(`--asr elevenlabs`).

Models download from Hugging Face on first use into the Hugging Face cache
(`~/.cache/huggingface/hub` unless `HF_HOME` or `LOCAL_ASR_CACHE_DIR` says otherwise).
"""

from __future__ import annotations

import asyncio
import platform
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.elevenlabs_batch import BatchTranscript, BatchWord

PROVIDER_NAME = "parakeet-mlx"
WHISPER_PROVIDER_NAME = "mlx-whisper"
DEFAULT_LOCAL_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
DEFAULT_WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"
DEFAULT_LOCAL_ENGINE = "whisper"
LOCAL_ENGINES = ("whisper", "parakeet")
FILE_ASR_CHOICES = ("local", "whisper", "parakeet", "elevenlabs")
# MLX keeps freed buffers in a cache; unbounded it pushed the whole-file Whisper run to a
# 12.5 GB peak footprint. 1 GB gave the same words at the same speed with a 3-4 GB peak.
WHISPER_MLX_CACHE_BYTES = 1 << 30
LOOP_MIN_REPEATS = 8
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


_LOOP_KEY = re.compile(r"[\W_]+")


def _loop_key(word: BatchWord) -> str:
    return _LOOP_KEY.sub("", word.text.lower())


def collapse_loops(words: list[BatchWord], *, min_repeats: int = LOOP_MIN_REPEATS, max_unit: int = 4) -> list[BatchWord]:
    """Keep one copy of a unit of 1-`max_unit` words repeated `min_repeats` times or more in a row.

    A decoding loop on noise ("tuiro, tuiro, tuiro, ..." thirty times) is not speech; a
    chant said a few times stays as it is.
    """

    keys = [_loop_key(word) for word in words]
    kept: list[BatchWord] = []
    index = 0
    while index < len(words):
        skipped = False
        for size in range(1, max_unit + 1):
            unit = keys[index:index + size]
            if len(unit) < size or not all(unit):
                break
            repeats = 1
            while keys[index + repeats * size:index + (repeats + 1) * size] == unit:
                repeats += 1
            if repeats >= min_repeats:
                kept.extend(words[index:index + size])
                index += repeats * size
                skipped = True
                break
        if not skipped:
            kept.append(words[index])
            index += 1
    return kept


_FIGURE_TAIL = re.compile(r"^(?:%|[.,]\d|-\d)")


def join_split_figures(words: list[BatchWord]) -> list[BatchWord]:
    """Whisper's word timing splits figures at its tokens ("5 ,7%", "30 %", "F -16"). Join them back.

    A word that starts with "%", ",<digit>", ".<digit>" or "-<digit>" is glued to the word before
    when that one ends in a digit (or, for "-<digit>", in a letter or digit), keeping both times.
    """

    joined: list[BatchWord] = []
    for word in words:
        if joined and _FIGURE_TAIL.match(word.text):
            last = joined[-1].text
            glue = last[-1:].isdigit() or (word.text.startswith("-") and last[-1:].isalnum())
            if glue:
                joined[-1] = joined[-1].model_copy(update={"text": last + word.text, "end_ms": max(joined[-1].end_ms, word.end_ms)})
                continue
        joined.append(word)
    return joined


_DOT_DECIMAL = re.compile(r"(?<![\d.,])(\d+)\.(\d{1,2})(?![\d.,])")
# Languages that write the decimal with a comma (and use the dot only for thousands: "2.000").
COMMA_DECIMAL_LANGUAGES = frozenset({"es", "pt", "it", "fr", "de"})


def comma_decimals(words: list[BatchWord], language: str) -> list[BatchWord]:
    """Whisper sometimes writes "2.5" in Spanish, where "1,5%" is the norm and "2.000" means two thousand.

    A dot followed by one or two digits is a decimal point in that text; it becomes a comma.
    Three digits after the dot ("2.000") are left alone.
    """

    if (language or "").split("-")[0].lower() not in COMMA_DECIMAL_LANGUAGES:
        return words
    return [word.model_copy(update={"text": _DOT_DECIMAL.sub(r"\1,\2", word.text)}) if _DOT_DECIMAL.search(word.text) else word
            for word in words]


def words_from_whisper(result: Any, speaker_id: str = SPEAKER_ID) -> list[BatchWord]:
    """Read `result["segments"][].words[]` ({word, start, end} in seconds) defensively, in time order."""

    words: list[BatchWord] = []
    segments = result.get("segments") if isinstance(result, dict) else getattr(result, "segments", None)
    for segment in segments or []:
        items = segment.get("words") if isinstance(segment, dict) else getattr(segment, "words", None)
        for item in items or []:
            get = item.get if isinstance(item, dict) else (lambda key, item=item: getattr(item, key, None))
            text, start, end = get("word"), get("start"), get("end")
            if not isinstance(text, str) or not text.strip() or not isinstance(start, (int, float)):
                continue
            if not isinstance(end, (int, float)) or end < start:
                end = start
            words.append(BatchWord(text=text.strip(), kind="word", start_ms=max(0, round(start * 1000)),
                                   end_ms=max(0, round(end * 1000)), speaker_id=speaker_id))
    words.sort(key=lambda word: word.start_ms)
    return words


class WhisperFileTranscriber:
    """Whisper on MLX with the language forced. Same interface: `await transcribe(path) -> BatchTranscript`."""

    name = WHISPER_PROVIDER_NAME
    install_hint = INSTALL_HINT

    def __init__(self, model: str = DEFAULT_WHISPER_MODEL, language: str = "es", *, cache_dir: str = "") -> None:
        self.model_id = model.strip() or DEFAULT_WHISPER_MODEL
        self.language = (language or "es").strip()
        self.cache_dir = cache_dir.strip()
        self._transcribe: Any = None
        self._path: str = ""

    def _load(self) -> Any:
        if self._transcribe is not None:
            return self._transcribe
        if not apple_silicon():
            raise ProviderUnavailable(WHISPER_PROVIDER_NAME, "MLX runs only on Apple Silicon Macs; use --asr elevenlabs")
        try:
            import mlx.core as mx  # optional dependencies, imported only here
            import mlx_whisper
        except ImportError:
            raise ProviderNotConfigured(WHISPER_PROVIDER_NAME, INSTALL_HINT) from None
        path = self.model_id
        if not Path(path).is_dir():
            try:
                from huggingface_hub import snapshot_download

                path = snapshot_download(repo_id=self.model_id, cache_dir=self.cache_dir or None)
            except Exception as exc:
                raise ProviderUnavailable(WHISPER_PROVIDER_NAME, f"could not download {self.model_id} ({type(exc).__name__}: {exc})"[:300]) from None
        try:
            mx.set_cache_limit(WHISPER_MLX_CACHE_BYTES)
        except Exception:  # older MLX: the limit is only a memory nicety
            pass
        self._transcribe, self._path = mlx_whisper.transcribe, str(path)
        return self._transcribe

    def _run(self, audio: Path) -> BatchTranscript:
        transcribe = self._load()
        try:
            result = transcribe(str(audio), path_or_hf_repo=self._path, language=self.language, word_timestamps=True,
                                condition_on_previous_text=False, verbose=None)
        except Exception as exc:
            raise ProviderUnavailable(WHISPER_PROVIDER_NAME, f"transcription failed ({type(exc).__name__}: {exc})"[:300]) from None
        words = collapse_loops(comma_decimals(join_split_figures(words_from_whisper(result)), self.language))
        return BatchTranscript(
            language_code=self.language or None,
            text=" ".join(word.text for word in words),
            duration_ms=words[-1].end_ms if words else None,
            words=words,
        )

    async def transcribe(self, path: str | Path) -> BatchTranscript:
        audio = Path(path)
        if not audio.is_file():
            raise ProviderUnavailable(WHISPER_PROVIDER_NAME, f"audio file not found: {audio}")
        return await asyncio.to_thread(self._run, audio)


def resolve_file_asr(settings: Any, provider: str | None = None) -> str:
    """The engine actually used: elevenlabs, whisper or parakeet. `local` reads LOCAL_ASR_ENGINE."""

    choice = (provider or getattr(settings, "file_asr_provider", "") or "elevenlabs").strip().lower()
    if choice not in FILE_ASR_CHOICES:
        raise ValueError(f"unknown file ASR provider {choice!r}; use {', '.join(FILE_ASR_CHOICES)}")
    if choice == "local":
        choice = (getattr(settings, "local_asr_engine", "") or DEFAULT_LOCAL_ENGINE).strip().lower()
        if choice not in LOCAL_ENGINES:
            raise ValueError(f"unknown LOCAL_ASR_ENGINE {choice!r}; use {' or '.join(LOCAL_ENGINES)}")
    return choice


def file_transcriber_for(settings: Any, provider: str | None = None) -> Any:
    """FILE_ASR_PROVIDER (or the given override): local -> LOCAL_ASR_ENGINE, whisper, parakeet, elevenlabs."""

    choice = resolve_file_asr(settings, provider)
    language = settings.elevenlabs_language or "es"
    if choice == "whisper":
        return WhisperFileTranscriber(getattr(settings, "local_whisper_model", "") or DEFAULT_WHISPER_MODEL, language,
                                      cache_dir=settings.local_asr_cache_dir)
    if choice == "parakeet":
        return LocalFileTranscriber(settings.local_asr_model, language, cache_dir=settings.local_asr_cache_dir)
    from live_factcheck.providers.elevenlabs_batch import ElevenLabsBatchTranscriber

    return ElevenLabsBatchTranscriber(
        settings.elevenlabs_api_key,
        settings.elevenlabs_batch_model,
        settings.elevenlabs_language,
    )


def describe_file_asr(settings: Any, provider: str | None = None) -> str:
    choice = resolve_file_asr(settings, provider)
    if choice == "whisper":
        model = getattr(settings, "local_whisper_model", "") or DEFAULT_WHISPER_MODEL
        return f"local {WHISPER_PROVIDER_NAME} ({model}, language {settings.elevenlabs_language or 'es'})"
    if choice == "parakeet":
        return f"local {PROVIDER_NAME} ({settings.local_asr_model or DEFAULT_LOCAL_MODEL})"
    return f"elevenlabs batch ({settings.elevenlabs_batch_model})"
