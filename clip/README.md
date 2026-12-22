# factclip: vertical debunk videos from a local clip

An offline tool. Give it a short video you already have on disk (a saved TikTok, Reel, or a cut of a broadcast). It transcribes the clip, runs the same fact-check pipeline as the live backend, and writes `cards.json` for a person to check. After review it renders a 1080x1920 (9:16) mp4 with the original audio. As each claim is said, its quote appears, then the verdict stamps in with a short explanation and the source names. An end card lists the sources.

The tool takes local files only. It never downloads a video.

Three stages, with files between them:

```
video.mp4 ──analyze──▶ cards.json (+ transcript.json) ──review (a person)──▶ cards.json ──render──▶ final.mp4
```

Only `analyze` calls APIs. `render` never does.

## Install

You need:

- **ffmpeg** and **ffprobe** on `PATH`: `brew install ffmpeg`. Render uses `libx264` and `aac`, which the Homebrew build includes.
- **Google Chrome** in `/Applications` (it runs headless; your profile is not touched). Set `FACTCLIP_CHROME=/path/to/chrome` to use another Chrome or Chromium binary.
- **Python 3.11+** with the backend installed. From the repo root:

```bash
cd backend
uv venv -p 3.12 .venv            # or: python3 -m venv .venv
uv pip install -p .venv/bin/python -e ".[dev]" -e ../clip
```

Node is not needed. The samples script also needs macOS `say`.

Every command below runs as `backend/.venv/bin/python -m factclip ...`. The `factclip` entry point does the same thing after activating the venv.

## Run it

All stages in one command:

```bash
python -m factclip run clip.mp4
```

The first run transcribes the clip and analyzes it into `clip-factclip/cards.json`. It then prints every card and renders `clip-factclip/draft.mp4` with a **BORRADOR · SIN REVISIÓN** watermark. Edit `cards.json`, mark the cards you checked as reviewed, and run the same command again. It reuses your edited `cards.json` and writes `clip-factclip/final.mp4`. Pass `--reanalyze` to start over, which discards your edits.

One stage at a time:

```bash
python -m factclip analyze clip.mp4                        # -> clip-factclip/cards.json, transcript.json
python -m factclip analyze clip.mp4 --transcript t.json    # skip speech-to-text
python -m factclip review clip-factclip/cards.json         # validate and print, changes nothing
python -m factclip review clip-factclip/cards.json --approve   # print, ask, then set reviewed: true
python -m factclip render clip.mp4 clip-factclip/cards.json    # -> final.mp4 (refuses unreviewed cards)
python -m factclip render clip.mp4 clip-factclip/cards.json --draft   # watermarked preview
```

Useful flags: `--providers mock|live|auto`, `--ledger PATH` (keeps the claim cache in a DuckDB file; the default is in memory), `--keep-frames DIR`, `--crf`, `--preset`, and `-o` on every stage.

### Try it with no key

```bash
backend/.venv/bin/python clip/samples/make_sample.py      # writes clip/samples/out/
cd clip/samples/out
../../../backend/.venv/bin/python -m factclip run vertical.mp4 --transcript transcript.json --providers mock
```

The sample is an invented exchange spoken by `say`, in a horizontal (1280x720) and a vertical (720x1280) version. Its frames show a test pattern with a seconds counter and the audio waveform. The transcript has exact turn times and `gold` answers for the mock providers.

## Stage 1: analyze

1. ffmpeg extracts the audio as 16 kHz mono WAV.
2. ElevenLabs batch Scribe transcribes it, with diarization and word timestamps (`backend/src/live_factcheck/providers/elevenlabs_batch.py`). This needs `ELEVENLABS_API_KEY`. The model is `ELEVENLABS_BATCH_MODEL` (default `scribe_v2`) and the language is `ELEVENLABS_LANGUAGE` (default `es`).
3. Words are grouped into turns. A turn breaks on a change of speaker, on a pause of 1.2 s or more, at the end of a sentence once the turn is 8 s long, and in any case at 30 s.
4. The turns go through the backend's replay path (`Pipeline.iter_fixture`): rolling buffer, triage, claim extraction with the verbatim quote guard, claim cache, fact-check, escalation, and contradiction retrieval. Every live card rule therefore applies here too. A fast `supported` verdict is not shown without escalation. Quotes must be verbatim. Irony, jokes, hypotheticals, and quotations pass through the noise gate and produce no card. Confidence floors apply. Only fact-check cards go into `cards.json`. Rhetoric and contradiction cards are not rendered.
5. Each card's time range is narrowed from the whole turn to the words of its quote.

