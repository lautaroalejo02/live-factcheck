from live_factcheck.buffer import RollingSpeakerBuffer, Utterance


def _utterance(utterance_id: str, speaker_id: str, end_ms: int, text: str, *, is_question: bool = False) -> Utterance:
    return Utterance(
        utterance_id=utterance_id,
        speaker_id=speaker_id,
        speaker_label=speaker_id,
        start_ms=end_ms - 1000,
        end_ms=end_ms,
        text=text,
        is_final=True,
        is_question=is_question,
    )


def test_window_and_chained_merge() -> None:
    buffer = RollingSpeakerBuffer(window_ms=60_000)
    buffer.add(_utterance("q", "speaker_0", 1000, "Is unemployment falling?", is_question=True))
    buffer.add(_utterance("a", "speaker_2", 3000, "The unemployment rate is two percent today."))
    buffer.add(_utterance("b", "speaker_1", 5000, "The unemployment rate is fifteen percent today."))
    buffer.merge("speaker_2", "speaker_1")
    affected = buffer.merge("speaker_1", "speaker_0", "Moderator")
    assert buffer.resolve("speaker_2") == "speaker_0"
    assert {item.speaker_id for item in buffer.utterances} == {"speaker_0"}
    assert set(affected) == {"a", "b"}
    window = buffer.window_for("speaker_2", end_ms=5000)
    assert [item.utterance_id for item in window] == ["q", "a", "b"]
    assert buffer.last_question(5000) is not None
    assert buffer.last_question(5000).utterance_id == "q"  # type: ignore[union-attr]
