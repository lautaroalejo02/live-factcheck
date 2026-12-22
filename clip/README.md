# factclip: vertical debunk videos from a local clip

An offline tool. Give it a short video you already have on disk (a saved TikTok, Reel, or a cut of a broadcast). It transcribes the clip, runs the same fact-check pipeline as the live backend, and writes `cards.json` for a person to check. After review it renders a 1080x1920 (9:16) mp4 with the original audio in the "En foco" motion design (`design/TIKTOK-MOTION.md`): a hook question, word-by-word captions, a quote panel for each claim, a verdict stamp with a short sound cue and the explanation, a running index of findings, and a recap with the sources. It also writes a cover image.

The tool takes local files only. It never downloads a video.

Three stages, with files between them:

```
video.mp4 ──analyze──▶ cards.json (+ transcript.json) ──review (a person)──▶ cards.json ──render──▶ final.mp4
```

Only `analyze` calls APIs. `render` never does. Around it, `discover` builds a queue of candidates from Chequeado's published checks and `export` packages a reviewed render for TikTok, Reels and Shorts (see "Content workflow").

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

Useful flags: `--providers mock|live|auto`, `--ledger PATH` (keeps the claim cache in a DuckDB file; the default is in memory), `--keep-frames DIR`, `--crf`, `--preset`, and `-o` on every stage. Analyze and run also take the speaker context, `--speaker "Nombre"`, `--speaker-role`, `--date` (YYYY-MM-DD; a free-text date is shown but cannot be checked), `--event`, `--country`, `--term-start` and `--context` (see "Speaker context" below), which name the main speaker on the cards, build the hook kicker and tell the checks whose term and which date are meant (with `--item` they default to the queue item's speaker, date and context sentence); `--max-cards N` (findings included by default; about three per 45 s otherwise) and `--min-confidence X` (cards below it are not included by default; 0.75 unless set). Render and run also take `--style pulso|indice|noche` (series look, default `pulso`), `--no-sfx`, `--no-cover`, `--low-motion` and `--workers N`.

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
6. Every verdict is escalated. The live socket escalates only numerical, `supported`, `uncertain` or low-confidence verdicts, to save latency; offline there is no latency budget, so analyze sets `FACTCHECK_ESCALATE_ALL` on its own copy of the settings and every card carries the reasoning model's explanation. A card whose escalation failed keeps the fast lane's placeholder text and is set to `include: false`.
7. Speaker context (`--speaker`, `--speaker-role`, `--date`, `--event`, `--country`, `--term-start`, `--context`): the speaker with the most cards (then the most speech) gets the display name, and `editorial.hook_kicker` becomes "Nombre, cargo · evento · 1/3/2025" from those confirmed values only. The same context also goes to the checks in step 4 (see "Speaker context").
8. Ranking (`factclip/selection.py`). A short video makes one point; generic statements dilute it. A card below the minimum confidence (`--min-confidence`, default 0.75) is dropped first, with "confidence 0.62 is below the 0.75 minimum for video inclusion" in `selection`: a low-confidence verdict is a poor thing to publish as a finding. It does not use up one of the slots. The rest are ordered: matched to a published check first, then non-supported verdicts, then specific claims (a figure, a date or period, a measured quantity); generic or doctrinal statements ("abrir la economía permite bienes de mejor calidad a menor precio") last. Generic cards are dropped when a specific one exists, and only the top `--max-cards` (default about three per 45 s, at least one) stay included. Dropped cards stay in `cards.json` with `include: false` and the reason in `selection`; set `include: true` to bring one back.
9. Video copy (`factclip/videocopy.py`). The fact-check explanation is written for a side panel (220-400 characters with `[2]` markers). One model call per clip, through `CHAT_PROVIDER` with `ESCALATION_MODEL` (else `REWRITE_MODEL`), writes for every card an on-screen `explanation` of at most about 140 characters that states the decisive fact and names the source in words, a 2-4 word `topic`, and `compare` when the evidence text has both figures; and the clip's `hook_question` ("¿No aumentó el desempleo?"). The original goes to `pipeline_explanation`. The model may only rephrase: every figure it writes (digits or Spanish number words, compared by value) must appear in that card's evidence (full explanation, claim, quote, source names and titles), `compare.said` must be in the quote and `compare.data` in the explanation or source titles, and the hook may only use figures the speaker said. Copy that fails a check, a failed call, or no configured chat provider falls back to the original explanation cut at a sentence boundary, without citation markers; `copy_note` says which. With `--providers mock` no chat call is made. Nothing is marked reviewed.
10. Period checks (`factclip/period.py`). analyze keeps the dates of the search results each verdict was judged on (`evidence_dates`) and fills `period_flags` with the reasons a card's period could not be confirmed against the statement date: no recorded or no dated evidence, sources dated after the statement, every dated source older than `--term-start`, a claim or explanation that names a month or quarter that had not ended on the statement date (or a later year), and a claim that still says "esa gestión", "este gobierno", "hoy" or "el año pasado". Flags never change a verdict or `include`. `factclip review` prints them as `PERIOD NOT CONFIRMED` under each included card and again under "check before publishing".

Providers: `--providers auto` (the default) uses the live lanes when `TRIAGE_PROVIDER` is not `mock`. They are configured from the environment and the repo `.env`, the same way as the backend (see `.env.example`; the two-key Perplexity + ElevenLabs setup works). With mock providers, cards come only from `gold` blocks in the transcript.

### Speaker context

Asking "¿aumentó la cantidad de personas que buscan trabajo?" without saying whose term or which year finds whatever matches: on a real clip the claim "Durante la gestión del hablante en Argentina..." retrieved a 2015-2019 report about another government and the card came out `supported` on evidence about the wrong period. The context fixes that at the source:

```bash
python -m factclip analyze clip.mp4 --speaker "Javier Milei" --speaker-role presidente \
  --date 2026-03-01 --event "Apertura de sesiones 2026" --country Argentina --term-start "diciembre de 2023"
```

| Option | What it is | Default |
| --- | --- | --- |
| `--speaker`, `--speaker-role` | Who speaks, as the kicker will show them. | With `--item`: the item's speaker. |
| `--date` | When it was said. Use `YYYY-MM-DD` (also read: `1/3/2026`, `1 de marzo de 2026`). Relative dates are resolved against it and the period checks need it. | With `--item`: the item's `said_on`. |
| `--event` | Where it was said. | With `--item`: the item's context sentence when it is 40 characters or less. |
| `--country` | Where the speaker holds office. | none |
| `--term-start` | When the speaker's term or government began, as you want it written ("diciembre de 2023"). Included as given; never guessed. | none |
| `--context` | A free-text note, sent to the prompts as written. | With `--item`: the item's context sentence when it is longer than 40 characters. |
| `--min-confidence` | Minimum card confidence (0 to 1) to be included by default. | 0.75 |

An option you pass wins over the item's value (an empty string clears it). The context is printed when analyze starts and saved in `cards.json` (`context`).

What it changes, only when something was given:

- Claim extraction resolves "nuestra gestión", "este gobierno", "hoy", "el año pasado" into an explicit subject and date ("Durante la presidencia de Javier Milei, iniciada en diciembre de 2023, ..."). It does not make up a start date: without `--term-start` the claim names the person and role only. The card's `quote` is still the verbatim words.
- The evidence judge and the escalation step receive the statement date and are told that evidence about another period or government supports nothing, that data published after the statement may only be cited as later context with its date, and that a claim whose only evidence is from another period is `uncertain`. Search results dated after the statement are tagged `POSTERIOR A LA DECLARACIÓN` in what the judge reads.
- The on-screen copy step keeps dates in the text and presents later data as later.

Without any of these options analyze behaves as before, and prints a warning that the claims were searched without a period. The live extension is unaffected: it sends no context (`Pipeline(context=...)` is the hook for later; see `ARCHITECTURE.md`).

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
| `explanation` | The on-screen text: one or two short sentences, in Rioplatense Spanish, naming the source. Analyze's video-copy step writes it (see Stage 1). It wraps to at most three lines (two with comparison bars) at the largest size from 47 px down to 36 px that fits above the disclosure; longer text is split into pages, at sentence ends when possible, shown in turn during the reading time, and render warns. Aim for under 140 characters (90 with bars). Each word adds `editorial.read_s_per_word` of reading time. |
| `pipeline_explanation` | The fact-check's full explanation, for you. Render ignores it. |
| `copy_note`, `selection` | How analyze wrote the on-screen copy (model, or template and why) and why it included or dropped the card. Render ignores them. |
| `sources[].name` | The name burned into the video. URLs are never shown; the end card shows the name and the bare domain. `url` and `title` are for you. |
| `claim` | The rewritten claim. Shown only as the fallback for an empty `topic`. |
| `topic` | Optional. The short subject (about 3 words, "Inflación interanual") shown in the strip under the speaker after the stamp and in the recap row. Empty uses the shortened claim; review flags it. |
| `compare` | Optional. Reviewed figures for the comparison bars, see below. |
| `speakers` | Display names. An empty name hides the speaker line. A diarization id is never shown. `--speaker` fills the main speaker's. |
| `context` | `speaker`, `speaker_role`, `date`, `event`, `country`, `term_start`, `note` as given to analyze. Informational; the kicker is already written into `editorial.hook_kicker`. |
| `evidence_dates`, `period_flags` | One date (or `undated`) per search result the verdict was judged on, and why the card's period could not be confirmed against `context.date`. For you; render ignores both. Review prints the flags of every card. |
| `confidence`, `escalated`, `utterance_id`, `note` | Information from analyze, plus a free note. Render ignores them. |
| `transcript` | Drives the word-by-word captions, with each word's own `start_ms`. Fix a misheard word here (`text` and the word's `text`). |
| `editorial` | Optional clip-level copy and edit choices, see below. |
| `video` | Written by analyze. Render checks that the clip's duration matches, within 0.5 s. |