Providers: `--providers auto` (the default) uses the live lanes when `TRIAGE_PROVIDER` is not `mock`. They are configured from the environment and the repo `.env`, the same way as the backend (see `.env.example`; the two-key Perplexity + ElevenLabs setup works). With mock providers, cards come only from `gold` blocks in the transcript.

### Transcript input (`--transcript`)

Three shapes are accepted:

- The format analyze writes (`transcript.json`), which you can also write by hand:

```json
{
  "format": "factclip-transcript@1",
  "language": "es",
  "speakers": {"speaker_1": "Nombre a mostrar"},
  "turns": [
    {"utterance_id": "t1", "speaker_id": "speaker_1", "start_ms": 4559, "end_ms": 9213,
     "text": "La inflación interanual está en el dos por ciento.",
     "words": [{"text": "La", "start_ms": 4559, "end_ms": 4700}]}
  ]
}
```

  `words` is optional. Without it, word times are spread over the turn by word length. A turn may also carry `gold`, the mock answers used by replay fixtures (see `backend/src/live_factcheck/fixtures/sample_debate.json`).
- A flat word list: `{"words": [{"text", "start_ms", "end_ms", "speaker_id"}]}`.
- A raw ElevenLabs batch response, saved as JSON.

## Stage 2: review (`cards.json`)

This is the checkpoint. The video publicly labels a real person's statement, so nothing renders as final until a person has read every card that will appear. Open `cards.json` in any editor, or print it with `factclip review`. Unknown keys are errors, so a typo cannot be silently ignored.

```json
{
  "format": "factclip-cards@1",
  "video": {"path": "clip.mp4", "width": 720, "height": 1280, "duration_ms": 22699},
  "language": "es",
  "generated_at": "2026-12-22T03:11:48+00:00",
  "providers": {"asr": "...", "triage": "decider"},
  "speakers": {"speaker_0": "", "speaker_1": ""},
  "cards": [
    {
      "id": "c1",
      "include": true,
      "reviewed": false,
      "start_ms": 4559,
      "end_ms": 9213,
      "speaker_id": "speaker_1",
      "quote": "La inflación interanual está en el dos por ciento, la más baja de la historia.",
      "claim": "La inflación interanual está en el dos por ciento y es la más baja de la historia.",
      "verdict": "refuted",
      "explanation": "La serie oficial del INDEC no muestra una inflación interanual del 2 %.",
      "sources": [{"name": "INDEC", "url": "https://www.indec.gob.ar/...", "title": "INDEC, IPC"}],
      "confidence": 0.9,
      "escalated": true,
      "utterance_id": "t2",
      "note": ""
    }
  ],
  "transcript": [ ... ],
  "warnings": []
}
```

