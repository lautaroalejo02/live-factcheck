"""Source <-> output clock with the single hold (the example in design/TIKTOK-MOTION.md)."""

import pytest

from factclip.timemap import TimeMap

# The spec's example: 738 source frames, a 12-frame hold before source frame 126.
SPEC = TimeMap(fps=30, source_frames=738, hold_at=126, hold_frames=12)


def test_output_to_source_matches_the_spec_example():
    assert [SPEC.source_frame(f) for f in (0, 125)] == [0, 125]
    assert {SPEC.source_frame(f) for f in range(126, 138)} == {125}
    assert SPEC.source_frame(138) == 126
    assert SPEC.source_frame(749) == 737
    assert SPEC.source_frame(900) == 737  # clamped: the tail holds the last frame


def test_events_shift_once_at_and_after_the_boundary():
    assert SPEC.event_frame(125) == 125
    assert SPEC.event_frame(126) == 138
    assert SPEC.event_frame(700) == 712
    assert SPEC.output_frames == 750


def test_every_source_frame_is_shown_in_order():
    shown = [SPEC.source_frame(f) for f in range(SPEC.output_frames)]
    assert sorted(set(shown)) == list(range(738))
    assert shown == sorted(shown)
    assert shown.count(125) == 13 and all(shown.count(f) == 1 for f in range(738) if f != 125)


def test_event_mapping_inverts_frame_mapping_outside_the_hold():
    for s in range(738):
        assert SPEC.source_frame(SPEC.event_frame(s)) == s


def test_milliseconds_snap_up_to_a_frame():
    tm = TimeMap(30, 300)
    assert tm.frame_of_ms(0) == 0
    assert tm.frame_of_ms(1000) == 30
    assert tm.frame_of_ms(1001) == 31
    assert SPEC.event_ms(126 * 1000 / 30) == 138
    assert SPEC.output_ms(5000) == pytest.approx(5400)
    assert SPEC.output_ms(1000) == 1000


def test_audio_split_and_silence_match_the_spec():
    assert SPEC.samples_per_frame == 1600
    assert SPEC.audio_split_sample == 201600
    assert SPEC.audio_inserted_samples == 19200


def test_no_hold_is_the_identity():
    tm = TimeMap(30, 100)
    assert tm.output_frames == 100 and tm.audio_split_sample is None and tm.audio_inserted_samples == 0
    assert [tm.source_frame(f) for f in range(5)] == [0, 1, 2, 3, 4]
    assert tm.event_frame(50) == 50


@pytest.mark.parametrize("args", [(30, 0), (30, 100, 0, 12), (30, 100, 100, 12), (30, 100, 50, 0), (30, 100, None, 5)])
def test_invalid_maps_are_refused(args):
    with pytest.raises(ValueError):
        TimeMap(*args)
