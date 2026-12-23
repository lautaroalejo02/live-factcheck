# En foco

Open [the prototype](tiktok-motion.html) directly in Chrome. Scrub or use the six beat buttons. **Portada** toggles a separate still. The illustrated speaker, date, numbers and publishers are fictional. The prototype is silent. The audio recipe below is for the mux. The demo assumes a reviewed export to show the final disclosure. Keep the fictional marker on any recording of this example.

The question sets up a number. The speaker says it, the stamp lands, then two bars show how far apart the figures are. Each stamp leaves its shape in the top line. By the end, that line is an index to four findings. The subject of every finding is a statement. Never attach a cross to a face, select a reaction shot for ridicule, or imply intent.

## Edit map

30 fps, 1080 × 1920, progressive. Intervals include their first frame and exclude their last. This deliberately dense example shows all four outcomes. Use fewer checks when speech or evidence needs more time. The four pauses between utterances represent available reading time in an edited source. Only the first impact adds time.

| Output frames | Seconds | Picture and sound |
|---|---|---|
| 0–54 | 0–1.80 | Open on the speaker and the complete question “¿Entregaron 800 viviendas?”. The number hits on frame 6. A verified role and date give context. Clear the hook over frames 47–54. |
| 54–126 | 1.80–4.20 | Show the exact quote. Highlight “Entregamos 800” then “viviendas.” at frame 90. Speech ends at 122. Keep four frames of air. |
| 126–138 | 4.20–4.60 | Hold source frame 125 and pause source sound for 12 frames. Stamp Refutado, contact at 130. The topic replaces the caption in this speech gap. |
| 138–213 | 4.60–7.10 | Resume at source 126. The difference between 800 and 320 is fully drawn at 150. Leave the publisher and explanation up through the handoff. |
| 213–306 | 7.10–10.20 | Second quote, caption change at 253. The first cross stays in slot 01. |
| 306–393 | 10.20–13.10 | Engañoso. Explain that renovations are included. No second hold. |
| 393–486 | 13.10–16.20 | Six neighborhoods, caption change at 437. |
| 486–573 | 16.20–19.10 | Respaldado. The map covers all six. Same impact and reading weight. |
| 573–666 | 19.10–22.20 | Completion date, caption change at 614. |
| 666–750 | 22.20–25.00 | Incierto. Explain the missing deadline without asserting that work will be delayed. |
| 750–900 | 25.00–30.00 | Stop the source. Four labeled results, three distinct publisher/domain pairs and “Seguinos para más chequeos”. Hold the completed composition for 122 frames. |

## Clock and compositing

Expose the equivalent of `renderFrame(outputFrame, horizontal, styleIndex, cover)`. The HTML uses a canvas so the illustration and overlay can be inspected together. Only the player uses requestAnimationFrame. Use integer frame indices throughout and sample at frame start. The prototype's caption pages are keyed in output frames, with equal word spacing solely for the fictional reading. Production captions use the original word timestamps on the source clock.

- Example source length is 738 frames (24.6 s). For output f before 126 use f, for 126 through 137 use 125, from 138 use min(f − 12, 737). Inverse mapping for events at source frames ≥126 adds 12. Schedule the stamp on the insertion boundary before shifting subsequent events. End duration is additional. Never shift a word twice.
- In the timeline, snap speech ends **up** to a frame. Choose a clean pause at least four frames after the last word and after at least 36 frames of readable quote. Use at most one hold, on the lead claim. Skip it if the boundary is inside speech, music, a cut or a reaction that would misrepresent the speaker. Keep the stamp on the output clock. The opening overlays existing lead-in. If speech starts immediately, use a short question above the caption or skip the hook. Never suppress opening words.
- In ffmpeg normalize rotation and fps first. Split video at source frame 126, clone the preceding frame 12 times, concatenate with the untouched remainder, reset timestamps and pad the end. Split decoded 48 kHz audio at sample 201600, insert 19200 silent samples, then resume with every original sample in order. Use 3 ms edge fades within quiet handles to avoid clicks. Pad to the full output duration before mixing cues. No looping a syllable or stretching speech. Apply the source punch inside its crop before compositing the overlay. Keep the text locked to the canvas.
- The existing renderer only holds the tail and reuses static PNGs. Add explicit intervals for every motion below and word pop. Continuous progress changes every frame. Draw that thin line separately during mux using output frame number, or budget for 900 captures. Keep the moving illustration out of production PNGs. For a lower capture budget step progress every 6 frames. Test with impulse audio and a burned source counter at both sides of the hold.

## Geometry and type

