# factclip: vertical debunk videos from a local clip

An offline tool. Give it a short video you already have on disk (a saved TikTok, Reel, or a cut of a broadcast). It transcribes the clip, runs the same fact-check pipeline as the live backend, and writes `cards.json` for a person to check. After review it renders a 1080x1920 (9:16) mp4 with the original audio in the "Al dato" design (`design/TIKTOK-V2.md`, prototype `design/tiktok-v2.html`): cut to the claim (no stray words before it, no fragment after it), the speaker full frame under an identity strip ("PÉREZ · 1 MAR 2026"), the attributed claim as the opening ("PÉREZ: «No aumentó el desempleo»"), word-by-word captions, one verdict word per claim with a short sound cue, one sourced fact (a before/after pair with periods, or said versus data), an optional later-data line, and a final card that carries the claim, the verdict, the source and the disclosure. It also writes a cover image and a narration script you can record and mix back in with `render --voice`. The first design ("En foco", `design/TIKTOK-MOTION.md`) has been replaced; there is no switch back to it.

The tool takes local files only. It never downloads a video.

Three stages, with files between them:

```
video.mp4 ──analyze──▶ cards.json (+ transcript.json) ──review (a person)──▶ cards.json ──render──▶ final.mp4
```

Only `analyze` calls APIs. `render` never does. Around it, `discover` builds a queue of candidates from Chequeado's published checks, `scout` finds the checkable moments in a long local file (a whole speech) with free local transcription and a capped API pass, `sources` lists official places to get footage, and `export` packages a reviewed render for TikTok, Reels and Shorts (see "Content workflow", "Scout" and "Footage sources").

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

When no card is included (nothing checkable came out, or you set every card to `include: false`), `run` stops after review with "nothing rendered: no card to show" and exit code 0, and writes no draft; `render` refuses the same file with exit code 3.

