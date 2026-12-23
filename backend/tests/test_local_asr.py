"""Local file transcriber (Parakeet via MLX). No model needed except for the one optional real test."""

from __future__ import annotations

import asyncio
import builtins
import importlib.util
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from live_factcheck.config import Settings
from live_factcheck.providers import local_asr
from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.elevenlabs_batch import ElevenLabsBatchTranscriber
from live_factcheck.providers.local_asr import (
    DEFAULT_LOCAL_MODEL,
    LocalFileTranscriber,
    Token,
    describe_file_asr,
    file_transcriber_for,
    merge_tokens,
    tokens_from_result,
    transcript_from_tokens,
)


def test_merge_tokens_joins_subwords_punctuation_and_decimal_figures():
    tokens = [
        Token(" La", 0.0, 0.2), Token(" infla", 0.2, 0.5), Token("ción", 0.5, 0.8), Token(" fue", 0.8, 1.0),
        Token(" del", 1.0, 1.2), Token(" 2", 1.2, 1.4), Token(",", 1.4, 1.45), Token("4", 1.45, 1.6), Token("%", 1.6, 1.9),
        Token(".", 1.9, 1.95),
    ]
    words = merge_tokens(tokens)
    assert [word.text for word in words] == ["La", "inflación", "fue", "del", "2,4%."]
    assert (words[1].start_ms, words[1].end_ms) == (200, 800)
    assert words[-1].start_ms == 1200 and words[-1].end_ms == 1950
    assert {word.speaker_id for word in words} == {"speaker_0"}
    assert all(word.kind == "word" for word in words)


def test_merge_tokens_first_token_without_space_and_empty_tokens():
    words = merge_tokens([Token("Hola", 0.0, 0.3), Token("", 0.3, 0.3), Token(" a", 0.4, 0.5), Token("migos", 0.5, 0.9)])
    assert [word.text for word in words] == ["Hola", "amigos"]
    assert merge_tokens([]) == []


def test_tokens_from_result_reads_duration_when_end_is_missing_and_sorts():
    result = SimpleNamespace(
        text="dos frases",
        sentences=[
            SimpleNamespace(tokens=[SimpleNamespace(text=" frases", start=1.0, duration=0.5)]),
            SimpleNamespace(tokens=[SimpleNamespace(text=" dos", start=0.2, end=0.6), SimpleNamespace(text=None, start=0.0)]),
        ],
    )
    tokens = tokens_from_result(result)
    assert tokens == [Token(" dos", 0.2, 0.6), Token(" frases", 1.0, 1.5)]
    batch = transcript_from_tokens(tokens, language="es", text=result.text)
    assert batch.language_code == "es" and batch.duration_ms == 1500 and batch.text == "dos frases"


def test_clip_turns_from_local_output():
    """The batch shape feeds the clip tool's turn grouping unchanged (no clip import here: shape only)."""

    batch = transcript_from_tokens([Token(" Hola.", 0.0, 0.5), Token(" Chau.", 3.0, 3.4)])
    assert [(w.text, w.start_ms, w.end_ms, w.speaker_id) for w in batch.words] == [
        ("Hola.", 0, 500, "speaker_0"), ("Chau.", 3000, 3400, "speaker_0"),
    ]


def test_file_transcriber_selection():
    settings = Settings()
    assert isinstance(file_transcriber_for(settings), ElevenLabsBatchTranscriber)  # default stays elevenlabs
    local = file_transcriber_for(settings, "local")
    assert isinstance(local, LocalFileTranscriber) and local.model_id == DEFAULT_LOCAL_MODEL
    chosen = file_transcriber_for(settings.model_copy(update={"file_asr_provider": "local", "local_asr_model": "/models/p"}))
    assert isinstance(chosen, LocalFileTranscriber) and chosen.model_id == "/models/p"
    assert describe_file_asr(settings, "local").startswith("local parakeet-mlx")
    assert describe_file_asr(settings).startswith("elevenlabs batch")
    with pytest.raises(ValueError):
        file_transcriber_for(settings, "whisper")


def test_missing_package_is_a_clear_configuration_error(monkeypatch, tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    monkeypatch.setattr(local_asr, "apple_silicon", lambda: True)
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("parakeet_mlx"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ProviderNotConfigured) as caught:
        asyncio.run(LocalFileTranscriber().transcribe(audio))
    assert "asr-local" in str(caught.value)


def test_not_apple_silicon_and_missing_file(monkeypatch, tmp_path):
    with pytest.raises(ProviderUnavailable, match="not found"):
        asyncio.run(LocalFileTranscriber().transcribe(tmp_path / "missing.wav"))
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    monkeypatch.setattr(local_asr, "apple_silicon", lambda: False)
    with pytest.raises(ProviderUnavailable, match="Apple Silicon"):
        asyncio.run(LocalFileTranscriber().transcribe(audio))


def test_fake_model_end_to_end(monkeypatch, tmp_path):
    """The transcriber drives a loaded model and maps its result; the model is a stand-in."""

    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")
    calls = {}

    class FakeModel:
        def transcribe(self, path, chunk_duration, overlap_duration):
            calls.update(path=path, chunk=chunk_duration, overlap=overlap_duration)
            return SimpleNamespace(text="El 5,7%.", sentences=[SimpleNamespace(tokens=[
                SimpleNamespace(text=" El", start=0.1, end=0.3), SimpleNamespace(text=" 5", start=0.3, end=0.5),
                SimpleNamespace(text=",", start=0.5, end=0.55), SimpleNamespace(text="7%.", start=0.55, end=1.0),
            ])])

    transcriber = LocalFileTranscriber()
    transcriber._model = FakeModel()
    batch = asyncio.run(transcriber.transcribe(audio))
    assert [w.text for w in batch.words] == ["El", "5,7%."]
    assert calls["chunk"] == local_asr.DEFAULT_CHUNK_S and calls["overlap"] == local_asr.DEFAULT_OVERLAP_S


def _model_cached() -> bool:
    if importlib.util.find_spec("parakeet_mlx") is None or not local_asr.apple_silicon():
        return False
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    found = try_to_load_from_cache(DEFAULT_LOCAL_MODEL, "model.safetensors")
    return isinstance(found, str) and Path(found).is_file()


@pytest.mark.skipif(not (_model_cached() and shutil.which("say") and shutil.which("ffmpeg")),
                    reason="needs parakeet-mlx, the cached model, macOS say and ffmpeg (optional real test)")
def test_real_model_reads_spanish_percentages(tmp_path):
    aiff, wav = tmp_path / "s.aiff", tmp_path / "s.wav"
    text = "El desempleo bajó al cinco coma siete por ciento y la inflación anual fue del doscientos once por ciento."
    subprocess.run(["say", "-v", "Paulina", "-o", str(aiff), text], check=True)
    subprocess.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(aiff), "-ar", "16000", "-ac", "1", str(wav)], check=True)
    batch = asyncio.run(LocalFileTranscriber().transcribe(wav))
    joined = " ".join(word.text for word in batch.words)
    assert "5,7%" in joined and "211%" in joined
    assert batch.words[0].start_ms < 1500 and batch.words[-1].end_ms > batch.words[0].end_ms