| Field | Edit it to |
| --- | --- |
| `include` | `false` drops the card from the video. |
| `reviewed` | `true` once you have checked the quote against the audio, the verdict, the explanation, and the sources. Render refuses any included card that is still `false`, unless you pass `--draft`. `review --approve` sets it on every included card, after asking. |
| `start_ms`, `end_ms` | Move the card. `start_ms` is when the quote appears. The verdict stamps after `end_ms`, once the quote has been on screen at least 1.2 s. At least 400 ms apart, and the card must start inside the video. |
| `quote` | The words shown in quotation marks. Keep them verbatim; review warns when they are not in the transcript. Aim for under 140 characters. |
| `verdict` | `refuted` (Refutado), `misleading` (Engañoso), `supported` (Respaldado), `uncertain` (Incierto). These are the same words as the extension. |
| `explanation` | One or two short sentences, in Rioplatense Spanish. Aim for under 160 characters. The type shrinks to fit, but it has to be readable in about three seconds. |
| `sources[].name` | The name burned into the video. URLs are never shown; the end card shows the name and the bare domain. `url` and `title` are for you. |
| `claim` | The rewritten claim. It is shown only in the one-line chip and on the end card. |
| `speakers` | Display names. An empty name hides the speaker line. A diarization id is never shown. |
| `confidence`, `escalated`, `utterance_id`, `note` | Information from analyze, plus a free note. Render ignores them. |
| `transcript` | Drives the live caption. Fix a misheard word here (`text` and the word's `text`). |
| `video` | Written by analyze. Render checks that the clip's duration matches, within 0.5 s. |

`factclip review` also lists things to look at: long quotes or explanations, cards without sources, quotes not found in the transcript, and overlapping cards.

## Stage 3: render

### Layout

- **Horizontal or square source**: the video sits in the upper part at full width (height capped at 700 px), the live caption is under it, and the cards are below that, on the cobalt background.
- **Vertical source** (aspect up to 0.85; 4:5 is cropped at the sides): the video fills the frame. Caption and cards are drawn over it on solid surfaces.
- All text stays inside a safe area: 60 px from the left, 150 px clear of the right action column, 170 px below the top, and 380 px above the bottom caption and music area of TikTok, Reels, and Shorts.
- A small persistent label reads **Chequeo automático · con revisión humana**, or **Chequeo automático** plus **BORRADOR · SIN REVISIÓN** on a draft.
- Card: speaker (if named), the quote, then a shape-coded verdict stamp (circled check, octagonal cross, half disk, diamond question, with the colors from `design/FLOATING.md`), the explanation, and the source names. When the next card arrives, the current one shrinks to a one-line chip. Quote 52 px, explanation 36 px, caption 44 px, sources 30 px on the 1080 px canvas. Long text shrinks to fit.
- After the clip ends, the last frame holds under an end card listing each verdict and every source (4.5 to 8 s), with a short disclosure.

### Approach and why

The overlay is an HTML and CSS scene (`factclip/scene/scene.html`) driven only by a time parameter. Python (`timeline.py`) decides the layout and every card time. Headless Chrome loads the page with a transparent background and captures the overlay PNG for each frame that can change. ffmpeg then scales or crops the source onto the canvas, holds the last frame for the end card, composites the PNGs (an ffconcat list gives each PNG its duration), and keeps the original audio.

- The design is real CSS: the extension's tokens, shapes, and type, with proper text wrapping and fitting. Doing this with ffmpeg `drawtext` would mean hand-wrapping text, and the Homebrew build here does not even include `drawtext`.
- It is deterministic: no CSS transitions, timers, or network. Every style is a pure function of `t`. The video is never played in the browser (browser seeking is not frame-accurate); ffmpeg handles every source pixel.
- It adds few dependencies: no Node, Puppeteer, Playwright, or Remotion. Chrome is driven over the DevTools protocol with the `websockets` package the backend already uses.
- It is fast enough: only frames inside an animation, or at a caption word change, are captured. Every other frame repeats the last capture.

### Speed

On this Mac (sample, 22.7 s clip plus a 6 s end card, 861 frames), render captured 179 frames. Capture took about 10 s for vertical and 16 s for horizontal (60 to 95 ms per frame). Encoding took about 3 s. The whole render takes 14 to 20 s, faster than real time. Speech-to-text and the live lanes add their own API time to analyze.

## Tests

```bash
cd clip && ../backend/.venv/bin/python -m pytest      # transcript, cards schema, timeline, analyze (mock)
cd backend && .venv/bin/python -m pytest              # includes test_elevenlabs_batch.py
```

No test calls a vendor. The batch Scribe client is tested over `httpx.MockTransport`. The clip tests do not need ffmpeg or Chrome.

## Known limits

- The batch Scribe request follows the API reference as read on 2026-12-21. It has not been run against the live API. The reference gives no list of model ids (its examples use `scribe_v2`) and no maximum duration.
- Turn segmentation and quote timing come from word timestamps. If diarization merges two people, fix `speaker_id` or the times by hand.
- Cards are laid out one at a time, with one chip of history. When claims come back to back, the next card waits up to 2.5 s of reading time, but never past the end of its own quote. The earlier card's explanation may then be on screen only briefly; the end card repeats every verdict.
- A 4:5 or 3:4 vertical source is cropped at the sides to fill the frame.
- Fonts are the system UI font (SF Pro on macOS). Another OS renders different fonts, and therefore different wrapping.
- Rotation metadata is honored through ffprobe and ffmpeg autorotate. Variable frame rate sources are resampled to 30 fps.
