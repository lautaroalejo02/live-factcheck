# Live Factcheck

Local prototype for watching a video and marking checkable claims, dodged questions, a short list of fallacies, and possible self-contradictions. A floating widget over the video page (a Chrome side panel on pages that take no injection) captures tab audio. A FastAPI process on `127.0.0.1` does the transcript and the three alert lanes. Nothing in this repo is a hosted web app.

The offline path is the one to run first. **Reproducir ejemplo** in the widget (or a `replay.start` WebSocket message) feeds a diarized debate fixture through the same pipeline as live audio. No API keys, no microphone, no credits.

## Repo map

| Path | Read it for |
| --- | --- |
| [SPEC.md](SPEC.md) | Goals, budgets, failure modes, calibration |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Diagram, WebSocket JSON, DuckDB schema, provider interfaces |
| [TASKS.md](TASKS.md) | Parallel implementation tracks for coding agents |
| [AGENTS.md](AGENTS.md) | Commands, replay mode, secrets, file ownership |
| `backend/` | Python 3.11+ service |
| `extension/` | Manifest V3: floating overlay over an offscreen engine, side panel as fallback |
| [clip/](clip/README.md) | Offline tool: fact-check a local video clip and render a reviewed 9:16 debunk video |

## Backend

```bash
cd backend
python3 -m pip install -e ".[dev]"
python3 -m pytest
python3 -m uvicorn live_factcheck.main:app --host 127.0.0.1 --port 8787
```

Health check: `curl -s http://127.0.0.1:8787/health`.

Settings live in the environment. Copy `.env.example` and export it if you are wiring a live provider. Empty keys keep the process on replay and mocks. The ledger file defaults to `backend/data/ledger.duckdb` and is gitignored.

## Extension

```bash
cd extension
npm install
npx tsc --noEmit
npm run build
```

In Chrome, open `chrome://extensions`, enable Developer mode, and load `extension/dist`. Click the toolbar icon on the video tab to show the floating widget; a second click hides it. Drag it by the mark in its header, minimize it to a pill with the dash, and move it with the arrow keys once the mark has focus. On `chrome://` pages, the Web Store and PDFs, where Chrome allows no injection, the icon opens the side panel instead, which shows the same state. Both talk to `ws://127.0.0.1:8787/ws/session`; the status button in the header opens the server address field.

**Reproducir ejemplo** runs the fixture. **Capturar pestaña** asks the service worker for a `tabCapture` stream id, plays the tab back through `AudioContext.destination` (tab capture mutes the tab unless you do this), and streams 16 kHz mono PCM. Live transcription needs `ASR_PROVIDER=elevenlabs` and `ELEVENLABS_API_KEY`; without them the backend accepts the socket and reports `provider_not_configured`. That is intentional, not a failure of the button.

## What the sample replay produces

The fixture is a fictional Rioplatense interview about inflation, marked as example data. The journalist asks if yearly inflation is under three percent. The minister states a rate, misrepresents the opposition, dodges a second question, tells a joke, and is later diarized as a new speaker who states a different rate. A `speakers_merged` event joins those ids. The side panel opens on **Fact-check**, with a Spanish verdict badge, the rewritten claim, the spoken quote, the timestamp, the source link, and a latency badge. Rhetoric and contradictions stay on their own tabs. The joke stays in the transcript and does not become an alert.

Live providers for the demo are Scribe v3 Live (`language_code=es`), Jev 1.16, Perplexity Decider v1.3 plus Perplexity Fast, and Anthropic or OpenAI for rewrite and escalation.

## Next step in T3 Code

Clone this repo, open it in T3 Code, and assign the tracks in `TASKS.md` to separate agents. Tracks A–G touch different files. Do not start two agents on `pipeline.py` or the protocol files. Run `pytest` and the extension build before merging a track.
