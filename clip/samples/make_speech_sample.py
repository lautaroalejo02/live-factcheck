"""Make a synthetic long speech for `factclip scout` and the local transcriber: no download, no key.

macOS `say` speaks a fictional speech by an invented governor, one sentence at a time,
with pauses. Most sentences are filler (greetings, slogans, thanks); a few carry
figures, percentages, dates, comparatives and superlatives, the kind of statement
scout should find. Each sentence's time is measured, so `reference.json` holds the
exact sentence times and the figures each one says, to measure transcription
accuracy and to check scout's suggested windows.

Writes into OUT (default clip/samples/out-speech/):
  speech.mp4      640x360, a still card with the audio
  speech.wav      16 kHz mono, the same audio
  reference.json  {"sentences": [{"index", "start_ms", "end_ms", "text", "figures", "checkable"}]}

Usage: python clip/samples/make_speech_sample.py [OUT] [--voice Paulina]
The speech is invented. It is not a real statement and its figures are not official data.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

GAP_S = 0.7
PARAGRAPH_S = 1.6
LEAD_S = 1.0
TAIL_S = 1.0

# (text, figures as a reader would write them, checkable). A blank text marks a paragraph break.
SPEECH: list[tuple[str, list[str], bool]] = [
    ("Buenas tardes a todos y a todas.", [], False),
    ("Muchas gracias por estar acá, en esta plaza que es de ustedes.", [], False),
    ("Quiero saludar a los intendentes, a los concejales y a cada vecino que vino desde lejos.", [], False),
    ("Es un día muy especial para nuestra provincia.", [], False),
    ("", [], False),
    ("Cuando asumimos, en diciembre de dos mil veintitrés, la inflación anual era del doscientos once por ciento.", ["2023", "211 %"], True),
    ("Hoy la inflación mensual de noviembre fue del dos coma cuatro por ciento.", ["2,4 %"], True),
    ("Eso no es magia, es trabajo.", [], False),
    ("Sabemos que todavía falta mucho, y no vamos a parar.", [], False),
    ("", [], False),
    ("Me acuerdo de cuando era chica y caminaba estas mismas calles con mi abuela.", [], False),
    ("Ella siempre decía que el trabajo dignifica, y tenía razón.", [], False),
    ("", [], False),
    ("Hablemos del empleo.", [], False),
    ("El desempleo en la provincia bajó al cinco coma siete por ciento, el nivel más bajo en diez años.", ["5,7 %", "10 años"], True),
    ("Detrás de cada número hay una familia.", [], False),
    ("Y quiero que lo escuchen bien: nunca antes se crearon tantos puestos de trabajo registrados como este año.", [], True),
    ("Gracias a los trabajadores, gracias a las pymes, gracias a todos los que apuestan por esta tierra.", [], False),
    ("", [], False),
    ("La pobreza pasó del cuarenta y uno al treinta y ocho por ciento en el último semestre.", ["41 %", "38 %"], True),
    ("Todavía es mucho, es una herida abierta.", [], False),
    ("Pero vamos por el camino correcto.", [], False),
    ("Lo digo con humildad y con mucha convicción.", [], False),
    ("No vinimos a administrar la decadencia, vinimos a transformar.", [], False),
    ("", [], False),
    ("Este año inauguramos ciento veinte escuelas, más que en los ocho años anteriores juntos.", ["120", "8 años"], True),
    ("Las escuelas son el futuro, los chicos son el futuro.", [], False),
    ("Y las exportaciones de la provincia alcanzaron un récord histórico de tres mil cuatrocientos millones de dólares.", ["3.400 millones de dólares"], True),
    ("", [], False),
    ("Algunos dicen que no se puede.", [], False),
    ("Yo les digo que sí se puede, y lo estamos demostrando.", [], False),
    ("Si me preguntan qué haría si fuera presidenta, les diría que primero hay que terminar el trabajo acá.", [], False),
    ("", [], False),
    ("El salario real creció un ocho por ciento desde marzo, y la deuda provincial se redujo a la mitad.", ["8 %", "la mitad"], True),
    ("Nadie nos regaló nada.", [], False),
    ("Recibimos una provincia con las cuentas en rojo y hoy tenemos superávit por segundo año consecutivo.", [], True),
    ("", [], False),
    ("Quiero agradecer a mi familia, que me banca todos los días.", [], False),
    ("A mi equipo, que trabaja sin descanso.", [], False),
    ("Y a ustedes, que son la razón de todo esto.", [], False),
    ("Viva la provincia, y muchas gracias.", [], False),
]


def run(*args: str) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout


def duration(path: Path) -> float:
    return float(run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)).strip())


def silence(path: Path, seconds: float) -> Path:
    run("ffmpeg", "-nostdin", "-y", "-v", "error", "-f", "lavfi", "-t", f"{seconds}", "-i", "anullsrc=r=16000:cl=mono", str(path))
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", nargs="?", default=str(Path(__file__).with_name("out-speech")))
    parser.add_argument("--voice", default="Paulina", help="a Spanish `say` voice (default Paulina)")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for tool in ("say", "ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"{tool} is required", file=sys.stderr)
            return 1
    with tempfile.TemporaryDirectory(prefix="factclip-speech-") as tmp:
        work = Path(tmp)
        gap, paragraph = silence(work / "gap.wav", GAP_S), silence(work / "para.wav", PARAGRAPH_S)
        pieces = [silence(work / "lead.wav", LEAD_S)]
        cursor = LEAD_S
        sentences = []
        for index, (text, figures, checkable) in enumerate(SPEECH):
            if not text:
                pieces.append(paragraph)
                cursor += PARAGRAPH_S
                continue
            aiff, wav = work / f"s{index}.aiff", work / f"s{index}.wav"
            run("say", "-v", args.voice, "-o", str(aiff), text)
            run(
                "ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-af",
                "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
                "silenceremove=start_periods=1:start_threshold=-45dB,areverse",
                "-ar", "16000", "-ac", "1", str(wav),
            )
            length = duration(wav)
            sentences.append({
                "index": len(sentences), "start_ms": round(cursor * 1000), "end_ms": round((cursor + length) * 1000),
                "text": text, "figures": figures, "checkable": checkable,
            })
            pieces.extend([wav, gap])
            cursor += length + GAP_S
        pieces.append(silence(work / "tail.wav", TAIL_S))
        listing = work / "audio.txt"
        listing.write_text("".join(f"file '{piece}'\n" for piece in pieces), encoding="utf-8")
        audio = out / "speech.wav"
        run("ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "pcm_s16le", str(audio))
        total = duration(audio)
        # A still card: a long speech does not need moving pictures to test scout or the transcriber.
        run(
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"color=c=0x1d2a3a:size=640x360:rate=10:duration={total:.3f}",
            "-i", str(audio),
            "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage",
            # AAC at 48 kHz: ffmpeg 9.1's aac encoder hung on this 16 kHz file with digital silence.
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-shortest", str(out / "speech.mp4"),
        )
    reference = {
        "source": f"synthetic speech (macOS say, voice {args.voice}); fictional governor, invented figures",
        "duration_ms": round(total * 1000),
        "sentences": sentences,
    }
    (out / "reference.json").write_text(json.dumps(reference, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {out}/speech.mp4, speech.wav, reference.json ({total:.1f} s, {len(sentences)} sentences)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
