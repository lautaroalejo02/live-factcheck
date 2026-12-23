"""`factclip run`: analyze, review, then a draft video, with and without --start/--end and --item.

The first test stubs ffmpeg (trim, probe) and render, so it runs anywhere and
checks the run path itself: which video render gets and that the draft is
written. The second one renders for real when ffmpeg and Chrome are installed.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from factclip import cli
from factclip.cards import load_cards
from factclip.media import MediaInfo
from factclip.queue import QueueFile, QueueItem, save_queue

GOLD_CLAIM = {
    "contains_verifiable_claim": True,
    "numerical_or_temporal": True,
    "factcheck": {
        "standalone_claim": "La inflación interanual está en el dos por ciento.",
        "fast_verdict": "refuted",
        "fast_confidence": 0.9,
        "fast_explanation": "rápido",
        "escalated_verdict": "refuted",
        "escalated_confidence": 0.9,
        "escalated_explanation": "La serie oficial marca 4,8 % interanual, no 2 %. Ejemplo ficticio.",
        "sources": [{"title": "INDEC", "url": "https://www.indec.gob.ar/"}],
    },
}


def write_transcript(path: Path, start_ms: int = 500) -> Path:
    data = {
        "format": "factclip-transcript@1",
        "language": "es",
        "source": "test",
        "speakers": {"speaker_1": ""},
        "turns": [
            {"utterance_id": "t1", "speaker_id": "speaker_1", "start_ms": start_ms, "end_ms": start_ms + 2000,
             "text": "La inflación interanual está en el dos por ciento.", "gold": GOLD_CLAIM},
        ],
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def stubbed(monkeypatch, tmp_path):
    """Trim copies the file, probe knows each file's length, render writes a marker file."""

    lengths: dict[str, int] = {}
    rendered: list[Path] = []

    def fake_trim(source, out, start_ms, end_ms):
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, out)
        lengths[str(out.resolve())] = (end_ms or lengths[str(Path(source).resolve())]) - start_ms
        return out

    def fake_probe(path):
        return MediaInfo(width=1280, height=720, duration_ms=lengths[str(Path(path).resolve())], fps=30, has_audio=True)

    def fake_render(video, cards_path, out, **kwargs):
        from factclip.render import RenderStats, check_ready

        cards = load_cards(cards_path)
        check_ready(cards, draft=kwargs["draft"])
        # The same duration check the real render does: the cards must match the video.
        assert abs(fake_probe(video).duration_ms - cards.video.duration_ms) <= 500, f"rendered the wrong video: {video}"
        rendered.append(Path(video))
        out.write_bytes(b"mp4")
        return RenderStats(10, 5, 0.1, 0.1, out)

    monkeypatch.setattr("factclip.reference.trim", fake_trim)
    monkeypatch.setattr("factclip.analyze.probe", fake_probe)
    monkeypatch.setattr("factclip.render.render", fake_render)
    original = tmp_path / "speech.mp4"
    original.write_bytes(b"not really a video")
    lengths[str(original.resolve())] = 60_000
    return original, rendered


def make_queue(tmp_path: Path, clip: Path) -> Path:
    queue = tmp_path / "queue.json"
    item = QueueItem(
        id="chq-1", article_url="https://chequeado.com/x/", article_title="t", statement="La inflación interanual está en el dos por ciento",
        speaker="Ana Pérez", said_on="2026-03-01", rating_label="Falso", rating_verdict="refuted", rating_clean=True,
        clip_path=str(clip),
    )
    save_queue(QueueFile(items=[item]), queue)
    return queue


