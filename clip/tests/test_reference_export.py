"""Linking a Chequeado check to cards, the review flags, and export's text and refusals. No ffmpeg needed."""

import os
import time
from pathlib import Path

import pytest

from factclip.cards import CardsFile, advisories, load_cards, save_cards
from factclip.export import (
    CAPTION_LIMIT,
    ExportRefused,
    caption,
    check_exportable,
    checklist,
    check_render,
    designed_cover,
    encode_command,
    hashtags,
    loudnorm_filter,
    sources_text,
    utf16_len,
)
from factclip.queue import QueueItem
from factclip.reference import attach_reference, overlap, parse_time, trim_command


def cards_file(verdict: str = "refuted", reviewed: bool = True) -> CardsFile:
    return CardsFile.model_validate(
        {
            "video": {"path": "clip.mp4", "width": 720, "height": 1280, "duration_ms": 20000},
            "speakers": {"speaker_0": "", "speaker_1": ""},
            "cards": [
                {"id": "c1", "reviewed": reviewed, "start_ms": 1000, "end_ms": 4000, "speaker_id": "speaker_0",
                 "quote": "El desempleo bajó a la mitad este año.", "verdict": "uncertain",
                 "explanation": "No hay datos para todo el año.", "sources": [{"name": "INDEC", "url": "https://www.indec.gob.ar/x"}]},
                {"id": "c2", "reviewed": reviewed, "start_ms": 6000, "end_ms": 10000, "speaker_id": "speaker_1",
                 "quote": "La exportación de trigo creció cuarenta por ciento en 2026.",
                 "claim": "La exportación de trigo creció 40% en 2026.", "verdict": verdict,
                 "explanation": "Según el INDEC, la suba fue del 12 %.",
                 "sources": [{"name": "INDEC", "url": "https://www.indec.gob.ar/comex", "title": "INDEC, comercio exterior"}]},
            ],
            "transcript": [],
        }
    )


def chequeado_item(**overrides) -> QueueItem:
    data = {
        "id": "chq-900101",
        "article_url": "https://chequeado.com/ultimas-noticias/ana-perez-trigo/",
        "article_title": "Ana Pérez: “La exportación de trigo creció 40% en 2026”",
        "statement": "La exportación de trigo creció 40% en 2026",
        "speaker": "Ana Pérez",
        "rating_label": "Falso",
        "rating_verdict": "refuted",
        "rating_clean": True,
        "topics": ["ana-perez", "exportaciones"],
    }
    return QueueItem.model_validate(data | overrides)


def test_attach_matches_the_statement_and_keeps_the_tool_verdict():
    cards = cards_file(verdict="misleading")
    matched = attach_reference(cards, chequeado_item(), queue_path="/q/queue.json", trim={"start_ms": 5000, "end_ms": 25000})
    assert matched == "c2"
    card = cards.cards[1]
    assert card.verdict == "misleading"  # Chequeado's rating never replaces it
    assert card.external.label == "Falso" and card.external.verdict == "refuted"
    assert card.sources[-1].name == "Chequeado" and card.sources[-1].url.startswith("https://chequeado.com/")
    assert cards.cards[0].external is None
    assert cards.reference.matched_card == "c2" and cards.reference.trim == {"start_ms": 5000, "end_ms": 25000}
    assert cards.speakers["speaker_1"] == "Ana Pérez"
    notes = advisories(cards)
    assert any("DISAGREES with Chequeado" in note for note in notes)


def test_agreement_and_rough_labels():
    cards = cards_file(verdict="refuted")
    attach_reference(cards, chequeado_item())
    assert not any("Chequeado" in note for note in advisories(cards))
    cards = cards_file(verdict="misleading")
    attach_reference(cards, chequeado_item(rating_label="Exagerado", rating_verdict="misleading", rating_clean=False))
    assert any("only roughly matches" in note for note in advisories(cards))
    cards = cards_file()
    attach_reference(cards, chequeado_item(rating_label="Inchequeable", rating_verdict=None, rating_clean=False))
    assert any("compare by hand" in note for note in advisories(cards))


def test_no_match_is_reported_not_forced():
    cards = cards_file()
    matched = attach_reference(cards, chequeado_item(statement="El precio del dólar se triplicó en una semana"))
    assert matched == ""
    assert all(card.external is None for card in cards.cards)
    assert any("no card matches" in note for note in advisories(cards))
    assert cards.warnings


