import json

import pytest
from pydantic import ValidationError

from factclip.cards import CardsFile, advisories, load_cards, save_cards, source_name
from factclip.render import RenderRefused, check_ready


def base(**card_overrides):
    card = {
        "id": "c1",
        "start_ms": 1000,
        "end_ms": 3000,
        "speaker_id": "speaker_1",
        "quote": "la inflación está en el dos por ciento",
        "verdict": "refuted",
        "explanation": "La serie oficial dice otra cosa.",
        "sources": [{"name": "INDEC", "url": "https://www.indec.gob.ar/x"}],
    }
    card.update(card_overrides)
    return {
        "video": {"width": 1280, "height": 720, "duration_ms": 10000},
        "cards": [card],
        "transcript": [
            {"utterance_id": "t1", "speaker_id": "speaker_1", "start_ms": 900, "end_ms": 3100,
             "text": "Bueno, la inflación está en el dos por ciento."}
        ],
    }


def test_minimal_file_defaults_to_unreviewed():
    cards = CardsFile.model_validate(base())
    assert cards.cards[0].include and not cards.cards[0].reviewed
    assert [c.id for c in cards.unreviewed()] == ["c1"]


@pytest.mark.parametrize(
    "override",
    [
        {"verdict": "false"},
        {"verdcit": "refuted"},
        {"quote": "  "},
        {"explanation": ""},
        {"end_ms": 1100},
        {"start_ms": 20000, "end_ms": 21000},
    ],
)
def test_invalid_cards_fail_loudly(override):
    with pytest.raises(ValidationError):
        CardsFile.model_validate(base(**override))


def test_duplicate_ids_rejected():
    data = base()
    data["cards"].append(dict(data["cards"][0]))
    with pytest.raises(ValidationError):
        CardsFile.model_validate(data)


def test_render_refuses_unreviewed_unless_draft():
    cards = CardsFile.model_validate(base())
    with pytest.raises(RenderRefused):
        check_ready(cards, draft=False)
    check_ready(cards, draft=True)
    cards.cards[0].reviewed = True
    check_ready(cards, draft=False)


def test_dropped_cards_do_not_block_render():
    data = base(reviewed=True)
    data["cards"].append({**data["cards"][0], "id": "c2", "reviewed": False, "include": False})
    cards = CardsFile.model_validate(data)
    assert [c.id for c in cards.included()] == ["c1"] and cards.unreviewed() == []
    check_ready(cards, draft=False)  # the dropped, unreviewed c2 does not need review


def test_all_cards_dropped_means_nothing_to_render():
    from factclip.render import NothingToRender

    cards = CardsFile.model_validate(base(include=False))
    assert cards.included() == [] and cards.unreviewed() == []
    for draft in (False, True):
        with pytest.raises(NothingToRender):
            check_ready(cards, draft=draft)


def test_advisories_flag_long_text_and_paraphrase():
    cards = CardsFile.model_validate(base(explanation="x" * 200, quote="algo que no se dijo así", sources=[]))
    notes = "\n".join(advisories(cards))
    assert "explanation is 200" in notes
    assert "not verbatim" in notes
    assert "no sources" in notes


def test_round_trip_keeps_edits(tmp_path):
    path = tmp_path / "cards.json"
    cards = CardsFile.model_validate(base())
    save_cards(cards, path)
    text = path.read_text(encoding="utf-8")
    assert '{"name": "INDEC"' in text  # small objects stay on one line
    data = json.loads(text)
    data["cards"][0]["verdict"] = "misleading"
    data["cards"][0]["reviewed"] = True
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    again = load_cards(path)
    assert again.cards[0].verdict == "misleading" and again.cards[0].reviewed


@pytest.mark.parametrize(
    ("url", "name"),
    [
        ("https://www.indec.gob.ar/indec/web/x", "INDEC"),
        ("https://sub.bcra.gob.ar/", "BCRA"),
        ("https://www.lanacion.com.ar/politica/nota", "lanacion.com.ar"),
        ("https://indec.gob.ar.evil.test/", "indec.gob.ar.evil.test"),
        ("", "Fuente X"),
    ],
)
def test_source_names(url, name):
    assert source_name(url, "Fuente X") == name


