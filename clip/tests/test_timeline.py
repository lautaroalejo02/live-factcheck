"""Framing, schedule, captions, cues and the ffmpeg graph, without ffmpeg or Chrome.

The one- and three-claim cases rebuild the frame scores of design/TIKTOK-V2.md
from word timings, so the schedule is checked against the prototype's numbers.
"""

import pytest

from factclip.cards import Card, CardsFile, Framing
from factclip.media import MediaInfo
from factclip.render import audio_graph, check_ready, RenderRefused, link_sequence, place_filter, video_graph
from factclip.timeline import (
    AIR_FRAMES,
    CANVAS_H,
    CANVAS_W,
    FACE_SAFE,
    SAFE,
    STYLES,
    VERDICT_TO_FACT,
    VERDICT_TO_FACT_SINGLE,
    FINAL_FRAMES,
    OPEN_FRAMES,
    build_timeline,
    group_words,
    placement_for,
)
from factclip.timemap import TimeMap
from factclip.transcript import Turn


def ms(frame: int) -> int:
    """A millisecond time that snaps up to exactly `frame` at 30 fps."""

    return frame * 1000 // 30


def speech(uid, words, end, speaker="speaker_1"):
    """A turn from [(frame, text), ...]; each word ends where the next starts, the last at `end`."""

    items = []
    for i, (frame, text) in enumerate(words):
        stop = words[i + 1][0] if i + 1 < len(words) else end
        items.append({"text": text, "start_ms": ms(frame), "end_ms": ms(stop)})
    return Turn(utterance_id=uid, speaker_id=speaker, start_ms=items[0]["start_ms"], end_ms=items[-1]["end_ms"],
                text=" ".join(t for _, t in words), words=items)


def card(cid, start, end, verdict="refuted", explanation="Se entregaron 320 casas.", **extra):
    extra.setdefault("sources", [{"name": "Registro de Obras"}])
    return Card(id=cid, start_ms=ms(start), end_ms=ms(end), quote=f"cita {cid}", verdict=verdict,
                explanation=explanation, reviewed=True, **extra)


def cards_file(cards, turns, frames=750, size=(1280, 720), **extra):
    return CardsFile.model_validate(
        {"video": {"width": size[0], "height": size[1], "duration_ms": ms(frames) + 1},
         "cards": [c.model_dump() for c in cards], "transcript": [t.model_dump() for t in turns], **extra}
    )


HOUSES = [(525, "En"), (535, "junio"), (546, "entregamos"), (569, "800"), (586, "casas.")]


def single_claim():
    intro = speech("t0", [(51, "Cuando"), (67, "arrancamos,"), (95, "la"), (103, "gente")], 115)
    quote = speech("t1", HOUSES, 602)
    compare = {"said": 800, "data": 320, "unit": "casas", "source": "Registro de Obras", "period": "junio 2026"}
    return cards_file([card("c1", 525, 602, compare=compare, topic="Casas entregadas")], [intro, quote])


def three_claims():
    turns = [
        speech("t1", [(45, "En"), (55, "junio"), (66, "entregamos"), (89, "800"), (106, "casas.")], 128),
        speech("t2", [(276, "Inauguramos"), (309, "seis"), (325, "escuelas.")], 359),
        speech("t3", [(507, "Sumamos"), (528, "40"), (542, "colectivos"), (566, "nuevos.")], 590),
    ]
    cards = [
        card("c1", 45, 128, topic="Casas entregadas"),
        card("c2", 276, 359, verdict="supported", explanation="Se inauguraron seis escuelas.", topic="Escuelas nuevas"),
        card("c3", 507, 590, verdict="misleading", explanation="La mitad eran usados.", topic="Colectivos nuevos"),
    ]
    return cards_file(cards, turns)


# ---- framing ----

def test_horizontal_crop_fills_and_aims_the_eyes():
    p = placement_for(1280, 720)
    assert p.scale == pytest.approx(1920 / 720)
    assert (p.w, p.h) == (3414, 1920)
    assert (p.x, p.y) == (-1206, 0)  # dead center: source window starts at 452.5
    assert p.canvas_to_source(0, 0)[0] == pytest.approx(452.2, abs=0.5)
    assert not p.blur and p.x % 2 == 0 and p.y % 2 == 0
    spec = placement_for(1280, 720, Framing(focus_x=672 / 1280, focus_y=207 / 720))
    assert -spec.x / spec.scale == pytest.approx(484.5, abs=0.5)  # the spec's example
    assert spec.eye[0] == pytest.approx(500, abs=1)


