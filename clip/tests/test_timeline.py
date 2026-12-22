"""Layout, schedule, captions, cues and the ffmpeg graph, without ffmpeg or Chrome."""

import pytest

from factclip.cards import Card, CardsFile
from factclip.render import audio_graph, link_sequence, progress_source, video_graph
from factclip.media import MediaInfo
from factclip.timeline import (
    AIR_FRAMES,
    CANVAS_H,
    CANVAS_W,
    CUE_LEVELS,
    END_PAGE_FRAMES,
    HOLD_FRAMES,
    HOOK_FRAMES,
    PANEL_FADE,
    QUOTE_MIN_FRAMES,
    READ_MIN_FRAMES,
    SAFE,
    STYLES,
    WINDOW,
    build_timeline,
    caption_pages,
    group_words,
    layout_for,
    plan_hold,
    read_frames,
    schedule,
    words_of,
)
from factclip.timemap import TimeMap
from factclip.transcript import Turn


def card(cid, start, end, verdict="refuted", explanation="porque no es así.", **extra):
    return Card(id=cid, start_ms=start, end_ms=end, quote=f"cita {cid} bastante larga", verdict=verdict,
                explanation=explanation, **extra)


def turn(uid, start, words, step=300, speaker="speaker_1"):
    return Turn(utterance_id=uid, speaker_id=speaker, start_ms=start, end_ms=start + step * len(words), text=" ".join(words))


def cards_file(cards, turns, duration=20000, size=(720, 1280), **extra):
    return CardsFile.model_validate(
        {"video": {"width": size[0], "height": size[1], "duration_ms": duration},
         "cards": [c.model_dump() for c in cards], "transcript": [t.model_dump() for t in turns], **extra}
    )


# ---- layout ----

@pytest.mark.parametrize("size", [(1080, 1920), (720, 1280), (1080, 1350), (600, 1300)])
def test_vertical_sources_fill_the_frame(size):
    layout = layout_for(*size)
    v = layout.video
    assert layout.mode == "fill"
    assert v.x <= 0 and v.y <= 0 and v.right >= CANVAS_W and v.bottom >= CANVAS_H


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1080), (1440, 1080), (2560, 1080)])
def test_other_sources_are_contained_in_the_window(size):
    layout = layout_for(*size)
    v = layout.video
    assert layout.mode == "stack"
    assert WINDOW.x <= v.x and WINDOW.y <= v.y and v.right <= WINDOW.right and v.bottom <= WINDOW.bottom
    assert v.w % 2 == 0 and v.h % 2 == 0
    assert abs(v.w / v.h - size[0] / size[1]) < 0.02


def test_sixteen_by_nine_fills_the_window():
    v = layout_for(1920, 1080).video
    assert (v.x, v.y, v.w, v.h) == (0, 300, 1080, 608)


def test_safe_area_matches_the_spec():
    assert (SAFE.x, SAFE.y, SAFE.right, SAFE.bottom) == (60, 170, 930, 1540)
    assert SAFE.bottom == CANVAS_H - 380 and SAFE.right == CANVAS_W - 150


# ---- hold and schedule ----

def test_lead_card_gets_one_hold_in_a_clean_pause():
    c1 = card("a", 1000, 3000)
    turns = [turn("t1", 1000, ["uno"] * 10, step=200), turn("t2", 4500, ["dos", "tres"])]
    tm = plan_hold([c1], words_of(turns, 10000), 300)
    assert tm.hold_at == 90 + AIR_FRAMES  # speech ends on frame 90, plus four frames of air
    assert tm.hold_frames == HOLD_FRAMES


def test_no_hold_when_speech_runs_through_the_boundary():
    c1 = card("a", 1000, 3000)
    turns = [turn("t1", 1000, ["uno"] * 10, step=200), turn("t2", 3100, ["sigue", "hablando", "sin", "parar"])]
    tm = plan_hold([c1], words_of(turns, 10000), 300)
    assert tm.hold_at is None


def test_no_hold_when_disabled_or_without_cards():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200)]
    assert plan_hold([card("a", 1000, 3000)], words_of(turns, 10000), 300, enabled=False).hold_at is None
    assert plan_hold([], words_of(turns, 10000), 300).hold_at is None


