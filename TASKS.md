# Implementation tracks

The skeleton on this branch already compiles, replays, and passes pytest. Tracks below are independent enough to run as parallel agents. Stay inside the owned files. If a task needs a protocol change, stop and do that as its own commit that edits `protocol.py`, `protocol.ts`, and `ARCHITECTURE.md` together. Do not combine it with provider work.

Shared commands, from the repo root after the setup in `AGENTS.md`:

```bash
cd backend && python3 -m pytest
cd extension && npx tsc --noEmit && npm run build
```

Every track re-runs the commands that cover its files before it is done. No live network in pytest. No new secrets in the tree.

## Frozen by the skeleton

Do not redo these unless a track below says you may touch the file:

- Wire protocol and the reducer behavior (`applyAction`, shared by the widget and the side panel) for merges
- `quote_verbatim`, `should_escalate`, thresholds in `taxonomy.py`
- DuckDB table names and columns
- The sample fixture's expected cards (see `test_sample_replay_over_websocket`)

## Track A — Scribe socket

The session URL already pins `language_code=es` for the Argentine Spanish demo. Keep that default. Another `ELEVENLABS_LANGUAGE` must still build a valid URL, and an empty code must omit the parameter. Do not drop diarization to force a language.

Owned:

- `backend/src/live_factcheck/providers/elevenlabs.py` (keep `parse_elevenlabs_event` behavior; `test_providers.py` covers it)
- `backend/tests/test_elevenlabs_stream.py` (new)

Allowed shared edit, and only this: in `backend/src/live_factcheck/session.py`, replace the `provider_not_implemented` branch so valid PCM is forwarded to `ElevenLabsScribeProvider`. Do not change replay or the not-configured error.

Acceptance:

- A test speaks to a local fake WebSocket server, or feeds recorded Scribe JSON through the parser plus a thin stream function. No call to `api.elevenlabs.io`.
- `partial_transcript`, `diarized_transcript`, and `speakers_merged` become the same internal events the pipeline already consumes.
- `committed_transcript` is still not emitted as a second copy.
- Existing pytest stays green.

Verify: `cd backend && python3 -m pytest tests/test_providers.py tests/test_elevenlabs_stream.py tests/test_replay.py`

## Track B — Triage HTTP

Owned:

- `backend/src/live_factcheck/providers/jev.py`
- `backend/src/live_factcheck/providers/decider.py`
- `backend/src/live_factcheck/providers/decision.py` (additive only: do not rename question ids)

Acceptance:

- `JevTriageProvider.triage` POSTs `build_request` when `TYPESAFE_API_KEY` is set, and `parse_response` is what the pipeline sees.
- Decider does the same, including a locate span, after you confirm the current Decisions URL in Perplexity's docs and write that URL into the module docstring.
- Missing keys still raise `ProviderNotConfigured`.
- Tests use recorded JSON fixtures, not the network.
- Question ids stay `verifiable_claim`, `numerical_or_temporal`, `noise`, `clarity`, `fallacy`, and `claim_span`.

Verify: `cd backend && python3 -m pytest tests/test_providers.py`

## P0 — Live fact-checking with sources

This is the hero track. The floating widget (and the side panel fallback) already opens on Fact-check and shows the verdict badge, rewritten claim, verbatim quote, timestamp, source links, and `latency_ms`. Your job is the live HTTP behind that card. Do not add another search vendor.

Owned:

- `backend/src/live_factcheck/providers/perplexity_search.py`
- `backend/src/live_factcheck/providers/jev.py` (`JevEvidenceJudge` only; triage HTTP is Track B)
- `backend/src/live_factcheck/providers/anthropic_text.py`
- `backend/src/live_factcheck/providers/openai_text.py`
- `backend/src/live_factcheck/providers/prompts.py` (keep the Rioplatense instructions)
- `backend/src/live_factcheck/providers/factory.py` (fact checker, rewriter, and escalator wiring only)

Acceptance:

- `FACTCHECK_PROVIDER=perplexity` runs Perplexity Fast and then `JevEvidenceJudge` over the snippets.
- `CHAT_PROVIDER=anthropic` and `CHAT_PROVIDER=openai` both rewrite and escalate. Empty key or empty model id raises `ProviderNotConfigured` and names the missing variable.
- Rewrite keeps voseo. Escalation explanations stay in the speaker's Spanish. Verdict enums stay English.
- `parse_escalation_text` behavior stays: bad JSON keeps the fast verdict and sets `escalated`.
- A fact card still carries `latency_ms`, `standalone_claim`, and `sources`.
- Recorded HTTP fixtures only. No Exa.

Verify: `cd backend && python3 -m pytest tests/test_providers.py tests/test_replay.py tests/test_guards.py`

## Track D — Semantic embeddings and contradiction judge

Owned:

- `backend/src/live_factcheck/providers/embeddings.py` (`RemoteEmbedder` only; leave `HashingEmbedder` in place as the default)
- `backend/src/live_factcheck/providers/contradiction.py` (new)
- `factory.py` judge wiring when `EMBEDDING_PROVIDER=remote` or a new `CONTRADICTION_PROVIDER` setting you add to `config.py` and `.env.example`