`factclip review` also lists things to look at: long quotes or explanations, cards without sources, quotes not found in the transcript, overlapping cards, incomplete comparisons, missing topics and hook figures the lead card does not back. It prints the on-screen copy that will render (series label, hook, recap heading, call to action), and how long the video will be and why: "34.1 s = 22.7 s clip + 0.4 s freeze + 6.0 s last frame held for reading + 5.0 s recap", each finding's reading time, and whether the cap cut them.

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
"editorial": {"series": "", "hook": true, "hook_kicker": "", "hook_question": "", "cta": "", "freeze": true, "punch": true,
              "read_min_s": 2.5, "read_s_per_word": 0.4, "max_overrun_s": 6.0, "read_floor_s": 1.5}
```

Analyze fills `hook_question` (video copy) and `hook_kicker` (speaker context) when it can; edit or empty them freely.

Empty strings use templates built from the reviewed cards, in Rioplatense Spanish, with no model call:

| Field | Template when empty |
| --- | --- |
| `series` | `EN FOCO`. The label in the top bar. |
| `hook_question` | `¿Posta 800 viviendas?` from the lead card's `compare.said` and `unit`; without figures, `¿Es cierto lo que dijo?`. The first figure in the question gets the highlighted block. Editorial copy, never a quotation. |
| `hook_kicker` | The lead speaker's display name. Add a role or date only if confirmed ("INTENDENTE / 12 JUN 2026"). |
| `cta` | `Seguinos para más chequeos`. |

Pacing: each finding stays up `max(read_min_s, words × read_s_per_word)` after its explanation appears. When the findings would keep the last frame held more than `max_overrun_s` after the clip ends, every reading time is cut by the same factor, never below `read_floor_s`; review says when that happened, and when even the floor leaves the tail over the cap (drop a finding or shorten the copy). The recap's 5 s per page comes after.

`hook: false` drops the opening question. `freeze: false` drops the hold at the lead verdict (use it when the boundary falls on a cut, music or a reaction). `punch: false` drops the punch-in on the held frame (use it when the zoom crops context).

## Stage 3: render

### What the video does

Times below are output frames at 30 fps (see `design/TIKTOK-MOTION.md` for the full score).

- **Hook** (frames 0-54): the role line and the hook question with its figure popping in. When speech starts inside these frames, a compact hook sits under the live caption instead, so no opening word is hidden.
- **Captions**: pages of 2-5 words that follow each word's own timestamp. The active word gets a solid highlight and a small pop; earlier words are white, upcoming ones grey. Quantities stay with their unit and a page does not end on "de" or "la".
- **Quote panel**: when a claim starts being said, its quote rises into the evidence panel (numbered, "LO QUE DIJO").
- **Verdict impact**: four frames after the last word and at least 36 frames after the quote appeared, the panel grows and a shape-coded stamp lands (octagon with a cross, half disk, circled check, diamond with a question mark; same shape in the index and the recap). Then the explanation, the comparison bars when reviewed, and the source credit. In the silence after the stamp a topic strip ("01 / Inflación interanual") replaces the caption.
- **Hold**: at the lead verdict only, when it falls in a clean pause, picture and sound freeze for 12 frames (400 ms) and the held frame punches in slightly. Everything after it moves 400 ms later; the audio keeps every original sample in order.
- **Reading time**: each finding stays at least 75 frames after its explanation appears, or 12 frames per word if longer (`editorial.read_min_s`, `read_s_per_word`). A later claim's panel waits for it while its speech is captioned; the stamp is never early, only late. After the clip ends the last frame holds until the last finding has been read, at most `editorial.max_overrun_s` (6 s): past that, every reading time is shortened by one factor down to `read_floor_s`.
- **Index and progress**: the top bar shows the series label and one numbered slot per finding (pages of four); each slot turns into its verdict shape at the stamp. A thin progress line fills continuously.
- **Recap**: "N chequeos", one row per finding (verdict and topic), the distinct publishers with bare domains, and the call to action, 5 s per page of four findings or three publishers.
- **Disclosure**: "Chequeo automático con revisión humana" on every frame; a draft shows "BORRADOR · SIN REVISIÓN · Chequeo automático" instead, on the cover and the recap too.
- **Sound**: original cues synthesized at render time (filtered noise, sine glides and blips; no samples or music) under the speech: a whoosh at frame 0 and before each stamp, an impact on each stamp (−10 dB from the speech peak during the hold, −16 dB otherwise), two blips as the bars finish, a soft chime with the call to action. Speech is brought to about −16 LUFS and the mix is limited below −1 dBTP. `--no-sfx` keeps only the speech.
- **Cover**: `<output>.cover.png`, 1080x1920: the held frame, the settled hook and the lead stamp.

Layouts. A **vertical source** (aspect up to 0.85) fills the frame and every text sits on a solid surface. **Any other source** is contained, uncropped, in a 16:9 window at y 300-908 with an 8 px seam; the lower field carries captions, panels and the disclosure. Below the disclosure (y 1540-1920) stays empty on purpose: the platforms put the account name, description and music there. Text stays inside x 60-930 and y 170-1540: clear of TikTok, Reels and Shorts' right action column, top tabs and bottom caption area.

Series looks (`--style`): `pulso` (blue, default), `indice` (mint, stamp on the right), `noche` (violet). Color never changes a verdict's meaning. `--low-motion` removes the hold, punch, scale, rotation and slides and uses short dissolves.

### Approach

Python decides everything (`timeline.py`, `timemap.py`); a canvas scene (`factclip/scene/scene.html`, ported from `design/tiktok-motion.html`) draws one frame as a pure function of the frame index. Headless Chrome is driven over the DevTools protocol with the `websockets` package the backend already uses; no Node or Puppeteer.

- **One clock map.** `TimeMap` converts source frames to output frames and back, and knows the hold. Word times, card times and the audio split all go through it once.
- **Only frames that change are captured.** The scene replays every frame into a recording context; frames whose draw list equals the previous one's are not captured. Captures are split across several Chrome processes (`--workers`, default half the cores up to 6).
- **ffmpeg does all the pixels of the source**: fps normalization, the hold (the frame before the boundary cloned 12 times), placement, the punch-in, the held tail, the overlay, and the progress line (drawn per frame with `geq`, so it never forces a capture). Audio: the source is split at the hold sample, 19,200 silent samples are inserted with 3 ms edge fades, and the cue track is mixed without normalization.
- **Deterministic**: no timers, transitions or network in the scene; every value is computed from the frame index.

### Speed

On this Mac (the sample: a 22.7 s clip becomes 32.5 s, 974 frames), render captures 428 frames in about 6.5 s with 6 browsers (22 s with one) and encodes in about 8 s: 14-15 s in all, about twice as fast as real time. The low-motion version captures 132 frames.

## Content workflow: from Chequeado to TikTok

Five commands. The person in the middle does the work only a person should: they find and save the clip, read the cards, and post.

```bash
python -m factclip discover                                   # -> factclip-queue/queue.json + queue.md
# open queue.md, pick an item, find the video (link or one-click search), download it yourself
python -m factclip queue set chq-120910 --clip ~/clips/bianco.mp4 --start 0:42 --end 1:05
python -m factclip run --item chq-120910                      # trims, analyzes, links Chequeado, renders a draft
python -m factclip review ~/clips/bianco-factclip/cards.json --approve   # after reading every card
python -m factclip run --item chq-120910                      # renders final.mp4
python -m factclip export ~/clips/bianco-factclip            # -> exports/chq-120910/ (video, cover, caption, sources, checklist)
python -m factclip queue set chq-120910 --post-url https://www.tiktok.com/@.../video/...   # status: posted
```

The tool never fetches a video file and never requests YouTube, X or TikTok. It has no downloader and must not get one (no yt-dlp or similar). You download the clip, from a source you are allowed to use, and give its local path.

### Chequeado: what we read and under what terms

Checked on 2026-12-21.

- **robots.txt** (`https://chequeado.com/robots.txt`). For generic agents (`User-agent: *`) it allows `/`, `/el-explicador/`, `/verificacionfb/` and `/ultimas-noticias/`. It disallows `/feed/`, any URL with a query string (`/*?*`), `/*.php$`, `/wp-admin/`, `/wp-includes/` and the plugin and theme folders. Named crawlers get crawl delays: Googlebot 5 s, meta-externalagent 10 s, UniversalFeedParser 15 s (and `/feed/` allowed for it), ChatGPT-User 30 s with `/wp-*` disallowed. `/wp-json/` is not disallowed for generic agents.
- **Feeds**: the RSS feed exists (`/feed/`), but robots.txt disallows it for generic agents, so the tool does not read it. The WordPress REST API is public. Checks live in the custom post type `nota` (`/wp-json/wp/v2/nota`, about 13,700 items); `/wp-json/wp/v2/posts` holds only institutional posts. Pagination and filters need a query string, which robots.txt disallows, so the tool reads only the bare collection: the newest 10 notes, with full content and taxonomy classes (`calificaciones-falso`, `tipos-de-chequeos-frases`, `tag-...`).
- **Archives**: `https://chequeado.com/tipo-de-chequeos/frases/` (statement checks) and `/viral/` are plain pages that robots.txt allows. They list the latest checks.
- **ClaimReview**: each check page carries schema.org `ClaimReview` JSON-LD: `claimReviewed`, `itemReviewed.author.name` (who said it), and `reviewRating.alternateName` (the rating label, on a 1 to 8 scale). Chequeado is IFCN-certified (`/codigo-de-principios`).
- **Terms and license**: there is no terms-of-use page (`/terminos-y-condiciones/` and `/aviso-legal/` return 404), and no Creative Commons or other license statement was found. The footer says "Copyright © 2026". The only reuse clause is in the privacy policy (`/politica-de-confidencialidad/`, clause 10), in Spanish: the material is protected by copyright; "Queda prohibida su publicación" and "su redistribución directa o indirecta por cualquier medio"; "Queda prohibido su almacenamiento total o parcial en computadoras, excepto para uso personal y sin fines comerciales." Nothing addresses automated access, crawling or the API. Rating definitions: `https://chequeado.com/metodo/`.

