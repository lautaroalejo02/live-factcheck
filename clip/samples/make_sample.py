"""Make a synthetic test clip with known timings: no download, no ASR, no key.

macOS `say` speaks a short fictional exchange in Spanish, one sentence at a time.
Each sentence's length is measured, so the transcript written next to the videos
has exact turn times. ffmpeg draws a test pattern (with a running counter) and the
audio waveform, so a frame shows whether speech is happening at that moment.

Writes into OUT (default clip/samples/out/):
  horizontal.mp4  1280x720
  vertical.mp4    720x1280
  transcript.json turns with `gold` answers, for `--providers mock`

Usage: python clip/samples/make_sample.py [OUT]
The dialogue is invented. It is not a real statement or an official figure.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

GAP_S = 0.45
LEAD_S = 0.6
TAIL_S = 1.2

INDEC = {"title": "INDEC, índice de precios al consumidor", "url": "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31"}
EPH = {"title": "INDEC, Encuesta Permanente de Hogares", "url": "https://www.indec.gob.ar/indec/web/Nivel4-Tema-4-46-152"}
SIPA = {"title": "Ministerio de Capital Humano, SIPA", "url": "https://www.argentina.gob.ar/trabajo/estadisticas"}
CHEQUEADO = {"title": "Chequeado", "url": "https://chequeado.com/el-explicador/"}

LINES = [
    {
        "speaker": "speaker_0",
        "voice": "Mónica",
        "text": "Ministro, ¿la inflación interanual está debajo del tres por ciento?",
        "gold": {"is_question": True, "numerical_or_temporal": True},
    },
    {
        "speaker": "speaker_1",
        "voice": "Paulina",
        "text": "La inflación interanual está en el dos por ciento, la más baja de la historia.",
        "gold": {
            "contains_verifiable_claim": True,
            "numerical_or_temporal": True,
            "factcheck": {
                "standalone_claim": "La inflación interanual está en el dos por ciento y es la más baja de la historia.",
                "fast_verdict": "supported",
                "fast_confidence": 0.61,
                "fast_explanation": "Una etiqueta rápida tomó un recorte parecido como respaldo.",
                "escalated_verdict": "refuted",
                "escalated_confidence": 0.9,
                "escalated_explanation": "La serie oficial del INDEC no muestra una inflación interanual del 2 %. Ejemplo ficticio.",
                "sources": [INDEC, CHEQUEADO],
            },
        },
    },
    {
        "speaker": "speaker_1",
        "voice": "Paulina",
        "text": "Además, el año pasado creamos doscientos mil empleos en la industria.",
        "gold": {
            "contains_verifiable_claim": True,
            "numerical_or_temporal": True,
            "factcheck": {
                "standalone_claim": "El año pasado se crearon doscientos mil empleos en la industria.",
                "fast_verdict": "misleading",
                "fast_confidence": 0.7,
                "fast_explanation": "El registro suma empleo de todos los sectores, no solo de la industria.",
                "escalated_verdict": "misleading",
                "escalated_confidence": 0.78,
                "escalated_explanation": "La cifra mezcla todos los sectores: en la industria el aumento fue mucho menor. Ejemplo ficticio.",
                "sources": [SIPA],
            },
        },
    },
    {
        "speaker": "speaker_1",
        "voice": "Paulina",
        "text": "Y la oposición solo quiere volver a emitir a lo loco.",
        "gold": {
            "fallacies": [{"label": "strawman", "confidence": 0.91, "quote": "Y la oposición solo quiere volver a emitir a lo loco."}]
        },
    },
    {
        "speaker": "speaker_1",
        "voice": "Paulina",
        "text": "La pobreza bajó diez puntos desde que asumimos.",
        "gold": {
            "contains_verifiable_claim": True,
            "numerical_or_temporal": True,
            "factcheck": {
                "standalone_claim": "La pobreza bajó diez puntos desde que asumió el gobierno.",
                "fast_verdict": "supported",
                "fast_confidence": 0.66,
                "fast_explanation": "La encuesta de hogares muestra una baja de esa magnitud.",
                "escalated_verdict": "supported",
                "escalated_confidence": 0.8,
                "escalated_explanation": "La Encuesta Permanente de Hogares muestra una baja de unos diez puntos en el período. Ejemplo ficticio.",
                "sources": [EPH],
            },
        },
    },
]


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def duration(path: Path) -> float:
    return float(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)).strip())


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("out")
    out.mkdir(parents=True, exist_ok=True)
    for tool in ("say", "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"{tool} is required", file=sys.stderr)
            return 1
    with tempfile.TemporaryDirectory(prefix="factclip-sample-") as tmp:
        work = Path(tmp)
        pieces: list[Path] = []
        turns = []
        cursor = LEAD_S
        silence = work / "gap.wav"
        run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-t", f"{GAP_S}", "-i", "anullsrc=r=48000:cl=mono", str(silence))
        lead = work / "lead.wav"
        run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-t", f"{LEAD_S}", "-i", "anullsrc=r=48000:cl=mono", str(lead))
        tail = work / "tail.wav"
        run("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-t", f"{TAIL_S}", "-i", "anullsrc=r=48000:cl=mono", str(tail))
        pieces.append(lead)
        for index, line in enumerate(LINES, start=1):
            aiff = work / f"line{index}.aiff"
            run("say", "-v", line["voice"], "-o", str(aiff), line["text"])
            wav = work / f"line{index}.wav"
            # Trim the leading/trailing silence `say` adds so turn times are tight.
            run(
                "ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-af",
                "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse",
                "-ar", "48000", "-ac", "1", str(wav),
            )
            length = duration(wav)
            turns.append(
                {
                    "utterance_id": f"t{index}",
                    "speaker_id": line["speaker"],
                    "start_ms": round(cursor * 1000),
                    "end_ms": round((cursor + length) * 1000),
                    "text": line["text"],
                    "gold": line["gold"],
                }
            )
            pieces.extend([wav, silence])
            cursor += length + GAP_S
        pieces.append(tail)
        listing = work / "audio.txt"
        listing.write_text("".join(f"file '{piece}'\n" for piece in pieces), encoding="utf-8")
        audio = work / "speech.wav"
        run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "pcm_s16le", str(audio))
        total = duration(audio)

        for name, (w, h) in {"horizontal": (1280, 720), "vertical": (720, 1280)}.items():
            wave_h = h // 4
            run(
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", f"testsrc=size={w}x{h}:rate=30:duration={total:.3f}",
                "-i", str(audio),
                "-filter_complex",
                f"[1:a]showwaves=s={w}x{wave_h}:mode=cline:rate=30:colors=white|white,format=rgba,colorchannelmixer=aa=0.9[wave];"
                f"[0:v][wave]overlay=0:{h - wave_h - h // 10}[v]",
                "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(out / f"{name}.mp4"),
            )

    transcript = {
        "format": "factclip-transcript@1",
        "language": "es",
        "source": "synthetic sample (macOS say); fictional dialogue",
        "speakers": {"speaker_0": "Periodista", "speaker_1": "Ministro (ficticio)"},
        "turns": turns,
    }
    (out / "transcript.json").write_text(json.dumps(transcript, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}/horizontal.mp4, vertical.mp4, transcript.json ({total:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