Do not change `Ledger.nearest`.

Acceptance:

- Default tests still use the hashing embedder and still find the inflation pair in `sample_debate.json`.

This track is P1. Do not block the fact-check demo on it.

Status: landed. `EMBEDDING_PROVIDER=perplexity` (`PerplexityEmbedder`) and `local` (`LocalEmbedder`, optional extra) replace the `RemoteEmbedder` skeleton; `CONTRADICTION_PROVIDER=decider` selects `DeciderContradictionJudge`. Tests: `tests/test_contradictions.py`.
- The new judge is a Noul: "does the new claim contradict the earlier claim?" with both verbatim quotes in `state`.
- Below-threshold and non-contradictions emit nothing.
- Speaker merge recheck still works (`test_sample_replay_over_websocket`).

Verify: `cd backend && python3 -m pytest tests/test_ledger.py tests/test_replay.py`

## Track E — Capture survives closing the view

Owned:

- `extension/src/capture/**`
- `extension/src/background/**`
- `extension/manifest.json`

Keep `startTabCapture(onPcm)` working. The offscreen engine calls it, so neither the floating widget nor the side panel needs to know how capture works, and audio continues when either is closed or hidden. PCM must still arrive as `audio.chunk` on the same WebSocket. The service worker injects the widget on an action click (`activeTab` + `scripting`) and opens the side panel only where injection is impossible.

Acceptance:

- `tabCapture` audio is still connected to `AudioContext.destination`.
- The worklet still outputs 16 kHz mono int16.
- `npx tsc --noEmit` and `npm run build` succeed.
- `dist/manifest.json`, `dist/background.js`, `dist/sidepanel.html`, `dist/offscreen.html`, `dist/offscreen.js`, `dist/overlay.js`, and `dist/pcm-worklet.js` exist. `overlay.js` stays one classic script.

Verify: `cd extension && npx tsc --noEmit && npm run build`

## P1 — Rhetoric and contradictions

Tracks D (embeddings and the contradiction judge) and the rhetoric thresholds already in the pipeline are secondary. The first demo has to shine on fact-checking. Do not add rhetoric or contradiction cards to the Fact-check tab.

## Track F — Floating widget and side panel polish

The floating widget is the primary surface; the side panel is the fallback for pages that take no injection. They render the same engine state, and the widget follows `design/FLOATING.md` (mock: `design/floating-mock.html`; the panel follows `design/README.md`). The copy is Spanish (Rioplatense labels, verdict badges, Fact-check as the large default tab). Do not switch it back to English and do not make the three tabs equal weight. Verdicts stay shape plus color.

Owned:

- `extension/src/overlay/**`
- `extension/src/sidepanel/**`
- `extension/src/views/**`
- `design/harness/**` (dev only, not part of the build)

Do not change `protocol.ts` or the capture function signature.

Acceptance:

- Three lanes stay separate. Merges still rewrite speaker ids on lines and cards (`applyEvent`).
- Replay, capture and stop still reach the engine through `chrome.runtime` ports only. The overlay opens no network connection.
- Typecheck and build stay clean.
- Empty states remain for a lane with zero cards and for an empty transcript.
- The widget stays inside the viewport in every state, remembers its position, size and selected lane, never expands by itself, and keeps the reader's scroll position when cards arrive.
- Everything stays inside the closed shadow root, with no external requests.

Verify: `cd extension && npx tsc --noEmit && npm run build`

## Track G — Calibration harness

Owned:

- `eval/**` (new)
- Nothing under `backend/src` or `extension/src`

Acceptance:

- A loader reads a JSONL or JSON file shaped like `Fixture` plus human labels.
- A script prints precision of emitted cards against those labels.
- It does not import FastAPI and does not open a socket unless the README in `eval/` says to run against a local server.
- Document the label fields in `eval/README.md` using the names in `SPEC.md` (claim, numerical, clarity, fallacy, contradiction pairs).

Verify: `cd eval && python3 -m pytest` if you add tests, or the command you document in `eval/README.md`. Do not weaken backend pytest.

## Track H — Concurrent live session

Start after Track A. Owned:

- `backend/src/live_factcheck/session.py`
- A new test file `backend/tests/test_session_concurrency.py`

You may call public `Pipeline` methods. Do not change their card rules.

Acceptance:

- Transcript deltas from ASR are sent while a fact-check is still running.
- `session.stop` cancels an in-flight replay or live stream.
- Replay of `sample_debate` at `instant` pace still matches `test_sample_replay_over_websocket` card for card in kind, verdict, and order of the contradiction relative to the merge.
- The socket stays single-threaded with respect to `Ledger` (it already has a lock; do not open a second DuckDB connection to the same `:memory:` database).

Verify: `cd backend && python3 -m pytest`

## Suggested order

P0 (live fact-checking with sources) is the first demo. Tracks A and B unblock live Spanish audio and Jev triage. Rhetoric, contradictions, and Track D are P1. E, F, and G can run beside P0. H waits until A's stream function exists. Nobody owns `pipeline.py` in this list; card rules change only with a spec edit. If P0 and Track B both touch `jev.py`, P0 stays inside `JevEvidenceJudge` and Track B stays inside `JevTriageProvider`.