What this means for the tool, and how it complies:

- Automated access is not forbidden, so discover runs. It obeys robots.txt (its own matcher handles `*` and `$`), never requests a URL with a query string or `/feed/`, sends a generic User-Agent that names the tool (`factclip/0.1 (offline fact-check video tool; low-rate, cached)`), and makes at most 6 requests per run, at least 1.5 s apart (`--max-requests`, `--interval`, minimum 1 s). Everything is cached on disk: robots.txt for 24 h, the REST collection for 30 min, archives for 2 h, articles for 7 days. `--offline` uses only the cache.
- The cache and the queue store Chequeado text on your computer. The privacy policy allows that only "para uso personal y sin fines comerciales".
- The video and the caption do not republish Chequeado's text. They show the politician's own words (from the clip), the tool's own verdict and explanation, and Chequeado's rating label with credit and a link ("Chequeado lo calificó como «Falso»", "Basado en un chequeo de Chequeado").
- The test fixtures keep the real response structure but use invented text (`tests/fixtures/chequeado/README.md`).
- **The owner must decide**: if the TikTok account is monetized or otherwise commercial, the storage clause and the ban on redistribution are a reason to ask Chequeado for permission first (they publish a contact page). The tool does not settle that.

### Discover: what each run does

1. robots.txt (cached).
2. `GET /wp-json/wp/v2/nota`: the newest 10 notes. Explainers and investigations are skipped; only items with the `tipos-chequeos` class or a rating class are kept.
3. `GET /tipo-de-chequeos/frases/` (`--archive viral` adds the viral archive, `--no-archive` skips it): article links the queue does not know yet.
4. Up to `--articles` (default 3) article pages that are not cached: first REST items missing a speaker or statement, then new archive links, then the best REST candidates. Cached pages are free. Links left over are read on a later run.