def test_vertical_source_keeps_every_pixel():
    p = placement_for(720, 1280, Framing(focus_x=0.5, focus_y=380 / 1280))
    assert (p.scale, p.w, p.h, p.x, p.y) == (1.5, 1080, 1920, 0, 0)
    assert p.eye == pytest.approx((540, 570))


@pytest.mark.parametrize("size", [(1280, 720), (1920, 1080), (720, 1280), (1080, 1350), (1080, 1080), (2560, 1080)])
@pytest.mark.parametrize("focus", [0.0, 0.3, 0.5, 1.0])
def test_fill_always_covers_the_canvas(size, focus):
    p = placement_for(*size, Framing(focus_x=focus))
    assert p.x <= 0 and p.y <= 0 and p.x + p.w >= CANVAS_W and p.y + p.h >= CANVAS_H


def test_focus_moves_the_window_and_clamps_at_the_edges():
    left, right = placement_for(1280, 720, Framing(focus_x=0.0)), placement_for(1280, 720, Framing(focus_x=1.0))
    assert left.x == 0 and right.x == CANVAS_W - right.w
    assert placement_for(1280, 720, Framing(focus_x=0.4)).x > placement_for(1280, 720).x


def test_fit_and_contain_keep_more_of_a_wide_shot_over_a_blurred_fill():
    fit = placement_for(1280, 720, Framing(mode="fit"))
    assert fit.blur and fit.h == 1320 and 0 <= fit.y <= CANVAS_H - fit.h  # short axis stays inside
    assert fit.x <= 0 and fit.x + fit.w >= CANVAS_W
    contain = placement_for(1280, 720, Framing(mode="contain"))
    assert contain.blur and (contain.w, contain.h) == (1080, 608) and (contain.x, contain.y) == (0, 326)
    assert "gblur" in place_filter(fit) and "gblur" not in place_filter(placement_for(1280, 720))


def test_safe_areas_match_the_spec():
    assert (SAFE.x, SAFE.y, SAFE.right, SAFE.bottom) == (60, 180, 900, 1500)
    assert (FACE_SAFE.x, FACE_SAFE.y, FACE_SAFE.right, FACE_SAFE.bottom) == (100, 260, 880, 800)


# ---- schedule: the prototype's frame scores ----

def test_single_claim_runs_the_finding_after_the_speech_then_the_final_card():
    tl = build_timeline(single_claim())
    beat, final = tl.beats
    assert (beat.v, beat.d, beat.end) == (606, 654, 744) and beat.tail and not beat.final
    assert beat.d - beat.v == VERDICT_TO_FACT_SINGLE
    assert final.final and (final.v, final.end) == (744, 744 + FINAL_FRAMES) and tl.end_card == (744, 834)
    # The source runs out at 750: the rest of the final card holds the last frame, in silence.
    (hold,) = tl.timemap.inserts
    assert (hold.at, hold.still, hold.frames) == (750, 749, 84) and tl.total_frames == 834
    assert tl.opening["large"] and tl.opening["end"] == OPEN_FRAMES and tl.opening["style"] == "claim"
    quote = [p for p in tl.captions if p.start >= 525]
    assert [[w.text for w in p.words] for p in quote] == [["En", "junio"], ["entregamos"], ["800", "casas."]]
    assert [p.start for p in quote] == [525, 546, 569]
    assert quote[-1].end == 606  # the last caption stays through V - 1
    assert [w.hl for w in quote[0].words] == [525, 535] and [w.hl for w in quote[-1].words] == [569, 586]
    assert tl.cards[0]["pair"] == {"unit": "CASAS", "said": "800", "data": "320"}
    assert tl.cards[0]["credit"] == "Fuente: Registro de Obras · junio 2026"


def test_three_claims_keep_their_gaps_and_the_last_opens_the_tail():
    tl = build_timeline(three_claims())
    assert [(b.v, b.d) for b in tl.beats[:3]] == [(132, 174), (363, 405), (594, 636)]
    assert all(b.d - b.v == VERDICT_TO_FACT for b in tl.beats[:3])
    # Evidence stays until the 70 ms handle before the next excerpt (the prototype cuts at 276 and 507).
    assert [b.end for b in tl.beats[:3]] == [273, 504, 726]
    assert tl.beats[2].tail and tl.beats[3].final and tl.end_card == (726, 816)
    assert [c.frame for c in tl.cues] == [5, 136, 136, 179, 367, 367, 410, 598, 598, 641]
    assert tl.cards[0]["pair"] is None and tl.cards[0]["fact"] == ["Se entregaron", "320 casas."]
    assert tl.cards[1]["word"] == ["VERDADERO"] and tl.cards[2]["word"] == ["ENGAÑOSO"]


