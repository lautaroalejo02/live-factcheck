# Al dato. Live Factcheck motion v2

Open [the standalone player](tiktok-v2.html) locally in Chrome. Start with **Reproducir**, or jump to **Veredicto** and then **Dato**. **Oír efectos** enables original synthesized cues. There is no voice recording. The illustration, publishers, claims, dates and figures are fictional. Preserve the example label on recordings. Changing the lead outcome loads a corresponding example, including different evidence. It must never become an override for a real card.

**Amended 2026-12-22.** Where this text and the [Amendments](#amendments) at the end disagree, the amendments win. They came from reviewing a real draft: it opened on a stray word, played a fragment after the verdict, hid who spoke and when, and asked a question whose answer contradicted the verdict word.

The edit has three beats. Hear the exact words. Read the judgment on that statement. See the one fact behind it. The question at frame zero previews the first beat. The last fact doubles as the end card.

## Why this reads as current

The first paused frame already asks “¿Entregaron 800 casas?” in the space over the speaker's chest. The number is the largest thing there. A short spoken phrase takes its place, with a solid highlighter moving at the cadence of the voice. This uses the visual grammar of creator-edited interview excerpts, where a viewer can join mid-sentence with sound off. A hard cut to a large word, a dry low hit and a brief pause give the judgment its own time. The same word then moves aside for the answer. “Dijo” and “El dato” take less effort to scan than a chart legend.

The Spanish uses local fact-check vocabulary and everyday nouns such as “casas” and “colectivos”. Keep local phrasing already in the recording. Avoid forced slang, canned outrage, canned applause, reaction zooms, flags, party palettes, news tickers, scoreboard slots and engagement prompts. The mark sits on the statement below the chin. No treatment implies intent or grades the person. These are design hypotheses for phone viewing, with no claim of measured platform performance.

## Canvas, crop and safety

1080 × 1920 progressive, 30 fps. Coordinates are output pixels from top left. Intervals are half-open. Sample at the start of integer frame f. The player calls `renderFrame(f, {wide, three, result, pair, draft, cover, low, guides})`. Defaults are horizontal, one claim, refuted, figures enabled and other flags off. The transport alone uses elapsed time. A seek, export or reverse scrub must give the same pixels.

**Working TikTok exclusion zones** are the top bar y 0–179, right rail x 900–1079, bottom account/caption/audio zone y 1500–1919 and left gutter x 0–59. All information including outlines stays in x [60,900), y [180,1500). Center copy on x 480. The bottom 420 px carry footage or background only. The red guide tint is inspection-only. Check in native previews with long captions and local UI before publication. These margins are conservative design choices, since app controls vary.

1. Autorotate, square the pixels and resample to 30 fps. For source W × H use scale s = max(1080/W,1920/H). Use an editor-confirmed eye midpoint (ex,ey) per shot, default (W/2,0.30H). Place at left = clamp(500 − s·ex, 1080 − s·W, 0), top = clamp(552 − s·ey, 1920 − s·H, 0). Round crop origins to even pixels for 4:2:0. Keep the crop constant within each shot. No inference about identity.
2. **16:9** at 1280 × 720 uses s = 2.6667, a 405 × 720 source window. In the example eyes (672,207) land at (500,552), source left 484.5 before rounding. A dead-center shot starts at 452.5 with the same left bias. **9:16** at 720 × 1280 uses s = 1.5, preserves every pixel and places (360,380) at (540,570). No added zoom. The example simulates these transforms directly on a neutral vector stand-in. Its head drift and lips are test footage only.
3. Check first, middle, last and extrema of each shot. Keep the entire head inside x 100–880, y 260–800, ideally 310–440 px face width. If a speaker, second person, essential sign or original caption gets cut, or a close-up would put the mark across a face, reframe by hand. Fallback uses a centered cover copy blurred at output σ 44 px, dimmed 35% black, behind a sharp copy. Try sharp scale min(s,max(1080/W,1320/H)), aim eyes at (500,552) and clamp within the output on short axes, allowing blurred fill there. For 16:9 that gives a 1320 px high foreground. If context still gets lost, contain the entire shot at min(1080/W,1080/H) centered at (540,630) over that fill. Review the cut or split it if information would still be obscured.
4. Full-frame black vertical gradient at height fractions 0, .34, .49, .71, 1 with opacities 4/15, 0, 4/15, 11/15, 3/15. The footage stays visible through the bottom. The output overlay retains v1's transparent pixel (0,0).

## Frame score

Both examples last 750 frames (25 s). No inserted freeze inside speech. In the examples the speaker stops four frames before V. Keep the last caption through V−1. For each scene the stand-in source index is min(f,V−1) until the next scene. The three-claim example represents edited excerpts with clean handles and separate stills. Real continuous footage follows the scheduling rules below.

| Single claim frames | What changes |
|---|---|
| 0–51 | Full question on frame 0. Number reaches maximum at 5 and settles at 9. |
| 51–525 | Context in verbatim caption pages. No quote box. |
| 525–606 | “En junio entregamos 800 casas.” Pages begin at 525, 546, 569. Word onsets 525, 535, 546, 569, 586. Last word ends at 602. |
| 606–646 | V = 606. Topic, mark, word and publisher appear together. Impact at 610, settled at 614. |
| 646–654 | Move and shrink the judgment. Remove topic as motion begins. Publisher remains locked. |
| 654–750 | D = 654. Show “CASAS / Dijo 800 / El dato 320” or “Se entregaron 320 casas.” Evidence settles at 663. Hold through 749. |

Single context page starts, with subsequent word onsets in parentheses, are 51, 67, 95(103), 118(129), 160(175), 187(194), 214(224), 254(264), 276(287), 304(319), 332(344), 358(371), 390(401), 421(428), 454(462), 484(501). The illustrative misleading version says “800 casas nuevas” with the last three words at 569, 580, 592. The script in `schedule()` is the exact reading.

| Three claims | Caption pages (word starts) | Full verdict | Move | Evidence through cut |
|---|---|---|---|---|
| Opening | Question 0–45 | | | |
| Houses | 45(55), 66, 89(106) | 132–166 | 166–174 | 174–276 |
| Schools | 276, 309(325) | 363–397 | 397–405 | 405–507 |
| Buses | 507, 528(542), 566 | 594–628 | 628–636 | 636–750 |

Each row starts a fresh excerpt. The last four frames before V are air. Hits land at 136, 367, 598. The alternate first reading changes the last page to 89(100), 112. The examples check a claimed delivery count, six school openings, and whether all 40 buses were new. Two claims use the same first and last structure with the real speech between. No blank slots or cumulative index.

**Adapting to real edits.** Keep original audio, speech order and all transcript words. Use a clean lead-in for the hook. If speech starts immediately, use the complete short question at (480,905), display 96 within 790 px, above captions through frame 45, or use the opening verbatim phrase as hook when space is tight. Respect `editorial.hook: false`. Snap word starts to the source frame, ends up. V is at least ceil(end_ms × .03)+4 and at least 36 frames after quote start. Allow 42 frames from V to D (48 for a single). Budget max(90, ceil(30 × read_min_s), ceil(30 × read_s_per_word × evidence words)) frames from D. Use extra time for longer copy.

If speech continues, keep captioning and defer the finding to the next adequate clean gap or tail. Never freeze a moving mouth, imply an unrelated speaker made the claim or interrupt a qualification. On delayed results replace the topic with a reviewed identifying excerpt, e.g. “800 casas en junio”, and use the correct neutral still. Use separate reviewed cuts when there is no time for all findings within `max_overrun_s`. Warn at review rather than silently dropping words, cutting a source or compressing three checks into one. No music freeze or reaction shot. Maintain a source-to-output frame map for edited excerpts.

## Drawing recipe

System Impact Regular for display on the target Mac, then local Arial Black or system sans. Supporting copy uses system-ui 850 (SF Pro on macOS). Use only installed system faces under the OS license. Do not redistribute proprietary fonts. For reproducible exports bundle Anton Regular for display and Inter Variable 850 for supporting copy, both SIL Open Font License 1.1, include their licenses, await font loading and remeasure. Colors are ink #141512, paper #FFFDF5, accent #C1FF80. Strokes use ink with round joins underneath the fill. Positions below are center/middle text anchors, sizes in px, widths maximum. Canvas `fillText` width limits model condensed display fitting. Check actual ink bounds, including accented capitals, on the export machine.

| Element | Geometry and style |
|---|---|
| Hook | Three centered lines at y 932, 1143, 1350. Display 146/302/146, widths 799/783/775, strokes 17/22/16. Paper, accent, paper. For a nonnumeric hook put one reviewed key phrase on the middle line, display 160–210. |
| Spoken page | Center (480,1128). System 106. Reserve each measured word advance +46, scale the row uniformly by min(1,805/sum). White with 15 stroke. Active ink on accent, rectangle centered on word, reserved width × 142, radius 16. Text y −3 local. Keep the rest of the page in place. |
| Subject | (480,906), system 68, paper with 13 stroke, width 794. |
| Verdict | Center (480,1127). Solid 814 × 242 r14 at local (−407,−125) over an ink copy offset (+8,+10). Shape centered (−314,0). Ink display 205 centered (+70,0), width 622. Uncertain uses two lines at −52 and +47, sizes 100 and 112. |
| Credit | Center (480,1364), paper system 36. Ink r10 underlay from y 1331, height 68, width min(824,measure+40). “Fuente: Registro de Obras · junio 2026”. Visible at full opacity on every frame carrying the judgment, including the cover. |
| Settled evidence | Same verdict at (480,874) × .49. Unit at (480,1002), system 54, width 762. “Dijo” and “El dato” at (274,1080), (677,1080), system 54 width 367. Paper, stroke 10. Figures at corresponding x, y 1212, display 170 paper and 214 accent, width 369, stroke 14. |
| No pair | Replace unit, labels and digits with a single sentence at y 1090 and 1234, display 135 width 804 stroke 15, paper then accent. |
| Disclosure | At (480,1461), paper system 34 on ink y 1433 h59 r9, width min(824,measure+34). “Chequeo automático con revisión humana” only after all included cards pass review. |
| Example and draft | Top-left (64,192), h62 r8, system 34 centered at y 222. Example only “EJEMPLO FICTICIO” in paper on ink w358. Production may omit this or use a confirmed short speaker/date. Draft always takes precedence, “BORRADOR · SIN REVISIÓN” in ink on paper w540. Bottom then reads “Chequeo automático” with “· Ejemplo ficticio” in the demo. |

| Enum | Screen word | Shape in ink with paper detail | Ground |
|---|---|---|---|
| refuted | FALSO | Octagon 112 across, diagonals ±20 stroke 13 | #FF715E |
| supported | VERDADERO | Disk r56, check stroke 14 | #72EFBD |
| misleading | ENGAÑOSO | Triangle 126 × 111, exclamation | #FFB674 |
| uncertain | NO SE PUEDE / SABER | Diamond 132 across, question mark 76 | #FFFDF5 |

“EXAGERADO” has no direct enum. Never infer it from a numeric difference or an external publisher's rating. Retain ENGAÑOSO for misleading. A future narrower label requires a separately reviewed semantic choice. The source provides evidence. Do not attribute the tool's own judgment to it.

### Motion and audio

Use E(t,n) = 1 − (1 − clamp(t/n,0,1))³. All transforms use the centers above. Unlisted transitions are cuts. No flashing fields, strobes or alternating polarity. The highlighter moves between words, with no blinking. Group rapid words to avoid more than three high-contrast pulses in a second.

- Hook accent scale .87 + .16 E(f,5) − .03 E(f−5,4). Current word scale 1 + .05 [E(age,2) − E(age−2,3)] at its own onset. Suppress pop below five frames.
- At t = f−V, verdict scale .72 + .30 E(t,4) − .02 E(t−4,4). At p = E(f−D+8,8), multiply by 1−.51p and subtract 253p from center y. Subject disappears when p > 0. Credit never moves. Wait until D to draw evidence.
- At u = f−D add 14 [1−E(u,7)] to both figure or sentence y positions. Evidence number alone scales .82 + .21 E(u,5) − .03 E(u−5,4). Print final values from the first sample. No count-up.
- **Reduced motion** starts paused. Use fixed size, no word pop, translation, zoom or bounce. Jump straight to the settled evidence layout at D. Keep word highlighting, beat lengths and stills. Audio is opt-in in the player and separately removable with `--no-sfx`.

Synthesize mono sine tones at 48 kHz centered in stereo. Each onset is frame × 1600 samples. Sweep frequency exponentially over the stated duration, attack linearly from zero for 3 ms then decay exponentially to amplitude .00001. Values below are peak dBFS before mastering. Match speech near −16 LUFS, lower cues a further 6 dB under speech and mute any collision with an important consonant. Preserve export's −14 LUFS integrated and −1.5 dBTP ceiling. No cheering, error buzzer, music or per-word sounds.

| Frame | Frequency | Duration | Peak |
|---|---|---|---|
| 5 | 640 → 950 Hz | 74 ms | −22 |
| Every V+4 | 210 → 89 Hz and 1160 → 520 Hz together | 190 and 45 ms | −12 and −21 |
| Every D+5 | 760 Hz | 112 ms | −20 |

## Editorial limits and handoff

Count visible characters including punctuation and spaces. Treat these as generation targets, then measure. If a critical qualifier will not fit, return the copy for review. Keep the full evidence, URLs and reasoning in the review and export files.

| Input | Limit and fallback |
|---|---|
| editorial.hook_question | 7 words, 36 characters, 3 lines, 15 per line. Only figures the speaker used. No invented quote. |
| Caption | 1–3 words, aim ≤15 characters per page, minimum effective size 72. Repage at a word boundary before shrinking. Preserve quantities, units, negatives and transcript punctuation. Keep the original full quote and claim in cards. |
| topic / delayed identifier | 4 words, 22 characters, one line. Use reviewed wording when the claim fallback is too long. |
| explanation | One decisive fact, ≤9 words, ≤42 characters, two lines of ≤21. Preserve time and scope. The visible source line can carry attribution. No extra sentence beside a comparison. |
| compare | ≤5 visible characters per value, ≤18 for shared unit with qualifier. Format es-AR, decimal comma. Only reviewed, comparable figures for the same measure, population, geography and period. Keep signs and precision. Use prose for incompatible values, uncertainty, or a comparison that obscures context. |
| Source / period | One named primary publisher ≤24 characters, period ≤12, complete line ≤46 at minimum 32 px. Match compare.source to sources[].name. Use an approved short name or rewrite. Missing source blocks a public verdict. In draft show “Falta la fuente” in place of the whole verdict and evidence. The publisher is the producer of the data, never an outlet that only reported it: with a resolved primary source the line is “Fuente: INDEC (EPH, 3er trim. 2025)”, dropping the program, then the period, to stay within 46; when no producer is known it credits the outlet as such, “Según Chequeado”. |
| Optional identity / series | ≤18 characters in the example flag geometry. Omit unknown names, raw speaker IDs and unconfirmed dates. Disclosure and draft texts are fixed. |

**Cover.** Use the neutral lead frame V−1, with an editorial check for expression and crop. Move the example/draft label to y 762. Question lines at (480,899) and (480,1019), display 107/128, widths 795/798, strokes 14/16, paper/accent. Verdict at (480,1196) × .86, source and disclosure unchanged. Keep all words within central square y 420–1499 and 3:4 slice y 240–1679. Write the still separately. No spoiler in the opening video.

**Series.** Keep v1 CLI aliases. Pulso is this lime-accent master. Índice uses paper #FFFDF5 for the active word ground, hook emphasis and evidence figure, with a 10 px lime underline 12 px below the evidence digit ink. Noche uses peach #FFD0AF for those three accents and increases gradient opacity at .49 to .40. All use exactly the same verdict colors, shapes, timing and editorial safeguards. Only Pulso is illustrated in the player.

**Renderer changes from v1**

1. Replace the horizontal band in ffmpeg with per-shot crop/fill and safe-face review. Keep all lettering in the transparent scene. The placeholder and guides never enter production.
2. Replace the index, quote panel, topic strip, comparison bars and recap grid with the caption, single judgment and evidence states. Change the video vocabulary locally. Keep the four wire values and original review, period, escalation and attribution checks intact.
3. Update video-copy constraints, preflight size checks and scheduling. Source naming becomes a hard gate. Preserve the scene recorder's change detection, including gradient parameters and word starts. Test random access on both sides of every cut.
4. Replace the recap-duration assumption in review, render and export together. Mark the final sourced proof interval as the end card, validate it and extract the designed cover instead of grabbing a fixed offset. Keep all distinct source URLs in the export package. Update tests for timing, draft language, blank sources, long accented words and cover crops.
5. Replace v1 cue timings and use the same frame map for audio, captions and mux. Verify on a muted phone, in mono and with the right rail and caption overlays visible.

## Amendments

Implemented in `clip/factclip` (README "Stage 2" and "Stage 3" give the fields). Each item replaces what the sections above say on the same point; the rest stands: render never calls an API, drafts are watermarked, a final render refuses unreviewed or unsourced cards, frames are deterministic, text stays in x [60,900) × y [180,1500), 30 fps, at most 3 flashes per second, no figure that the evidence lacks, primary-source attribution with intermediaries as "vía", and no wording that calls anyone a liar.

**A1. Cut to the claim.** The video no longer plays the whole clip. Analyze stores a proposed `cut` (`in_ms`, `out_ms`, `reasons`, `dropped_before`, `dropped_after`, `kept_clause`) in cards.json. In: the start of the sentence, or of a later clause, that leads into the lead claim; the earliest one that puts the verdict by 10 s; it may drop the quote's lead-in, never the clause where the claim headline starts; never inside the previous word. Out: the end of the claim's sentence (its clause when the sentence runs on 6 s past the claim), keeping a following qualifying clause ("pero", "salvo", "sino", the "sino" of a "no solo") and flagging it. Review prints what is cut and why. Targets: verdict at about 7–10 s, total 18–25 s.

**A2. Identity strip.** From frame 0 to the end, top left under the draft label: a lime series-mark box, then `MILEI · 1 MAR 2026` in a dark box, at most 24 characters. It shortens by rule (date to `MAR 2026`, then `2026`, then the name is cut with a period) and is never dropped. `context.speaker_short` sets the name (default: the last word of the speaker's name). The event is an optional second line (≤32 characters), the `series` label (`EJEMPLO FICTICIO`) a third. Replaces the flag.

**A3. The opening is the attributed claim.** Default `editorial.hook_style: claim`: `MILEI: «No aumentó el desempleo»`, large for 45 frames, then a bar above the verdict area that stays through the verdict, the fact and the final card. The headline is the quote's own words in order: ≤32 characters, up to 5 skipped words inside its span, the same number of negations as that span, never starting right after a negation it leaves out. So it may shorten, never change meaning or polarity. The reviewer edits `editorial.headline`. `hook_style: question` uses a positive question whose answer is the verdict ("¿Es cierto que no aumentó el desempleo?" → FALSO): ≤9 words, ≤44 characters, never opening on a negation. Replaces the hook question of frames 0–51 and its compact variant.

**A4. Before/after fact.** A claim with no spoken figure gets `before_after`: two values of the same measure, each under its period at the evidence's precision (`3.er trim. 2023: 5,7 %` → `3.er trim. 2025: 6,6 %`), and the source line `Fuente: INDEC (EPH)` (periods are on the values). Values at 140/150 px display, period labels 40 px drawn above them. The said-versus-data pair stays for claims with a figure. The video-copy step picks the variant and takes values and periods only from the evidence; the number check applies to both.

**A5. Context beat.** Optional `context_beat` after the fact: `DESPUÉS: 8,3 % (3.er trim. 2026)` (or `ANTES`, `CONTEXTO`), ≤40 characters, at least 75 frames, a label chip plus text at y 1378. Labelled as later data, never the basis of the verdict (the caption says so). Off when its text is empty. Reviewer-editable; the model may propose one from the evidence only.

**A6. No dead time.** A mid-video still is capped at `editorial.max_still_s` (0.9 s). A finding that needs more waits for the out point. After the out point the source picture keeps playing muted (120 ms fade), the findings run back to back, then the final card (90 frames), then the video stops. Source speech never resumes after a verdict. When the source runs out, its last frame is held. Replaces "the last fact is the end card" and the 3 s reprise.

**A7. Disclosure.** The always-on "Chequeo automático" goes. A discreet series mark (`AL DATO`) sits in the strip on every frame. The disclosure "Chequeo asistido por IA, revisado por una persona" is in small type on the final card and in the export caption. The draft label "BORRADOR · SIN REVISIÓN" stays on every frame of a draft.

**A8. Picture.** The gradient darkens only where text sits: stops at 0, .16, .40, .52, .68, .80, 1 with opacities .42, 0, 0, .30, .55, .45, .25 (Noche .42 in the middle). Two slow punch-ins on the same shot: 1.00 → 1.04 by the first verdict, 1.04 → 1.08 from the fact to the final card, then held. They are piecewise-linear in the output frame, drawn with a sub-pixel `perspective` warp. Review warns when the fill enlarges the source more than 2× (below 1080p) and recommends a 1080p source. Cover: the frame about 300 ms before the end of the lead quote, or `editorial.cover_ms`, carrying the strip, the claim and the verdict.

**A9. Broadcaster logos.** A heuristic samples 12 frames and looks in each corner for static, high-contrast detail. Review names the corner and says whether the vertical crop shows it. `framing.focus_x` and `framing.zoom` (1–2) move it out.

**A10. Narration.** Review writes `narration.txt` (claim, verdict, the fact with spoken periods, the context). `render --voice FILE` mixes a recording the reviewer made: it starts 10 frames after the fact appears, is matched to the speech's loudness, and the source is ducked 14 dB under it. No synthetic voice.

**A11. Export.** The caption opens with the search phrasing ("¿Es cierto que no aumentó el desempleo? Qué dijo Milei y qué dice el INDEC."), then the attributed claim with date, the verdict and fact, the data with periods, the context, sources (primary first), the full quote, the disclosure and 3–5 specific hashtags (topic, person, series, country). `sources.txt` reads as a first comment. The checklist asks for the cover to be set by hand at the given time.

**A12. Review structure.** Review prints the video second by second: cut, strip, opening, claim bar, speech, each verdict, fact and context, the final card. Then a totals line: length, verdict time against 7–10 s, mid-video stills against the cap, the held frame, and silent time (no source speech).

**Layout used.** Draft label y 192, strip box below it. Claim bar kicker y 812, claim y 878 at 80 px (large opening: 150 px on one line, 136 px on two, 108 px on three). Captions y 1292. Verdict y 1127 at impact, settled y 990. Before/after labels y 1086, values y 1192. Source line y 1300, context y 1378. Final card footer y 1392 and 1442 over an 80% ink panel.