That is at most 6 requests. Because the REST collection cannot be paged, the queue grows by running discover regularly (it merges; it never drops items or your edits), not by reaching back in time.

From each check it extracts:

| Field | From |
| --- | --- |
| `statement` | The title (`Nombre: “frase”`, `Es falso que X dijo: “frase”`), else ClaimReview `claimReviewed`, else the first quoted phrase of 4+ words (flagged). Roundups get none. |
| `speaker` | The title, else ClaimReview author. |
| `context`, `said_on` | Chequeado's first sentence up to the quote ("afirmó en una entrevista con Radio X el 15 de diciembre"), and a date found in it. |
| `rating_label` | ClaimReview `alternateName`, else the `calificaciones-*` class. Kept verbatim. |
| `video_links` | Links and embeds in the article body: YouTube (watch, youtu.be, embed, shorts, live), X/Twitter status, TikTok video, Instagram reel/post, Facebook video, Vimeo, and `.gob.ar` pages about a video or speech. Chequeado's own accounts are ignored. ClaimReview `appearance` URLs too. |
| `search_queries`, `search_links` | When there is no video link: the exact phrase plus speaker, a looser query, the interviewer's outlet when the context names one, and the official channel name (Casa Rosada for the president, Diputados or Senado) when the context points there. Links open YouTube, Google Videos, X video search and TikTok search. The tool does not open them. |

