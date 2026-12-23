# Guide for coding agents

This repo is a weekend prototype skeleton. The contracts and the offline path already run. Your job is one track in `TASKS.md`, on a branch, without editing files another track owns.

## Layout

| Path | What it is |
| --- | --- |
| `SPEC.md` | Product behavior, budgets, failure modes, calibration |
| `ARCHITECTURE.md` | Wire protocol, schema, provider interfaces |
| `TASKS.md` | Parallel tracks, owned files, acceptance commands |
| `backend/` | FastAPI + WebSocket + DuckDB. Package `live_factcheck` |
| `extension/` | Manifest V3 floating overlay over an offscreen engine, side panel as fallback. Load the unpacked build from `extension/dist` |
| `.env.example` | Every setting the backend reads. Secrets stay empty in git |

`backend/src/live_factcheck/protocol.py` and `extension/src/protocol.ts` are the same JSON contract. Change them in the same commit, and update `ARCHITECTURE.md` in that commit. Do not sneak a field in on one side.

## Commands

From a clean checkout:

```bash
cd backend
python3 -m pip install -e ".[dev]"
python3 -m pytest
python3 -m uvicorn live_factcheck.main:app --host 127.0.0.1 --port 8787
```

```bash
cd extension
npm install
npx tsc --noEmit
npm run build
```

Load `extension/dist` as an unpacked extension. Clicking the toolbar icon on a video tab shows the floating widget (a second click hides it); on `chrome://` pages, the Web Store, and PDFs it opens the side panel instead. The widget's **Reproducir ejemplo** button drives the offline demo. Backend health: `curl -s http://127.0.0.1:8787/health`.

`make test` and `make build` from the repo root run those checks.

## Mock replay

Default providers are `ASR_PROVIDER=replay`, `TRIAGE_PROVIDER=mock`, `FACTCHECK_PROVIDER=mock`, `EMBEDDING_PROVIDER=hashing`, `CONTRADICTION_PROVIDER=none`. No API key is required. The demo language is Spanish (`ELEVENLABS_LANGUAGE=es`). Live vendors are Scribe, Jev, Perplexity (Search, Decider, and the Orchestrator chat API), and Anthropic or OpenAI. `CHAT_PROVIDER` is `anthropic`, `openai`, or `perplexity`. A two-key setup (Perplexity + ElevenLabs) runs every lane with `TRIAGE_PROVIDER=decider`, `FACTCHECK_PROVIDER=perplexity`, `CHAT_PROVIDER=perplexity`, `EMBEDDING_PROVIDER=perplexity`, `CONTRADICTION_PROVIDER=decider`. Jev is optional. Do not add Exa.

The backend loads the repo-root `.env`, then a cwd `.env`. Real environment variables win. `backend/tests/conftest.py` turns that off for pytest.

Send this on `ws://127.0.0.1:8787/ws/session`:

```json
{"type": "replay.start", "fixture": "sample_debate", "pace": "instant"}
```

The server streams the fixture in `backend/src/live_factcheck/fixtures/sample_debate.json` through the real buffer, ledger, quote guard, cache, and contradiction retrieval. `pace` `realtime` sleeps on the fixture timestamps. Tests use `instant`.

A second replay on the same socket returns `session_busy`. Open a new socket.

Live audio is accepted only after `session.start` with `mode: "live"`. Without `ASR_PROVIDER=elevenlabs` and `ELEVENLABS_API_KEY`, the server replies once with `provider_not_configured` and stays up. That is intentional. Do not point the extension at a hosted URL.

## Rules that keep lanes from lying

- A fallacy, dodge, or contradiction quote must occur verbatim in the transcript (`quote_verbatim`). Whitespace may collapse. Case may not change. Quotes shorter than 12 characters are dropped.
- Do not show a fast `supported` verdict until escalation returns. Numerical, temporal, uncertain, and low-confidence verdicts also escalate (`should_escalate`).
- Irony, jokes, hypotheticals, and quotations are a noise gate. They do not become alerts.
- Clarity labels are `clear`, `ambiguous`, `non_reply`. Alert on `non_reply` at `RHETORIC_MIN_CONFIDENCE` (0.75). Alert on `ambiguous` only at `AMBIGUOUS_MIN_CONFIDENCE` (0.85).
- One primary fallacy per turn, from the closed list in `taxonomy.py`.
- Speaker merges rewrite ids in the buffer, the ledger, and the extension state (lines and cards). Contradiction search uses the canonical id.
- The hashing embedder (`EMBEDDING_PROVIDER=hashing`, the default and what pytest uses) is lexical. It is not a semantic model; do not describe its neighbors as semantic. `EMBEDDING_PROVIDER=perplexity` (uses `PERPLEXITY_API_KEY`) and `local` (fastembed, `pip install -e ".[local]"`) are semantic. Vectors from different embedders are never compared: every stored vector carries its embedding space, and the contradiction lane retrieves with `Ledger.nearest_in_space`. Do not change `Ledger.nearest`.
- The live contradiction judge is `CONTRADICTION_PROVIDER=decider` (one Noul, body exactly `model`, `state`, `questions`). A figure that changed because it refers to another period or date is not a contradiction; that rule lives in the question text.
- Cross-session contradiction retrieval exists in the ledger but stays off until something calls `Ledger.set_speaker_key` with a confirmed identity. Never guess a speaker's identity across sessions.
- The claim cache is global in the local DuckDB file. Delete `backend/data/ledger.duckdb` to drop poisoned verdicts. Do not cache a `supported` verdict that never made it through escalation.

## Secrets

Read keys from the environment. The names are in `.env.example`. Do not print them, do not put them in fixtures, and do not add a `.env` file to a commit. Tests must pass with every key empty.

## Tests

Pytest is the backend contract. If you change a provider's request builder or parser, extend `backend/tests/test_providers.py` or add a test next to your track. Do not mark tests skipped to go green. Do not call live vendor APIs from pytest.

The extension gate is `npx tsc --noEmit` and `npm run build`. Both must be clean. `dist/` must hold `manifest.json`, `background.js`, `sidepanel.html`, `offscreen.html`, `overlay.js`, and `pcm-worklet.js`.

## Extension rules

- The offscreen document owns the WebSocket, the capture, and the state. The overlay content script never opens a network connection; it talks only over `chrome.runtime` ports. Message types live in `extension/src/bridge/messages.ts`.
- No `<all_urls>`, no static content script, no web-accessible resources. The overlay is injected on an action click through `activeTab` + `scripting`.
- Overlay CSS goes into its shadow root only. `overlay.js` must stay a single classic script.
- Presentational components (`src/sidepanel/PanelView.tsx` and children, `src/overlay/FloatingShell.tsx`) take state and callbacks only. Plumbing stays in `src/bridge/`, `src/offscreen/`, and `src/background/`.

## Shared files

`pipeline.py`, `session.py`, `protocol.py`, `protocol.ts`, and `factory.py` are shared. A track may touch `factory.py` only to register the provider it owns. A track may touch `session.py` only for the edit `TASKS.md` names. Anything else in those files belongs in a separate contract commit that updates both clients and `ARCHITECTURE.md`.
