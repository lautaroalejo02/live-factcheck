# factclip: vertical debunk videos from a local clip

An offline tool. Give it a short video you already have on disk (a saved TikTok, Reel, or a cut of a broadcast). It transcribes the clip, runs the same fact-check pipeline as the live backend, and writes `cards.json` for a person to check. After review it renders a 1080x1920 (9:16) mp4 with the original audio in the "En foco" motion design (`design/TIKTOK-MOTION.md`): a hook question, word-by-word captions, a quote panel for each claim, a verdict stamp with a short sound cue and the explanation, a running index of findings, and a recap with the sources. It also writes a cover image.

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

Useful flags: `--providers mock|live|auto`, `--ledger PATH` (keeps the claim cache in a DuckDB file; the default is in memory), `--keep-frames DIR`, `--crf`, `--preset`, and `-o` on every stage. Render and run also take `--style pulso|indice|noche` (series look, default `pulso`), `--no-sfx`, `--no-cover`, `--low-motion` and `--workers N`.

### Try it with no key

```bash
backend/.venv/bin/python clip/samples/make_sample.py      # writes clip/samples/out/
cd clip/samples/out
../../../backend/.venv/bin/python -m factclip run vertical.mp4 --transcript transcript.json --providers mock
../../../backend/.venv/bin/python ../fill_review.py vertical-factclip/cards.json   # topics, figures, series label
../../../backend/.venv/bin/python -m factclip run vertical.mp4 --style indice        # draft again, with the data beat
```

`fill_review.py` plays the reviewer for the sample: it adds a topic to each card, the comparison figures for the inflation card and the `EJEMPLO FICTICIO` label. It does not mark anything reviewed.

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
| `start_ms`, `end_ms` | Move the card. `start_ms` is when the quote appears (later if the previous finding is still being read). The verdict stamps four frames after `end_ms`, once the quote has been on screen at least 1.2 s. At least 400 ms apart, and the card must start inside the video. |
| `quote` | The words shown in quotation marks. Keep them verbatim; review warns when they are not in the transcript. Aim for under 140 characters. |
| `verdict` | `refuted` (Refutado), `misleading` (Engañoso), `supported` (Respaldado), `uncertain` (Incierto). These are the same words as the extension. |
| `explanation` | One or two short sentences, in Rioplatense Spanish. It wraps to at most three lines (two with comparison bars), shrinking down to 36 px; aim for under 130 characters. Each word adds 0.4 s of reading time. |
| `sources[].name` | The name burned into the video. URLs are never shown; the end card shows the name and the bare domain. `url` and `title` are for you. |
| `claim` | The rewritten claim. Shown only as the fallback for an empty `topic`. |
| `topic` | Optional. The short subject (about 3 words, "Inflación interanual") shown in the strip under the speaker after the stamp and in the recap row. Empty uses the shortened claim; review flags it. |
| `compare` | Optional. Reviewed figures for the comparison bars, see below. |
| `speakers` | Display names. An empty name hides the speaker line. A diarization id is never shown. |
| `confidence`, `escalated`, `utterance_id`, `note` | Information from analyze, plus a free note. Render ignores them. |
| `transcript` | Drives the word-by-word captions, with each word's own `start_ms`. Fix a misheard word here (`text` and the word's `text`). |
| `editorial` | Optional clip-level copy and edit choices, see below. |
| `video` | Written by analyze. Render checks that the clip's duration matches, within 0.5 s. |

`factclip review` also lists things to look at: long quotes or explanations, cards without sources, quotes not found in the transcript, overlapping cards, incomplete comparisons, missing topics and hook figures the lead card does not back. It prints the on-screen copy that will render (series label, hook, recap heading, call to action).

### Comparison bars (`compare`, optional)

```json
"compare": {"said": 2, "data": 4.8, "unit": "%", "period": "junio 2026", "source": "INDEC", "data_label": "Serie oficial"}
```