Coordinates in output pixels. Keep meaningful pixels inside x 60–930, y 170–1540. Reserve 150 right for actions, 380 bottom for account, music and captions, 170 top for tabs. These are working margins. Check native previews with expanded captions and local UI before posting. Solid surfaces protect all copy on white, black and moving footage.

| Layer | Placement and typography |
|---|---|
| Progress and index | x60 y174 w870 h12. Linear fill (f+1)/900. Header at y201 h80 radius 21. Wave/check mark 53 square. Series or verified context 33/850. Four 30/800 tabular slots centered at x616, 700, 784, 868. |
| Original | Aspect ≤0.85 fills the frame. Check face, signage and original lower thirds after crop. Otherwise use a full-width 16:9 window at y300 h608 with an 8 px seam. Contain other ratios in that window on ink blue when cropping would change context. Keep the upper index outside the picture. |
| Hook | x60 y905 w870 h434 r30. Role/date 32/780, question 106/900, number 152/950 in a 320 × 184 block, noun 92/900. Preserve Spanish punctuation. |
| Caption or topic | Center x495 y984. Caption slab up to 850 × 116, r25. Type 62/850, active inset 19 per side on a 90 high highlight. Topic strip y945 h92, 43/770, only during silence. |
| Evidence | x60 y1070 w870 h212 → 388 r30, 36 inset, 9 px edge. Quote 56/850, kicker 30/800. Stamp 580 × 112, 5 outline, 62/950, 76 icon. Center x396 y1147. Explanation 47/57 weight 750 or 39/720 below bars. Source 32/700 at baseline 1427. |
| Disclosure | x60 y1475 w870 h63. Center 33/680 “Chequeo automático con revisión humana”. Keep through the last frame. |
| End | Heading baseline 444, 120/920. Four 870 × 110 rows from y504 at 124 pitch, labels 41/850, topics 37/670. Sources y1070–1261, 40/740 and domains 33/600. CTA y1330 h108, type 48/820. |

Use system-ui, SF Pro on macOS, Segoe UI on Windows, sans-serif fallback. For locked metrics bundle Inter Variable (SIL Open Font License 1.1), cap weight at 900 and refit after fonts load. Use tabular digits for measures. Shell #101624, dock #151e31, rules #354159, ink #f6f8ff, secondary #adb9d2. The horizontal version uses the entire safe lower field for speech, topic, evidence and disclosure. Keep the area beneath that quiet for platform text.

| Series | Accent / action | Composition |
|---|---|---|
| Pulso | #a6c4ff / #315bdf | Left stamp, blue number and CTA. |
| Índice | #59edc4 / #126058 | Right stamp centered at x594, left evidence axis. Mint speech highlight. |
| Noche | #dab4ff / #523383 | Left stamp, violet number and seam. |

| Verdict | Shape | Ink / solid fill |
|---|---|---|
| Refutado | Octagon with cross | #ff9fb9 / #502139 |
| Engañoso | Outlined circle, left half filled | #dab4ff / #422a62 |
| Respaldado | Circled check | #74f2cf / #103e39 |
| Incierto | Diamond with question mark | #edf3ff / #323e55 |

Keep glyph, label and palette together on evidence and recap. The compact index repeats the glyph in the same numbered slot. Series color never changes verdict meaning.

## Motion score

All times below are frames. Let E(a,n) = 1 − (1 − clamp((f − a)/n, 0, 1))³. Interpolate position and opacity with E unless marked linear. Use fixed anchors and compute from scratch on every seek.

- Hook number scale 0.78 + 0.27 E(0,6) − 0.05 E(6,4). Keep the words readable on frame zero. Hook opacity 1 − E(47,7).
- Quote rises 30 px and fades in over 8. For each word starting at w, scale 1 + 0.075 E(w,2) − 0.075 E(w+2,3) around its own center. Move the solid accent immediately, with shell text. Earlier words stay white, upcoming words secondary. Reserve widths before motion. Use color only for words shorter than 5 frames. Group 2–5 words by sense, retain punctuation, avoid splitting quantities and units. Clear at phrase end. For continuous speech keep the caption lane live, move the previous subject into the evidence panel or omit that strip.
- At verdict V, grow the quote surface to 388 over 6. Stamp scale 1.18 − 0.22 E(V,4) + 0.04 E(V+4,4), rotation −3.15° to level over 7, alpha linear 1/3 to 1 over the first three samples. Contact V+4. Replace the corresponding number with a glyph, radius 33 → 26 over 6. First source only, scale 1 + 0.075 E(V,5) − 0.075 E(V+12,10) about the subject. Disable when it clips context. No shake, flash or luminance inversion.
- Explanation, evidence and credit rise 16 and fade in from V+6 over 8. Bars start V+8 and V+11, each draws over 13 from the same zero, width 401 × value/max, height 23. Print final digits immediately so no intermediate number can be screenshotted as a finding. Both bars use the same unit, geography, population and period. Fade the panel over the final 7 frames before the next quote or recap.
- End background fades from the held picture over 7. Rows rise 26 and fade over 8 starting at offsets 3, 6, 9, 12. CTA rises 22 and fades over 9 at +19. No exit fade. For a low-motion export remove scale, rotation, translation and hold, show complete bars and use 4-frame dissolves. The prototype starts paused under reduced motion.

