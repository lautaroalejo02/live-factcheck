from factclip.transcript import (
    Transcript,
    Turn,
    Word,
    locate_quote,
    spread_words,
    transcript_from_data,
    words_to_turns,
)


def w(text, start, end, speaker="speaker_0"):
    return Word(text=text, start_ms=start, end_ms=end, speaker_id=speaker)


def test_speaker_change_starts_a_turn():
    turns = words_to_turns([w("Hola", 0, 300), w("che.", 320, 600), w("Buenas", 700, 1000, "speaker_1")])
    assert [(t.speaker_id, t.text) for t in turns] == [("speaker_0", "Hola che."), ("speaker_1", "Buenas")]
    assert (turns[0].start_ms, turns[0].end_ms) == (0, 600)
    assert [t.utterance_id for t in turns] == ["t1", "t2"]


def test_long_pause_starts_a_turn():
    turns = words_to_turns([w("uno", 0, 300), w("dos", 1600, 1900)], max_gap_ms=1200)
    assert len(turns) == 2


def test_sentence_end_splits_only_long_turns():
    short = words_to_turns([w("Bajó.", 0, 500), w("Subió.", 600, 1000)])
    assert len(short) == 1
    words = [w(f"p{i}", i * 500, i * 500 + 400) for i in range(17)] + [w("fin.", 8500, 8900), w("Otra", 9000, 9300)]
    assert [len(t.words) for t in words_to_turns(words, sentence_split_ms=8000)] == [18, 1]


def test_max_turn_length_is_enforced():
    words = [w(f"p{i}", i * 400, i * 400 + 350) for i in range(100)]
    turns = words_to_turns(words, max_turn_ms=10_000)
    assert all(t.end_ms - t.start_ms <= 10_000 for t in turns)
    assert sum(len(t.words) for t in turns) == 100


def test_vendor_response_is_detected_and_spacing_dropped():
    data = {
        "language_code": "es",
        "language_probability": 0.9,
        "text": "La inflación bajó. Mentira.",
        "words": [
            {"text": "La", "type": "word", "start": 0.0, "end": 0.2, "speaker_id": "speaker_0", "logprob": 0},
            {"text": " ", "type": "spacing", "start": 0.2, "end": 0.25, "speaker_id": "speaker_0", "logprob": 0},
            {"text": "inflación", "type": "word", "start": 0.25, "end": 0.8, "speaker_id": "speaker_0", "logprob": 0},
            {"text": "bajó.", "type": "word", "start": 0.85, "end": 1.2, "speaker_id": "speaker_0", "logprob": 0},
            {"text": "(risas)", "type": "audio_event", "start": 1.2, "end": 1.5, "speaker_id": "speaker_0", "logprob": 0},
            {"text": "Mentira.", "type": "word", "start": 1.6, "end": 2.0, "speaker_id": "speaker_1", "logprob": 0},
        ],
    }
    transcript = transcript_from_data(data)
    assert [t.text for t in transcript.turns] == ["La inflación bajó.", "Mentira."]
    assert transcript.turns[0].words[2].start_ms == 850
    assert transcript.speakers == {"speaker_0": "", "speaker_1": ""}


def test_hand_written_turn_gets_spread_words():
    transcript = transcript_from_data(
        {"turns": [{"utterance_id": "a", "speaker_id": "s", "start_ms": 1000, "end_ms": 3000, "text": "uno dos tres"}]}
    )
    words = transcript.turns[0].words
    assert [x.text for x in words] == ["uno", "dos", "tres"]
    assert words[0].start_ms == 1000 and words[-1].end_ms == 3000
    assert all(a.end_ms == b.start_ms for a, b in zip(words, words[1:]))


def test_spread_words_handles_empty():
    assert spread_words("   ", 0, 100) == []


def test_flat_word_list_format():
    transcript = transcript_from_data({"words": [{"text": "hola", "start_ms": 0, "end_ms": 200, "speaker_id": "a"}]})
    assert transcript.turns[0].text == "hola"


def test_locate_quote_maps_to_word_times():
    turn = Turn(
        utterance_id="t",
        start_ms=0,
        end_ms=4000,
        text="Bueno, la inflación está en el dos por ciento, eso.",
        words=[w(x, i * 400, i * 400 + 350) for i, x in enumerate("Bueno, la inflación está en el dos por ciento, eso.".split())],
    )
    assert locate_quote(turn, "la inflación está en el  dos por ciento") == (400, 3550)


def test_locate_quote_falls_back_to_turn():
    turn = Turn(utterance_id="t", start_ms=100, end_ms=900, text="algo dicho")
    assert locate_quote(turn, "otra cosa") == (100, 900)


def test_transcript_rejects_unknown_keys():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Transcript.model_validate({"turns": [], "speekers": {}})