### Ranking

`score` (shown with its reasons) adds: a video link +40 (a post link that may hold the video +22); a statement of 120 characters or less +20 (up to 200: +10); rating Falso +20, Engañoso +18, Exagerado +12, Insostenible +10, Verdadero pero +8, Verdadero +6; recency up to +20, falling to 0 at 30 days; a statement check (`frases`) +10. It subtracts 15 for an item with no single rating (a roundup or promise tracker) and 25 for a fabricated quote ("Es falso que X dijo..."): no video of the person saying it exists, so the clip could only be the fake post.

### Rating mapping

Chequeado's label is never used as the verdict. It is shown next to the tool's verdict in review, and a mismatch is flagged.

| Chequeado | Tool verdict | Clean? | Why not |
| --- | --- | --- | --- |
| Falso | refuted | yes | |
| Verdadero | supported | yes | |
| Engañoso | misleading | yes | |
| Discutible | uncertain | yes | |
| Exagerado | misleading | **no** | Not strictly true, but the trend it points to is. |
| Verdadero, pero... | supported | **no** | Consistent with the data but omits context; could read as misleading. |
| Apresurado | uncertain | **no** | A projection, not a measured fact. |
| Insostenible | uncertain | **no** | No support or serious method errors; close to refuted. |
| Inchequeable | none | **no** | Chequeado gives no verdict. |
| anything else | none | **no** | Compare by hand. |