## Editorial constraints and exceptions

- Use included cards in source order. Apply the existing review gate. Drafts always show “BORRADOR · SIN REVISIÓN” and “Chequeo automático” in place of any positive review language, including on the cover and recap. Retain the watermark across cuts. Never display diarization IDs. Omit unconfirmed names and dates. The question is editorial copy, never a fabricated quotation. Keep exact transcript words between quotes.
- Strict cards v1 has no comparison pair, recording date or editorial hook. Use a separately reviewed design input keyed to card ID and source revision, or formally version the schema. Require explicit hook, attribution, period, two values, unit and evidence reference for the relevant treatments. Recheck after edits. Without these, fall back to the reviewed quote, explanation and publisher. Never mine a second number from prose. For negatives, ranges, different periods, incompatible denominators or zero maximum use explanatory text. Format real numbers with es-AR conventions.
- Production reading budget after reveal is at least 75 frames and preferably 12 frames per explanation word, whichever is longer. Keep the previous finding while the next speech is captioned. If its quote would miss the window, use the verbatim captions as its quote, then show its clearly named subject and verdict in sequence. Never stamp early or overlay two full findings. For overlaps with ambiguous speakers, queue a labeled recap after speech or split the edit for review. Extend the tail to meet reading time, up to a cap (6 s by default); beyond it shorten every reading budget by one factor, never under 1.5 s, and tell the reviewer. With more than four findings use pages of four slots plus a completed count and recap every item. For zero findings omit the score and use “Sin chequeos en este clip”.
- Measure before playback. Wrap quotes to three lines at 44 minimum, explanations to three at 36 minimum, credits at 30 minimum. Size the explanation by height too: the panel must end above the disclosure (y 1460), so take the largest size whose wrapped panel fits; past the minimum, split it into evidence pages at sentence ends, shown in equal shares of the reading time with a small "1/2" beside the credit. Split captions into shorter pages before reducing below 48. For overflow remove decorative padding, use a second evidence page or return for copy editing. Never truncate a qualifier. Show primary publisher on impact and all distinct names and verified bare hosts in the recap. Missing source gets “Sin fuente citada” and a review flag. Paginate beyond four results or three publishers, 5–8 seconds per page. Keep the disclosure on every page.
- Cover uses frozen source 125 in this demo, a settled question at x60 y818 h524 and the full Refutado stamp centered at y1267. Export separately at 1080 × 1920. Check the central square y420–1500 and the 3:4 crop. Use the actual reviewed lead outcome. Never reveal future outcomes in the opening frames.

## Original audio cues

No music or sampled material. Use 48 kHz mono oscillators or fixed-seed noise, centered in stereo. Calibrate to active speech around −16 LUFS before mixing. Levels below are peak offsets from the measured peak of nearby clean speech. Limit the final mix to −1 dBTP. Audition on a phone and in mono.

| Onset | Recipe | Relative peak |
|---|---|---|
| Frame 0 and V−3 | 100 ms seeded white noise through 650 Hz high-pass and 3 kHz low-pass. 65 ms rise, 35 ms fall. | −18 dB |
| V+4 | 115 ms sine glide 165 → 82 Hz with 3 ms attack and exponential decay. Layer 12 ms of 1.8 kHz filtered noise 9 dB below the sine. Same sound for every outcome. | −10 dB during hold, −16 dB under speech |
| First V+11 and V+24 | 36 ms sine at 950 Hz then 1180 Hz, 2 ms attack and 34 ms fade. | −21 dB |
| End +19 | 140 ms 520 Hz sine with 780 Hz partial at −9 dB, 5 ms attack and soft tail. | −18 dB |

Generate with ffmpeg aevalsrc or anoisesrc, filters and afade. Delay by onset frame × 1600 samples, mix after inserting holds, disable automatic mix normalization. Omit cues over important consonants and skip repeated hits within 30 frames. Caption pops are silent.
