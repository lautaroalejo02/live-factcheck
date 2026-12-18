# Live Factcheck

Local prototype for watching a video and marking checkable claims, dodged questions, a short list of fallacies, and possible self-contradictions. A Chrome side panel captures tab audio. A FastAPI process on `127.0.0.1` does the transcript and the three alert lanes. Nothing in this repo is a hosted web app.

The offline path is the one to run first. **Replay sample** in the side panel (or a `replay.start` WebSocket message) feeds a diarized debate fixture through the same pipeline as live audio. No API keys, no microphone, no credits.

## Repo map

| Path | Read it for |
| --- | --- |
| [SPEC.md](SPEC.md) | Goals, budgets, failure modes, calibration |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Diagram, WebSocket JSON, DuckDB schema, provider interfaces |
| [TASKS.md](TASKS.md) | Parallel implementation tracks for coding agents |
| [AGENTS.md](AGENTS.md) | Commands, replay mode, secrets, file ownership |
| `backend/` | Python 3.11+ service |
| `extension/` | Manifest V3 side panel |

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

In Chrome, open `chrome://extensions`, enable Developer mode, and load `extension/dist`. Click the toolbar icon to open the side panel. The panel talks to `ws://127.0.0.1:8787/ws/session`.

**Replay sample** runs the fixture. **Arm capture** asks the service worker for a `tabCapture` stream id, plays the tab back through `AudioContext.destination` (tab capture mutes the tab unless you do this), and streams 16 kHz mono PCM. Live transcription is not wired yet: without an ElevenLabs key the backend accepts the socket and reports `provider_not_configured`. That is the scaffold, not a failure of the button.

## What the sample replay produces

The fixture is a short debate. The moderator asks about unemployment. Senator A states a rate, misrepresents an opponent, dodges a second question with a whataboutism, tells a joke, and is later diarized as a new speaker who states a different rate. A `speakers_merged` event joins those ids. The pipeline emits fact-check cards (the fast "supported" label is escalated to "refuted" before display), rhetoric cards, and one possible-contradiction card that appears only after the merge. The joke stays in the transcript and does not become an alert.

## Next step in T3 Code

Clone this repo, open it in T3 Code, and assign the tracks in `TASKS.md` to separate agents. Tracks A–G touch different files. Do not start two agents on `pipeline.py` or the protocol files. Run `pytest` and the extension build before merging a track.
