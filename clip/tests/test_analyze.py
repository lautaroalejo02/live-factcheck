"""Analyze through the real replay pipeline with mock providers. No ffmpeg, no keys."""

import asyncio

from live_factcheck.config import Settings

from factclip.analyze import build_cards, choose_providers, run_pipeline, services_for
from factclip.media import MediaInfo
from factclip.transcript import transcript_from_data

TRANSCRIPT = {
    "turns": [
        {"utterance_id": "t1", "speaker_id": "speaker_0", "start_ms": 0, "end_ms": 2000,
         "text": "¿La inflación está debajo del tres por ciento?", "gold": {"is_question": True}},
        {"utterance_id": "t2", "speaker_id": "speaker_1", "start_ms": 2200, "end_ms": 6000,
         "text": "Mirá, la inflación está en el dos por ciento, la más baja.",
         "gold": {"contains_verifiable_claim": True, "numerical_or_temporal": True, "factcheck": {
             "standalone_claim": "La inflación está en el dos por ciento.",
             "fast_verdict": "supported", "fast_confidence": 0.6, "fast_explanation": "rápido",
             "escalated_verdict": "refuted", "escalated_confidence": 0.9, "escalated_explanation": "No coincide con INDEC.",
             "sources": [{"title": "INDEC", "url": "https://www.indec.gob.ar/"}]}}},
        {"utterance_id": "t3", "speaker_id": "speaker_1", "start_ms": 6200, "end_ms": 8000,
         "text": "Es un chiste, la inflación es cero.",
         "gold": {"contains_verifiable_claim": True, "noise": True, "noise_reason": "joke"}},
    ]
}


def test_auto_provider_choice_follows_triage_setting():
    assert choose_providers(Settings(), "auto") == "mock"
    assert choose_providers(Settings(triage_provider="decider"), "auto") == "live"
    assert choose_providers(Settings(triage_provider="decider"), "mock") == "mock"


def test_pipeline_yields_escalated_fact_card_and_honors_noise_gate():
    transcript = transcript_from_data(TRANSCRIPT)
    settings = Settings()
    alerts, warnings = asyncio.run(run_pipeline(transcript, settings, services_for(transcript, settings, "mock")))
    assert warnings == []
    assert [alert.utterance_id for alert in alerts] == ["t2"]
    assert alerts[0].verdict == "refuted" and alerts[0].escalated

    media = MediaInfo(width=720, height=1280, duration_ms=9000, fps=30, has_audio=True)
    cards = build_cards(transcript, alerts, media, video_path="v.mp4", providers={"lanes": "mock"}, warnings=[])
    (card,) = cards.cards
    assert card.reviewed is False and card.include is True
    assert card.sources[0].name == "INDEC"
    assert (card.start_ms, card.end_ms) == (2200, 6000) or card.start_ms >= 2200
    assert all(turn.gold is None for turn in cards.transcript)
    assert cards.video.width == 720 and cards.video.height == 1280