| Field | Meaning |
| --- | --- |
| `said` | The figure in the quote, as a number (`800`, `2`, `4.8`). |
| `data` | What the evidence says, in the same unit, geography, population and period. |
| `unit` | `%`, `viviendas`, `puntos`... Units of up to 3 characters print beside the digits. |
| `period` | Shown after the source: "Fuente · INDEC · junio 2026". |
| `source` | The evidence; it should be one of the card's `sources[].name`. |
| `data_label` | The label of the second bar (default: `source`). Keep it short, about 14 characters. |

Two bars ("Dijo" and the data label) are drawn from the same zero, with the final digits printed at once, only when both figures are present, non-negative, not both zero, and `unit` and `source` are filled. Otherwise the card shows its explanation; review says why. For ranges, different periods or incompatible denominators, leave `compare` out and say it in the explanation. Analyze fills only `said` (and `unit` when it is `%`), and only when the quote has exactly one figure written in digits that is not a year. It never fills `data`: that is read from the evidence by a person.

### On-screen copy (`editorial`, optional)

```json
"editorial": {"series": "", "hook": true, "hook_kicker": "", "hook_question": "", "cta": "", "freeze": true, "punch": true}
```

Empty strings use templates built from the reviewed cards, in Rioplatense Spanish, with no model call:

| Field | Template when empty |
| --- | --- |
| `series` | `EN FOCO`. The label in the top bar. |
| `hook_question` | `¿Posta 800 viviendas?` from the lead card's `compare.said` and `unit`; without figures, `¿Es cierto lo que dijo?`. The first figure in the question gets the highlighted block. Editorial copy, never a quotation. |
| `hook_kicker` | The lead speaker's display name. Add a role or date only if confirmed ("INTENDENTE / 12 JUN 2026"). |
| `cta` | `Seguinos para más chequeos`. |

`hook: false` drops the opening question. `freeze: false` drops the hold at the lead verdict (use it when the boundary falls on a cut, music or a reaction). `punch: false` drops the punch-in on the held frame (use it when the zoom crops context).

## Stage 3: render

### What the video does

Times below are output frames at 30 fps (see `design/TIKTOK-MOTION.md` for the full score).

- **Hook** (frames 0-54): the role line and the hook question with its figure popping in. When speech starts inside these frames, a compact hook sits under the live caption instead, so no opening word is hidden.
- **Captions**: pages of 2-5 words that follow each word's own timestamp. The active word gets a solid highlight and a small pop; earlier words are white, upcoming ones grey. Quantities stay with their unit and a page does not end on "de" or "la".
- **Quote panel**: when a claim starts being said, its quote rises into the evidence panel (numbered, "LO QUE DIJO").
- **Verdict impact**: four frames after the last word and at least 36 frames after the quote appeared, the panel grows and a shape-coded stamp lands (octagon with a cross, half disk, circled check, diamond with a question mark; same shape in the index and the recap). Then the explanation, the comparison bars when reviewed, and the source credit. In the silence after the stamp a topic strip ("01 / Inflación interanual") replaces the caption.
- **Hold**: at the lead verdict only, when it falls in a clean pause, picture and sound freeze for 12 frames (400 ms) and the held frame punches in slightly. Everything after it moves 400 ms later; the audio keeps every original sample in order.
- **Reading time**: each finding stays at least 75 frames after its explanation appears, or 12 frames per word if longer. A later claim's panel waits for it while its speech is captioned; the stamp is never early, only late. After the clip ends the last frame holds until the last finding has been read.
- **Index and progress**: the top bar shows the series label and one numbered slot per finding (pages of four); each slot turns into its verdict shape at the stamp. A thin progress line fills continuously.
- **Recap**: "N chequeos", one row per finding (verdict and topic), the distinct publishers with bare domains, and the call to action, 5 s per page of four findings or three publishers.
- **Disclosure**: "Chequeo automático con revisión humana" on every frame; a draft shows "BORRADOR · SIN REVISIÓN · Chequeo automático" instead, on the cover and the recap too.
- **Sound**: original cues synthesized at render time (filtered noise, sine glides and blips; no samples or music) under the speech: a whoosh at frame 0 and before each stamp, an impact on each stamp (−10 dB from the speech peak during the hold, −16 dB otherwise), two blips as the bars finish, a soft chime with the call to action. Speech is brought to about −16 LUFS and the mix is limited below −1 dBTP. `--no-sfx` keeps only the speech.
- **Cover**: `<output>.cover.png`, 1080x1920: the held frame, the settled hook and the lead stamp.