@pytest.mark.parametrize("trimmed", [False, True])
@pytest.mark.parametrize("with_item", [False, True])
def test_run_writes_the_draft_from_the_video_the_cards_were_made_for(stubbed, tmp_path, trimmed, with_item, capsys):
    original, rendered = stubbed
    transcript = write_transcript(tmp_path / "transcript.json", start_ms=500 if trimmed else 10_500)
    workdir = tmp_path / "work"
    argv = ["run", "--transcript", str(transcript), "--providers", "mock", "--workdir", str(workdir)]
    if with_item:
        argv += ["--queue", str(make_queue(tmp_path, original)), "--item", "chq-1"]
    else:
        argv += [str(original), "--speaker", "Ana Pérez"]
    if trimmed:
        argv += ["--start", "10", "--end", "40"]
    assert cli.main(argv) == 0, capsys.readouterr().err
    draft = workdir / "draft.mp4"
    assert draft.is_file()
    (video,) = rendered
    if trimmed:
        assert video.name == "speech-10s-40s.mp4" and video.parent == workdir.resolve()
    else:
        assert video.resolve() == original.resolve()
    cards = load_cards(workdir / "cards.json")
    assert [card.reviewed for card in cards.cards] == [False]
    assert cards.speakers["speaker_1"] == "Ana Pérez"
    assert cards.editorial.hook_kicker.startswith("Ana Pérez")
    out = capsys.readouterr().out
    assert "structure (output seconds):" in out and "rendering a watermarked DRAFT" in out
    assert "cut (edit `cut`" in out and (workdir / "narration.txt").is_file()

    # Second run: cards.json exists, analyze is skipped, the same clip is rendered again.
    draft.unlink()
    argv_again = [a for a in argv if a not in ("--speaker", "Ana Pérez")]
    assert cli.main(argv_again) == 0
    assert draft.is_file() and rendered[-1] == video


def test_render_reports_a_wrong_video_instead_of_a_traceback(monkeypatch, tmp_path, capsys):
    from factclip.media import MediaError

    def broken(*args, **kwargs):
        raise MediaError("video is 60000 ms long but cards.json was made for 30000 ms; is this the same clip?")

    monkeypatch.setattr("factclip.render.render", broken)
    code = cli.main(["render", str(tmp_path / "v.mp4"), str(tmp_path / "cards.json"), "--draft"])
    assert code == 1
    assert "render failed: video is 60000 ms long" in capsys.readouterr().err


def _have_render_tools() -> bool:
    from factclip.chrome import ChromeError, find_chrome

    try:
        find_chrome()
    except ChromeError:
        return False
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


@pytest.mark.skipif(not _have_render_tools(), reason="needs ffmpeg, ffprobe and Chrome (real render)")
def test_run_with_a_trim_renders_a_real_draft(tmp_path):
    source = tmp_path / "speech.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=6",
         "-f", "lavfi", "-i", "sine=frequency=300:duration=6", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(source)],
        check=True,
    )
    transcript = write_transcript(tmp_path / "transcript.json", start_ms=300)
    workdir = tmp_path / "work"
    code = cli.main([
        "run", str(source), "--transcript", str(transcript), "--providers", "mock", "--workdir", str(workdir),
        "--start", "1", "--end", "4.5", "--workers", "2", "--no-cover", "--preset", "ultrafast",
    ])
    assert code == 0
    draft = workdir / "draft.mp4"
    assert draft.is_file() and draft.stat().st_size > 10_000
    duration = float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(draft)],
        check=True, capture_output=True, text=True,
    ).stdout)
    assert duration > 3.5


def test_run_with_no_card_exits_cleanly_without_a_draft(stubbed, tmp_path, capsys):
    """A transcript where nothing comes out (mock providers, no gold) used to crash in the cover step."""

    original, rendered = stubbed
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps({
        "format": "factclip-transcript@1", "language": "es", "speakers": {"speaker_1": ""},
        "turns": [{"utterance_id": "t1", "speaker_id": "speaker_1", "start_ms": 500, "end_ms": 2500,
                   "text": "Buenas tardes a todos."}],
    }), encoding="utf-8")
    workdir = tmp_path / "work"
    code = cli.main(["run", str(original), "--transcript", str(transcript), "--providers", "mock", "--workdir", str(workdir)])
    assert code == 0
    assert rendered == [] and not (workdir / "draft.mp4").exists() and not (workdir / "final.mp4").exists()
    assert "nothing rendered: no card to show" in capsys.readouterr().out


def test_render_with_no_included_card_is_refused_before_any_work(tmp_path, capsys):
    from factclip.cards import CardsFile
    from factclip.render import NothingToRender, check_ready

    empty = CardsFile.model_validate({"video": {"width": 1280, "height": 720, "duration_ms": 6000}, "cards": [], "transcript": []})
    for draft in (True, False):
        with pytest.raises(NothingToRender, match="no card to show"):
            check_ready(empty, draft=draft)
    cards_path = tmp_path / "cards.json"
    cards_path.write_text(empty.model_dump_json(), encoding="utf-8")
    out = tmp_path / "draft.mp4"
    # Refused before probing the video (there is none here), so no draft and no traceback.
    code = cli.main(["render", str(tmp_path / "missing.mp4"), str(cards_path), "--draft", "-o", str(out)])
    assert code == 3 and not out.exists()
    assert "nothing rendered: no card to show" in capsys.readouterr().err
