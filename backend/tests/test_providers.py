import pytest

from live_factcheck.providers.anthropic_text import build_rewrite_body, parse_escalation_text
from live_factcheck.providers.decider import DeciderTriageProvider
from live_factcheck.providers.elevenlabs import ElevenLabsScribeProvider, parse_elevenlabs_event
from live_factcheck.providers.base import FactCheckResult, ProviderNotConfigured, RewriteRequest, TriageRequest
from live_factcheck.providers.decision import triage_state
from live_factcheck.providers.jev import JevEvidenceJudge, JevTriageProvider
from live_factcheck.providers.openai_text import build_openai_rewrite_body
from live_factcheck.providers.perplexity_search import build_fast_search_request, parse_search_results
from live_factcheck.taxonomy import FALLACY_LABELS, Q_CLARITY, Q_FALLACY, Q_VERIFIABLE


def _request() -> TriageRequest:
    return TriageRequest(
        utterance_id="u",
        speaker_id="speaker_1",
        speaker_label="Senator A",
        text="The unemployment rate is two percent.",
        window_text="[Senator A] The unemployment rate is two percent.",
        prior_question="Is unemployment under three percent?",
    )


def test_jev_request_covers_the_closed_taxonomy() -> None:
    provider = JevTriageProvider(api_key="")
    payload = provider.build_request(_request())
    questions = payload["questions"]
    assert isinstance(questions, dict)
    assert Q_VERIFIABLE in questions
    assert Q_CLARITY in questions
    fallacy = questions[Q_FALLACY]
    assert isinstance(fallacy, dict)
    criteria = fallacy["criteria"]
    assert isinstance(criteria, dict)
    for label in FALLACY_LABELS:
        assert label in criteria
    assert "none" in criteria
    with pytest.raises(ProviderNotConfigured):
        import asyncio

        asyncio.run(provider.triage(_request()))


def test_jev_parser_reads_noul_and_choice() -> None:
    provider = JevTriageProvider(api_key="test")
    decision = provider.parse_response(
        {
            "model": "jev-1.16.0",
            "answers": {
                "verifiable_claim": {"type": "noul", "noul": 0.91},
                "numerical_or_temporal": {"type": "noul", "noul": 0.2},
                "noise": {"type": "choice", "choice": "none", "confidence": 0.8},
                "clarity": {"type": "choice", "choice": "non_reply", "confidence": 0.93},
                "fallacy": {"type": "choice", "choice": "whataboutism", "confidence": 0.88},
            },
        }
    )
    assert decision.contains_verifiable_claim is True
    assert decision.numerical_or_temporal is False
    assert decision.noise is False
    assert decision.clarity == "non_reply"
    assert decision.fallacies[0].label == "whataboutism"


def test_decider_locate_span_becomes_the_fallacy_quote() -> None:
    provider = DeciderTriageProvider(api_key="")
    payload = provider.build_request(_request())
    assert payload["questions"]["claim_span"]["type"] == "locate"  # type: ignore[index]
    decision = provider.parse_response(
        {
            "answers": {
                "fallacy": {"type": "choice", "choice": "strawman", "confidence": 0.8},
                "claim_span": {"type": "locate", "spans": [{"start": 0, "end": 11, "text": "raise taxes", "score": 0.7}]},
            }
        }
    )
    assert decision.claim_span == "raise taxes"
    assert decision.fallacies[0].quote == "raise taxes"
    with pytest.raises(ProviderNotConfigured):
        import asyncio

        asyncio.run(provider.triage(_request()))


def test_elevenlabs_events_map_onto_internal_asr() -> None:
    partial = parse_elevenlabs_event(
        {
            "message_type": "partial_transcript",
            "text": "The unemployment",
            "words": [{"text": "The", "start": 0.1, "end": 0.3, "speaker_id": "speaker_1"}],
        }
    )
    assert partial is not None
    assert partial.is_final is False  # type: ignore[attr-defined]
    assert partial.speaker_id == "speaker_1"  # type: ignore[attr-defined]
    assert partial.start_ms == 100  # type: ignore[attr-defined]

    committed = parse_elevenlabs_event({"message_type": "committed_transcript", "text": "ignored", "segment_index": 0})
    assert committed is None

    diarized = parse_elevenlabs_event(
        {
            "message_type": "diarized_transcript",
            "segment_index": 3,
            "text": "Hello there.",
            "words": [
                {"text": "Hello", "start": 1.0, "end": 1.4, "speaker_id": "speaker_0"},
                {"text": "there.", "start": 1.4, "end": 1.8, "speaker_id": "speaker_0"},
            ],
        }
    )
    assert diarized is not None
    assert diarized.utterance_id == "segment-3"  # type: ignore[attr-defined]
    assert diarized.end_ms == 1800  # type: ignore[attr-defined]
    assert diarized.speaker_label == "Hablante 1"  # type: ignore[attr-defined]

    merge = parse_elevenlabs_event(
        {"message_type": "speakers_merged", "from_speaker_id": "speaker_3", "to_speaker_id": "speaker_1"}
    )
    assert merge is not None
    assert merge.from_speaker_id == "speaker_3"  # type: ignore[attr-defined]
    names = parse_elevenlabs_event({"message_type": "speaker_names", "speaker_names": {"speaker_1": "Senator A"}})
    assert names is not None
    assert names.names["speaker_1"] == "Senator A"  # type: ignore[attr-defined]

    provider = ElevenLabsScribeProvider("")
    assert "scribe_v3_live" in provider.websocket_url()
    assert "language_code=es" in provider.websocket_url()
    assert "language_code" not in ElevenLabsScribeProvider("", language_code="").websocket_url()
    assert provider.input_audio_message("AAA=")["message_type"] == "input_audio_chunk"

    async def _iterate() -> None:
        async for _event in provider.stream(None):
            pass

    with pytest.raises(ProviderNotConfigured):
        import asyncio

        asyncio.run(_iterate())


