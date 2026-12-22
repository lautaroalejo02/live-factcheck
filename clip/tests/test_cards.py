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
    cards = CardsFile.model_validate(base(include=False))
    assert cards.included() == [] and cards.unreviewed() == []
    check_ready(cards, draft=False)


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