def test_schedule_stamps_after_speech_and_reading_time():
    tm = TimeMap(30, 600)
    (slot,), end = schedule([card("a", 1000, 3000)], tm)
    assert slot.appear == 30
    assert slot.hit == 90 + AIR_FRAMES
    assert slot.ready == slot.hit + read_frames(card("a", 1000, 3000))
    assert slot.leave == end == 600


def test_short_quote_still_reads_for_36_frames():
    (slot,), _ = schedule([card("a", 1000, 1500)], TimeMap(30, 600))
    assert slot.hit == 30 + QUOTE_MIN_FRAMES


def test_reading_budget_is_75_frames_or_12_per_word():
    assert read_frames(card("a", 0, 1000, explanation="corto")) == 6 + READ_MIN_FRAMES
    long = " ".join(["palabra"] * 10)
    assert read_frames(card("a", 0, 1000, explanation=long)) == 6 + 120


def test_next_card_waits_for_the_previous_finding_and_never_stamps_early():
    tm = TimeMap(30, 900)
    a, b = schedule([card("a", 1000, 3000), card("b", 3200, 5000)], tm)[0]
    assert b.appear == a.ready + PANEL_FADE
    assert b.hit >= b.appear + QUOTE_MIN_FRAMES
    assert b.hit >= 150 + AIR_FRAMES  # never before its own speech ends
    assert a.leave == b.appear


def test_tail_extends_until_the_last_finding_is_read():
    tm = TimeMap(30, 120)  # 4 s clip
    (slot,), end = schedule([card("a", 1000, 3500)], tm)
    assert end == slot.ready + PANEL_FADE > tm.output_frames


def test_hold_shifts_later_cards_once():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200), turn("t2", 5000, ["dos", "tres", "cuatro"])]
    data = cards_file([card("a", 1000, 3000), card("b", 5000, 5900)], turns, duration=20000)
    tl = build_timeline(data)
    tm = tl.timemap
    assert tm.hold_at == 94
    a, b = tl.slots
    assert a.hit == tm.hold_at  # the stamp sits on the insertion boundary
    assert b.appear >= 150 + HOLD_FRAMES  # 5000 ms is frame 150 on the source clock
    assert tl.cover_source_frame == tm.hold_at - 1
    assert tl.punch_at == a.hit


def test_low_motion_has_no_hold_and_no_punch():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200)]
    tl = build_timeline(cards_file([card("a", 1000, 3000)], turns), low_motion=True)
    assert tl.timemap.hold_at is None and tl.punch_at is None


def test_editorial_switches_freeze_and_punch():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200)]
    tl = build_timeline(cards_file([card("a", 1000, 3000)], turns, editorial={"punch": False}))
    assert tl.timemap.hold_at is not None and tl.punch_at is None
    tl = build_timeline(cards_file([card("a", 1000, 3000)], turns, editorial={"freeze": False}))
    assert tl.timemap.hold_at is None


# ---- captions ----

def test_caption_pages_group_two_to_five_words_and_follow_word_times():
    words = "la inflación interanual está en el dos por ciento, la más baja de la historia.".split()
    turns = [turn("t1", 1000, words)]
    pages = caption_pages(turns, TimeMap(30, 600), 20000)
    texts = [" ".join(w.text for w in p.words) for p in pages]
    assert texts[-1].endswith("historia.")
    assert all(2 <= len(p.words) <= 6 for p in pages)
    assert not any(t.split()[-1] in {"la", "de", "el", "en"} for t in texts[:-1])
    for page in pages:
        starts = [w.start for w in page.words]
        assert starts == sorted(starts) and page.start == starts[0]
    first = pages[0].words[0]
    assert first.start == 30  # 1000 ms snaps to frame 30
    for left, right in zip(pages, pages[1:]):
        assert left.end <= right.start


def test_quantities_stay_with_their_unit():
    texts = "dijo que entregamos 800 viviendas nuevas en total".split()
    pages = group_words(texts, [False] * len(texts))
    joined = [" ".join(texts[i] for i in page) for page in pages]
    assert any("800 viviendas" in page for page in joined)


