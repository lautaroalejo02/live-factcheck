"""Make the cut-to-the-claim sample: one fictional claim inside a longer recording.

The clip starts mid-sentence ("…el trabajo."), then a fictional minister makes one
claim in three clauses, then starts a new sentence that the clip cuts off
("El análisis es muy simple: cuando"). Analyze should propose a cut that drops
both ends. macOS `say` speaks each clause on its own, so every clause's start and
end are exact; words are spread inside each clause. The picture is the neutral
stand-in from `make_speaker.py` with a fake broadcaster badge in the top-right
corner, to exercise the corner-logo warning.

Writes into OUT (default clip/samples/out-claim/):
  claim-horizontal.mp4  1280x720, badge in the top-right corner
  claim-vertical.mp4    720x1280
  transcript.json       turns with words and `gold` answers, for `--providers mock`
  voice.m4a             a stand-in narration (a `say` voice) to try `render --voice`

Usage: python clip/samples/make_claim_sample.py [OUT]
Then:  python clip/samples/fill_review.py OUT/claim-horizontal-factclip/cards.json --claim

Everything here is invented: the person, the claim and the figures. It is not a
real statement or an official figure.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from make_speaker import render as render_speaker  # noqa: E402

from factclip.transcript import spread_words  # noqa: E402

VOICE = "Paulina"
NARRATOR = "Mónica"
SPEAKER = "speaker_1"

EPH = {"title": "INDEC, Encuesta Permanente de Hogares", "url": "https://www.indec.gob.ar/indec/web/Nivel4-Tema-4-31-58"}
CHEQUEADO = {"title": "Chequeado", "url": "https://chequeado.com/el-explicador/"}

CLAIM = ("Pese a lo que dicen los críticos, durante nuestra gestión no solo que no aumentó el desempleo, "
         "sino que además aumentó la cantidad de personas que buscan trabajo.")

# (text, pause after in seconds). The first turn is the tail of a sentence cut by the clip.
STRAY = [("el trabajo.", 0.85)]
CLAUSES = [
    ("Pese a lo que dicen los críticos,", 0.28),
    ("durante nuestra gestión no solo que no aumentó el desempleo,", 0.30),
    ("sino que además aumentó la cantidad de personas que buscan trabajo.", 0.90),
]
FRAGMENT = [("El análisis es muy simple: cuando", 0.0)]
TAIL_S = 0.35

GOLD = {
    "contains_verifiable_claim": True,
    "numerical_or_temporal": True,
    "factcheck": {
        "standalone_claim": "Durante la gestión de la ministra no aumentó el desempleo.",
        "fast_verdict": "supported",
        "fast_confidence": 0.6,
        "fast_explanation": "Una etiqueta rápida lo tomó como respaldo.",
        "escalated_verdict": "refuted",
        "escalated_confidence": 0.9,
        "escalated_explanation": ("Según la EPH del INDEC, la desocupación pasó de 5,7 % en el tercer trimestre de 2023 "
                                  "a 6,6 % en el tercer trimestre de 2025. Ejemplo ficticio."),
        "sources": [EPH, CHEQUEADO],
    },
}

NARRATION = ("Pérez dijo que no aumentó el desempleo. Eso es falso. Según el INDEC, el desempleo pasó de cinco coma "
             "siete por ciento a seis coma seis por ciento.")


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def duration(path: Path) -> float:
    return float(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)).strip())


def spoken(text: str, voice: str, work: Path, name: str) -> Path:
    aiff = work / f"{name}.aiff"
    run("say", "-v", voice, "-o", str(aiff), text)
    wav = work / f"{name}.wav"
    run("ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-af",
        "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse",
        "-ar", "48000", "-ac", "1", str(wav))
    return wav


def silence(seconds: float, work: Path, name: str) -> Path:
    path = work / f"{name}.wav"
    run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-t", f"{seconds:.3f}", "-i", "anullsrc=r=48000:cl=mono", str(path))
    return path


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("out-claim")
    out.mkdir(parents=True, exist_ok=True)
    for tool in ("say", "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"{tool} is required", file=sys.stderr)
            return 1
    with tempfile.TemporaryDirectory(prefix="factclip-claim-") as tmp:
        work = Path(tmp)
        pieces: list[Path] = []
        cursor = 0.0
        groups: dict[str, list[dict]] = {"t1": [], "t2": [], "t3": []}
        for uid, lines in (("t1", STRAY), ("t2", CLAUSES), ("t3", FRAGMENT)):
            for index, (text, pause) in enumerate(lines):
                wav = spoken(text, VOICE, work, f"{uid}-{index}")
                length = duration(wav)
                start, end = round(cursor * 1000), round((cursor + length) * 1000)
                groups[uid] += [w.model_dump() for w in spread_words(text, start, end, SPEAKER)]
                pieces.append(wav)
                cursor += length
                if pause:
                    pieces.append(silence(pause, work, f"{uid}-{index}-gap"))
                    cursor += pause
        pieces.append(silence(TAIL_S, work, "tail"))
        listing = work / "audio.txt"
        listing.write_text("".join(f"file '{piece}'\n" for piece in pieces), encoding="utf-8")
        speech = work / "speech.wav"
        run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "pcm_s16le", str(speech))
        audio = work / "speech.m4a"
        run("ffmpeg", "-y", "-v", "error", "-i", str(speech), "-c:a", "aac", "-b:a", "160k", str(audio))
        total = duration(speech)
        turns = []
        for uid, words in groups.items():
            turn = {"utterance_id": uid, "speaker_id": SPEAKER, "start_ms": words[0]["start_ms"],
                    "end_ms": words[-1]["end_ms"], "text": " ".join(w["text"] for w in words), "words": words}
            if uid == "t2":
                turn["gold"] = GOLD
            turns.append(turn)
        talk = [[t["start_ms"] / 1000, t["end_ms"] / 1000] for t in turns]
        frames = round(total * 30)
        for name, size, eyes in (("horizontal", (1280, 720), (640, 207)), ("vertical", (720, 1280), (360, 380))):
            plain = render_speaker(work, name, size, eyes, audio, talk, frames)
            target = out / f"claim-{name}.mp4"
            if name == "horizontal":
                # A fake broadcaster badge: static, high contrast, in the top-right corner.
                badge = ("drawbox=x=1090:y=28:w=160:h=62:color=white@0.95:t=fill,"
                         "drawbox=x=1100:y=38:w=40:h=42:color=0xd6252b:t=fill,"
                         "drawbox=x=1150:y=40:w=88:h=10:color=black:t=fill,"
                         "drawbox=x=1150:y=56:w=70:h=8:color=black:t=fill,"
                         "drawbox=x=1150:y=70:w=82:h=8:color=black:t=fill")
                run("ffmpeg", "-y", "-v", "error", "-i", str(plain), "-vf", badge, "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "copy", str(target))
            else:
                shutil.copyfile(plain, target)
        narration = spoken(NARRATION, NARRATOR, work, "narration")
        run("ffmpeg", "-y", "-v", "error", "-i", str(narration), "-c:a", "aac", "-b:a", "128k", str(out / "voice.m4a"))
    transcript = {
        "format": "factclip-transcript@1",
        "language": "es",
        "source": "synthetic sample (macOS say); fictional speaker and claim",
        "speakers": {SPEAKER: "Ana Pérez (ministra ficticia)"},
        "turns": turns,
    }
    (out / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}/claim-horizontal.mp4, claim-vertical.mp4, transcript.json, voice.m4a ({total:.1f}s)")
    for turn in turns:
        print(f"  {turn['start_ms'] / 1000:6.2f}-{turn['end_ms'] / 1000:6.2f}  {turn['text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
