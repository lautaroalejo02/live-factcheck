# Panel harness (dev only)

Mounts the real side panel components (`PanelView` and everything under it) with hand-built state, outside Chrome, so the panel can be screenshotted at 320, 380 and 480 px in both themes. It is not part of the extension build and ships nothing.

```bash
cd extension
HARNESS_OUT=/tmp/panel-harness npx vite build --config ../design/harness/vite.config.mts
cd /tmp/panel-harness && python3 -m http.server 8791
```

Open `http://127.0.0.1:8791/index.html?scenario=listening&lane=fact_check`.

Scenarios: `idle`, `listening`, `replaying`, `stopped`, `offline`, `offline-results`, `connecting`, `error`, `empty`, `long`. Lanes: `fact_check`, `rhetoric`, `contradiction`. The page exposes `window.harness` (`addAlert`, `addLine`, `reviseLast`) to exercise arrivals and partial revisions. All data is illustrative.