def test_no_caption_or_hook_inside_a_beat_and_random_access_on_both_sides_of_every_cut():
    for data in (single_claim(), three_claims()):
        tl = build_timeline(data)
        for beat in tl.beats:
            for page in tl.captions:
                assert page.end <= beat.v or page.start >= beat.end
            assert tl.hook["end"] <= beat.v
        frames = sorted({f for b in tl.beats for f in (b.v - 1, b.v, b.d - 1, b.d, b.end - 1, b.end) if 0 <= f < tl.total_frames})
        again = build_timeline(data)
        assert [tl.timemap.source_frame(f) for f in reversed(frames)] == [again.timemap.source_frame(f) for f in reversed(frames)]


def test_a_short_gap_never_freezes_longer_than_the_cap_and_defers_the_finding():
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100),
             speech("t2", [(124, "Y"), (130, "además"), (160, "más.")], 190, speaker="speaker_0")]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=300))
    beat, final = tl.beats
    assert beat.tail and beat.delayed and beat.v == 300 and final.final
    # No mid-video still: the only insert is the hold after the source runs out.
    assert [i.at for i in tl.timemap.inserts] == [300]
    assert tl.pacing.stills == 0 and tl.pacing.deferred == ["c1"]
    later = next(p for p in tl.captions if p.words[0].text == "Y")
    assert later.start == 124  # nothing moved


def test_a_gap_that_fits_with_a_short_still_takes_it():
    length = VERDICT_TO_FACT_SINGLE + 90
    gap_end = 104 + length - 10  # the beat needs a still of about 10 frames
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100),
             speech("t2", [(gap_end + 3, "Sigo"), (gap_end + 20, "con")], gap_end + 40)]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=gap_end + 200))
    beat, final = tl.beats
    assert not beat.tail and beat.v == 104 and final.final and final.v == beat.end
    (still,) = tl.timemap.inserts
    assert (still.at, still.still) == (104, 103) and 0 < still.frames <= round(0.9 * 30)
    assert tl.total_frames == beat.end + FINAL_FRAMES  # the speech after the finding never resumes


def test_speech_through_the_boundary_moves_the_finding_to_the_tail_with_its_excerpt():
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100),
             speech("t2", [(101, "No,"), (120, "eso"), (140, "no")], 160, speaker="speaker_0"),
             speech("t3", [(260, "Sigo.")], 280)]
    data = cards_file([card("c1", 30, 100, excerpt="800 casas en junio", topic="Casas entregadas")], turns, frames=400)
    tl = build_timeline(data)
    beat = tl.beats[0]
    assert beat.delayed and beat.tail
    assert tl.cards[0]["subject"] == "800 casas en junio"
    assert any(p.words[0].text == "No," and p.end <= beat.v for p in tl.captions)  # nothing said is hidden


def test_delayed_finding_without_an_excerpt_warns():
    turns = [speech("t1", [(30, "Entregamos")], 100), speech("t2", [(250, "Sumamos")], 300),
             speech("t3", [(301, "No")], 360, speaker="speaker_0"), speech("t4", [(400, "Sigo")], 420)]
    second = card("c2", 250, 300, verdict="supported", explanation="Se sumaron.")
    tl = build_timeline(cards_file([card("c1", 30, 100), second], turns, frames=600))
    assert tl.beats[1].id == "c2" and tl.beats[1].delayed and tl.beats[1].tail
    assert any(w.startswith("c2 ") and "excerpt" in w for w in tl.warnings)


def test_speech_after_the_finding_is_left_out_and_the_video_ends_on_the_final_card():
    turns = [speech("t1", [(30, "Entregamos")], 100), speech("t2", [(400, "Gracias"), (420, "a")], 450)]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=500))
    first, final = tl.beats
    assert not first.tail and first.v == 104 and final.final
    assert final.end == tl.total_frames and tl.end_card == (final.v, final.end)
    assert tl.total_frames < 400  # the later speech never plays
    assert not any(c.frame >= final.v for c in tl.cues)  # the final card adds no new cue


def test_freeze_false_never_inserts_a_mid_video_still():
    turns = [speech("t1", [(30, "Entregamos")], 100), speech("t2", [(130, "Otra"), (150, "cosa.")], 170)]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=600, editorial={"freeze": False}))
    assert all(i.at >= 600 for i in tl.timemap.inserts)
    assert tl.beats[0].delayed


