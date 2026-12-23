# Harness (dev only)

Two pages that render the real components outside Chrome so they can be screenshotted and scripted. Neither is part of the extension build and neither ships anything.

- `index.html`: the side panel (`PanelView` and everything under it) with hand-built state, at 320, 380 and 480 px in both themes.
- `overlay.html`: the real overlay bundle entry (`overlay/main.tsx`: host, port replica, floating shell) over a fake video page with hostile page styles. A shim in `chrome-shim.ts` fakes `chrome.runtime` ports and `chrome.storage.local` (backed by `localStorage`), and opens the shadow root so scripts can reach in. Nothing else about the widget changes.

```bash
cd extension
HARNESS_OUT=/tmp/harness npx vite build --config ../design/harness/vite.config.mts
cd /tmp/harness && python3 -m http.server 8793 --bind 127.0.0.1   # check the port is free first
```

Panel: `http://127.0.0.1:8793/index.html?scenario=listening&lane=fact_check`. Scenarios: `idle`, `listening`, `replaying`, `stopped`, `offline`, `offline-results`, `connecting`, `error`, `empty`, `long`. Lanes: `fact_check`, `rhetoric`, `contradiction`. `window.harness` offers `addAlert`, `addLine`, `reviseLast`.

Overlay: `http://127.0.0.1:8793/overlay.html?scenario=live&reset=1`. Scenarios: `live`, `pill`, `idle`, `empty`, `replay`, `arrival`, `merge`, `stopped`, `offline`, `offline-results`, `connecting`, `error`, `server-error`, `elsewhere`, `long`. `reset=1` clears the stored position and collapsed state; leave it off to test persistence across a reload. The scenario is applied before the overlay connects, like a real engine whose first snapshot already holds the session. `window.harness` offers `apply(name)`, `dispatch(action)`, `snapshot(state)`, `toggle()` (the toolbar click), `drop()` (drop the ports), and `sample`.

All data is illustrative. Capture, replay and server changes are simulated.
