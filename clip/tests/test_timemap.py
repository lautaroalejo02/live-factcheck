"""Source <-> output clock with inserted stills."""

import pytest

from factclip.timemap import Insert, TimeMap

# A 600-frame clip: a 40-frame still of frame 99 before frame 100, and a 30-frame
# still of frame 250 (a delayed finding's own neutral frame) before frame 400.
TM = TimeMap(fps=30, source_frames=600, inserts=(Insert(100, 99, 40), Insert(400, 250, 30)))


def test_segments_alternate_played_runs_and_stills():
    assert [(s.kind, s.source, s.frames, s.out) for s in TM.segments()] == [
        ("play", 0, 100, 0), ("still", 99, 40, 100), ("play", 100, 300, 140), ("still", 250, 30, 440), ("play", 400, 200, 470),
    ]
    assert TM.output_frames == 670 and TM.inserted == 70


def test_output_to_source():
    assert [TM.source_frame(f) for f in (0, 99)] == [0, 99]
    assert {TM.source_frame(f) for f in range(100, 140)} == {99}
    assert TM.source_frame(140) == 100
    assert {TM.source_frame(f) for f in range(440, 470)} == {250}
    assert TM.source_frame(470) == 400 and TM.source_frame(669) == 599
    assert TM.source_frame(10_000) == 599  # clamped


def test_events_shift_once_by_every_earlier_still():
    assert TM.event_frame(99) == 99
    assert TM.event_frame(100) == 140
    assert TM.event_frame(399) == 439
    assert TM.event_frame(400) == 470
    assert TM.insert_start(0) == 100 and TM.insert_start(1) == 440


def test_every_source_frame_is_played_once_in_order():
    played = [s for seg in TM.segments() if seg.kind == "play" for s in range(seg.source, seg.source + seg.frames)]
    assert played == list(range(600))
    for s in range(600):
        assert TM.source_frame(TM.event_frame(s)) == s


def test_stills_can_share_a_boundary_and_follow_the_end():
    tm = TimeMap(30, 300, (Insert(200, 150, 20), Insert(200, 180, 25), Insert(300, 299, 90)))
    assert tm.insert_start(0) == 200 and tm.insert_start(1) == 220 and tm.insert_start(2) == 345
    assert tm.event_frame(200) == 245 and tm.output_frames == 435
    assert tm.source_frame(210) == 150 and tm.source_frame(230) == 180 and tm.source_frame(400) == 299


def test_milliseconds_snap_up_to_a_frame():
    tm = TimeMap(30, 300)
    assert tm.frame_of_ms(0) == 0 and tm.frame_of_ms(1000) == 30 and tm.frame_of_ms(1001) == 31
    assert TM.event_ms(100 * 1000 / 30) == 140
    assert TM.output_ms(5000) == pytest.approx(5000 + 40 * 1000 / 30)
    assert TM.output_ms(1000) == 1000
    assert TM.samples_per_frame == 1600


def test_no_stills_is_the_identity():
    tm = TimeMap(30, 100)
    assert tm.output_frames == 100 and [tm.source_frame(f) for f in range(3)] == [0, 1, 2] and tm.event_frame(50) == 50
    assert [(s.kind, s.frames) for s in tm.segments()] == [("play", 100)]


@pytest.mark.parametrize(
    "inserts",
    [(Insert(101, 0, 5),), (Insert(10, 100, 5),), (Insert(10, 0, 0),), (Insert(50, 0, 5), Insert(10, 0, 5))],
)
def test_invalid_maps_are_refused(inserts):
    with pytest.raises(ValueError):
        TimeMap(30, 100, inserts)
    with pytest.raises(ValueError):
        TimeMap(30, 0)