def test_opening_is_the_attributed_claim_and_stays_a_bar_when_the_large_opening_is_off():
    turns = [speech("t1", [(3, "Entregamos"), (30, "800"), (50, "casas.")], 80)]
    tl = build_timeline(cards_file([card("c1", 3, 80)], turns, frames=400))
    assert tl.opening["style"] == "claim" and tl.opening["large"] and tl.opening["end"] == OPEN_FRAMES
    assert not any(c.kind == "hook" for c in tl.cues)
    off = build_timeline(cards_file([card("c1", 60, 100)], [speech("t1", [(60, "Entregamos")], 100)],
                                    editorial={"hook": False}))
    assert off.opening["large"] is False and off.opening["end"] == 0  # the claim bar still shows


def test_no_opening_and_no_beats_without_cards():
    empty = build_timeline(cards_file([], [speech("t1", [(60, "Entregamos")], 100)]))
    assert empty.opening is None and empty.beats == [] and empty.end_card is None


# ---- captions ----

def test_pages_are_one_to_three_words_and_keep_quantities():
    texts = "dijo que entregamos 800 viviendas nuevas en total".split()
    pages = [" ".join(texts[i] for i in page) for page in group_words(texts, [False] * len(texts))]
    assert any("800 viviendas" in page for page in pages)
    assert all(len(page.split()) <= 3 for page in pages)
    assert all(len(page) <= 15 or "800" in page for page in pages)
    texts = "la inflación interanual está en el dos por ciento, la más baja".split()
    pages = [[texts[i] for i in page] for page in group_words(texts, [False] * len(texts))]
    assert ["dos", "por", "ciento,"] in pages
    texts = "subió un 10 % el precio de la nafta".split()
    pages = [[texts[i] for i in page] for page in group_words(texts, [False] * len(texts))]
    assert ["un", "10", "%"] in pages and not any(page[-1] in {"la", "de", "el"} for page in pages[:-1])
    texts = "dijo que dimos todo".split()
    assert group_words(texts, [False, False, True, False]) == [[0, 1], [2, 3]]  # a pause breaks the page


def test_highlight_changes_at_most_three_times_a_second():
    words = [(100 + 6 * i, f"w{i}") for i in range(12)]
    tl = build_timeline(cards_file([], [speech("t1", words, 200)], frames=300))
    pages = tl.captions
    turns = {p.start for p in pages}  # a new page is unavoidable: it follows speech
    onsets = sorted({w.hl for p in pages for w in p.words} | turns)
    pulses = [o for o in onsets if o not in turns]
    assert pulses  # some words still pulse
    for pulse in pulses:  # a pulse never makes a fourth change within a second
        assert len([o for o in onsets if pulse - 30 < o <= pulse]) <= 3
    assert all(b.hl - a.hl >= 5 for p in pages for a, b in zip(p.words, p.words[1:]) if b.hl != a.hl)


# ---- scene data, labels and gates ----

def test_verdict_words_labels_and_shapes():
    turns = [speech("t1", [(30, "a")], 100), speech("t2", [(300, "b")], 330), speech("t3", [(600, "c")], 630)]
    cards = [card("c1", 30, 100, verdict="uncertain"), card("c2", 300, 330, verdict="misleading", label="exagerado"),
             card("c3", 600, 630, verdict="supported")]
    tl = build_timeline(cards_file(cards, turns, frames=900))
    assert [c["word"] for c in tl.cards] == [["NO SE PUEDE", "SABER"], ["EXAGERADO"], ["VERDADERO"]]
    assert [c["shape"] for c in tl.cards] == [3, 1, 2]  # EXAGERADO keeps the misleading triangle


def test_unsourced_cards_are_refused_for_a_final_render_but_drafted():
    data = cards_file([card("c1", 30, 100, sources=[])], [speech("t1", [(30, "a")], 100)])
    with pytest.raises(RenderRefused, match="without a source"):
        check_ready(data, draft=False)
    check_ready(data, draft=True)
    assert build_timeline(data, draft=True).cards[0]["credit"] is None  # the scene shows "Falta la fuente"


@pytest.mark.parametrize("style", STYLES)
def test_styles_reach_the_scene(style):
    tl = build_timeline(single_claim(), style=style)
    assert tl.to_scene()["style"] == STYLES.index(style)


def test_unknown_style_is_refused():
    with pytest.raises(ValueError):
        build_timeline(single_claim(), style="neón")


def test_low_motion_keeps_beats_stills_and_captions():
    assert build_timeline(single_claim(), low_motion=True).beats == build_timeline(single_claim()).beats


# ---- ffmpeg graphs ----