def test_caption_pages_break_on_pauses():
    turns = [Turn(utterance_id="t1", start_ms=0, end_ms=4000, text="uno dos tres cuatro", words=[
        {"text": "uno", "start_ms": 0, "end_ms": 300}, {"text": "dos", "start_ms": 300, "end_ms": 600},
        {"text": "tres", "start_ms": 2000, "end_ms": 2300}, {"text": "cuatro", "start_ms": 2300, "end_ms": 2600}])]
    pages = caption_pages(turns, TimeMap(30, 300), 10000)
    assert [[w.text for w in p.words] for p in pages] == [["uno", "dos"], ["tres", "cuatro"]]


def test_words_after_the_hold_shift_by_the_hold_exactly_once():
    turns = [Turn(utterance_id="t1", start_ms=0, end_ms=6000, text="antes después", words=[
        {"text": "antes", "start_ms": 1000, "end_ms": 1300}, {"text": "después", "start_ms": 5000, "end_ms": 5300}])]
    tm = TimeMap(30, 600, hold_at=100, hold_frames=12)
    pages = caption_pages(turns, tm, 20000)
    starts = {w.text: w.start for p in pages for w in p.words}
    assert starts == {"antes": 30, "después": 150 + 12}


# ---- scene data ----

def test_scene_data_carries_bars_only_for_complete_comparisons():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200)]
    good = card("a", 1000, 3000, compare={"said": 800, "data": 320, "unit": "viviendas", "source": "Registro"},
                sources=[{"name": "Registro"}])
    bad = card("b", 6000, 7000, compare={"said": 800, "unit": "viviendas"})
    tl = build_timeline(cards_file([good, bad], turns))
    a, b = tl.cards
    assert a["bars"] == {"said": "800", "data": "320", "labels": ["Dijo", "Registro"], "ratio": [1.0, 0.4]}
    assert a["source"] == "Fuente · Registro"
    assert b["bars"] is None and b["source"] == "Sin fuente citada"
    assert a["kicker"].startswith("01  /  02")
    assert a["quote"].startswith("“") and a["quote"].endswith("”")


def test_hook_is_compact_when_speech_starts_inside_it():
    early = build_timeline(cards_file([card("a", 500, 3000)], [turn("t1", 500, ["uno"] * 10, step=250)]))
    late = build_timeline(cards_file([card("a", 2500, 4000)], [turn("t1", 2500, ["uno"] * 5)]))
    assert early.hook["compact"] is True and late.hook["compact"] is False
    assert early.hook["above"] is True  # its quote panel is on screen at frame 15
    talk_first = build_timeline(cards_file([card("a", 3000, 4000)], [turn("t1", 500, ["uno"] * 12, step=300)]))
    assert talk_first.hook["compact"] is True and talk_first.hook["above"] is False
    assert late.hook["end"] == HOOK_FRAMES


def test_no_hook_and_empty_recap_without_cards():
    tl = build_timeline(cards_file([], [turn("t1", 500, ["uno"] * 5)]))
    assert tl.hook is None
    assert tl.end["heading"] == "Sin chequeos en este clip"
    assert tl.total_frames == tl.end_start + END_PAGE_FRAMES


def test_recap_paginates_past_four_findings():
    cards = [card(f"c{i}", 1000 + i * 4000, 3000 + i * 4000, sources=[{"name": f"Fuente {i}"}]) for i in range(5)]
    tl = build_timeline(cards_file(cards, [turn("t1", 1000, ["uno"] * 5)], duration=30000))
    pages = tl.end["pages"]
    assert len(pages) == 2
    assert [len(p["rows"]) for p in pages] == [4, 1]
    assert [len(p["sources"]) for p in pages] == [3, 2]
    assert pages[1]["start"] == pages[0]["start"] + END_PAGE_FRAMES


@pytest.mark.parametrize("style", STYLES)
def test_styles_reach_the_scene(style):
    tl = build_timeline(cards_file([card("a", 1000, 3000)], [turn("t1", 1000, ["uno"] * 5)]), style=style)
    assert tl.to_scene()["style"] == STYLES.index(style)
    assert progress_source(tl).startswith("color=")


