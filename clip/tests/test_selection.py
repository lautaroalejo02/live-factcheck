"""Card ranking for a short video, speaker context, and the pacing cap."""

from factclip.cards import Card, CardsFile, ClipContext, ExternalRating
from factclip.queue import QueueItem
from factclip.selection import apply_context, assess, context_from_item, hook_kicker_for, max_cards_for, rank_cards
from factclip.timeline import build_timeline, describe_length
from factclip.transcript import Turn


def card(cid, start, quote, verdict="supported", **extra):
    return Card(id=cid, start_ms=start, end_ms=start + 3000, quote=quote, verdict=verdict,
                explanation=extra.pop("explanation", "Según el INDEC, no."), escalated=extra.pop("escalated", True), **extra)


def cards_file(cards, duration=45000, turns=(), **extra):
    return CardsFile.model_validate(
        {"video": {"width": 1280, "height": 720, "duration_ms": duration},
         "cards": [c.model_dump() for c in cards], "transcript": [t.model_dump() for t in turns], **extra}
    )


# The four cards of the real run, paraphrased: two doctrinal statements rated supported.
REAL_RUN = [
    card("c1", 2000, "abrir la economía permite bienes de mejor calidad a menor precio"),
    card("c2", 9000, "no aumentó el desempleo en nuestro gobierno", verdict="refuted"),
    card("c3", 17000, "la competencia genera más inversión para todos"),
    card("c4", 26000, "la inflación de 2024 fue la más baja en treinta años", verdict="misleading"),
]


def test_doctrinal_statements_are_dropped_with_a_reason_and_kept_in_the_file():
    cards = cards_file(REAL_RUN)
    included = rank_cards(cards)
    assert set(included) == {"c2", "c4"}
    by_id = {c.id: c for c in cards.cards}
    assert len(cards.cards) == 4  # nothing is deleted
    for cid in ("c1", "c3"):
        assert not by_id[cid].include
        assert by_id[cid].selection.startswith("dropped:") and "generic or doctrinal" in by_id[cid].selection
        assert "include: true" in by_id[cid].selection
    assert by_id["c2"].selection.startswith("included: rank")


def test_cap_is_about_three_per_45_seconds_and_configurable():
    assert max_cards_for(45000) == 3 and max_cards_for(22000) == 1 and max_cards_for(30000) == 2
    assert max_cards_for(5000) == 1 and max_cards_for(90000) == 6
    many = [card(f"c{i}", i * 4000, f"la pobreza bajó {10 + i} puntos en 2024", verdict="refuted") for i in range(1, 6)]
    cards = cards_file(many)
    assert len(rank_cards(cards)) == 3
    dropped = [c for c in cards.cards if not c.include]
    assert all("over the limit of 3" in c.selection for c in dropped)
    assert len(rank_cards(cards, max_cards=5)) == 5


def test_specific_non_supported_claims_rank_first_and_a_published_check_wins():
    numerical = assess(card("a", 0, "la inflación de marzo fue de 3,7 %", verdict="refuted"))
    vague = assess(card("b", 0, "la inflación bajó", verdict="refuted"))
    supported = assess(card("c", 0, "la inflación de marzo fue de 3,7 %"))
    assert numerical.score > vague.score and numerical.score > supported.score
    external = card("d", 0, "la inflación bajó", verdict="refuted",
                    external=ExternalRating(label="Falso", verdict="refuted", clean=True))
    assert assess(external).score > numerical.score


def test_an_unescalated_card_is_never_included_by_default():
    cards = cards_file([card("c1", 1000, "el desempleo bajó al 5 % en 2024", verdict="refuted", escalated=False)])
    assert rank_cards(cards) == []
    assert "placeholder" in cards.cards[0].selection


def test_all_generic_cards_still_leave_something_to_show():
    cards = cards_file([REAL_RUN[0], REAL_RUN[2]])
    assert len(rank_cards(cards)) >= 1