### Queue file (`queue.json`, format `factclip-queue@1`)

```json
{
  "format": "factclip-queue@1",
  "source": "https://chequeado.com",
  "updated_at": "2026-12-22T02:01:13+00:00",
  "items": [
    {
      "id": "chq-120910",
      "status": "video_found",
      "article_url": "https://chequeado.com/ultimas-noticias/carlos-bianco-.../",
      "article_title": "Carlos Bianco: “En el primer semestre de 2026 ...”",
      "published_at": "2026-12-18T19:42:32+00:00",
      "check_type": "frases",
      "statement": "En el primer semestre de 2026 el salario mínimo real argentino se redujo 11% interanual, ...",
      "speaker": "Carlos Bianco",
      "context": "El ministro de Gobierno de la Provincia de Buenos Aires, Carlos Bianco, afirmó en su cuenta de X",
      "said_on": "",
      "rating_label": "Verdadero", "rating_verdict": "supported", "rating_clean": true, "rating_note": "",
      "topics": ["carlos-bianco", "salario-minimo-vital-y-movil"],
      "video_links": [{"url": "https://x.com/Carli_Bianco/status/...", "platform": "x", "kind": "post", "where": "article"}],
      "search_queries": ["\"En el primer semestre de 2026 el salario mínimo\" Carlos Bianco", "..."],
      "search_links": [{"label": "YouTube", "url": "https://www.youtube.com/results?search_query=..."}],
      "score": 65, "score_reasons": ["+22 post link (x), may hold the video", "..."],
      "flags": [],
      "video_url": "", "clip_path": "", "start": "", "end": "",
      "workdir": "", "export_dir": "", "post_url": "", "notes": "",
      "first_seen": "...", "updated_at": "..."
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `status` | `new` → `video_found` (a link is known) → `clip_saved` (`clip_path` set) → `analyzed` → `reviewed` (every card approved) → `rendered` (final.mp4) → `posted` (`post_url` set). Stages only move it forward; `queue set --status` can move it back. |
| `video_links[].kind` | `video` is a video page; `post` may or may not contain the video (an X post, an Instagram post). `where`: `article`, `claimreview` or `manual`. |
| `flags` | Things to check: fabricated quote, roundup, statement guessed from the first quote, rating that does not map cleanly, unknown speaker. |
| `clip_path`, `start`, `end`, `video_url`, `notes`, `post_url` | Yours. A refresh never overwrites them. `start`/`end` are seconds or `m:ss` in the clip. |
| `workdir`, `export_dir` | Written by analyze and export. |

`queue.md` is the same queue as a readable list, best first, regenerated on every change. `factclip queue list [--status S]` prints it in the terminal.

### Analyze or run with a queue item

`--item ID` (with `--queue PATH`, default `factclip-queue/queue.json`) makes the video argument optional: it defaults to the item's `clip_path`. `--start` and `--end` (seconds or `m:ss`; default: the item's `start`/`end`) cut the clip with ffmpeg first: a frame-accurate re-encode (x264 CRF 16, AAC 192k stereo 48 kHz) into the workdir, named `<clip>-<start>s-<end>s.mp4`. Analyze and render then use that file. A `--transcript` you pass must be timed against the trimmed clip.

After the pipeline runs, normally, `cards.json` gets:

- `reference`: the Chequeado article (`item_id`, `queue_path`, `url`, `title`, `statement`, `speaker`, `rating_label`, `rating_verdict`, `rating_clean`, `published_at`, `matched_card`, `trim`).
- On the card whose quote (or claim) covers at least 45% of the statement's content words (accents and stopwords ignored), `external` with Chequeado's label and mapped verdict, and Chequeado as a source with the article URL. If the card already cited Chequeado, the article replaces that link and the old URL goes into `note`, so the name is shown once. An unnamed speaker on that card gets the item's speaker name.

The card's `verdict`, `explanation` and other sources are untouched. `factclip review` prints Chequeado's rating next to the tool's (`agrees`, `roughly agrees`, `DISAGREES with the tool`, `COMPARE BY HAND`), and "check before publishing" lists every disagreement and the case where no card matched the statement. Render ignores `reference` and `external`.

## Export: a folder ready to upload

```bash
python -m factclip export clip-factclip                 # or a cards.json path
python -m factclip export clip-factclip --cover-at 0:12 -o ~/exports --name bianco-salario
```

It refuses, with exit code 3, when: an included card is not reviewed; there is no included card; the video is a draft (`draft` in its name); `cards.json` is newer than the render (edited after rendering); the video is not 1080x1920 or has no end card (it is not a factclip render); the folder already has files (pass `--force`).

`exports/<item id or workdir name>/`:

| File | What |
| --- | --- |
| `video.mp4` | Re-encoded: H.264 High profile, level 4.1, yuv420p, 1080x1920, 30 fps constant, CRF 18 capped at 12 Mb/s, BT.709 tags, AAC-LC 192 kb/s 48 kHz stereo, `+faststart` (moov first). Audio is loudness-normalized in two passes with ffmpeg `loudnorm` to −14 LUFS integrated, −1.5 dBTP true peak, LRA 11 (linear mode from the first pass's measurement). −14 LUFS is the usual short-form target; the platforms do not publish one. |
| `cover.jpg` | 1080x1920 JPEG of the moment the first verdict has stamped (render's own schedule, plus 0.9 s), or `--cover-at`. |
| `caption.txt` | Template text in Rioplatense Spanish: for each card "Nombre dijo: “cita”", the verdict with its mark and the explanation, "Chequeado lo calificó como «X»." when linked; then "Fuentes: ... Los links están en el primer comentario.", "Basado en un chequeo de Chequeado (chequeado.com)." when the item came from the queue, "Chequeo automático con revisión humana.", and the hashtags. No URLs (TikTok captions do not link). At most 2,200 UTF-16 units; when longer it drops later explanations, then shortens quotes. No model is called. |
| `hashtags.txt` | Up to 6: `#chequeo`, the verdict (`#falso`, `#engañoso`, `#verdadero`), the speaker (`#CarlosBianco`), up to two Chequeado topics, `#datos`, `#argentina`. |
| `sources.txt` | Every source URL with its name and title, plus the Chequeado article. Paste it as the first comment or in the description. |
| `checklist.md` | What export verified (all reviewed, final render, every card sourced, caption length, duration, Chequeado attribution) and what a person must tick: watched it all, quotes match the audio, disclosure visible, cover fair, right to use the clip, privacy chosen by hand, sources posted, Chequeado's rating reported accurately, and every tool/Chequeado disagreement resolved. |
| `manifest.json` | ffprobe of `video.mp4`, loudness before, cover time, caption length, the `reference`, warnings. |

