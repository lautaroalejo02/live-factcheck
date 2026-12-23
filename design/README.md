# On air, with receipts

The mark turns a waveform into a check. Cobalt tracks the live signal, selection and source links. The strongest type on each sheet is the speaker’s actual wording. Read straight down from the verdict to the quote, then compare it with the indented claim and the evidence. The transcript runs along the bottom like captions so speech can continue while the reader stays with a check.

Open [the mock](sidepanel-mock.html) directly in Chrome. The controls outside the panel simulate session, theme and width. At narrow widths the viewport sets the width. The debate is illustrative, and “Sesión larga” repeats it for scroll testing. Only deliberate clicks on source links leave the file. Ship neither the viewer nor its sample renderer.

## Tokens

Use CSS `color-scheme: light dark` and `light-dark()` to follow the system. Only the viewer forces a theme.

| Property | Light | Dark |
|---|---|---|
| canvas / paper | #eff2f8 / #ffffff | #10131b / #191e29 |
| ink / text | #10172b / #313d54 | #f4f6ff / #d4dbeb |
| quiet / line | #55627a / #dbe1ec | #abb7cf / #343d51 |
| blue / wash | #244bd8 / #ebf0ff | #9db6ff / #25345b |
| sea / yes-bg | #006b62 / #d9f8ee | #66e6cf / #113e38 |
| no / no-bg | #b61746 / #ffe6ee | #ff98b5 / #492133 |
| violet / half-bg | #7435b4 / #f2e6ff | #ceaaff / #392653 |
| text / unknown-bg | #313d54 / #e9edf5 | #d4dbeb / #313b50 |
| shadow | 0 2px 6px #1828570a | 0 2px 6px #0002 |

| Token | Use |
|---|---|
| sans / mono | system-ui, -apple-system, Segoe UI, sans-serif / ui-monospace, SFMono-Regular, Consolas, monospace |
| xs / sm / body | 12 px metadata and time, 13 px transcript and claim, 14 px explanation and verdict. Line height 1.45, mono 1.5 |
| secondary / hero / lead / title | 15 px secondary quote, 16 px primary tab, 17 px quote at 620/1.34, 19 px title at 700/1.2 |
| a–e | 4, 8, 12, 16, 24 px. Use 12 between cards and 16 inside |
| small / round | 6 px controls and verdicts, 12 px sheets. Only sheets cast a shadow |
| enter / pulse | 180 ms ease-out, 4 px rise on a new visible check. 1800 ms ease-in-out on live glyph and partial caret |

## Layout and states

- Keep the masthead, tabs, transcript dock and privacy line in the viewport. The remaining space belongs to the active feed. At 320–359 px stack counts under labels, use 8 px feed gutters and 12 px card padding. Allow long labels to wrap. Below 680 px height reduce the transcript to 82 px and allow the masthead to scroll for long errors. Below 540 px allow outer scrolling.
- The connection disclosure opens **Servidor**. Keep Enter/blur, trimming and the local default. Show **conectando** with a dotted ring and disable starts. Offline opens the field, shows **sin conexión** and a persistent alert, and disables starts. Keep session status and connection independent. Preserve existing results if a connection drops.
- In **en espera**, show status, detail, capture and replay. During **escuchando** or **reproduciendo**, replace start actions with **Detener**. Keep any nonempty server detail below status. After **detenido**, retain results, drop the live animation and restore starts. Use a fresh socket for a new session if the previous one is spent. Capture errors leave starts available when connected. Display errors near the controls, with wrapping and no timeout.
- Default to Fact-check. Keep it larger and bolder with a filled count even when another tab is selected. Underline only the active tab. Show each lane’s own zero message. Put the hero title and hint in the empty fact lane. Use the existing transcript placeholder until speech arrives.
- Newest checks first. Follow arrivals only at the top. Else preserve the first visible card and offset by ID, update counts quietly and preserve each lane’s position. Never switch lanes on arrival. The transcript follows the bottom only while the reader is there. Start on a whole turn when it fits. Keep the dock height stable during revisions. Use stable utterance IDs, apply merges and renames to both surfaces, and assign speaker symbols by canonical ID. Pair square and circle with distinct names and colors, extending with triangle and diamond for additional voices. Partial text is italic with a caret.
- Bind the four verdicts to circled check, octagonal cross, half circle and diamond question mark. Keep confidence separate from reasoning review. Show the original time range, exact quote, labeled standalone claim, explanation and every supplied source title as an underlined link. Open sources in a separate tab with noreferrer. Show **revisado** for true, **sin revisión** for explicit false and omit unknown review state. Show supplied lane latency in ms, including the existing sub-millisecond format. Omit absent fields without inventing values. Render only emitted verdicts.
- Retórica uses the translated label, confidence, speaker, range, verbatim quote and explanation. Contradicciones adds **Antes**, its own range and the earlier quote underneath. Always retain **Posible**. Keep secondary verdicts neutral.

## Access and copy

Use native controls, a named tablist with roving focus, arrows, Home/End and a linked focusable tabpanel. Make both scroll regions keyboard reachable. Use a 2 px blue focus ring. Announce status politely and errors once as alerts. Avoid announcing each partial revision. Hide decorative SVG from assistive technology. Disable both animations under reduced motion. Normal text targets 4.5:1 or better. The four badge pairs measure at least 5.56:1 in both themes.

Proposed additions to the Spanish copy are **Transcripción**, **Confianza**, **sin revisión**, the accessible label **Tiempo de chequeo** and **No se pudo conectar al servidor local. Revisá la dirección del servidor.** Keep the existing footer verbatim. The mock retains the current idle detail and transcript placeholder. For production consider “Reproducí el ejemplo o capturá la pestaña del video” when already connected and “La transcripción aparece acá” in place of the first placeholder sentence.

## Deliberate omissions

The tab hints repeat the session state or narrow the meaning of a lane, so the strip keeps names and counts. The server address stays one click away during viewing. No animated level meter, trend chart or invented speaker portraits. The protocol supplies neither amplitude nor identity photos, and the viewer’s attention belongs on the debate. No new data fields, fonts, libraries or provider requests are needed.
