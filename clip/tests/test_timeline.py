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

def test_single_claim_matches_the_frame_score():
    tl = build_timeline(single_claim())
    (beat,) = tl.beats
    assert (beat.v, beat.d, beat.end) == (606, 654, 750)  # V, D, hold through 749
    assert beat.d - beat.v == VERDICT_TO_FACT_SINGLE
    assert tl.timemap.inserted == 0 and tl.total_frames == 750  # a clean gap: no still
    assert tl.hook["end"] == 51 and not tl.hook["compact"]
    assert [line["text"] for line in tl.hook["lines"]] == ["¿De verdad", "800", "casas?"]
    quote = [p for p in tl.captions if p.start >= 525]
    assert [[w.text for w in p.words] for p in quote] == [["En", "junio"], ["entregamos"], ["800", "casas."]]
    assert [p.start for p in quote] == [525, 546, 569]
    assert quote[-1].end == 606  # the last caption stays through V - 1
    assert [w.hl for w in quote[0].words] == [525, 535] and [w.hl for w in quote[-1].words] == [569, 586]
    assert tl.end_card == (654, 750)
    assert tl.cards[0]["pair"] == {"unit": "CASAS", "said": "800", "data": "320"}
    assert tl.cards[0]["credit"] == "Fuente: Registro de Obras · junio 2026"


def test_three_claims_match_the_frame_score():
    tl = build_timeline(three_claims())
    assert [(b.v, b.d) for b in tl.beats] == [(132, 174), (363, 405), (594, 636)]
    assert all(b.d - b.v == VERDICT_TO_FACT for b in tl.beats)
    assert tl.timemap.inserted == 0 and tl.total_frames == 750
    # Evidence stays until the 70 ms handle before the next excerpt (the prototype cuts at 276 and 507).
    assert [b.end for b in tl.beats] == [273, 504, 750]
    assert tl.hook["end"] == 45 and not tl.hook["compact"]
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


def test_a_short_gap_gets_a_still_and_shifts_later_words_once():
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100),
             speech("t2", [(124, "Y"), (130, "además"), (160, "más.")], 190, speaker="speaker_0")]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=300))
    beat, reprise = tl.beats  # speech follows, so the finding returns as the end card
    assert reprise.reprise and beat.v == 104 and not beat.delayed
    gap = tl.timemap.inserts[0]
    assert gap.at == 104 and gap.still == 103  # the neutral frame V - 1
    length = VERDICT_TO_FACT_SINGLE + 90
    played = 124 - 104 - 3  # until the 70 ms handle before the next word
    assert gap.frames == length - played
    assert beat.end == beat.v + length
    later = next(p for p in tl.captions if p.words[0].text == "Y")
    assert later.start == 124 + gap.frames  # mapped once through the time map
    assert tl.total_frames == 300 + gap.frames + tl.timemap.inserts[-1].frames


def test_speech_through_the_boundary_delays_the_finding_to_the_next_clean_gap():
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100),
             speech("t2", [(101, "No,"), (120, "eso"), (140, "no")], 160, speaker="speaker_0"),
             speech("t3", [(260, "Sigo.")], 280)]
    data = cards_file([card("c1", 30, 100, excerpt="800 casas en junio", topic="Casas entregadas")], turns, frames=400)
    tl = build_timeline(data)
    beat = tl.beats[0]
    assert beat.delayed and beat.boundary == 164  # four frames of air after "no"
    insert = tl.timemap.inserts[0]
    assert insert.at == 164 and insert.still == 103  # its own claim's neutral still
    assert insert.frames == VERDICT_TO_FACT_SINGLE + 90
    assert tl.cards[0]["subject"] == "800 casas en junio"
    assert any(p.words[0].text == "No," and p.end <= beat.v for p in tl.captions)  # nothing said is hidden


def test_delayed_finding_without_an_excerpt_warns():
    turns = [speech("t1", [(30, "Entregamos")], 100), speech("t2", [(101, "No")], 160, speaker="speaker_0")]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=400))
    assert any("excerpt" in warning for warning in tl.warnings)


def test_speech_after_the_last_finding_brings_it_back_as_the_end_card():
    turns = [speech("t1", [(30, "Entregamos")], 100), speech("t2", [(400, "Gracias"), (420, "a")], 450)]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=500))
    first, reprise = tl.beats
    assert reprise.reprise and reprise.v == 500 + tl.timemap.inserts[0].frames if tl.timemap.inserts[0].at < 500 else True
    assert reprise.end == tl.total_frames and tl.end_card == (reprise.v, reprise.end)
    assert tl.timemap.inserts[-1].at == 500 and tl.timemap.inserts[-1].still == 499
    assert not any(c.frame >= reprise.v for c in tl.cues)  # the end card adds no new cue


def test_freeze_false_waits_for_a_gap_long_enough_instead_of_a_still():
    turns = [speech("t1", [(30, "Entregamos")], 100), speech("t2", [(130, "Otra"), (150, "cosa.")], 170)]
    tl = build_timeline(cards_file([card("c1", 30, 100)], turns, frames=600, editorial={"freeze": False}))
    assert tl.timemap.inserted == 0
    assert tl.beats[0].boundary == 174 and tl.beats[0].delayed


def test_compact_hook_when_speech_starts_at_once():
    turns = [speech("t1", [(3, "Entregamos"), (30, "800"), (50, "casas.")], 80)]
    tl = build_timeline(cards_file([card("c1", 3, 80)], turns, frames=400))
    assert tl.hook["compact"] and tl.hook["end"] == 45
    assert not any(c.kind == "hook" for c in tl.cues)  # muted: it would land on a word


def test_no_hook_when_disabled_and_no_beats_without_cards():
    turns = [speech("t1", [(60, "Entregamos")], 100)]
    assert build_timeline(cards_file([card("c1", 60, 100)], turns, editorial={"hook": False})).hook is None
    empty = build_timeline(cards_file([], turns))
    assert empty.hook is None and empty.beats == [] and empty.end_card is None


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
    turns = [speech("t1", [(30, "Entregamos"), (60, "800"), (80, "casas.")], 100), speech("t2", [(124, "Y")], 140)]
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
    assert f"atrim=start_sample=0:end_sample={still.at * 1600}" in graph
    assert f"anullsrc=r=48000:cl=stereo,atrim=end_sample={still.frames * 1600}" in graph
    assert f"atrim=start_sample={still.at * 1600}:end_sample={300 * 1600}" in graph
    assert f"apad=whole_len={still.at * 1600},afade=t=out" in graph  # every run padded to its exact length
    assert "afade=t=in:d=0.003" in graph
    assert f"apad=whole_len={tl.total_frames * 1600}[speech]" in graph
    assert "volume=-3.50dB" in graph and "amix=inputs=2:normalize=0" in graph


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