Useful flags: `--providers mock|live|auto`, `--ledger PATH` (keeps the claim cache in a DuckDB file; the default is in memory), `--keep-frames DIR`, `--crf`, `--preset`, and `-o` on every stage. Analyze and run also take the speaker context, `--speaker "Nombre"`, `--speaker-role`, `--date` (YYYY-MM-DD; a free-text date is shown but cannot be checked), `--event`, `--country`, `--term-start` and `--context` (see "Speaker context" below), which name the main speaker on the cards, build the hook kicker and tell the checks whose term and which date are meant (with `--item` they default to the queue item's speaker, date and context sentence); `--max-cards N` (findings included by default; about three per 45 s otherwise) and `--min-confidence X` (cards below it are not included by default; 0.75 unless set). `--speaker-short NAME` sets the name on the identity strip (default: the last word of `--speaker`). Render and run also take `--style pulso|indice|noche` (series look, default `pulso`), `--no-sfx`, `--no-cover`, `--low-motion` and `--workers N`. `render --voice take.m4a` mixes a recording you made over the fact and context (see "Voice track").

### Try it with no key

```bash
backend/.venv/bin/python clip/samples/make_sample.py      # writes clip/samples/out/
backend/.venv/bin/python clip/samples/make_speaker.py     # a stand-in speaker at a lectern, to check framing
cd clip/samples/out
../../../backend/.venv/bin/python -m factclip run speaker-horizontal.mp4 --transcript transcript.json --providers mock
../../../backend/.venv/bin/python ../fill_review.py speaker-horizontal-factclip/cards.json --all   # topics, copy, figures, flag
../../../backend/.venv/bin/python -m factclip run speaker-horizontal.mp4 --style indice          # draft again, with the comparison
```

`fill_review.py` plays the reviewer for the sample: it adds a topic, an excerpt and a period to each card, fact copy within the limits, the comparison figures for the inflation card and the `EJEMPLO FICTICIO` flag. `--all` includes every card (three findings), `--one` keeps only the first. It does not mark anything reviewed.

For the cut-to-the-claim edit there is a second sample: one fictional minister, one claim in three clauses, a stray "…el trabajo." before it and a cut-off "El análisis es muy simple: cuando" after it, with a fake broadcaster badge in the top-right corner:

```bash
backend/.venv/bin/python clip/samples/make_claim_sample.py   # writes clip/samples/out-claim/ (needs Chrome, ffmpeg, say)
cd clip/samples/out-claim
F=../../../backend/.venv/bin/factclip
$F analyze claim-horizontal.mp4 --transcript transcript.json --providers mock --no-primary-source \
   --speaker "Ana Pérez" --date 2026-03-01 --event "Entrevista radial"
../../../backend/.venv/bin/python ../fill_review.py claim-horizontal-factclip/cards.json --claim   # before/after, context, INDEC
$F review claim-horizontal-factclip/cards.json --video claim-horizontal.mp4
$F render claim-horizontal.mp4 claim-horizontal-factclip/cards.json --draft
$F render claim-horizontal.mp4 claim-horizontal-factclip/cards.json --draft --voice voice.m4a -o claim-horizontal-factclip/draft-voice.mp4
```

For `scout` and the local transcriber there is a long-speech sample: an invented governor's 2.8-minute speech, mostly filler with nine checkable sentences, and `reference.json` with the true sentence times and figures:

```bash
backend/.venv/bin/python clip/samples/make_speech_sample.py      # writes clip/samples/out-speech/ (needs say, ffmpeg)
cd clip/samples/out-speech
../../../backend/.venv/bin/factclip scout speech.mp4 --no-api --speaker "Laura Ríos" --speaker-role gobernadora --date 2026-12-01
```

The first sample is an invented exchange spoken by `say`, in a horizontal (1280x720) and a vertical (720x1280) version. Its frames show a test pattern with a seconds counter and the audio waveform. The transcript has exact turn times and `gold` answers for the mock providers.

## Stage 1: analyze

1. ffmpeg extracts the audio as 16 kHz mono WAV.
2. Speech-to-text with word timestamps. `--asr` (or `FILE_ASR_PROVIDER`) picks the engine: `elevenlabs` (the default) is ElevenLabs batch Scribe, paid, with diarization (`backend/src/live_factcheck/providers/elevenlabs_batch.py`; needs `ELEVENLABS_API_KEY`, model `ELEVENLABS_BATCH_MODEL`, default `scribe_v2`, language `ELEVENLABS_LANGUAGE`, default `es`). `local` runs on this Mac, free, one speaker: Whisper with the language forced by default, or Parakeet (see "Local transcription").
3. Words are grouped into turns. A turn breaks on a change of speaker, on a pause of 1.2 s or more, at the end of a sentence once the turn is 8 s long, and in any case at 30 s.
4. The turns go through the backend's replay path (`Pipeline.iter_fixture`): rolling buffer, triage, claim extraction with the verbatim quote guard, claim cache, fact-check, escalation, and contradiction retrieval. Every live card rule therefore applies here too. A fast `supported` verdict is not shown without escalation. Quotes must be verbatim. Irony, jokes, hypotheticals, and quotations pass through the noise gate and produce no card. Confidence floors apply. Only fact-check cards go into `cards.json`. Rhetoric and contradiction cards are not rendered.
5. Each card's time range is narrowed from the whole turn to the words of its quote.
6. Every verdict is escalated. The live socket escalates only numerical, `supported`, `uncertain` or low-confidence verdicts, to save latency; offline there is no latency budget, so analyze sets `FACTCHECK_ESCALATE_ALL` on its own copy of the settings and every card carries the reasoning model's explanation. A card whose escalation failed keeps the fast lane's placeholder text and is set to `include: false`.
7. Primary source (`backend/.../providers/primary_source.py`, see SPEC.md "Primary source"). For every card, who produced the decisive fact (INDEC, BCRA, ...), the document and period, and the intermediaries that reported it. One chat call per card (strict JSON, reasoning off, validated against the snippets; rules when there is no model or the reply is unusable) and at most one Fast Search restricted to the institution's domain. `primary_source.verified` is true only when that domain's snippet showed the figure; `url` is only ever a real result on that domain. With mock providers it runs on rules and titles, without search. `--no-primary-source` skips it. It runs right after the pipeline, before the steps below; the video copy uses it.
8. Speaker context (`--speaker`, `--speaker-role`, `--date`, `--event`, `--country`, `--term-start`, `--context`): the speaker with the most cards (then the most speech) gets the display name, and `editorial.hook_kicker` becomes "Nombre, cargo · evento · 1/3/2025" from those confirmed values only. The same context also goes to the checks in step 4 (see "Speaker context").
9. Ranking (`factclip/selection.py`). A short video makes one point; generic statements dilute it. A card below the minimum confidence (`--min-confidence`, default 0.75) is dropped first, with "confidence 0.62 is below the 0.75 minimum for video inclusion" in `selection`: a low-confidence verdict is a poor thing to publish as a finding. It does not use up one of the slots. The rest are ordered: matched to a published check first, then non-supported verdicts, then specific claims (a figure, a date or period, a measured quantity); generic or doctrinal statements ("abrir la economía permite bienes de mejor calidad a menor precio") last. Generic cards are dropped when a specific one exists, and only the top `--max-cards` (default about three per 45 s, at least one) stay included. Dropped cards stay in `cards.json` with `include: false` and the reason in `selection`; set `include: true` to bring one back.
10. Video copy (`factclip/videocopy.py`). The fact-check explanation is written for a side panel (220-400 characters with `[2]` markers). One model call per clip, through `CHAT_PROVIDER` with `ESCALATION_MODEL` (else `REWRITE_MODEL`), writes for every card an on-screen `explanation` that states the decisive fact (at most 9 words and 42 characters; the source goes on its own line; if it names where the data comes from it names the producer, never a fact-checker or medium that only reported it; its period as precise as the evidence: "3er trim. 2025", never "en 2025" for a quarter), a `topic` of at most 4 words and 22 characters, and `compare` when the evidence text has both figures (each figure at most 5 characters, period at most 12); and the clip's `hook_question` (at most 7 words and 36 characters, "¿Bajó el desempleo?"). Copy over a limit is rejected like copy with an invented figure, and so is copy that credits an intermediary ("según Chequeado", "citado por") when the producer is known, or writes only the year when the evidence gives a quarter, month or semester. The original goes to `pipeline_explanation`. The model may only rephrase: every figure it writes (digits or Spanish number words, compared by value) must appear in that card's evidence (full explanation, claim, quote, source names and titles), `compare.said` must be in the quote and `compare.data` in the explanation or source titles, and the hook may only use figures the speaker said. Copy that fails a check, a failed call, or no configured chat provider falls back to the original explanation without citation markers or a leading "Según …,", cut to 42 characters at a word boundary; `copy_note` says which. With `--providers mock` no chat call is made. Nothing is marked reviewed.
    The fact's comparison is chosen by rule before the call (`factclip/datapoints.py`, stored in `fact_variant`): a figure the speaker said means said versus data (`compare`); a claim about a change or its absence ("no aumentó", "bajó", "se duplicó") with no spoken figure means before/after; otherwise a single fact. For before/after the rules read every (value, period) pair written in the card's evidence snippets (kept in `evidence`) and full explanation: a number next to a quarter, month, semester or year in the same sentence, in any spelling ("3º trimestre", "tercer trimestre", "3er trim.", "3T2025"), compared on the normalized period and shown as "3.er trim. 2025". The model only picks candidate ids and names the measure. When snippets date the same value differently, the pair from the primary source's domain wins, then the one most snippets state; `before_after.alternatives` lists the readings and `needs_confirmation` blocks a final render until a person sets it false. For a claim about the speaker's term with `--term-start`, the before value is the last period that starts at or before the term start, and the after value must end by the statement date; `before_after.baseline` says which and why. No valid pair keeps the single fact and `copy_note` says why. When the producer is known and one of the two values is missing, analyze runs one search on the producer's domains for it (`followup` snippets); render never searches.
11. Period checks (`factclip/period.py`). analyze keeps the dates of the search results each verdict was judged on (`evidence_dates`) and fills `period_flags` with the reasons a card's period could not be confirmed against the statement date: no recorded or no dated evidence, sources dated after the statement, every dated source older than `--term-start`, a claim or explanation that names a month or quarter that had not ended on the statement date (or a later year), and a claim that still says "esa gestión", "este gobierno", "hoy" or "el año pasado". Flags never change a verdict or `include`. `factclip review` prints them as `PERIOD NOT CONFIRMED` under each included card and again under "check before publishing".

Providers: `--providers auto` (the default) uses the live lanes when `TRIAGE_PROVIDER` is not `mock`. They are configured from the environment and the repo `.env`, the same way as the backend (see `.env.example`; the two-key Perplexity + ElevenLabs setup works). With mock providers, cards come only from `gold` blocks in the transcript.

### Local transcription (`--asr local`, free)

`FILE_ASR_PROVIDER=local` or `--asr local` transcribes on the Mac instead of calling ElevenLabs. Code: `backend/src/live_factcheck/providers/local_asr.py`. It returns the same transcript shape as Scribe (timed words, grouped into turns the same way). Two engines, both on Apple Silicon through MLX; `local` means `LOCAL_ASR_ENGINE` (default `whisper`), and `--asr whisper` / `--asr parakeet` (or `FILE_ASR_PROVIDER=whisper|parakeet`) pick one directly:

| Engine | What runs | Model | Notes |
| --- | --- | --- | --- |
| `whisper` (default) | [mlx-whisper](https://github.com/ml-explore/mlx-examples) 0.4.3 (MIT) | `mlx-community/whisper-large-v3-turbo` (`LOCAL_WHISPER_MODEL`), one 1.61 GB file | Language forced to `ELEVENLABS_LANGUAGE` (`es`), word timestamps, `condition_on_previous_text` off. |
| `parakeet` | [parakeet-mlx](https://github.com/senstella/parakeet-mlx) 0.8.2 (Apache-2.0) | NVIDIA `parakeet-tdt-0.6b-v3` (`LOCAL_ASR_MODEL`, CC-BY-4.0), one 2.51 GB file | No language parameter; 2.5x faster; drifts into English on real speeches (below). |

Install once (Apple Silicon only; neither package is imported unless its engine is selected):

```bash
uv pip install -p backend/.venv/bin/python -e "backend[asr-local]"
```

Models download on first use into the Hugging Face cache (`~/.cache/huggingface/hub`; `HF_HOME` moves it, `LOCAL_ASR_CACHE_DIR` overrides it for this tool). Either model setting also takes a local folder. Scout's transcript cache remembers the engine: a cached transcript made by another engine is redone, not reused.

**Why Whisper is the default.** Parakeet was first chosen on synthetic `say` speech, where it was faster and more precise in time. On a real speech (102 minutes, Argentine Spanish, one speaker at a lectern, applause and chanting from the chamber; measured 2026-12-22 on an Apple M6 with 32 GB) it switched language on long stretches. It translated rather than transcribed ("Fruit of this, the grand mayor of the empresas were deficitarian"), once went into Italian ("Un cambio di epoca che può resumirse"), and dropped words: 70 words where Whisper heard 261 in one two-minute stretch. A figure-free false claim at 1:06:55 came out as "no aumental disemplay", which no rule can find. What was tried, on 10-, 6- and 2-minute excerpts and then the whole file:

| | Parakeet (greedy, 120 s chunks) | Parakeet, beam + booster penalizing English words | Parakeet, 30-60 s chunks | Whisper turbo, `es` forced |
| --- | --- | --- | --- | --- |
| Sentences with 2+ English function words, minutes 20-30 | 17 of 38 | 0 of 23, but it skipped about a minute of speech | 21-22 (worse) | 0 of 51 |
| Whole file: sentences with 2+ English function words | 176 of 531 | not run | not run | 0 of 591 |
| Whole file: words | 7,966 | | | 10,138 |
| Whole file through `factclip scout`, model cached | 76 s (from the cached run) | | | 186 s (33x real time) |
| Peak memory footprint (whole file) | not measured on this file (6.6 GB on a synthetic 100-minute one) | | | 5.7 GB with MLX's buffer cache capped at 1 GB (12.5 GB uncapped) |
| Scout candidates with 2+ English function words | 21 of 58 | | | 0 of 83 |

parakeet-mlx 0.8.2 has no way to pin the language: `transcribe` takes chunking and a `DecodingConfig`, and the only steering is beam-search word boosting, which is the column above. A hybrid (Parakeet, then Whisper on the drifted sentences) would have had to re-decode 61 spans covering 32% of the file to save about 100 s. It would still keep Parakeet's errors that do not look English ("situation", "pression", "necessitados", dropped words). Whisper alone is simpler and better.

Figures, checked against the published text of the same speech: Whisper wrote every one of 31 figures in 20 sentences correctly (57%, "7 de cada 10", 5%, 30%, "6 meses", 10%, 300%, 17%, 65%, 20%, 492,9%, 600.000, 137,5%, 25.000 and 45.000 millones de dólares, 32 proyectos, 11 provincias, 60.000 puestos, 20%, 40%, 2.000 millones de dólares, 65%, 6,6%, 3,3%, "más del 10%", 1,5%, 50% de M2, 41.000 millones, 25.000 millones, 57% → 30%, 500%, 1.100%). Two slips elsewhere: "dos puntos y medio" came out "2.5" (now written "2,5", see below), and "17.000% anualizado" lost its "%". A published text is what was prepared, not a recording; listen to the figures in a clip before you publish it.

What the Whisper path adds after decoding:

- Figures split across its word timings are joined back: "5 ,7%" → "5,7%", "30 %" → "30%", "F -16" → "F-16".
- In Spanish (and other decimal-comma languages) "2.5" becomes "2,5". "2.000" (thousands) is left alone.
- A decoding loop on crowd noise ("tuiro, tuiro, tuiro, ..." thirty times) keeps one copy when a 1-4 word unit repeats 8 times or more in a row. Real chants in the test speech ("¡Presidente!", "¡Libertad!") repeated at most 7 times and stay.

On the synthetic 2.8-minute sample (`make_speech_sample.py`): Whisper 6.9 s, Parakeet 2.5 s, both with every figure right. Sentence starts are a median 373 ms off the true times for Whisper (worst 1.1 s) and 184 ms for Parakeet (worst 350 ms). Scout's windows start 0.4 s before a sentence and `run` cuts again on word timings, so check the in point in review.

What it does not do:

- **No diarization.** Every word is `speaker_0`. A speech is one speaker, so that is fine; with an interviewer or a debate the turns are not split by who speaks and the cards name one speaker. Use `--asr elevenlabs` when several people talk.
- A quoted sentence in another language is written in that language ("Make America Great Again"); scout flags such text (see "Scout").
- Parakeet decodes long files in 120 s chunks with a 15 s overlap; Whisper uses its own 30 s windows over the whole file.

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
| `start_ms`, `end_ms` | Move the card. The verdict lands four frames after `end_ms` (and at least 36 frames after `start_ms`), at the first clean boundary: no word in the 4 frames before it or the 70 ms after it. At least 400 ms apart, and the card must start inside the video. |
| `quote` | What was said, verbatim (review warns when it is not in the transcript). The caption quotes it in full; the screen shows the shorter `editorial.headline` taken from it. Without a `cut`, aim for under 140 characters. |
| `before_after` | Optional. Two values of the same measure at two periods, see "Before/after and context". |
| `context_beat` | Optional. A labelled line after the fact (`DESPUÉS: 8,3 % (3.er trim. 2026)`); empty `text` turns it off. |
| `verdict` | `refuted`, `misleading`, `supported`, `uncertain`. On screen: FALSO, ENGAÑOSO, VERDADERO, NO SE PUEDE / SABER, each with its own shape (octagon with a cross, triangle, circled check, a question mark). |
| `label` | Optional display word from a small allowed list: only `misleading` has a choice, `ENGAÑOSO` (default) or `EXAGERADO`. Anything else is an error. The shape stays the verdict's. When a Chequeado rating names an allowed label, review prints it as a SUGGESTION; it is never applied for you. |
| `explanation` | The sourced fact on screen when there is no comparison: at most 9 words and 42 characters, two lines of 21, in Rioplatense Spanish. Analyze's video-copy step writes it within those limits (see Stage 1); review and render name any element over its limit. Render still draws it (condensed), never crashes. Each word adds `editorial.read_s_per_word` of reading time. |
| `pipeline_explanation` | The fact-check's full explanation, for you. Render ignores it. |
| `copy_note`, `selection` | How analyze wrote the on-screen copy (model, or template and why) and why it included or dropped the card. Render ignores them. |
| `sources[].name` | Everything the verdict was judged on, best tier first. URLs are never shown. `url` and `title` are for you. A final render refuses a card with no source; a draft shows "Falta la fuente" in place of the verdict. |
| `primary_source` | Who produced the decisive fact (analyze step 7): `name`, `document`, `program`, `period` (as the evidence states it), `period_short`, `figure`, `url`, `verified`, `date`, `after_statement`, `method`, `searched`, `notes`. The source line names `name` whenever it is set: "Fuente: INDEC (EPH, 3er trim. 2025)", dropping the program, then the period, to stay within 46 characters. `verified: false` still names it, and review flags it as UNVERIFIED: open the document, and set `verified` (or fix `url`, `document`) if it backs the figure. An empty `name` means no producer was identified: the line credits the intermediary honestly, "Según Chequeado". Absent (an older file): the line names `sources[0]` as before ("Fuente: INDEC · junio 2026"). |
| `intermediaries` | Who reported the fact (fact-checkers, media), best tier first. Shown as "vía" in `sources.txt` and the caption, never alone on the source line when a producer is known. |
| `period` | Optional, overrides the period on the source line. With the legacy "Fuente: X · period" line it is at most 12 characters; empty uses `compare.period` (or `primary_source.period_short`). |
| `excerpt` | Optional, at most 22 characters. Shown above the verdict when the finding had to wait past other speech (so viewers know which statement it answers); render warns when such a card has none. |
| `claim` | The rewritten claim. Shown only as the fallback for an empty `topic`. |
| `topic` | Optional. The short subject (at most 4 words and 22 characters, "Inflación interanual") shown above the verdict as it lands. Empty uses the claim cut to 22 characters; review flags it. |
| `compare` | Optional. Reviewed figures for the comparison bars, see below. |
| `speakers` | Display names. An empty name hides the speaker line. A diarization id is never shown. `--speaker` fills the main speaker's. |
| `context` | `speaker`, `speaker_short`, `speaker_role`, `date`, `event`, `country`, `term_start`, `note` as given to analyze. The identity strip reads `speaker_short` (or the last word of `speaker`) and `date`; `event` is its optional second line (at most 32 characters). |
| `cut` | The part of the source the video plays, see "Cut". |
| `evidence_dates`, `period_flags` | One date (or `undated`) per search result the verdict was judged on, and why the card's period could not be confirmed against `context.date`. For you; render ignores both. Review prints the flags of every card. |
| `confidence`, `escalated`, `utterance_id`, `note` | Information from analyze, plus a free note. Render ignores them. |
| `transcript` | Drives the word-by-word captions, with each word's own `start_ms`. Fix a misheard word here (`text` and the word's `text`). |
| `editorial` | Optional clip-level copy and edit choices, see below. |
| `framing` | Optional. How the source fills the vertical frame, see below. |
| `video` | Written by analyze. Render checks that the clip's duration matches, within 0.5 s. |

`factclip review` prints the cut and why (what it drops before and after), the on-screen copy (identity strip, opening, claim headline, question alternative, cover time), the picture checks (softness, a possible broadcaster logo in a corner and whether the crop shows it), and the structure second by second with the total length, the verdict time against the 7-11 s target and the silent time. It writes `narration.txt` next to `cards.json` (see "Voice track"). Under each card it prints the video fact (before/after, comparison or prose), the context line, the primary source (name, document, period and figure, URL or "none found; never invented", VERIFIED or UNVERIFIED, how it was found) and every intermediary, and lists among the things to look at every UNVERIFIED attribution and every primary document dated after the statement. It also lists copy over its limit (element, length and limit), cards without sources, quotes not found in the transcript, overlapping cards, incomplete comparisons, missing topics, hook figures the lead card does not back and label suggestions. It prints the on-screen copy that will render (flag, hook lines, cover), the framing (mode, focus, scale, the source window that stays visible and where the eyes land) and how long the video will be and why: each finding's verdict frame, the still inserted for its reading time, and whether the cap cut them. `review --preview --video clip.mp4` also writes `framing.png`: the placed first frame with the platform zones in red, the face box in green and the eye target in yellow.

### Cut (`cut`)

```json
"cut": {"enabled": true, "in_ms": 3699, "out_ms": 11938, "method": "auto", "card": "c1", "kept_clause": false,
        "reasons": ["in at 3.70 s: the start of the clause that leads into the claim ...", "out at 11.94 s: ..."],
        "dropped_before": "… trabajo. Pese a lo que dicen los críticos,", "dropped_after": "El análisis es muy simple: cuando"}
```

Analyze proposes it around the lead claim from word timings: sentence punctuation, clause punctuation, pauses (700 ms ends a sentence, 250 ms a clause) and speaker changes.

- **In**: the start of the sentence that leads into the claim, or of a later clause in it, never inside the previous word. The verdict aims at a soft 7-11 s range: the earliest start that lands it there wins. A clause inside the quote may open the video ("Pese a lo que dicen los críticos," can go), but not past the start of the claim's own clause with its subject and time frame ("durante nuestra gestión no solo que no aumentó…": a pause after "gestión" does not count as a boundary). That clause is kept even when the verdict lands a little past 11 s; the cut goes into it only when the verdict would otherwise pass about 12 s, and the reasons say "CUT INTO THE CLAIM'S CLAUSE".
- **Out**: the end of the claim's sentence, or of its clause when the sentence runs on more than 6 s past the claim. A following clause that qualifies it ("pero", "salvo", "sino", ..., or the "sino" a "no solo" waits for) is kept, and `kept_clause` flags it.

Source speech is heard only inside `[in_ms, out_ms)`; it fades out over 120 ms at `out_ms`. After that the source picture keeps playing muted under the verdict and the fact, and when the source runs out its last frame is held. Move `in_ms` and `out_ms` freely; `"enabled": false` plays the whole clip. Cards entirely outside the cut are left out of the video, and review says so.

### Before/after and context

```json
"before_after": {"before": {"period": "3.er trim. 2023", "value": 5.7}, "after": {"period": "3.er trim. 2025", "value": 6.6},
                 "unit": "%", "label": "el desempleo", "source": "INDEC"},
"context_beat": {"label": "DESPUÉS", "text": "8,3 % (3.er trim. 2026)"}
```

For a claim with no spoken figure ("no aumentó el desempleo"), the fact shows two values side by side, each under its period at the evidence's precision, and the source line becomes "Fuente: INDEC (EPH)". `source` must be one of the card's sources or its primary source, the periods must differ, and the verdict must not be `uncertain`; otherwise the card shows its explanation and review says why. The said-versus-data `compare` stays for claims with a figure. The video-copy step picks the variant and takes both values and periods only from the evidence; a value that is not in it is dropped. `context_beat` adds one labelled line after the fact (`DESPUÉS`, `ANTES` or `CONTEXTO`, at most 40 characters). It is never the basis of the verdict, and the caption says so.

### Framing (`framing`, optional)

```json
"framing": {"mode": "fill", "focus_x": 0.5, "focus_y": 0.30, "zoom": 1.0, "punch_in": true}
```

`zoom` (1-2) enlarges the shot beyond what the mode needs, to push a corner logo or a second person out of the crop. `punch_in: false` turns off the two slow pushes (to 1.04 by the verdict, to 1.08 by the final card).

The tool cannot detect faces. `focus_x` and `focus_y` are where the speaker's eyes are, as fractions of the source width and height; render puts that point at (500, 552) of the 1080x1920 frame, clamped so the picture always covers it.

| `mode` | What it does |
| --- | --- |
| `fill` (default) | Scale to cover 1080x1920 and crop. A 1280x720 shot is scaled to 3414x1920; with the default focus the window keeps source x 452-857 (a speaker centered at a lectern stays centered). A 720x1280 shot loses nothing. |
| `fit` | A wide shot at most 1320 px high, cropped at the sides, over a blurred, dimmed copy of itself. |
| `contain` | The whole shot, 1080 px wide (1080x608 for 16:9), over the blurred copy. |

The head should stay inside x 100-880, y 260-800; the face box in `review --preview` shows it. One framing applies to the whole clip: a shot change moves the speaker.

### Comparison (`compare`, optional)

```json
"compare": {"said": 2, "data": 4.8, "unit": "%", "period": "junio 2026", "source": "INDEC", "data_label": "inflación anual"}
```

| Field | Meaning |
| --- | --- |
| `said` | The figure in the quote, as a number (`800`, `2`, `4.8`). |
| `data` | What the evidence says, in the same unit, geography, population and period. |
| `unit` | `%`, `casas`, `puntos`... A symbol (`%`) is attached to the digits; a word becomes the line above the figures (at most 18 characters). |
| `period` | After the publisher on the source line ("Fuente: INDEC · junio 2026"), at most 12 characters. |
| `source` | The evidence; it must be one of the card's `sources[].name`, or the card shows its explanation. |
| `data_label` | With a symbol unit, the line above the figures ("INFLACIÓN ANUAL"); empty uses the topic. |

"Dijo" and "El dato" are drawn side by side, each at most 5 characters, only when both figures are present and drawable, the verdict is not `uncertain`, and `source` matches. Otherwise the card shows its explanation; review says why. For ranges, different periods or incompatible denominators, leave `compare` out and say it in the explanation. Analyze fills only `said` (and `unit` when it is `%`), and only when the quote has exactly one figure written in digits that is not a year. It never fills `data`: that is read from the evidence by a person.

### On-screen copy (`editorial`, optional)

```json
"editorial": {"series_mark": "AL DATO", "series": "", "hook": true, "hook_style": "claim", "headline": "",
              "hook_question": "", "cover_ms": null, "max_still_s": 0.9, "freeze": true,
              "read_min_s": 2.5, "read_s_per_word": 0.4, "read_floor_s": 3.0}
```

Analyze fills `headline` and `hook_question` (video copy) when it can; edit or empty them freely.

| Field | Use, and the template when empty |
| --- | --- |
| `series_mark` | The small lime box before the identity strip, on every frame. |
| `series` | An extra label under the strip (`EJEMPLO FICTICIO`), at most 18 characters. Empty: none. |
| `hook_style` | `claim` (default): the opening is the attributed claim, `PÉREZ: «No aumentó el desempleo»`, large for 1.5 s, then a bar that stays through the verdict and the final card. `question`: `¿Es cierto que no aumentó el desempleo?`. |
| `headline` | The claim as shown, at most 32 characters. It must be the quote's own words in the same order: it may skip up to 5 words inside the span it covers, must keep every negation of that span and must not start right after one, so the meaning and polarity cannot change. Empty: the quote's clause closest to the claim, by rule. Review names any headline that fails. |
| `hook_question` | For `hook_style: question`, at most 9 words and 44 characters, asked positively ("¿Es cierto que …?") so the verdict word answers it. A question that opens on a negation is refused. |
| `cover_ms` | Source time of the cover frame. Empty: about 300 ms before the end of the lead quote. |
| `max_still_s` | The longest frozen frame inserted mid-video (default 0.9 s). `max_overrun_s` caps all of them together (default 15 s). |
| `hook` | `false` skips the large opening; the claim bar still shows. |
| `hook_kicker`, `cta`, `punch` | Not drawn by this design; kept so older files still load. |

Pacing: each finding holds its fact for `max(3 s, read_min_s, words × read_s_per_word)` after it appears, then its context line (at least 2.5 s) when set. A finding is shown in the pause after its claim when the pause, plus a still of at most `max_still_s`, holds its whole beat. Otherwise it waits for the out point: after it the findings run back to back over the muted picture, then the final card (3 s), then the video ends. Source speech never resumes after a verdict. `freeze: false` never inserts a mid-video still.

## Stage 3: render

### What the video does

Times are output frames at 30 fps. V is a finding's verdict frame, D = V + 42 (V + 48 with a single finding) its fact. The amended design is in `design/TIKTOK-V2.md` ("Amendments"); the sample above comes out at verdict 8.2 s, total 19.7 s.

- **Cut**: the video starts at the cut's in point and the source is heard until its out point (see "Cut").
- **Identity strip** (every frame, top left): the series mark, `PÉREZ · 1 MAR 2026` (at most 24 characters: the date shortens to `MAR 2026`, then `2026`, then the name is cut; it is never dropped), the event as an optional second line and the `series` label.
- **Opening** (frames 0-45): the attributed claim headline, large, then it settles into a bar above the verdict area that stays to the end. With `hook_style: question`, the positive question.
- **Captions**: pages of 1-3 words and at most 15 characters, breaking at pauses of 600 ms and phrase ends. The active word gets a solid highlight that changes at most three times a second. The claim's last page stays through V − 1.
- **Verdict impact** (V): the verdict word on its colored ground with its shape, scaling in over 6 frames with a low thump and a short click at V + 4, under the claim bar. One flash at most; never more than 3 per second.
- **Fact** (D): the verdict moves up and shrinks; the before/after pair, the said-versus-data comparison or one or two lines of prose appear, with the source line and a soft tick at D + 5.
- **Context** (optional): the labelled later-data line under the fact, with a soft tick.
- **Final card** (3 s, last): a dark panel over the picture with the strip, the claim, the verdict, the fact, the source line, "Fuentes en el primer comentario" and, small, "Chequeo asistido por IA, revisado por una persona". No new cue. Then the video stops.
- **Draft**: "BORRADOR · SIN REVISIÓN" above the strip on every frame.
- **Picture**: two slow punch-ins on the same shot (1.00 to 1.04 by the first verdict, to 1.08 by the final card), a pure function of the frame number. The gradient darkens only where text sits.
- **Sound**: cues synthesized at render time at fixed levels under the speech; a cue that would land on a spoken word is muted. Speech is brought to about −16 LUFS and the mix is limited below −1 dBTP. `--no-sfx` keeps only the speech.
- **Cover**: `<output>.cover.png`, 1080x1920: the frame at `editorial.cover_ms` (default: just before the end of the lead quote) with the strip, the claim and the verdict.

Text stays inside x 60-900 and y 180-1500, clear of TikTok, Reels and Shorts' right action column, top tabs and bottom caption area.

Series looks (`--style`): `pulso` (lime accent, default), `indice` (paper accents, lime underline on the data), `noche` (peach accents, darker middle). Color never changes a verdict's meaning; the shape carries it. `--low-motion` uses fixed sizes, no word pop, rise or impact scale, and shows the evidence settled.

Fonts: Anton (display) and Inter (text), both SIL Open Font License, bundled in `factclip/scene/fonts/` with their licenses and loaded from disk (no network). Anton is scaled so its cap height matches the prototype's Impact, so sizes in the spec carry over.

### Voice track

Review writes `narration.txt`: two or three sentences in the voice of the series ("Pérez dijo que no aumentó el desempleo. Eso es falso. Según el INDEC, el desempleo pasó de 5,7 por ciento en el tercer trimestre de 2023 a …"), with the time the fact, context and final card leave for it. Record it yourself and pass the file to `render --voice`. The voice starts 10 frames after the fact appears, is brought to the speech's loudness, and the source is ducked 14 dB under it; a recording longer than the room fades out 6 frames before the end, and render says so. No synthetic voice is made.

### Approach

Python decides everything (`timeline.py`, `timemap.py`); a canvas scene (`factclip/scene/scene.html`, ported from `design/tiktok-v2.html`) draws one frame as a pure function of the frame index. Headless Chrome is driven over the DevTools protocol with the `websockets` package the backend already uses; no Node or Puppeteer.

- **One clock map.** `TimeMap` holds the inserted stills (`at`, `still`, `frames`) and converts source frames to output frames and back. Word times, card times, cues and the audio all go through it once.
- **Only frames that change are captured.** The scene replays every frame into a recording context; frames whose draw list equals the previous one's are not captured. Captures are split across several Chrome processes (`--workers`, default half the cores up to 6).
- **ffmpeg does all the pixels of the source**: fps normalization, placement (scale and crop, or the blurred, dimmed fill for `fit` and `contain`), the segments of the time map (played runs trimmed, stills one cloned frame), and the overlay. Audio: each played run is cut and padded to its exact sample count (1,600 per frame) with 3 ms fades at the cuts, silence goes under each still, and the cue track is mixed without normalization.
- **Deterministic**: no timers, transitions or network in the scene; every value is computed from the frame index.
- **The cut's clock**: `cut_view` shifts every time to the in point and drops speech after the out point before the timeline is built; ffmpeg trims the source at the in point (picture and sound alike) and fades the sound out at the out point.
- **Punch-ins**: ffmpeg `perspective` with cubic interpolation and a per-frame expression, so the push moves in sub-pixel steps (zoompan's whole-pixel crop stepped visibly at this speed).

### Speed

On this Mac, the sample (a 23.9 s clip) renders in about 9-10 s: with three findings it becomes 1,068 frames (35.6 s), of which 353 change, captured in about 4 s with 6 browsers, and encoded in about 5 s. With one finding, 939 frames, 306 captured. Four renders (horizontal and vertical, one and three findings) take 37 s.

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
| `origin` | `chequeado` (from discover, the default) or `scout` (added by `factclip scout --add`; no article fields, no rating). |
| `scout` | Set by `scout --add`: `candidates` (the candidates.json), `candidate_id`, `claim`, `score`, `transcript` (the window transcript analyze uses with `--item`), `run_command`, `context` (the speaker context scout was given). |

`queue.md` is the same queue as a readable list, best first, regenerated on every change. `factclip queue list [--status S]` prints it in the terminal.

### Analyze or run with a queue item

`--item ID` (with `--queue PATH`, default `factclip-queue/queue.json`) makes the video argument optional: it defaults to the item's `clip_path`. `--start` and `--end` (seconds or `m:ss`; default: the item's `start`/`end`) cut the clip with ffmpeg first: a frame-accurate re-encode (x264 CRF 16, AAC 192k stereo 48 kHz) into the workdir, named `<clip>-<start>s-<end>s.mp4`. Analyze and render then use that file. A `--transcript` you pass must be timed against the trimmed clip.

After the pipeline runs, normally, `cards.json` gets:

- `reference`: the Chequeado article (`item_id`, `queue_path`, `url`, `title`, `statement`, `speaker`, `rating_label`, `rating_verdict`, `rating_clean`, `published_at`, `matched_card`, `trim`).
- On the card whose quote (or claim) covers at least 45% of the statement's content words (accents and stopwords ignored), `external` with Chequeado's label and mapped verdict, and Chequeado as a source with the article URL. If the card already cited Chequeado, the article replaces that link and the old URL goes into `note`, so the name is shown once. An unnamed speaker on that card gets the item's speaker name.

The card's `verdict`, `explanation` and other sources are untouched. `factclip review` prints Chequeado's rating next to the tool's (`agrees`, `roughly agrees`, `DISAGREES with the tool`, `COMPARE BY HAND`), and "check before publishing" lists every disagreement and the case where no card matched the statement. Render ignores `reference` and `external`.

## Scout: find the moments worth checking in a long file

`factclip scout` takes a local video or audio file of any length (a 100-minute speech is fine) and lists the statements worth a video, each with a suggested clip window and the exact `run` command. It never downloads anything.

```bash
F=backend/.venv/bin/factclip
$F scout discurso.mp4 --no-api --speaker "Javier Milei" --speaker-role presidente \
   --date 2026-03-01 --event "Apertura de sesiones 2026" --country Argentina --term-start "diciembre de 2023"
$F scout discurso.mp4 --dry-run ...          # rules + the API plan, no call, nothing written
$F scout discurso.mp4 ...                     # rules, then triage + claim extraction on the top 25
$F scout discurso.mp4 --check 2 ...           # also a preliminary fact check of the top 2 confirmed claims
$F scout discurso.mp4 --add c7m31,c52m10 ...  # add chosen candidates to the queue (rerun is free: see caching)
```

What it does:

1. **Transcribes the whole file once**, with the local transcriber by default (Whisper with the language forced; `--asr parakeet` for the faster engine, `--asr elevenlabs` to pay for diarization). The transcript goes to `<video>-scout/transcript.json` with the file's size and modification time in `transcript.meta.json` with the engine; a rerun on the same file with the same engine reads it (0.3 s on the 100-minute test), another engine transcribes again. `--retranscribe` redoes it, `--transcript FILE` uses yours. A dry run never starts a paid transcription.
2. **Splits it into sentences**: at sentence punctuation, a pause of 0.9 s or more, a speaker change, or 60 words.
3. **Rule pass (free)** scores every sentence (`score_sentence` and `WEIGHTS` in `factclip/scout.py`). Each signal counts once:

   | Signal | Points | Examples |
   | --- | --- | --- |
   | percentage | +3 | `%`, "por ciento", "puntos porcentuales" |
   | figure | +2, +0.5 per extra figure (two at most) | "5,7", "3.400 millones", "doscientos once"; a year alone is a date, not a figure |
   | named measure (topic) | +2 | inflación, pobreza, indigencia, desempleo, empleo, salarios, jubilaciones, deuda, déficit/superávit, reservas, PBI, exportaciones, impuestos, inversión, tarifas, dólar, riesgo país, seguridad, educación, salud, vivienda, obra pública, ... |
   | comparison | +1.5 | bajó, creció, aumentó, se redujo, la mitad, el doble, más que, "del 41 al 38" |
   | superlative | +1.5 | récord, nunca, jamás, histórico, por primera vez, el más bajo, el mejor, ningún |
   | money | +1 | pesos, dólares, millones de |
   | date or period | +1 | a year, a month, trimestre, interanual, "cuando asumimos", "en los últimos diez años", "durante nuestra gestión" |
   | claims a result | +1 | logramos, hicimos, inauguramos, recibimos, bajamos |
   | change in a measure | +2.5 | a named measure (the topics above, plus trabajo, ocupación) within 6 words of a change in the past or perfect tense: "no aumentó el desempleo", "la pobreza bajó", "hemos triplicado el salario". Negation counts ("no aumentó"). Present tense ("suben los salarios") is how doctrine is said and does not count; unaccented "bajo" counts only after the measure ("el desempleo bajo"), since "bajo la pobreza" is the preposition. Not in a question. |
   | claimed scope (with a change) | +2 | "durante nuestra gestión", "en nuestro gobierno", "desde que asumimos", "en estos dos años", "en 2025", "el año pasado" |
   | question | −3 | "¿...?" |
   | hypothetical or promise | −3 | si fuera, si me preguntan, haría, vamos a, sería, habría, estarían, hubiera, "si el progreso técnico generara ..." (si + imperfect subjunctive) |
   | ceremony (only without a figure) | −2 | gracias, buenas tardes, saludar, viva, queridos |
   | reported speech | −1.5 | dicen que, como dijo, algunos dicen |
   | opinion | −1 | creo que, me parece |
   | short (under 6 words) | −1.5 | |

   A sentence is a candidate when it scores at least 3 (`--min-score`) and has at least one of figure, percentage, topic, comparison, superlative or a change in a measure. These are keywords, not understanding: irony and quoted claims are what the API pass's noise gate is for.

   The change rules (rules version 2) exist for claims with no figure. In the real 102-minute test speech, "durante nuestra gestión, no sólo que no aumentó el desempleo, sino que además ... aumentó la cantidad de personas que buscan trabajo" (1:06:52; INDEC: 5,7 % → 6,6 %) scored 3.5 under version 1, far below weaker sentences. It now scores 9 and ranks 8th of 83. The change rule fires on 9 of the speech's 591 sentences, so it does not flood the list. The counterfactuals "si el progreso técnico generara desempleo ... sería del 90%" and "habría un desempleo de 90 %" dropped from 7 to 4.

   **Language check.** Every candidate is also checked for text that drifted out of Spanish (`factclip/language.py`): two or more English (or unambiguous Italian) function words that are not also Spanish words ("the", "of", "with", "when"; never "a", "no", "he", "has", "me", "son"), or one that makes up at least 15% of a short sentence. A flagged candidate keeps its rank and gets `language_warning` in `candidates.json`, a "⚠ Language" line in `candidates.md` (plus a count at the top), and "! LANGUAGE" under it in the printed list, with the ids again at the end. Listen to it before running it: its captions and the claim sent to extraction would carry the drifted words. On the old Parakeet transcript of the test speech it flagged 20 of 58 candidates ("Hoy a 30% of commercial exterior from the PBI ..."); on the Whisper transcript, 0 of 83.
4. **Repeats are grouped**: a candidate that shares at least 60% of its content words with a better one (40% when the figures are the same) is listed under it as "also said at".
5. **Chequeado matches**: when the queue file exists (`--queue`, default `factclip-queue/queue.json`), a candidate that covers at least 45% of a Chequeado statement's content words (the same test as `--item` linking) is marked and ranked up (+4): it has an independent check. When both `--speaker` and the item's speaker are known, their surnames must agree.
6. **API pass (optional, capped)**: the top `--cap` candidates (default 25) go through the configured triage (`TRIAGE_PROVIDER`) and, for those triage confirms, the claim extraction (`CHAT_PROVIDER` with `REWRITE_MODEL`, with the speaker context so the claim names who and when). The quote guard applies: a claim's quote must be verbatim. Before any call it prints the plan: "up to N triage call(s) ... up to N claim-extraction call(s) ... at most M call(s) in all". No search and no verdict unless `--check K` (at most 5): each check is the fast check (1-2 searches and an evidence judgment) plus the escalation, about 4 calls; it is preliminary, and `run` checks again. `--no-api` skips the pass; with `TRIAGE_PROVIDER=mock` it is skipped too. Answers are cached in `candidates.json` and reused on a rerun under the same provider configuration, so `--add` after a run costs nothing.
7. **Windows**: each candidate gets a clip window aligned to sentence boundaries: it starts 0.4 s before a sentence (one short sentence before the claim is kept when it is close, so "eso" has its referent), extends over following sentences to at least 15 s, then over earlier ones if still short, and never passes 30 s or cuts a sentence. A window transcript (`windows/<id>.transcript.json`, times shifted to the window) lets `run` skip speech-to-text. On the sample, re-transcribing the trimmed clip gave the same 43 words with a median start difference of 0 ms (worst 80 ms).
8. **Output**: `<video>-scout/candidates.json` and `candidates.md`, ranked: confirmed first, then rules-only and errors, then what triage rejected (kept for reference); within each, by score (+4 for a Chequeado match).

Ids are the start time (`c7m31` = 7:31), stable across reruns. Each `run_command` looks like:

```bash
factclip run /abs/discurso.mp4 --start 51.2 --end 70.7 --workdir /abs/discurso-factclip-c0m53 \
  --transcript /abs/discurso-scout/windows/c0m53.transcript.json --speaker 'Laura Ríos' --speaker-role gobernadora --date 2026-12-01 --event 'Acto en la plaza'
```

`run` needs a video file; for an audio-only input the command is printed but there is no picture to render.

### Cost

The rule pass and local transcription cost nothing. The API pass is capped, not proportional to length: with the default cap it makes at most 25 triage calls and at most 25 claim-extraction calls per run, whether the file is 10 minutes or 2 hours (more candidates simply stay `rules_only`). With the planning prices in `SPEC.md` (Decider around $0.02 per million input tokens, about a thousand tokens per call), triage is well under a cent per run; claim extraction is 25 short calls to your `REWRITE_MODEL` (about 1-2k input tokens each), typically a few cents with a small model. `--check 2` adds 2 to 4 Fast Searches ($0.001 each) plus 2 evidence judgments and 2 escalations to `ESCALATION_MODEL`, which dominate. These are order-of-magnitude figures from the repo's planning numbers, not a quote; nothing was spent to measure them. Paid alternative for comparison: ElevenLabs Scribe was planned at about $0.22 per audio hour in `SPEC.md`.

### `candidates.json` (format `factclip-scout@1`)

| Field | Meaning |
| --- | --- |
| `video`, `duration_ms`, `generated_at` | The file scouted (absolute path) and when. |
| `transcript`, `asr` | The cached transcript and the engine that made it. |
| `context` | The speaker context given (`speaker`, `speaker_role`, `date`, `event`, `country`, `term_start`, `note`). |
| `rules_version`, `min_score`, `sentences` | Rule set version (2: change in a measure, claimed scope, wider hypotheticals), score floor, sentence count. |
| `api` | `mode` (`none` or `live`), `reason` when none, `config` (triage and chat provider/model; cached answers are reused only under the same one), `cap`, `check`, `calls` made per lane, `reused` answers. |
| `candidates[]` | Ranked list, below. |
| `.id`, `.rank` | Start-time id (`c7m31`) and position. |
| `.start_ms`, `.end_ms`, `.text` | The sentence in the source file, verbatim from the transcript. |
| `.context_before` | The two sentences before it (sent to triage and extraction). |
| `.score`, `.reasons`, `.figures`, `.topics` | Rule score and why. |
| `.language_warning` | Empty, or why the sentence looks language-mixed (see "Language check"). Read it before running the candidate. |
| `.status`, `.status_note` | `rules_only` (not sent), `confirmed` (triage found a verifiable claim), `not_checkable`, `rejected` (noise gate or a question), `error` (a lane failed; the note says why). |
| `.numerical_or_temporal` | Triage's flag, when it ran. |
| `.standalone_claim`, `.claims[]` | The claim as extraction wrote it (with who and when), and each `{quote, standalone_claim}`; the sentence itself when no extraction model is set. |
| `.check` | With `--check`: `{verdict, confidence, explanation, escalated, sources[]}`. Preliminary. |
| `.queue_match` | `{id, statement, speaker, rating_label, url, overlap}` of the Chequeado item it matches. |
| `.duplicates[]` | `{start_ms, end_ms, text}` of the repeats grouped under it. |
| `.window` | `{start_ms, end_ms, sentences, note}`; `note` says when it could not reach 15 s or the sentence alone exceeds 30 s. |
| `.window_transcript`, `.run_command` | The window's transcript and the command that makes the video. |

### Into the queue (`--add`)

`--add ID[,ID...]` (repeatable) writes the chosen candidates into the queue file after the run, with `--add-status` (default `clip_saved`, since the file is on disk):

- A candidate that matches a Chequeado item fills that item instead: `clip_path`, `start`, `end` (the window), a note "scouted at 7:31 in file.mp4", and `scout`. It keeps the independent reference.
- Otherwise a new item with `origin: "scout"`, id `sct-<hash of file and time>`, `statement` = the sentence, `speaker`/`said_on`/`context` from the scout context, `score` = rule score × 10, `clip_path`/`start`/`end` = the window, and `scout` (below). Adding it again updates the same item.

Then `factclip run --item sct-...` works like any queue item: it trims to the window, uses the window transcript (no speech-to-text), takes role, country and term start from `scout.context`, and links no published check (`reference` stays empty, since there is none).

## Footage sources (`factclip sources`)

`factclip sources [ID] [--json] [--file PATH]` prints `clip/factclip/footage_sources.json`: official and archive places to get footage of Argentine politics, written by hand (not scraped) and meant to be edited. Each entry (`factclip-sources@1`) has `id`, `name`, `url`, `url_status` (what loading it returned and when), `also` (related pages and official channels), `offers`, `licence` (short), `licence_confirmed` (a quote of what the site itself says, empty when nothing was found), `licence_url` (where that quote is), `must_ask` (what to ask and of whom), `contact`, `attribution`, `eras`.

As checked on 2026-12-22:

| Source | Reuse terms found on the site |
| --- | --- |
| Casa Rosada (discursos, videos, YouTube channel) | Confirmed: footer "Los contenidos de Casa Rosada están licenciados bajo Creative Commons Reconocimiento 2.5 Argentina License". Ask whether it covers the embedded YouTube videos. |
| Argentina.gob.ar | Confirmed: CC BY 4.0 for the portal's contents "excepto cuando se declare lo contrario". |
| Senado (Senado TV, versiones taquigráficas) | None found; ask. |
| Diputados (Diputados TV) | Site refused automated reading (403); nothing confirmed; ask. |
| Televisión Pública | None found; ask. |
| RTA historical archive (Prisma) | Confirmed: all rights reserved; paid licences, but its reglamento allows free use, paying only copying, of records of official activity "con el alcance y restricciones que las autoridades respectivas hayan impuesto". Ask per item. |
| Archivo General de la Nación | No reuse terms for footage found; paid copies; the audio/video request was suspended for a system update on the day checked; ask. |
| Biblioteca del Congreso | None found. |

The tool still never downloads video: you get the file, under the terms that apply, and give `scout` or `run` the local path.

## Export: a folder ready to upload

```bash
python -m factclip export clip-factclip                 # or a cards.json path
python -m factclip export clip-factclip --cover-at 0:12 -o ~/exports --name bianco-salario
```

It refuses, with exit code 3, when: an included card is not reviewed; there is no included card; the video is a draft (`draft` in its name); `cards.json` is newer than the render (edited after rendering); the video is not 1080x1920, its length does not match the reviewed cards' timeline (within 100 ms), or it does not end on a final sourced fact of at least 3 s; a card has no source; the designed cover is missing or older than `cards.json` (without `--cover-at`); the folder already has files (pass `--force`).

`exports/<item id or workdir name>/`:

| File | What |
| --- | --- |
| `video.mp4` | Re-encoded: H.264 High profile, level 4.1, yuv420p, 1080x1920, 30 fps constant, CRF 18 capped at 12 Mb/s, BT.709 tags, AAC-LC 192 kb/s 48 kHz stereo, `+faststart` (moov first). Audio is loudness-normalized in two passes with ffmpeg `loudnorm` to −14 LUFS integrated, −1.5 dBTP true peak, LRA 11 (linear mode from the first pass's measurement). −14 LUFS is the usual short-form target; the platforms do not publish one. |
| `cover.jpg` | The designed cover render wrote (`<video>.cover.png`), as JPEG; or a frame grabbed at `--cover-at`. |
| `caption.txt` | Template text in Rioplatense Spanish, in this order: the search phrasing ("¿Es cierto que no aumentó el desempleo? Qué dijo Pérez y qué dice el INDEC."), the attributed claim with date and event, the verdict with its mark and the explanation, the data (before/after with periods, or said versus data), the context line marked as later data, "Fuentes: ..." (primary source first, "vía" the intermediaries), the full quote, "Chequeado lo calificó como «X»." when linked, the disclosure ("Chequeo asistido por IA, revisado por una persona. Los links están en el primer comentario.") and the hashtags. No URLs. At most 2,200 UTF-16 units; when longer it drops later explanations, then shortens the head, never the disclosure or the tags. No model is called. |
| `hashtags.txt` | 3 to 5, specific: the topic (`#desempleo`), the person (`#Perez`), the series (`#AlDato`), the country and, if room, a second topic. |
| `sources.txt` | Formatted as a first comment: "Fuentes del chequeo 👇", then for each card with a known producer, its primary document first ("• INDEC — Mercado de trabajo ... (tercer trimestre de 2025): URL", or "[documento original no encontrado; dato citado por los intermediarios]"), then its intermediaries ("  vía Chequeado — título: URL"); then every other source URL once, plus the Chequeado article, the full quote when the caption had to shorten it, and the disclosure. The caption's "Fuentes:" line follows the same order ("INDEC (vía Chequeado)"). Paste it as the first comment or in the description. |
| `checklist.md` | What export verified (all reviewed, final render, every card sourced, caption length, duration, Chequeado attribution) and what a person must tick: watched it all, quotes match the audio, the disclosure on the final card and in the caption, the identity strip names the right person and date, cover fair, set the cover by hand in the app (at the time the checklist gives), right to use the clip, privacy chosen by hand, sources posted, Chequeado's rating reported accurately, and every tool/Chequeado disagreement resolved. |
| `manifest.json` | ffprobe of `video.mp4`, loudness before, the cover used, the end card in ms, caption length, the `reference`, warnings. |

The disclosure ("Chequeo asistido por IA, revisado por una persona") is on the final card and in the caption; the series mark is on every frame.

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
cd clip && ../backend/.venv/bin/python -m pytest      # transcript, cards, framing and timeline, time map, analyze (mock), selection, context and period checks, video copy, primary source, run, discover, queue, scout and sources, export, and the amended edit (cut, strip, headline, before/after, schedule, final card, caption, voice mix, picture checks)
cd backend && .venv/bin/python -m pytest              # includes test_elevenlabs_batch.py and test_local_asr.py
```

No test calls a vendor or Chequeado. The local transcriber's tests use stand-in models; two real tests transcribe a `say` sentence, each skipped unless its package (parakeet-mlx, mlx-whisper) and downloaded model are present. Scout runs with fake lanes, a fake transcriber and stubbed ffmpeg. The batch Scribe client is tested over `httpx.MockTransport`; discover runs against saved response shapes in `tests/fixtures/chequeado/` through a fake transport and a fake clock; video copy uses fake chat clients. Two tests need Chrome: a real draft render of a generated clip (`test_run.py`, also needs ffmpeg) and a check that scene frames come out the same in any order (`test_timeline.py`); they are skipped when the tools are missing. Every other clip test runs without them.

## Known limits

- Scout's rules are keywords. They miss a claim with no figure, measure, change or superlative ("no aumentó el desempleo durante nuestra gestión" scores, "les devolvimos la esperanza" does not) and can rank up a figure in a joke; the API pass (noise gate) and you catch the rest. The language check is a word list: it does not catch a drift into Spanish-looking nonsense, and it flags a quoted English phrase. Sentence boundaries come from ASR punctuation; a run-on without punctuation is cut at pauses or 60 words.
- Scout's windows are sentence-aligned, not shot-aligned: a window can start on a cutaway or a reaction shot.
- The local transcriber was measured on synthetic speech and one real 102-minute speech (Whisper: 31 of 31 checked figures right, against a published text rather than the audio; two slips elsewhere, see "Local transcription"). Rallies with heavier crowd noise and speakers who talk over each other are harder; listen to the figures in the clips you publish. It has no diarization. Whisper's word times are coarser than Parakeet's (median 373 ms off at sentence starts on the sample).
- The batch Scribe request follows the API reference as read on 2026-12-21. It has not been run against the live API. The reference gives no list of model ids (its examples use `scribe_v2`) and no maximum duration.
- Turn segmentation and quote timing come from word timestamps. If diarization merges two people, fix `speaker_id` or the times by hand.
- Findings are shown one at a time. A finding that does not fit a pause plus a still of at most `max_still_s` waits for the out point (with its `excerpt`). Several such findings run back to back there, so a clip with many claims gets long; cut it shorter or drop cards.
- The cut is a heuristic over word timings and punctuation. ASR punctuation and pauses decide sentence and clause boundaries, so a missing comma can move the in point; review prints the reasons, and `in_ms`/`out_ms` are meant to be edited. It never splits a word, but it can keep a clause that changes the reading ("sino …"); `kept_clause` flags that.
- When the source ends before the final card, its last frame is held under the fact and the final card (the punch-in keeps moving). A longer clip keeps the picture playing; review prints the held time.
- The corner-logo check samples 12 frames for static, high-contrast detail. A static background can trigger it and a semi-transparent or animated logo can escape it.
- The headline check compares words, not meaning: it blocks a dropped or added negation and reordered words, but a skipped qualifier word inside the span can still pass. Read it against the quote.
- Period guidance is a prompt and a date tag, not a proof. A judge can still read a source's period wrongly, so a card with confident `supported` and no flags is not verified; the flags only catch what dates and wording show. Evidence dates are the search results' own `date` fields: a source without one, a publication date that differs from the period it describes, and a verdict served from the claim cache (no new evidence recorded) all show up as "not confirmed" or go unnoticed.
- `--term-start` is free text, and only a date, "mes de año" or a bare year is compared with source dates. Anything else is still given to the prompts but not checked.
- The ranking is a keyword heuristic (figures, dates, measured quantities, doctrinal verbs). It can misjudge a card; that is why dropped cards stay in the file with the reason.
- Primary-source verification reads search snippets, not documents. A PDF whose text the snippet does not expose (or a figure in a table) gives "figure not confirmed" or "not found" even when the document has it; review then says UNVERIFIED and a person checks it. Only the institutions in `INSTITUTIONS` get a domain search. A cached verdict has no recorded snippets, so its primary source rests on source titles only.
- The video-copy check catches invented figures, not invented words: a rephrasing that changes a qualifier passes it. Read the on-screen text against `pipeline_explanation`.
- A verdict needs a pause of about 4 frames plus 70 ms; render cannot see cuts, music or reaction shots, so a still can land on one. Set `editorial.freeze: false` to never insert a still.
- Framing is one focus point per clip, set by a person; there is no face detection and no per-shot framing. Non-square pixels (SAR) are ignored.
- Copy over its limit is drawn condensed and named in a render warning; edit it. The template fallback for the fact can drop a qualifier when it cuts to 42 characters.
- Pixel (0, 0), under the platform UI, is left transparent in every overlay frame so Chrome keeps the alpha channel.
- Rotation metadata is honored through ffprobe and ffmpeg autorotate. Variable frame rate sources are resampled to 30 fps.
- Discover sees only Chequeado's newest 10 notes and the first page of the statement-check archive per run, because robots.txt disallows query strings (no paging). Run it every day or two to keep up.
- Extraction follows Chequeado's markup as of 2026-12-21 (title patterns, `calificaciones-*` classes, ClaimReview, `c-nota__content-from-editor`). A redesign can break it; the fixtures show what it expects.
- Roundups and promise trackers have no single rating or statement; the queue flags them and you pick the statement.
- Search links are a starting point. The tool cannot tell whether an X or Instagram post contains the video.
- The statement match is lexical (45% of content words). A paraphrased card may not match; review then says no card matched.
- ffmpeg 9.1's native AAC encoder stalls at 192 kb/s on mono input, so trim and export always write stereo.