The disclosure label ("Chequeo automático · con revisión humana") is burned in by render and repeated in the caption.

### Upload targets (checked 2026-12-21)

Confirmed from official pages:

| Platform | What the page says | Source |
| --- | --- | --- |
| TikTok (Content Posting API) | Video: MP4 (recommended), WebM or MOV; H.264 (recommended), H.265, VP8 or VP9; 23 to 60 fps; 360 to 4096 px per side; up to 4 GB; up to 10 minutes ("All creators can post 3-minute videos, and some can post 5-minute or 10-minute videos"). | developers.tiktok.com/doc/content-posting-api-media-requirements |
| TikTok (Content Posting API) | Title/caption: "Maximum: 2,200 UTF-16 runes". | developers.tiktok.com/doc/content-posting-api-reference-direct-post |
| TikTok (Content Posting API) | Photos: WebP or JPEG, up to 1080p, 20 MB each. | developers.tiktok.com/doc/content-posting-api-media-requirements |
| YouTube Shorts | Square or vertical, up to 3 minutes (uploads from October 15, 2024). | support.google.com/youtube/answer/15424877 and /answer/12779649 (seen through search results) |
| Instagram | Captions up to 2,200 characters, 30 hashtags, 20 @ tags. | Meta's Instagram Graph API reference, IG User Media (seen through search results); help.instagram.com allows at most 30 tags on a post |