def test_motion_fields_are_optional_and_round_trip(tmp_path):
    old = CardsFile.model_validate(base())  # a file written before these fields existed
    assert old.cards[0].topic == "" and old.cards[0].compare is None
    assert old.editorial.hook and old.editorial.freeze and old.editorial.punch
    data = base(topic="Inflación", compare={"said": 2, "data": 4.8, "unit": "%", "period": "2026", "source": "INDEC"})
    data["editorial"] = {"series": "En foco", "hook_question": "¿Posta 2 %?", "cta": "Seguinos"}
    path = tmp_path / "cards.json"
    save_cards(CardsFile.model_validate(data), path)
    again = load_cards(path)
    assert again.cards[0].compare.data == 4.8 and again.cards[0].compare.drawable()
    assert again.editorial.hook_question == "¿Posta 2 %?"


@pytest.mark.parametrize(
    "override",
    [{"compare": {"said": 2, "dato": 3}}, {"compare": {"said": "dos"}}, {"topik": "x"}],
)
def test_motion_fields_are_strict(override):
    with pytest.raises(ValidationError):
        CardsFile.model_validate(base(**override))


def test_unknown_editorial_key_fails():
    data = base()
    data["editorial"] = {"hook_text": "¿?"}
    with pytest.raises(ValidationError):
        CardsFile.model_validate(data)


@pytest.mark.parametrize(
    ("compare", "reason"),
    [
        ({"said": 2, "unit": "%", "source": "INDEC"}, "both"),
        ({"said": 2, "data": 3, "source": "INDEC"}, "unit"),
        ({"said": 2, "data": 3, "unit": "%"}, "source"),
        ({"said": -2, "data": 3, "unit": "%", "source": "INDEC"}, "negative"),
        ({"said": 0, "data": 0, "unit": "%", "source": "INDEC"}, "zero"),
    ],
)
def test_incomplete_comparisons_fall_back_to_text_with_an_advisory(compare, reason):
    cards = CardsFile.model_validate(base(compare=compare))
    assert not cards.cards[0].compare.drawable()
    assert reason in cards.cards[0].compare.problem()
    assert any("compare" in note for note in advisories(cards))


def test_compare_source_must_be_a_card_source():
    cards = CardsFile.model_validate(base(compare={"said": 2, "data": 3, "unit": "%", "source": "Otra"}))
    assert any("compare.source" in note for note in advisories(cards))


def test_display_label_is_a_small_allowed_list_per_verdict():
    card = CardsFile.model_validate(base(verdict="misleading", label="exagerado")).cards[0]
    assert card.label == "EXAGERADO" and card.word == "EXAGERADO"
    assert CardsFile.model_validate(base(verdict="misleading")).cards[0].word == "ENGAÑOSO"
    for verdict in ("refuted", "supported", "uncertain"):
        with pytest.raises(ValidationError):
            CardsFile.model_validate(base(verdict=verdict, label="EXAGERADO"))
    with pytest.raises(ValidationError):
        CardsFile.model_validate(base(verdict="misleading", label="MENTIRA"))


def test_an_external_rating_is_only_suggested():
    from factclip.cards import label_suggestion

    data = base(verdict="misleading", external={"publisher": "Chequeado", "label": "Exagerado", "verdict": "misleading"})
    card = CardsFile.model_validate(data).cards[0]
    hint = label_suggestion(card)
    assert hint and '"label": "EXAGERADO"' in hint
    assert not card.label and card.word == "ENGAÑOSO"  # never applied by itself
    refuted = CardsFile.model_validate(base(external={"publisher": "Chequeado", "label": "Exagerado"})).cards[0]
    assert label_suggestion(refuted) is None  # not an allowed label for that verdict


def test_unsourced_card_blocks_a_final_render():
    cards = CardsFile.model_validate(base(reviewed=True, sources=[]))
    with pytest.raises(RenderRefused, match="source"):
        check_ready(cards, draft=False)
    check_ready(cards, draft=True)


def test_framing_defaults_and_bounds():
    cards = CardsFile.model_validate(base())
    assert (cards.framing.mode, cards.framing.focus_x, cards.framing.focus_y) == ("fill", 0.5, 0.30)
    with pytest.raises(ValidationError):
        CardsFile.model_validate({**base(), "framing": {"focus_x": 1.5}})
    with pytest.raises(ValidationError):
        CardsFile.model_validate({**base(), "framing": {"mode": "stretch"}})