def test_speaker_context_names_the_main_speaker_and_builds_the_kicker():
    turns = [Turn(utterance_id="t1", speaker_id="speaker_0", start_ms=0, end_ms=1000, text="hola"),
             Turn(utterance_id="t2", speaker_id="speaker_1", start_ms=1000, end_ms=40000, text="discurso")]
    cards = cards_file([card("c1", 2000, "el desempleo bajó al 5 % en 2024", speaker_id="speaker_1")], turns=turns)
    apply_context(cards, ClipContext(speaker="Ana Pérez", speaker_role="presidenta", date="2025-03-01", event="Cadena nacional"))
    assert cards.speakers == {"speaker_1": "Ana Pérez"}
    assert cards.editorial.hook_kicker == "Ana Pérez, presidenta · Cadena nacional · 1/3/2025"
    assert hook_kicker_for(ClipContext()) == ""
    assert hook_kicker_for(ClipContext(date="marzo de 2025")) == "marzo de 2025"


def test_context_defaults_from_the_queue_item_and_cli_values_win():
    item = QueueItem(id="chq-1", article_url="u", article_title="t", speaker="Ana Pérez", said_on="2025-03-01",
                     context="En la apertura de sesiones")
    ctx = context_from_item(item, speaker=None, role="presidenta", date=None, event=None)
    assert (ctx.speaker, ctx.speaker_role, ctx.date, ctx.event) == ("Ana Pérez", "presidenta", "2025-03-01", "En la apertura de sesiones")
    ctx = context_from_item(item, speaker="Otra Persona", role=None, date="", event=None)
    assert (ctx.speaker, ctx.date) == ("Otra Persona", "")
    assert context_from_item(None, speaker=None, role=None, date=None, event=None) == ClipContext()


# ---- pacing ----

LONG_COPY = " ".join(["palabra"] * 50)


def queued(n=4, duration=45000, **editorial):
    cards = [card(f"c{i}", 30000 + i * 2500, f"la pobreza bajó {i} puntos en 2024", verdict="refuted", explanation=LONG_COPY)
             for i in range(n)]
    return cards_file(cards, duration=duration, editorial=editorial)


def test_long_explanations_no_longer_stretch_the_video_past_the_cap():
    uncapped = build_timeline(queued(max_overrun_s=600))
    capped = build_timeline(queued())
    fps = 30
    assert uncapped.timemap.inserted > 60 * fps  # findings queued after the speech, each 21 s long
    assert capped.timemap.inserted <= 15 * fps
    assert capped.pacing.factor < 1 and not capped.pacing.over_cap
    assert all(b >= 90 for b in capped.pacing.budgets)
    lines = describe_length(capped)
    assert "s clip" in lines[0] and "of stills" in lines[0]
    assert any("cut to" in line and "editorial.max_overrun_s" in line for line in lines)


def test_reading_rule_is_configurable():
    fast = build_timeline(queued(n=1, read_s_per_word=0.1, read_min_s=1.0, max_overrun_s=600))
    slow = build_timeline(queued(n=1, read_s_per_word=0.5, max_overrun_s=600))
    assert fast.pacing.budgets == [round(0.1 * 30 * 50)]
    assert slow.pacing.budgets == [round(0.5 * 30 * 50)]
    assert fast.total_frames < slow.total_frames


def test_floor_wins_over_the_cap_and_says_so():
    tight = build_timeline(queued(n=4, max_overrun_s=0, read_floor_s=2.0))
    assert tight.pacing.over_cap and all(b == 90 for b in tight.pacing.budgets)  # never under 3 s
    assert any("separate reviewed cuts" in line for line in describe_length(tight))
    assert any("separate reviewed cuts" in warning for warning in tight.warnings)


def test_short_copy_keeps_the_default_budget():
    cards = cards_file([card("c1", 2000, "el desempleo bajó al 5 % en 2024", verdict="refuted")], duration=20000)
    timeline = build_timeline(cards)
    assert timeline.pacing.factor == 1.0 and timeline.pacing.budgets == [90]