Not confirmed: TikTok's in-app caption limit (the help center redirected; third-party pages say 2,200 or 4,000), TikTok's in-app upload length and size, a TikTok cover specification (the API has no cover upload; the API's `video_cover_timestamp_ms` picks a frame), the maximum Reels length and Reels cover rules, and Shorts title or description limits. The export targets the strictest confirmed values: 9:16 1080x1920, 30 fps, H.264, MP4, a 2,200-unit caption, and a warning past 3 minutes.

### Direct upload to TikTok (not implemented)

Findings from developers.tiktok.com (get-started, direct-post, content-sharing-guidelines, media-transfer-guide), 2026-12-21:

- You need an app registered on the TikTok Developer Portal with the Content Posting API product and the `video.publish` scope, plus OAuth consent from the account that posts (`video.upload` is the draft or inbox flow).
- "Until your app passes the Content Posting API audit, every direct post is restricted to private viewing." Unaudited clients can post only `SELF_ONLY`, and up to 5 users can post in a 24-hour window. The error is `unaudited_client_can_only_post_to_private_accounts`; the fix is to request an audit.
- Before every post, the app must call Query Creator Info (privacy options, `max_video_post_duration_sec`). The user picks the privacy level from a dropdown with no default. The request carries `brand_content_toggle` and `brand_organic_toggle` and may set `is_aigc` ("Creator labeled as AI-generated").
- Limits: 6 requests per minute per user token, typically about 15 posts per day per creator. Uploads are in 5 to 64 MB chunks (a final chunk up to 128 MB; a file under 5 MB goes whole), and must finish within an hour. `PULL_FROM_URL` needs a verified domain.

What the owner would need: a TikTok developer account and app, a privacy policy and terms URL for it, a demo of the posting UI that meets the content-sharing guidelines, and a passed audit before anything is public. Until then, upload the exported folder by hand in the app or TikTok Studio. Whether to tick TikTok's "AI-generated" label is the owner's call: the video is real footage with text from an automated pipeline, reviewed by a person.

## Tests

```bash
cd clip && ../backend/.venv/bin/python -m pytest      # transcript, cards, timeline, analyze (mock), selection, context and period checks, video copy, run, discover, queue, export
cd backend && .venv/bin/python -m pytest              # includes test_elevenlabs_batch.py
```

No test calls a vendor or Chequeado. The batch Scribe client is tested over `httpx.MockTransport`; discover runs against saved response shapes in `tests/fixtures/chequeado/` through a fake transport and a fake clock; video copy uses fake chat clients. Only one test needs ffmpeg and Chrome (`test_run.py`, a real draft render of a generated clip); it is skipped when either is missing. Every other clip test runs without them.

## Known limits

- The batch Scribe request follows the API reference as read on 2026-12-21. It has not been run against the live API. The reference gives no list of model ids (its examples use `scribe_v2`) and no maximum duration.
- Turn segmentation and quote timing come from word timestamps. If diarization merges two people, fix `speaker_id` or the times by hand.
- Findings are shown one at a time. Back-to-back claims push later panels later; the captions still follow the speech, so a later panel can appear after its words were said. The overrun cap shortens reading times rather than dropping a finding.
- Period guidance is a prompt and a date tag, not a proof. A judge can still read a source's period wrongly, so a card with confident `supported` and no flags is not verified; the flags only catch what dates and wording show. Evidence dates are the search results' own `date` fields: a source without one, a publication date that differs from the period it describes, and a verdict served from the claim cache (no new evidence recorded) all show up as "not confirmed" or go unnoticed.
- `--term-start` is free text, and only a date, "mes de año" or a bare year is compared with source dates. Anything else is still given to the prompts but not checked.
- The ranking is a keyword heuristic (figures, dates, measured quantities, doctrinal verbs). It can misjudge a card; that is why dropped cards stay in the file with the reason.
- The video-copy check catches invented figures, not invented words: a rephrasing that changes a qualifier passes it. Read the on-screen text against `pipeline_explanation`.
- The hold needs a pause of about 4 frames plus 70 ms after the lead quote; otherwise there is none. Render cannot see cuts, music or reaction shots: set `editorial.freeze: false` when the boundary lands on one.
- Render cannot measure the punch-in against the picture: set `editorial.punch: false` when it crops something that matters.
- Text that does not fit after shrinking to the minimum sizes is split into pages (explanations) or reported as a render warning; edit the copy. Long topics and source names are squeezed horizontally as a last resort.
- A 4:5 or 3:4 vertical source is cropped at the sides to fill the frame. Other shapes are never cropped.
- Pixel (0, 0), under the platform UI, is left transparent in every overlay frame so Chrome keeps the alpha channel.
- Fonts are the system UI font (SF Pro on macOS). Another OS renders different fonts, and therefore different wrapping.
- Rotation metadata is honored through ffprobe and ffmpeg autorotate. Variable frame rate sources are resampled to 30 fps.
- Discover sees only Chequeado's newest 10 notes and the first page of the statement-check archive per run, because robots.txt disallows query strings (no paging). Run it every day or two to keep up.
- Extraction follows Chequeado's markup as of 2026-12-21 (title patterns, `calificaciones-*` classes, ClaimReview, `c-nota__content-from-editor`). A redesign can break it; the fixtures show what it expects.
- Roundups and promise trackers have no single rating or statement; the queue flags them and you pick the statement.
- Search links are a starting point. The tool cannot tell whether an X or Instagram post contains the video.
- The statement match is lexical (45% of content words). A paraphrased card may not match; review then says no card matched.
- ffmpeg 9.1's native AAC encoder stalls at 192 kb/s on mono input, so trim and export always write stereo.
