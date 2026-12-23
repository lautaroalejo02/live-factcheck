# Floating monitor

Open [floating-mock.html](floating-mock.html) directly in Chrome. The top bar and fictional broadcast belong to the viewer. **Siguiente** cycles through scenarios. The monitor itself lives in a declarative shadow root. All data is illustrative. Capture, replay and connection changes are simulated. Source disclosures reveal the supplied URLs locally so the demo never needs a network request.

## Watching and reading

Use the pill for watching and the expanded monitor for reading. First invocation opens the idle monitor. Keep the chosen size during a session. Never expand on speech, a verdict, a merge or an error. The waveform check doubles as a move handle, leaving the rest of the header for status and session controls.

| Part | Geometry and behavior |
|---|---|
| Host | Fixed, initially 3vw from the right and 14dvh from the top. Clamp to an 8 px viewport inset. No backdrop or full-screen hit target. |
| Pill | 44 px tall, content width (about 268 px in the listening example), 30 px radius. Show the connection/session dot and label, unread fact count, latest fact symbol and expand arrow. Omit the symbol before the first verdict. Include the verdict name and count in the expansion button’s accessible name and tooltip. |
| Monitor | 388 px wide, capped at viewport width minus 16 px. Content height up to 70dvh, 22 px radius. Preserve the nearer horizontal edge when changing size. |
| Header | 50 px tall, 26 px mark, minimum 32 px control height. Drag from the mark or free header space. The status button opens **Servidor** in either size. |
| Lanes | 40 px strip. Keep the primary count filled and the selected lane underlined. Below 381 px stack counts under labels. |
| Feed | Scroll independently, 10 px gutters and gaps, 14 px card padding, 15 px radius, 10 px internal gaps. Keep at least 106 px for the feed and allow outer scrolling on short viewports or long errors. |
| Transcript | 66 px dock with latest speaker and one ellipsized line. **Transcripción** replaces the line with a scrollable list up to 17dvh or 148 px. No change to host height when already at the cap. |

## Tokens

| Use | Value |
|---|---|
| Shell / card / dock / divider | #101624 / #1b2436 / #151e31 / #354159 |
| Heading / body / metadata | #f6f8ff / #d5def2 / #adb9d2 |
| Selection / links / action | #729bff / #a6c4ff / #315bdf with white text |
| Active / idle / error dot | #59edc4 / #a6b3cf / #ff8aa9 |
| Supported · circled check | #74f2cf on #103e39 |
| Refuted · octagonal cross | #ff9fb9 on #502139 |
| Misleading · half disk | #dab4ff on #422a62 |
| Uncertain · diamond question | #edf3ff on #323e55 |
| Edge / elevation | 1 px #ffffff38, shadows 0 16px 48px #0007 and 0 3px 10px #0003 |
| Type | system-ui, -apple-system, Segoe UI, sans-serif. Body 14/1.43, quote 18/1.3 weight 640, secondary quote 16, primary tab 15, claim and transcript 13, metadata 12. Use ui-monospace, SFMono-Regular, Consolas, monospace for ranges and latency. |

Use solid surfaces. On hover-capable devices fade the whole widget to 96% opacity when neither hovered nor focused. Keep warnings fully opaque. Transition opacity over 160 ms. A visible arrival rises into place from 4 px above over 180 ms ease-out. Pulse only the active dot’s halo over 2 s. Under reduced motion remove animations and transitions. Dragging and scroll restoration are immediate.

## State and data rules

- Keep connection and session independent. **en espera** offers **Capturar pestaña** and **Reproducir ejemplo** with the connected hint. While **conectando** or **sin conexión**, disable both. Offline expands the address field within the open monitor, shows the persistent connection alert and retains results. Enter or blur trims the address and restores the local default for blank input. Use the existing extension settings and local socket lifecycle.
- **escuchando** and **reproduciendo** show **Detener**. **detenido** preserves cards, lane and transcript and restores both starts. An error keeps the translated reason near the controls until resolved. Allow retry while connected. Closing hides the surface and preserves session state. The toolbar action restores it. Keep the browser capture indicator and stop path available while hidden.
- Start on Fact-check. Each tab shows its own total and zero message. Render only received cards, newest first. Keep the exact quote, speaker, original range, labeled standalone claim, explanation and all source titles. In production use ordinary underlined links opening in a separate tab with noreferrer. Keep confidence separate from review and latency. Use the current formatters, including sub-millisecond times. Omit absent values. Map explicit false review to **sin revisión**. Use the neutral secondary treatment for rhetoric and **Posible contradicción**, with **Antes**, earlier quote and earlier range.
- Unread counts include only new fact cards received while hidden, minimized, on another lane or away from the top. Reset on viewing the expanded fact feed within 4 px of the top. Never switch lanes automatically. Save each lane’s first visible alert ID and pixel offset before prepending. Restore after layout. Offer a jump button until the reader returns to the top. **Nuevo chequeo** starts partway down and inserts a fact after 1.4 s. **Minimizado** seeds two unread checks.
- Follow transcript updates only within 8 px of the bottom. Revise by utterance ID. Italicize partial speech and keep the drawer stable. **Unificar voces** shows a temporary diamond speaker on recent turns, then folds it into the circle speaker after 2.2 s. Apply canonical speaker IDs, labels and symbols everywhere, including inactive lanes and the ticker. Preserve card IDs and scroll anchors.

## Injection and access

Mount only the widget in an isolated shadow root with explicit language, direction, font, box sizing and color scheme. Keep icons local. Render provider text as text nodes and validate source URLs. The mock’s string templates use fixed fixtures only. Re-clamp after resize, zoom, drawer changes and fullscreen transitions. In fullscreen, mount inside a visible fullscreen container when possible. A native video element may require a separate browser surface.

Use pointer capture on primary drag, release on cancel or loss, and limit touch-action suppression to the handle area. Arrow keys on the handle move 10 px or 40 px with Shift. Keep player shortcuts from intercepting widget keystrokes. Leave all space outside the host interactive. No focus trap. Restore focus to the corresponding button after a size change. Use a 2 px #b6d5ff focus ring, roving tabs with Left/Right and Home/End, a labeled focusable tabpanel and a keyboard-scrollable transcript. Announce session changes politely and errors once. Avoid announcing partial revisions.