def test_search_payloads_and_escalation_parser() -> None:
    request = build_fast_search_request("unemployment rate")
    assert request["search_type"] == "fast"
    sources = parse_search_results(
        {"results": [{"title": "BLS", "url": "https://www.bls.gov/cps/", "snippet": "series"}]}
    )
    assert sources[0].title == "BLS"
    judge = JevEvidenceJudge("")
    reviewed = judge.parse_response({"answers": {"verdict": {"choice": "uncertain", "confidence": 0.4}}})
    assert reviewed.verdict == "uncertain"
    fallback = FactCheckResult(verdict="supported", confidence=0.6, explanation="fast", escalated=False)
    escalated = parse_escalation_text('{"verdict":"refuted","confidence":0.91,"explanation":"series disagrees"}', fallback)
    assert escalated.verdict == "refuted"
    assert escalated.escalated is True
    kept = parse_escalation_text("not json", fallback)
    assert kept.verdict == "supported"
    assert kept.escalated is True
    rewrite = RewriteRequest(utterance_id="u", text="La inflación está en el dos por ciento.", window_text="[Ministro] La inflación está en el dos por ciento.")
    anthropic = build_rewrite_body(rewrite, "rewrite-model")
    openai = build_openai_rewrite_body(rewrite, "rewrite-model")
    assert "voseo" in str(anthropic["system"])
    assert "rioplatense" in str(anthropic["system"]).lower() or "Rioplatense" in str(anthropic["system"])
    assert anthropic["system"] == openai["messages"][0]["content"]  # type: ignore[index]
    assert "voseo" in triage_state(_request())


def _word(text: str, speaker: str, start: float) -> dict[str, object]:
    return {"text": text, "start": start, "end": start + 0.3, "speaker_id": speaker}


def test_a_diarized_segment_with_two_speakers_becomes_two_turns() -> None:
    from live_factcheck.providers.elevenlabs import parse_elevenlabs_events

    words = [
        _word("La", "speaker_0", 1.0),
        _word("inflación", "speaker_0", 1.3),
        _word("bajó.", "speaker_0", 1.6),
        _word("Eso", "speaker_1", 2.0),
        _word("no", "speaker_1", 2.3),
        _word("es", "speaker_1", 2.6),
        _word("cierto.", "speaker_1", 2.9),
    ]
    events = parse_elevenlabs_events(
        {"message_type": "diarized_transcript", "segment_index": 4, "text": "La inflación bajó. Eso no es cierto.", "words": words}
    )
    assert [(e.utterance_id, e.speaker_id, e.text) for e in events] == [  # type: ignore[union-attr]
        ("segment-4-0", "speaker_0", "La inflación bajó."),
        ("segment-4-1", "speaker_1", "Eso no es cierto."),
    ]
    assert events[1].start_ms == 2000 and 3190 <= events[1].end_ms <= 3200  # type: ignore[union-attr]
    assert all(e.is_final for e in events)  # type: ignore[union-attr]


def test_a_single_speaker_segment_keeps_its_id_and_exact_text() -> None:
    from live_factcheck.providers.elevenlabs import parse_elevenlabs_events

    events = parse_elevenlabs_events(
        {
            "message_type": "diarized_transcript",
            "segment_index": 2,
            "text": "Hello there.",
            "words": [_word("Hello", "speaker_0", 1.0), _word("there.", "speaker_0", 1.4)],
        }
    )
    assert [(e.utterance_id, e.text) for e in events] == [("segment-2", "Hello there.")]  # type: ignore[union-attr]


def test_a_one_word_speaker_flicker_stays_with_the_previous_speaker() -> None:
    from live_factcheck.providers.elevenlabs import parse_elevenlabs_events

    words = [
        _word("Bajamos", "speaker_0", 1.0),
        _word("la", "speaker_0", 1.3),
        _word("pobreza", "speaker_1", 1.6),
        _word("diez", "speaker_0", 1.9),
        _word("puntos.", "speaker_0", 2.2),
    ]
    events = parse_elevenlabs_events(
        {"message_type": "diarized_transcript", "segment_index": 1, "text": "Bajamos la pobreza diez puntos.", "words": words}
    )
    assert [(e.utterance_id, e.speaker_id) for e in events] == [("segment-1", "speaker_0")]  # type: ignore[union-attr]


def test_spacing_tokens_are_kept_as_spacing_and_partials_split_too() -> None:
    from live_factcheck.providers.elevenlabs import parse_elevenlabs_events

    words = [
        _word("Hola", "speaker_0", 0.1),
        {"text": " ", "type": "spacing"},
        _word("che.", "speaker_0", 0.4),
        {"text": " ", "type": "spacing"},
        _word("Buenas", "speaker_1", 0.8),
        {"text": " ", "type": "spacing"},
        _word("tardes.", "speaker_1", 1.1),
    ]
    events = parse_elevenlabs_events({"message_type": "partial_transcript", "text": "Hola che. Buenas tardes.", "words": words})
    assert [(e.utterance_id, e.speaker_id, e.text, e.is_final) for e in events] == [  # type: ignore[union-attr]
        ("partial-current", "speaker_0", "Hola che.", False),
        ("partial-current-1", "speaker_1", "Buenas tardes.", False),
    ]