def test_unknown_style_is_refused():
    with pytest.raises(ValueError):
        build_timeline(cards_file([], [turn("t1", 0, ["uno"])]), style="neón")


# ---- cues ----

def test_cues_follow_the_motion_score():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200), turn("t2", 5000, ["dos", "tres"])]
    lead = card("a", 1000, 3000, compare={"said": 2, "data": 4.8, "unit": "%", "source": "INDEC"}, sources=[{"name": "INDEC"}])
    tl = build_timeline(cards_file([lead, card("b", 5000, 5600)], turns))
    a, b = tl.slots
    cues = {(c.kind, c.frame): c.level_db for c in tl.cues}
    assert cues[("whoosh", 0)] == CUE_LEVELS["whoosh"]
    assert cues[("whoosh", a.hit - 3)] == CUE_LEVELS["whoosh"]
    assert cues[("impact", a.hit + 4)] == CUE_LEVELS["impact_hold"]
    assert cues[("impact", b.hit + 4)] == CUE_LEVELS["impact"]
    assert ("tick_low", a.hit + 11) in cues and ("tick_high", a.hit + 24) in cues
    assert ("chime", tl.end_start + 19) in cues


def test_repeated_cues_within_30_frames_are_skipped():
    from factclip.timeline import Slot, plan_cues

    slots = [Slot("a", 0, 100, 200), Slot("b", 0, 120, 300)]
    cues = plan_cues(slots, [False, False], None, False, 400, 600)
    assert [c.frame for c in cues if c.kind == "impact"] == [104]


# ---- ffmpeg graph ----

def test_video_graph_inserts_the_hold_and_the_punch():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200)]
    tl = build_timeline(cards_file([card("a", 1000, 3000)], turns))
    graph = ";".join(video_graph(tl))
    h = tl.timemap.hold_at
    assert f"trim=end_frame={h},tpad=stop_mode=clone:stop={HOLD_FRAMES}" in graph
    assert f"trim=start_frame={h},setpts=PTS-STARTPTS" in graph
    assert f"trim=start_frame={h}:end_frame={h + 23}" in graph and "zoompan" in graph
    assert f"trim=end_frame={tl.total_frames}[canvas]" in graph
    assert "overlay=0:0:eof_action=repeat" in graph


def test_stack_graph_places_the_window():
    tl = build_timeline(cards_file([], [turn("t1", 0, ["uno"])], size=(1280, 720)))
    graph = ";".join(video_graph(tl))
    assert "scale=1080:608" in graph and "overlay=0:300:eof_action=repeat" in graph
    assert "zoompan" not in graph and "tpad" not in graph


def test_audio_graph_inserts_silence_at_the_split_sample():
    turns = [turn("t1", 1000, ["uno"] * 10, step=200)]
    tl = build_timeline(cards_file([card("a", 1000, 3000)], turns))
    media = MediaInfo(width=720, height=1280, duration_ms=20000, fps=30, has_audio=True)
    graph = ";".join(audio_graph(tl, media, -3.5, "2:a", None))
    split = tl.timemap.hold_at * 1600
    assert f"atrim=end_sample={split}" in graph and f"atrim=start_sample={split}" in graph
    assert f"atrim=end_sample={HOLD_FRAMES * 1600}[gap]" in graph
    assert "volume=-3.50dB" in graph and "amix=inputs=2:normalize=0" in graph
    assert f"apad=whole_len={tl.total_frames * 1600}" in graph


def test_link_sequence_repeats_the_last_capture(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    for index in (0, 3):
        (frames / f"f{index:06d}.png").write_bytes(b"png")
    pattern = link_sequence([0, 3], 6, frames, tmp_path / "seq")
    links = sorted((tmp_path / "seq").iterdir())
    assert pattern.endswith("s%06d.png") and len(links) == 6
    assert [link.resolve().name for link in links] == ["f000000.png"] * 3 + ["f000003.png"] * 3


def test_numbers_keep_their_unit_on_one_line():
    from factclip.timeline import _tidy

    assert _tidy("bajó al  2 % anual") == "bajó al 2\u00a0% anual"