def test_reference_survives_a_save(tmp_path):
    cards = cards_file()
    attach_reference(cards, chequeado_item())
    save_cards(cards, tmp_path / "cards.json")
    again = load_cards(tmp_path / "cards.json")
    assert again.reference.item_id == "chq-900101" and again.cards[1].external.label == "Falso"
    # Files written before this feature still load.
    plain = cards_file()
    save_cards(plain, tmp_path / "plain.json")
    assert "reference" not in (tmp_path / "plain.json").read_text()


def test_overlap_ignores_accents_and_stopwords():
    assert overlap("La exportación de trigo creció", "la EXPORTACION del trigo crecio mucho") == 1.0


@pytest.mark.parametrize("text, ms", [("75", 75000), ("75.5", 75500), ("1:15", 75000), ("0:01:15.25", 75250)])
def test_parse_time(text, ms):
    assert parse_time(text) == ms


@pytest.mark.parametrize("text", ["", "a", "1:2:3:4", "-5"])
def test_parse_time_rejects(text):
    with pytest.raises(ValueError):
        parse_time(text)


def test_trim_command_is_accurate(monkeypatch):
    monkeypatch.setattr("factclip.reference.require", lambda tool: tool)
    command = trim_command(Path("in.mp4"), Path("out.mp4"), 12500, 40000)
    assert command[command.index("-ss") + 1] == "12.500"
    assert command.index("-ss") < command.index("-i")
    assert command[command.index("-t") + 1] == "27.500"
    assert "libx264" in command


# --- export ------------------------------------------------------------------------


def test_caption_is_rioplatense_attributes_chequeado_and_fits():
    cards = cards_file()
    attach_reference(cards, chequeado_item())
    tags = hashtags(cards, ["ana-perez", "exportaciones"])
    text = caption(cards, tags)
    search = "¿Es cierto que la exportación de trigo creció? Qué dijo Pérez y qué dice el INDEC."
    assert text.startswith(search)  # the phrasing a person would type comes first
    order = [search, "Pérez: «La exportación de trigo creció»", "❌ Falso. Según el INDEC", "Chequeado lo calificó como «Falso».",
             "Fuentes: INDEC, Chequeado.", "Cita completa: “La exportación de trigo creció cuarenta por ciento en 2026.”",
             "Basado en un chequeo de Chequeado (chequeado.com).",
             "Chequeo asistido por IA, revisado por una persona. Los links están en el primer comentario."]
    positions = [text.index(part) for part in order]
    assert positions == sorted(positions)
    assert "Chequeo automático" not in text
    assert "http" not in text
    assert text.endswith(" ".join(tags))
    assert utf16_len(text) <= CAPTION_LIMIT


def test_hashtags():
    cards = cards_file()
    attach_reference(cards, chequeado_item())
    tags = hashtags(cards, ["ana-perez", "exportaciones", "falso-en-las-redes"])
    # topic, person, series, country (and one more topic): specific, never #chequeo or #datos
    assert tags[:4] == ["#exportaciones", "#Perez", "#AlDato", "#Argentina"]
    assert 3 <= len(tags) <= 5 and len({tag.lower() for tag in tags}) == len(tags)
    assert "#chequeo" not in tags and "#datos" not in tags
    cards.cards[1].topic = "Exportación de trigo"
    cards.context.country = "Uruguay"
    cards.editorial.series_mark = ""
    assert hashtags(cards, []) == ["#exportaciondetrigo", "#Perez", "#Uruguay"]


def test_caption_shrinks_to_the_limit():
    cards = cards_file()
    for card in cards.cards:
        card.explanation = "Una explicación muy larga. " * 60
        card.quote = "Una cita interminable " * 30
    text = caption(cards, ["#chequeo"], limit=400)
    assert utf16_len(text) <= 400
    assert "Chequeo asistido por IA, revisado por una persona." in text


def test_sources_list_every_url_once():
    cards = cards_file()
    attach_reference(cards, chequeado_item())
    text = sources_text(cards)
    assert text.count("https://") == 3
    assert "https://chequeado.com/ultimas-noticias/ana-perez-trigo/" in text


def test_checklist_flags_disagreement_and_attribution():
    cards = cards_file(verdict="supported")
    attach_reference(cards, chequeado_item())
    text = checklist(cards, caption_len=300, duration_s=30.0, warnings=[])
    assert "[x] Attribution to Chequeado" in text
    assert "the tool says Verdadero, Chequeado says «Falso»" in text
    assert "- [ ] I watched the whole video.mp4" in text