def _with_still():
    """One finding in a gap ten frames too short: a 10-frame still, then the final card."""

    gap_end = 104 + VERDICT_TO_FACT_SINGLE + 90 - 10
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100),
             speech("t2", [(gap_end + 3, "Y")], gap_end + 20)]
    return build_timeline(cards_file([card("c1", 30, 100)], turns, frames=300))


def test_video_graph_cuts_the_time_map_into_segments():
    tl = _with_still()
    graph = ";".join(video_graph(tl))
    still = tl.timemap.inserts[0]
    assert "scale=3414:1920:flags=lanczos,setsar=1,crop=1080:1920:1206:0" in graph
    assert f"trim=start_frame=0:end_frame={still.at}" in graph
    assert f"trim=start_frame={still.still}:end_frame={still.still + 1},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop={still.frames - 1}" in graph
    assert f"concat=n={len(tl.timemap.segments())}:v=1:a=0" in graph and f"trim=end_frame={tl.total_frames}[canvas]" in graph


def test_audio_graph_keeps_sync_with_silence_under_each_still():
    tl = _with_still()
    media = MediaInfo(width=1280, height=720, duration_ms=10000, fps=30, has_audio=True)
    graph = ";".join(audio_graph(tl, media, -3.5, "2:a", None))
    still = tl.timemap.inserts[0]
    run = tl.timemap.segments()[2]  # the run between the still and the final card's hold
    assert f"atrim=start_sample=0:end_sample={still.at * 1600}" in graph
    assert f"anullsrc=r=48000:cl=stereo,atrim=end_sample={still.frames * 1600}" in graph
    assert f"atrim=start_sample={still.at * 1600}:end_sample={(run.source + run.frames) * 1600}" in graph
    assert run.source == still.at and tl.timemap.inserts[-1].at == 300  # the hold after the source ends
    assert f"apad=whole_len={still.at * 1600},afade=t=out" in graph  # every run padded to its exact length
    assert "afade=t=in:d=0.003" in graph
    assert f"apad=whole_len={tl.total_frames * 1600}[speech]" in graph
    assert "volume=-3.50dB" in graph and "amix=inputs=2:normalize=0" in graph


def test_audio_graph_starts_at_the_in_point_and_mutes_after_the_out_point():
    tl = _with_still()
    tl.offset, tl.speech_end = 45, 120
    media = MediaInfo(width=1280, height=720, duration_ms=10000, fps=30, has_audio=True)
    graph = ";".join(audio_graph(tl, media, 0.0, None, None))
    assert f"atrim=start_sample={45 * 1600},asetpts=PTS-STARTPTS" in graph
    assert "afade=t=out:st=3.8800:d=0.12" in graph  # 120 frames = 4.0 s, faded over the last 0.12 s


def test_link_sequence_repeats_the_last_capture(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    for index in (0, 3):
        (frames / f"f{index:06d}.png").write_bytes(b"png")
    pattern = link_sequence([0, 3], 6, frames, tmp_path / "seq")
    links = sorted((tmp_path / "seq").iterdir())
    assert pattern.endswith("s%06d.png") and len(links) == 6
    assert [link.resolve().name for link in links] == ["f000000.png"] * 3 + ["f000003.png"] * 3


def test_timemap_drives_every_clock():
    tl = _with_still()
    assert isinstance(tl.timemap, TimeMap) and tl.total_frames == tl.timemap.output_frames
    assert tl.beats[0].v == tl.timemap.insert_start(0) and AIR_FRAMES == 4


def _have_chrome() -> bool:
    from factclip.chrome import ChromeError, find_chrome

    try:
        find_chrome()
    except ChromeError:
        return False
    return True


@pytest.mark.skipif(not _have_chrome(), reason="needs Chrome")
def test_scene_frames_are_pure_functions_of_the_frame_index(tmp_path):
    import json

    from factclip.chrome import Chrome
    from factclip.render import scene_path

    tl = build_timeline(single_claim(), draft=True)
    scene = json.dumps(tl.to_scene(), ensure_ascii=False)
    probes = [30, 560, 606, 612, 654, 700]
    shots = {}
    with Chrome(CANVAS_W, CANVAS_H) as chrome:
        chrome.open(scene_path())
        chrome.evaluate(f"window.__scene.init({scene})")
        for order, frames in (("fwd", probes), ("rev", list(reversed(probes)))):
            for frame in frames:
                chrome.evaluate(f"window.__scene.render({frame})")
                path = tmp_path / f"{order}-{frame}.png"
                chrome.screenshot(path)
                shots[(order, frame)] = path.read_bytes()
    for frame in probes:
        assert shots[("fwd", frame)] == shots[("rev", frame)], frame
    assert len({shots[("fwd", f)] for f in probes}) == len(probes)  # every beat looks different