Layouts. A **vertical source** (aspect up to 0.85) fills the frame and every text sits on a solid surface. **Any other source** is contained, uncropped, in a 16:9 window at y 300-908 with an 8 px seam; the lower field carries captions, panels and the disclosure. Text stays inside x 60-930 and y 170-1540: clear of TikTok, Reels and Shorts' right action column, top tabs and bottom caption area.

Series looks (`--style`): `pulso` (blue, default), `indice` (mint, stamp on the right), `noche` (violet). Color never changes a verdict's meaning. `--low-motion` removes the hold, punch, scale, rotation and slides and uses short dissolves.

### Approach

Python decides everything (`timeline.py`, `timemap.py`); a canvas scene (`factclip/scene/scene.html`, ported from `design/tiktok-motion.html`) draws one frame as a pure function of the frame index. Headless Chrome is driven over the DevTools protocol with the `websockets` package the backend already uses; no Node or Puppeteer.

- **One clock map.** `TimeMap` converts source frames to output frames and back, and knows the hold. Word times, card times and the audio split all go through it once.
- **Only frames that change are captured.** The scene replays every frame into a recording context; frames whose draw list equals the previous one's are not captured. Captures are split across several Chrome processes (`--workers`, default half the cores up to 6).
- **ffmpeg does all the pixels of the source**: fps normalization, the hold (the frame before the boundary cloned 12 times), placement, the punch-in, the held tail, the overlay, and the progress line (drawn per frame with `geq`, so it never forces a capture). Audio: the source is split at the hold sample, 19,200 silent samples are inserted with 3 ms edge fades, and the cue track is mixed without normalization.
- **Deterministic**: no timers, transitions or network in the scene; every value is computed from the frame index.

### Speed

On this Mac (the sample: a 22.7 s clip becomes 32.5 s, 974 frames), render captures 428 frames in about 6.5 s with 6 browsers (22 s with one) and encodes in about 8 s: 14-15 s in all, about twice as fast as real time. The low-motion version captures 132 frames.

## Tests

```bash
cd clip && ../backend/.venv/bin/python -m pytest      # transcript, cards schema, time map, timeline, captions, cues, analyze (mock)
cd backend && .venv/bin/python -m pytest              # includes test_elevenlabs_batch.py
```

No test calls a vendor. The batch Scribe client is tested over `httpx.MockTransport`. The clip tests do not need ffmpeg or Chrome.

## Known limits

- The batch Scribe request follows the API reference as read on 2026-12-21. It has not been run against the live API. The reference gives no list of model ids (its examples use `scribe_v2`) and no maximum duration.
- Turn segmentation and quote timing come from word timestamps. If diarization merges two people, fix `speaker_id` or the times by hand.
- Findings are shown one at a time with a full reading budget. Back-to-back claims push later panels (and the end of the video) later; the captions still follow the speech, so a later panel can appear after its words were said.
- The hold needs a pause of about 4 frames plus 70 ms after the lead quote; otherwise there is none. Render cannot see cuts, music or reaction shots: set `editorial.freeze: false` when the boundary lands on one.
- Render cannot measure the punch-in against the picture: set `editorial.punch: false` when it crops something that matters.
- Text that does not fit after shrinking to the minimum sizes is reported as a render warning; edit the copy. Long topics and source names are squeezed horizontally as a last resort.
- A 4:5 or 3:4 vertical source is cropped at the sides to fill the frame. Other shapes are never cropped.
- Pixel (0, 0), under the platform UI, is left transparent in every overlay frame so Chrome keeps the alpha channel.
- Fonts are the system UI font (SF Pro on macOS). Another OS renders different fonts, and therefore different wrapping.
- Rotation metadata is honored through ffprobe and ffmpeg autorotate. Variable frame rate sources are resampled to 30 fps.