def _files(tmp_path: Path, cards: CardsFile, video_name: str = "final.mp4", video_older: bool = False) -> tuple[Path, Path]:
    cards_path = tmp_path / "cards.json"
    video = tmp_path / video_name
    video.write_bytes(b"")
    save_cards(cards, cards_path)
    if video_older:
        old = time.time() - 60
        os.utime(video, (old, old))
    return cards_path, video


def test_export_refuses_unreviewed_draft_stale_and_empty(tmp_path):
    with pytest.raises(ExportRefused, match="not reviewed"):
        check_exportable(cards_file(reviewed=False), *_files(tmp_path, cards_file(reviewed=False)))
    with pytest.raises(ExportRefused, match="draft"):
        check_exportable(cards_file(), *_files(tmp_path, cards_file(), "draft.mp4"))
    with pytest.raises(ExportRefused, match="changed after"):
        check_exportable(cards_file(), *_files(tmp_path, cards_file(), video_older=True))
    empty = cards_file()
    for card in empty.cards:
        card.include = False
    with pytest.raises(ExportRefused, match="nothing to publish"):
        check_exportable(empty, *_files(tmp_path, empty))
    with pytest.raises(ExportRefused, match="does not exist"):
        check_exportable(cards_file(), tmp_path / "cards.json", tmp_path / "missing.mp4")
    check_exportable(cards_file(), *_files(tmp_path, cards_file()))


def test_encode_settings(monkeypatch):
    monkeypatch.setattr("factclip.export.require", lambda tool: tool)
    command = " ".join(encode_command(Path("in.mp4"), Path("out.mp4"), loudnorm_filter(None)))
    for part in ("-c:v libx264", "-profile:v high", "-pix_fmt yuv420p", "-r 30", "scale=1080:1920", "-c:a aac",
                 "-ar 48000", "-movflags +faststart", "loudnorm=I=-14.0:TP=-1.5"):
        assert part in command
    silent = encode_command(Path("in.mp4"), Path("out.mp4"), None)
    assert "-c:a" not in silent and "0:a:0" not in silent


def test_second_loudnorm_pass_uses_measurements():
    measured = {"input_i": "-23.1", "input_tp": "-4.0", "input_lra": "6.2", "input_thresh": "-33.5", "target_offset": "0.3"}
    text = loudnorm_filter(measured)
    assert "measured_I=-23.1" in text and "linear=true" in text and "offset=0.3" in text


def _probe_as(monkeypatch, duration_ms, size=(1080, 1920)):
    from factclip.media import MediaInfo

    monkeypatch.setattr("factclip.export.probe", lambda path: MediaInfo(size[0], size[1], duration_ms, 30, True))


def test_render_must_match_the_timeline_and_end_on_the_sourced_fact(monkeypatch, tmp_path):
    from factclip.timeline import build_timeline

    cards = cards_file()
    timeline = build_timeline(cards)
    total_ms = round(timeline.total_frames * 1000 / 30)
    _probe_as(monkeypatch, total_ms)
    start_ms, end_ms = check_render(cards, tmp_path / "final.mp4")
    start, end = timeline.end_card
    assert end == timeline.total_frames and end - start >= 90
    assert (start_ms, end_ms) == (round(start * 1000 / 30), total_ms)
    _probe_as(monkeypatch, total_ms - 2000)
    with pytest.raises(ExportRefused, match="render again"):
        check_render(cards, tmp_path / "final.mp4")
    _probe_as(monkeypatch, total_ms, size=(1080, 1080))
    with pytest.raises(ExportRefused, match="not a factclip render"):
        check_render(cards, tmp_path / "final.mp4")


def test_export_uses_the_designed_cover_not_a_fixed_offset(tmp_path):
    cards_path, video = _files(tmp_path, cards_file())
    with pytest.raises(ExportRefused, match="cover.png not found"):
        designed_cover(cards_path, video)
    cover = video.with_suffix(".cover.png")
    cover.write_bytes(b"png")
    assert designed_cover(cards_path, video) == cover
    old = time.time() - 60
    os.utime(cover, (old, old))
    with pytest.raises(ExportRefused, match="older than"):
        designed_cover(cards_path, video)


def test_export_refuses_an_unsourced_card(tmp_path):
    cards = cards_file()
    cards.cards[0].sources = []
    with pytest.raises(ExportRefused, match="without a source"):
        check_exportable(cards, *_files(tmp_path, cards))
