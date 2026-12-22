import pytest

from factclip.cards import Card, CardsFile
from factclip.render import concat_list, video_filter
from factclip.timeline import (
    ANIM,
    CANVAS_H,
    CANVAS_W,
    EARLY_STAMP_MS,
    HOLD_MS,
    MIN_QUOTE_MS,
    MIN_READ_MS,
    SAFE,
    VERDICT_DELAY_MS,
    build_timeline,
    caption_pages,
    frames_to_capture,
    layout_for,
    schedule,
)
from factclip.transcript import Turn


def card(cid, start, end, verdict="refuted"):
    return Card(id=cid, start_ms=start, end_ms=end, quote=f"cita {cid} bastante larga", verdict=verdict, explanation="porque sí")


def inside(box, area):
    return box.x >= area.x and box.y >= area.y and box.right <= area.right and box.bottom <= area.bottom


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1080), (1440, 1080)])
def test_horizontal_and_square_sources_stack(size):
    layout = layout_for(*size)
    assert layout.mode == "stack" and layout.anchor == "top"
    assert layout.video.x >= 0 and layout.video.right <= CANVAS_W
    assert layout.video.h <= 700
    assert layout.caption.y >= layout.video.bottom
    assert layout.cards.y >= layout.caption.bottom
    for box in (layout.header, layout.caption, layout.cards):
        assert inside(box, SAFE)
    assert layout.cards.h >= 550
    assert layout.video.w % 2 == 0 and layout.video.h % 2 == 0


def test_sixteen_by_nine_is_full_width():
    layout = layout_for(1920, 1080)
    assert (layout.video.w, layout.video.h) == (1080, 608)


@pytest.mark.parametrize("size", [(1080, 1920), (720, 1280), (1080, 1350), (600, 1300)])
def test_vertical_sources_fill_and_keep_text_safe(size):
    layout = layout_for(*size)
    assert layout.mode == "fill" and layout.anchor == "bottom"
    v = layout.video
    assert v.x <= 0 and v.y <= 0 and v.right >= CANVAS_W and v.bottom >= CANVAS_H
    for box in (layout.header, layout.caption, layout.cards):
        assert inside(box, SAFE)
    # Clear of the right action column and the bottom caption zone.
    assert layout.cards.right <= CANVAS_W - 150
    assert layout.caption.bottom <= CANVAS_H - 380


def test_video_filter_matches_layout():
    assert "pad=1080:1920:0:110" in video_filter(layout_for(1280, 720), 30, 4.5)
    fill = video_filter(layout_for(720, 1280), 30, 4.5)
    assert "scale=1080:1920" in fill and "crop=1080:1920:0:0" in fill
    assert "tpad=stop_mode=clone:stop_duration=4.500" in fill


def test_single_card_schedule():
    (t,) = schedule([card("a", 2000, 4000)], 20000)
    assert t.appear == 2000
    assert t.verdict_at == 4000 + VERDICT_DELAY_MS
    assert t.compact_at == t.verdict_at + HOLD_MS
    assert t.exit_at == 20000


def test_short_quote_still_shows_minimum_time():
    (t,) = schedule([card("a", 2000, 2500)], 20000)
    assert t.verdict_at == 2000 + MIN_QUOTE_MS + VERDICT_DELAY_MS


def test_next_card_waits_for_reading_time_but_not_past_its_quote():
    a, b = schedule([card("a", 1000, 3000), card("b", 3200, 9000)], 30000)
    assert b.appear == a.verdict_at + MIN_READ_MS
    assert a.compact_at == b.appear
    assert a.exit_at == b.compact_at  # one chip at a time


def test_back_to_back_short_claims_cap_the_wait():
    a, b = schedule([card("a", 1000, 3000), card("b", 3100, 4000)], 30000)
    assert b.appear == 4000 - 300
    assert a.verdict_at <= a.compact_at - EARLY_STAMP_MS or a.verdict_at == a.appear


def test_card_near_the_end_still_stamps_before_end_card():
    (t,) = schedule([card("a", 9500, 9900)], 10000)
    assert t.verdict_at <= 10000 and t.appear < t.verdict_at
    assert t.compact_at == t.exit_at == 10000


def test_schedule_is_monotonic_for_many_cards():
    cards = [card(f"c{i}", i * 1500, i * 1500 + 1200) for i in range(8)]
    timings = schedule(cards, 30000)
    for left, right in zip(timings, timings[1:]):
        assert left.appear <= right.appear
        assert left.compact_at <= right.appear or left.compact_at == right.appear
    for t in timings:
        assert t.appear <= t.verdict_at <= t.compact_at <= t.exit_at


def turn(uid, start, words):
    return Turn(utterance_id=uid, start_ms=start, end_ms=start + 300 * len(words), text=" ".join(words))


def test_caption_pages_break_on_length_pause_and_turn():
    long_words = "la inflación interanual está en el dos por ciento la más baja de la historia".split()
    pages = caption_pages([turn("t1", 0, long_words), turn("t2", 9000, ["Mentira."])], 20000)
    assert len(pages) >= 2
    for page in pages[:-1]:
        assert 1 <= len(page.lines) <= 2
        for line in page.lines:
            assert len(" ".join(w.text for w in line)) <= 30 or len(line) == 1
    assert pages[-1].lines[0][0].text == "Mentira."
    for left, right in zip(pages, pages[1:]):
        assert left.end <= right.start


def test_frames_cover_animations_and_word_changes():
    data = {
        "video": {"width": 1280, "height": 720, "duration_ms": 6000},
        "cards": [card("a", 1000, 2000).model_dump()],
        "transcript": [turn("t1", 900, ["uno", "dos", "tres"]).model_dump()],
    }
    timeline = build_timeline(CardsFile.model_validate(data), draft=True)
    frames = set(frames_to_capture(timeline))
    assert 0 in frames
    appear = 30  # 1000 ms at 30 fps
    assert set(range(appear, appear + ANIM["quote_in"] * 30 // 1000)) <= frames
    assert 27 in frames  # word "uno" starts at 900 ms
    assert len(frames) < timeline.frame_count
    assert max(frames) < timeline.frame_count
    assert timeline.total_ms > 6000 and timeline.to_scene()["draft"] is True


def test_concat_list_durations_add_up():
    text = concat_list([0, 5, 6], 30, 30, lambda i: f"f{i}.png")
    durations = [float(line.split()[1]) for line in text.splitlines() if line.startswith("duration")]
    assert durations == pytest.approx([5 / 30, 1 / 30, 24 / 30], abs=1e-6)
    assert text.splitlines()[-1] == "file 'f6.png'"


def test_numbers_keep_their_unit_on_one_line():
    from factclip.timeline import _tidy

    assert _tidy("bajó al  2 % anual") == "bajó al 2\u00a0% anual"
