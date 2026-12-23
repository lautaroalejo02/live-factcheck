# Architecture

The extension and the backend share one JSON protocol. Python models are in `backend/src/live_factcheck/protocol.py`. TypeScript types are in `extension/src/protocol.ts`. Neither side converts camel case.

## Pipeline

```mermaid
flowchart LR
  subgraph extension [Chrome extension]
    Tab[Video tab]
    Worklet[AudioWorklet 16 kHz PCM]
    Dest[AudioContext.destination]
    Engine[Offscreen engine]
    SW[Service worker relay]
    Panel[Floating overlay / side panel]
  end
  subgraph backend [Local FastAPI]
    WS["/ws/session"]
    ASR[ASR provider]
    Buf[Rolling speaker buffer]
    Triage[Lane A triage]
    Fact[Lane B rewrite, cache, search, escalation]
    Rhet[Lane C rhetoric]
    Led[(DuckDB ledger and cache)]
  end
  Tab --> Worklet
  Tab --> Dest
  Worklet --> Engine
  Engine --> WS
  WS --> ASR
  ASR --> Buf
  Buf --> Engine
  Buf --> Triage
  Triage --> Rhet
  Triage --> Fact
  Fact --> Led
  Led --> Fact
  Rhet --> Engine
  Fact --> Engine
  Engine --> SW
  SW --> Panel
  Panel -- commands --> SW
  SW -- commands --> Engine
```

Replay skips the worklet. `replay.start` loads a fixture and feeds the same buffer, triage, fact, and ledger code.

Speaker merges are applied in the buffer and in DuckDB, then a `speakers.merged` message tells the extension to rewrite ids it already rendered. The server does not resend old transcript deltas.

## Processes

| Process | Role |
| --- | --- |
| Extension service worker | On `action.onClicked` (the click that grants `activeTab`), injects or toggles the overlay with `chrome.scripting.executeScript`, or opens the side panel where injection is impossible. Creates the offscreen document, calls `tabCapture.getMediaStreamId({targetTabId})`, and relays state and commands between the views and the engine. Holds no session state |
| Offscreen document (`offscreen.html`, reason `USER_MEDIA`) | The engine and single source of truth: `SessionClient` WebSocket, `getUserMedia` + worklet, the reducer state (`applyEvent`) |
| Overlay content script (`overlay.js`) | Floating widget in a closed shadow root on the video page. Renders the replica, sends commands. Opens no network connection |
| Side panel | Fallback view over the same engine state, for pages that take no injection |
| `uvicorn live_factcheck.main:app` | HTTP `/health`, WebSocket `/ws/session`, DuckDB |

One WebSocket is one session and one in-memory buffer. The DuckDB file is process-wide, so the claim cache survives reconnects. Replay refuses to start if the buffer already has turns (`session_busy`).

### Concurrency

`SessionEngine.handle` only dispatches a command; it never runs lanes. Every server frame goes through one FIFO outbox that `main.py` drains with a single sender task, so frame order is the order of `emit` calls. Background tasks per socket:

| Task | Does |
| --- | --- |
| `replay` | Feeds a fixture through the pipeline. `session.stop` cancels it. A second replay while one runs gets `session_busy`. |
| `scribe-reader` | Reads Scribe events. Sends partial and final `transcript.delta` frames at once, applies `speaker_names` at once, and queues final turns and `speakers_merged` for the worker. |
| `scribe-worker` | The serial lane. Takes queued turns and merges one at a time, in arrival order, and runs only the cheap part: rolling buffer, triage, rhetoric cards, and the buffer and ledger half of a merge. It never waits for a fact-check. |
| `scribe-factcheck` | One task per claim turn for the slow part (claim extraction, then per claim: cache, search, evidence judge, escalation, embedding, claim store, contradiction judging), and one per merge for the contradiction recheck. At most `FACTCHECK_CONCURRENCY` (default 3) run at once. The claims of one turn run concurrently inside its task, and a second pipeline-level semaphore of the same size bounds per-claim checks across all turns, so a four-claim turn never runs more than `FACTCHECK_CONCURRENCY` searches. A claim never waits for a turn slot, so the two cannot deadlock. |

`session.stop`, a client disconnect, and an upstream failure all close the Scribe socket. Stop and disconnect also cancel the reader, the worker, and every fact-check task (turns still queued are dropped). After an upstream failure the worker is kept so turns already queued still get their cards.

### Live concurrency model

A slow fact-check for one turn does not delay triage, rhetoric cards, or fact-checks for later turns. Cards from different turns can therefore leave in a different order than the turns arrived. A card always follows its own turn's `transcript.delta`. Replay is unchanged: it runs both phases of each turn back to back, in fixture order.

Every ledger call and every buffer read or write is synchronous, so a block with no `await` is atomic on the event loop. The slow awaits sit between those blocks. Two identical claims in flight share one check: the cache lookup and the in-flight registration have no `await` between them. A claim is stored and its neighbors are read in one step, so of two claims that finish together the second sees the first.

Merge ordering: the worker applies a merge in arrival order with the turns (buffer, ledger rows, aliases, the `speakers.merged` frame), and the contradiction recheck runs afterwards as a fact-check task. A fact-check already in flight resolves its speaker when it stores the claim, so a claim that finishes after the merge lands under the canonical id and searches that speaker's claims itself.

## WebSocket protocol

URL: `ws://127.0.0.1:8787/ws/session`

On accept the server sends:

```json
{"type": "session.status", "state": "idle", "detail": "connected"}
```

Invalid JSON objects get `{"type":"error","code":"invalid_message","message":"..."}` and the socket stays open. Unknown fields are rejected (`extra: forbid`).

### Client to server

`session.start` — arm a live session. PCM is 16 kHz, mono, `pcm_s16le`, base64.

```json
{
  "type": "session.start",
  "mode": "live",
  "sample_rate_hz": 16000,
  "channels": 1,
  "encoding": "pcm_s16le"
}
```

`mode: "replay"` on this message is an alias for replaying `sample_debate` at `instant` pace. The panel uses `replay.start` instead.

`audio.chunk`

```json
{
  "type": "audio.chunk",
  "session_id": "optional",
  "seq": 1,
  "timestamp_ms": 40,
  "pcm_base64": "AAAA"
}
```

`session.stop` — `{"type":"session.stop"}`.

`replay.start`

```json
{"type": "replay.start", "fixture": "sample_debate", "pace": "instant"}
```

`pace` is `instant` or `realtime`.

### Server to client

`session.status` — `state` is `idle`, `listening`, `replaying`, `stopped`, or `error`.

`error` — `code` plus `message`. Codes used today: `invalid_message`, `invalid_audio`, `not_listening`, `provider_not_configured`, `provider_not_implemented`, `provider_unavailable`, `unknown_fixture`, `session_busy`, `internal_error`.

Live ASR failures (Scribe refuses the connection, sends an error event, or drops mid-stream) send one `error` with `provider_unavailable` followed by `session.status` `error`. The socket stays open; audio chunks that arrive after a failure or a `session.stop` are ignored without a reply. Messages never contain an API key. `internal_error` means a background task died; it is sent once per socket and the cause is in the backend log.

`audio.ack` — sent after a valid, even-length PCM chunk was forwarded to Scribe. Without `ASR_PROVIDER=elevenlabs` and `ELEVENLABS_API_KEY` there is no ack; the first chunk gets one `provider_not_configured` instead.

`transcript.delta`

```json
{
  "type": "transcript.delta",
  "session_id": "…",
  "utterance_id": "u2",
  "speaker_id": "speaker_1",
  "speaker_label": "Ministro",
  "start_ms": 3400,
  "end_ms": 7800,
  "text": "La inflación interanual está en el dos por ciento, la más baja de la historia.",
  "is_final": true,
  "revision": 1
}
```

The panel upserts on `utterance_id` and ignores a lower `revision`. Partials use a stable id (`partial-current` from the Scribe parser) so they replace in place; a final delta removes the `partial-current` line. In live mode a final delta is sent as soon as Scribe delivers the turn, before its lanes run. A second live connection on the same socket prefixes final ids (`c2-segment-0`) so they do not collide with the first.

`speakers.merged`

```json
{
  "type": "speakers.merged",
  "session_id": "…",
  "merges": [
    {
      "from_speaker_id": "speaker_3",
      "to_speaker_id": "speaker_1",
      "to_speaker_label": "Ministro"
    }
  ],
  "affected_utterance_ids": ["u7"]
}
```

Field names match ElevenLabs (`from_speaker_id`, `to_speaker_id`). Apply entries in order. A chain `speaker_2 -> speaker_1` then `speaker_1 -> speaker_0` must end on `speaker_0`. The panel rewrites both transcript lines and alerts, including `related_speaker_id`.

`speakers.renamed` — `names` is a map of speaker id to label, from Scribe `speaker_names` (sent in full each time the names change). The replay fixture does not emit this.

`alert.card`

| Field | Notes |
| --- | --- |
| `lane` | `fact_check`, `rhetoric`, `contradiction` |
| `kind` | `fact_check`, `fallacy`, `dodged_question`, `possible_contradiction` |
| `quote` | Verbatim in the transcript |
| `label`, `verdict` | Fact lane: `supported`, `refuted`, `uncertain`, `misleading`. Rhetoric: the clarity or fallacy label. Contradiction: `possible_contradiction` |
| `confidence` | 0 to 1 |
| `explanation` | Short |
| `sources` | `{title, url}` list, possibly empty |
| `escalated` | True when a reasoning model reviewed the fact verdict |
| `standalone_claim` | Rewritten claim, fact lane only. Spanish, voseo preserved. A turn with several claims sends several fact cards with the same `utterance_id`, one per claim; clients key cards by `alert_id` |
| `latency_ms` | Fact-check lane elapsed time in milliseconds, excluding ASR. Omitted on other lanes |
| `related_quote`, `related_start_ms`, `related_end_ms`, `related_speaker_id`, `related_utterance_id` | The earlier side of a contradiction |

Null fields are omitted (`exclude_none`). There is no `alert.updated` message yet. A future contract can replace a card by `alert_id`; do not invent it in a lane track.

## DuckDB schema

Created by `Ledger` in `backend/src/live_factcheck/ledger.py`.

```sql
CREATE TABLE claim_cache (
  claim_hash VARCHAR PRIMARY KEY,
  normalized_claim VARCHAR NOT NULL,
  verdict VARCHAR NOT NULL,
  confidence DOUBLE NOT NULL,
  explanation VARCHAR NOT NULL,
  sources_json VARCHAR NOT NULL,
  escalated BOOLEAN NOT NULL,
  created_at TIMESTAMP NOT NULL
);

CREATE TABLE speaker_claims (
  claim_id VARCHAR PRIMARY KEY,
  session_id VARCHAR NOT NULL,
  speaker_id VARCHAR NOT NULL,
  normalized_claim VARCHAR NOT NULL,
  verbatim_quote VARCHAR NOT NULL,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,
  utterance_id VARCHAR NOT NULL,
  embedding_json VARCHAR NOT NULL,
  created_at TIMESTAMP NOT NULL
);

CREATE TABLE speaker_aliases (
  session_id VARCHAR NOT NULL,
  from_speaker_id VARCHAR NOT NULL,
  into_speaker_id VARCHAR NOT NULL,
  PRIMARY KEY (session_id, from_speaker_id)
);

-- Added by Track D. Created on open if missing, so an older file upgrades in place.
CREATE TABLE claim_embedding_spaces (
  claim_id VARCHAR PRIMARY KEY,   -- speaker_claims.claim_id
  space VARCHAR NOT NULL,         -- e.g. hashing/64, perplexity/pplx-embed-v2-context-0.6b/1024
  dim INTEGER NOT NULL
);

CREATE TABLE speaker_keys (
  session_id VARCHAR NOT NULL,
  speaker_id VARCHAR NOT NULL,    -- canonical id when the key was set
  speaker_key VARCHAR NOT NULL,   -- stable identity from outside the ledger (speaker naming)
  created_at TIMESTAMP NOT NULL,
  PRIMARY KEY (session_id, speaker_id)
);
```

`claim_hash` is SHA-256 of `normalize_claim`. Embeddings are unit vectors stored as JSON arrays. Cosine is a dot product in Python, top 5, minimum from the embedder (`EmbeddingProvider.min_cosine`: 0.20 hashing, 0.35 Perplexity, 0.45 local, or `EMBEDDING_MIN_COSINE`). A VSS index can replace that function later without changing callers, as long as `Ledger.nearest` keeps its signature.

Embedding spaces. `embedding_space(embedder)` names provider, model, and dimension. The pipeline stores it with each claim (`StoredClaim.embedding_space`) and retrieves with `Ledger.nearest_in_space`, which is `nearest` restricted to rows of the same space and dimension. `nearest` itself is unchanged and unfiltered. Rows with no space (written before this table existed) never match a tagged claim. Claim times are written as naive UTC because DuckDB casts an aware datetime to local time when it stores a `TIMESTAMP`; `StoredClaim.created_at` is read back as UTC.

Cross-session retrieval. `Ledger.set_speaker_key(session, speaker, key)` binds a session speaker to a stable key (stored on the canonical id; an empty key removes it). `Ledger.speaker_key(session, speaker)` resolves aliases. `Ledger.nearest_in_earlier_sessions(key, embedding, space, exclude_session_id=...)` ranks that key's claims from every other session in the same space and returns them with `created_at`. No key or no space returns `[]`. The pipeline does not call it yet: nothing sets a key until speaker naming exists, and a cross-session card needs wire fields for the earlier session and date.

`merge_speaker` rewrites `speaker_claims.speaker_id` and inserts aliases. `resolve_speaker` walks aliases with a cycle guard.

## Provider interfaces

All in `backend/src/live_factcheck/providers/base.py`.

| ABC | Method | Live skeleton |
| --- | --- | --- |
| `TriageProvider` | `triage(TriageRequest) -> TriageDecision` | `DeciderTriageProvider`, `JevTriageProvider` (both HTTP) |
| `ClaimRewriter` | `rewrite(RewriteRequest) -> str`; `extract(RewriteRequest) -> list[ClaimItem]` (what the pipeline calls; the default wraps `rewrite` as one unquoted claim) | `AnthropicRewriter`, `OpenAIRewriter`, `PerplexityRewriter` (HTTP) override `extract` |
| `FactChecker` | `check(FactCheckRequest) -> FactCheckResult` | `PerplexityFactChecker`: Fast search, source ranking (optionally one priority-domain search), then `DeciderEvidenceJudge` or `JevEvidenceJudge` (HTTP) |
| `Escalator` | `escalate(EscalationRequest) -> FactCheckResult` | `AnthropicEscalator`, `OpenAIEscalator`, `PerplexityEscalator` (HTTP) |
| `EmbeddingProvider` | `embed(text) -> list[float]`, plus `dim`, `space`, `min_cosine` | `HashingEmbedder` (default, lexical), `PerplexityEmbedder` (HTTP), `LocalEmbedder` (fastembed, optional extra) |
| `ContradictionJudge` | `judge(ContradictionRequest) -> ContradictionResult` | Replay mock. `DeciderContradictionJudge` (HTTP) with `CONTRADICTION_PROVIDER=decider`; otherwise a judge that never alerts. |

Embedders (`providers/embeddings.py`, chosen by `EMBEDDING_PROVIDER`):

- `perplexity`: `POST {PERPLEXITY_BASE_URL}/v1/embeddings`, Bearer `PERPLEXITY_API_KEY`, body `{"model", "input", "encoding_format": "base64_int8", "input_type": "query"}` (`input_type` only for `pplx-embed-v2*`; `dimensions` when set). The response's `data[0].embedding` is base64 of signed int8, one byte per dimension; the adapter decodes it, checks the length against the model's dimension, and returns a unit vector. Every claim uses `input_type: "query"` because each claim is both stored and searched. Timeout 4 s.
- `local`: `fastembed.TextEmbedding(model_name=EMBEDDING_MODEL or paraphrase-multilingual-MiniLM-L12-v2, cache_dir=EMBEDDING_CACHE_DIR)`, loaded on first use, run with `asyncio.to_thread`. `pip install -e ".[local]"`. Missing package, failed download, or failed inference is `ProviderUnavailable`.
- anything else: `HashingEmbedder`.

Contradiction judge (`providers/contradiction.py`): `POST {PERPLEXITY_BASE_URL}/v1/decisions` with exactly `model` (`CONTRADICTION_MODEL`, else `DECIDER_MODEL`), `state`, `questions`. `state` lists the earlier claim, then the new one, each as a verbatim quote and the normalized standalone claim, and the earlier claim's date when `ContradictionRequest.prior_said_on` is set. `questions` is one Noul, `contradiction`, in Rioplatense Spanish, whose instructions exclude changes across periods or dates, refinements, different quantities, and quoted third parties. `contradicts` is `noul >= 0.7`; `confidence` is the Noul probability. A missing or non-numeric answer is `ProviderUnavailable`. Timeout 6 s.

The pipeline embeds the standalone claim (not the accent-stripped ledger key) after the fact card, inside the claim's slow job. An embedder `ProviderUnavailable` or `ProviderNotConfigured` degrades the `embedding` lane once and skips storing the claim; any other exception still propagates as a bug.

`ProviderNotConfigured`, `ProviderUnavailable`, and `NotImplementedError` are caught per lane. Live adapters raise `ProviderUnavailable` for timeouts, HTTP errors, and unparseable payloads, never a raw transport exception. The first failure in a lane becomes an `error` frame (`provider_not_configured`, `provider_unavailable`, or `provider_not_implemented`). The transcript delta for that turn is already sent. A missing contradiction judge does not drop the socket.

Replay builds `LaneServices` from the fixture's `gold` block via `services_for_fixture`. Live sessions use `build_live_lanes`. Gold is not a field on the wire.

All live HTTP goes through `providers/http.py` (`post_json`). It sets a per-lane timeout (search 5 s, triage 6 s, evidence 8 s, rewrite 12 s, escalation 45 s), and turns timeouts, connection errors, non-2xx statuses, and non-object JSON into `ProviderUnavailable`. Error text carries the status and the vendor's short error, never a header value. Providers accept an optional `httpx.AsyncClient`. Without one they share a pooled client per event loop. Tests swap its transport with `override_transport`.

Two-key setup (Perplexity + ElevenLabs): `TRIAGE_PROVIDER=decider`, `FACTCHECK_PROVIDER=perplexity`, `CHAT_PROVIDER=perplexity`. Every lane except ASR then uses `PERPLEXITY_API_KEY` against `PERPLEXITY_BASE_URL`. Jev stays available and is never required. The evidence judge is Decider when triage is Decider or `TYPESAFE_API_KEY` is empty, and Jev otherwise.

Settings load from the repo-root `.env` (found from the module path), then a cwd `.env`, then real environment variables, which win. `backend/tests/conftest.py` turns `.env` loading off and clears those variables, so pytest sees only defaults.

### Scribe v3 Live

`ElevenLabsScribeProvider.websocket_url` is:

`wss://api.elevenlabs.io/v1/speech-to-text/realtime?model_id=scribe_v3_live&audio_format=pcm_16000&diarize=true&infer_speaker_names=true&commit_strategy=vad&language_code=es`

`commit_strategy=vad` is there because the default (`manual`) only commits after about 36 s of audio, and every `diarized_transcript` follows a commit. `language_code` is omitted when `ELEVENLABS_LANGUAGE` is empty. The provider takes the host as `base_url` (tests point it at a local fake server).

Header `xi-api-key`. Client audio frames use `message_type: input_audio_chunk`, `audio_base_64`, `commit`, `sample_rate: 16000`. Error events (`error`, `auth_error`, `quota_exceeded`, `rate_limited`, `invalid_request`, `transcriber_error`, and the others listed in the `elevenlabs.py` docstring) become `ProviderUnavailable`. The module docstring lists the doc URLs and what is still unverified.

`parse_elevenlabs_event` maps:

| Scribe event | Internal result |
| --- | --- |
| `partial_transcript` | non-final utterance, id `partial-current` |
| `committed_transcript` | ignored, so diarized text is not duplicated |
| `diarized_transcript` | final utterance, id `segment-{segment_index}` |
| `speakers_merged` | `AsrSpeakerMerge` |
| `speaker_names` | `AsrSpeakerNames` |

Word `start` and `end` are seconds. `diarize` cannot be combined with `filter_background_audio`. `infer_speaker_names` requires diarize.

### Jev and Decider

`build_triage_questions` in `providers/decision.py` is the shared question set. Jev request body:

```json
{"model": "jev-1.16.0", "state": "…", "questions": {"verifiable_claim": {"type": "noul"}, "fallacy": {"type": "choice"}}}
```

POST `https://api.typesafe.ai/v1/systemone` with `Authorization: Bearer`. Pin `jev-1.16.0`.

Decider is `POST {PERPLEXITY_BASE_URL}/v1/decisions` (default `https://api.perplexity.ai/v1/decisions`) with `Authorization: Bearer $PERPLEXITY_API_KEY` (docs: https://docs.perplexity.ai/api-reference/decisions-post). The body is exactly `model`, `state`, `questions`; unknown top-level fields are a 400. Decider adds `"claim_span": {"type": "locate", "instructions": "…"}` (v1.3 models only). `parse_triage_answers` reads `noul`, `choice`, `confidence`, and locate `spans[].text/start/end`. A span whose offsets fail `state[start:end] == text` keeps its text, loses its offsets, and still has to pass `quote_verbatim`. A response with no `answers` object is `ProviderUnavailable`, not a neutral decision.

Evidence verdicts use a Choice named `verdict` with `supported`, `refuted`, `misleading`, `uncertain`, over `Claim:` plus the rendered Fast Search snippets. `DeciderEvidenceJudge` and `JevEvidenceJudge` send the same question to their own endpoints.

Perplexity Fast is `POST {PERPLEXITY_BASE_URL}/search` with `{"query", "search_type": "fast", "max_results", "country", "max_tokens_per_page": 512}` (docs: https://docs.perplexity.ai/api-reference/search-post). Results carry `title`, `url`, `snippet`, `date`, `last_updated`. `PerplexityFactChecker` returns the judge's verdict with the search `sources`, and also the rendered snippets in `FactCheckResult.evidence`. That field is internal: it is not on the wire and not cached. The escalator sees those snippets.

Source priority (`providers/source_priority.py`, `PerplexityFactChecker.check`). The search body gains one optional field, `search_domain_filter` (array of strings, at most 200 entries; a bare entry is an allowlist, a `-` prefix excludes; a root domain matches its subdomains; docs: https://docs.perplexity.ai/docs/search/filters/domain-filter.md). The default request is unchanged. `check` runs:

1. First search. The body carries `search_domain_filter: ["-blocked.example", …]` only when `SOURCE_BLOCKED_DOMAINS` is set.
2. If no result is from an authoritative tier (`official`, `international`, `fact_checker`, `priority`; `government_statement` and `media` do not count) and `SOURCE_PRIORITY_SECOND_SEARCH` is on, a second search with the same query and `search_domain_filter` set to the authoritative domains (best tier first, blocked removed). `asyncio.wait_for` and the HTTP timeout both use `SOURCE_PRIORITY_SECOND_SEARCH_TIMEOUT_S` (default 1.0). `ProviderUnavailable` and timeouts are swallowed and the first results are used.
3. `SourcePolicy.rank_results` drops blocked hosts and duplicate URLs, orders by tier (`official`, `international`, `fact_checker`, `priority`, `government_statement`, `media`, unlisted; the vendor order inside a tier), and cuts to the search's `max_results`.
4. `parse_search_results` builds `sources` from the ranked list. `render_snippets(payload, policy)` renders the same list, prefixes snippets from the first three tiers with `FUENTE OFICIAL`, `ORGANISMO INTERNACIONAL` or `VERIFICADOR` and government statements with `COMUNICACIÓN DEL GOBIERNO`, and starts with `SOURCE_PRIORITY_NOTE` (in `providers/prompts.py`) when any snippet is tagged. The Decider and Jev requests keep their shape; the tags travel inside `state`.

Host matching uses `urlsplit(...).hostname`, lowercased, without port, userinfo or trailing dot. A host matches a domain when it is equal or ends with `.` plus the domain, so `www.indec.gob.ar` matches `indec.gob.ar` and `notindec.gob.ar.example.com`, `evilindec.gob.ar` and `indec.gob.ar@evil.test` do not. The longest listed domain wins; a blocked domain beats a priority one. `SOURCE_PRIORITY_DOMAINS` accepts `domain` or `domain:tier`. No wire field carries the tier: the protocol is unchanged. One rule also reads the path: `is_government_press(url)` is true on a `GOVERNMENT_PRESS_HOSTS` host (executive branch: `argentina.gob.ar`, `economia.gob.ar`, `trabajo.gob.ar`, `anses.gob.ar`, `arca.gob.ar`, `afip.gob.ar`) when a path segment is in `GOVERNMENT_PRESS_SEGMENTS` (`noticias`, `prensa`, `discursos`, `comunicados`, ...), and then `tier_of` returns `government_statement` before any host entry; `casarosada.gob.ar` is in that tier as a whole host. Query strings and fragments are not read.

Rewrite and escalation go to Anthropic, OpenAI, or Perplexity (`CHAT_PROVIDER`). Prompts in `providers/prompts.py` keep Argentine voseo and ask for Spanish explanations. The default Scribe URL includes `language_code=es`.

Primary source (`providers/primary_source.py`, slow path, not on the wire). `PrimarySourceResolver.resolve(claim, explanation, evidence, sources, statement_date) -> PrimarySource` runs after a verdict. `parse_evidence` reads `render_snippets` output back into items (index, title, URL, ISO date, snippet, tier); `items_from_links` adds title-only items for sources whose snippets were not recorded. Identification uses a `TextCompleter` (`providers/text_completion.py`: Anthropic Messages, or chat completions with `reasoning_effort: "none"` and `max_tokens: 4096` on Perplexity) with `PRIMARY_SOURCE_SYSTEM` and validates the JSON reply (`validate_identification`); `identify_by_rules` is the fallback. The lookup checks evidence items on the institution's domains, then makes one `PerplexityFastSearch.search(query, domain_filter=institution.domains, timeout_s=PRIMARY_SOURCE_SEARCH_TIMEOUT_S)`; host matching is `source_priority.host_matches`, and `is_government_press` pages never count. `PrimarySource` fields: `name`, `document`, `program`, `period`, `period_short`, `figure`, `url`, `verified`, `date`, `after_statement`, `cited_via: list[SourceLink]`, `method` (`model` | `rules` | `none`), `searched`, `notes`. Settings: `PRIMARY_SOURCE_RESOLUTION` (default false; the pipeline and the socket never read it, factclip turns it on), `PRIMARY_SOURCE_MODEL`, `PRIMARY_SOURCE_SEARCH_TIMEOUT_S` (5.0). No protocol or schema change: the extension's `AlertCard` is untouched and nothing is cached.

### Chat providers

- Anthropic: `POST https://api.anthropic.com/v1/messages` with `x-api-key` and `anthropic-version: 2023-06-01`. Reply text is the concatenated `type: "text"` content blocks.
- OpenAI: `POST https://api.openai.com/v1/chat/completions` with `Authorization: Bearer`. Reply text is `choices[0].message.content`. No token cap is sent, because `max_tokens` is deprecated.
- Perplexity: Sonar `/chat/completions` stopped being supported on 2026-09-27, so this uses the OpenAI-compatible Orchestrator API at `POST {PERPLEXITY_BASE_URL}{PERPLEXITY_CHAT_PATH}` (default `https://api.perplexity.ai/orchestrator/v1/chat/completions`), with Bearer auth on the same key. Model ids look like `provider/model`, for example `perplexity/glm-5.3` or `anthropic/claude-sonnet-5-5`. Requests send `max_tokens` (1024 for rewrite, 4096 for escalation), so reasoning models have room for their reasoning.

Multi-claim extraction. `RewriteRequest.max_claims` carries `MAX_CLAIMS_PER_TURN`. The live rewriters send `prompts.extract_system(max_claims)` with the same user message as a rewrite and expect `{"claims":[{"quote","standalone_claim"}]}`. `anthropic_text.parse_claim_items` accepts that object, a bare list, a fenced reply, or prose around the JSON; plain text becomes one item with `quote=None`; broken JSON becomes no items. `pipeline.select_claims` then keeps items whose quote passes `quote_verbatim`, dedupes by normalized claim, applies the cap, and falls back to one claim when nothing survives. No wire change: each claim is an ordinary `fact_check` `alert.card` with its own `alert_id`, `quote`, and `standalone_claim`, sharing the turn's `utterance_id` and time range. Anthropic's extract `max_tokens` is `256 + 192 * max_claims`.

Statement context. `providers/base.py` has no new wire type: `StatementContext` (`statement_context.py`: `speaker`, `role`, `date`, `event`, `country`, `term_start`, `note`, all optional strings) is an optional `context` field on `RewriteRequest`, `FactCheckRequest` and `EscalationRequest`. `Pipeline(settings, ledger, context=None)` stores it as `Pipeline.context` (an empty one is `None`) and puts it on the three requests; `session.py` does not set it yet, and doing so later needs no protocol change. `anthropic_text.build_rewrite_body` / `build_extract_body` add `prompts.context_block(context)` to the user message and `prompts.CONTEXT_CLAIM_NOTE` (plus `CONTEXT_QUOTE_NOTE` for extraction) to the system prompt; `build_escalation_body` adds the block and `prompts.period_rules(context)` (`PERIOD_RULES`, plus `PERIOD_NO_DATE_NOTE` when the date is missing). OpenAI and Perplexity bodies are built from the Anthropic ones, so they follow. The evidence judges (`jev.evidence_state`, `jev.build_evidence_questions(context)`) put the block at the top of `state` and `PERIOD_JUDGE_NOTE` in the `verdict` question; the Decider request is still exactly `model`, `state`, `questions`. `render_snippets(payload, policy, statement_date)` appends ` · POSTERIOR A LA DECLARACIÓN` to the date of a snippet published after the statement date. `Pipeline._verdict` keys the cache and the in-flight map by `normalized @date` when the context has a date. With no context every body and key is unchanged; `backend/tests/http_fixtures/no_context_bodies.json` holds bodies captured before the feature and `test_statement_context.py` compares against them.

File speech-to-text for the clip tool (`providers/local_asr.py`, not on the wire). `file_transcriber_for(settings, provider)` returns an object with `async transcribe(path) -> BatchTranscript` (the shape of `elevenlabs_batch.py`). `FILE_ASR_PROVIDER` (or `--asr`) is `elevenlabs` (default), `whisper`, `parakeet` or `local`, which reads `LOCAL_ASR_ENGINE` (`whisper` by default, or `parakeet`). `whisper` is `WhisperFileTranscriber`: `mlx_whisper.transcribe` with `LOCAL_WHISPER_MODEL` (default `mlx-community/whisper-large-v3-turbo`), `language=ELEVENLABS_LANGUAGE`, word timestamps and `condition_on_previous_text=False`, then `join_split_figures`, `comma_decimals` and `collapse_loops`. `parakeet` is `LocalFileTranscriber` with `LOCAL_ASR_MODEL`. Both take `LOCAL_ASR_CACHE_DIR`; both packages are the optional `asr-local` extra and are imported only when selected. `describe_file_asr` names the engine; scout keys its transcript cache on it.

`FACTCHECK_ESCALATE_ALL` (default false) makes `Pipeline._check` escalate every fast verdict, and `Pipeline._verdict` skip a cached row whose `escalated` is false. The live socket leaves it off; `clip/factclip/analyze.py` sets it on a copy of the settings.

A missing key or model id raises `ProviderNotConfigured` and names the variable. The factory falls back to a passthrough rewriter when the rewrite key or model is missing. `parse_escalation_text` accepts a JSON object in the model text and keeps the fast verdict, marked escalated, when the text is not JSON. The escalated result always keeps the fast result's `sources`.

## Extension

### Contexts and permissions

Permissions: `activeTab`, `scripting`, `tabCapture`, `offscreen`, `storage`, `sidePanel`. Host permission: `http://127.0.0.1:8787/*` only. There is no `<all_urls>`, no static content script, and no web-accessible resource. The overlay exists only in tabs where the user clicked the action.

| Built file | Source | Context |
| --- | --- | --- |
| `background.js` | `src/background/service-worker.ts` | Module service worker: injection, offscreen lifecycle, stream ids, relay |
| `offscreen.html`, `offscreen.js` | `src/offscreen/` | Engine: socket, capture, state |
| `overlay.js` | `src/overlay/` | Content script, one classic IIFE with React bundled (esbuild, see `vite.config.ts`), because `executeScript({files})` cannot run ES modules |
| `sidepanel.html`, `sidepanel.js` | `src/sidepanel/` | Fallback view, and the presentational components both views share |
| `pcm-worklet.js` | `src/capture/pcm-worklet.ts` | AudioWorklet, single IIFE with no imports. `registerProcessor` and `sampleRate` are worklet globals |

Presentation and plumbing are split. `src/sidepanel/PanelView.tsx` and its children are pure functions of state. `src/overlay/FloatingShell.tsx` is the floating frame. `src/views/ConnectedPanel.tsx` binds either view to the engine replica. `src/bridge/` holds the typed messages (`messages.ts`), the reducer over engine state (`controllerState.ts`), and the view hook (`useController.ts`).

### Action click

1. `action.onClicked` gets the tab. If its URL cannot take a content script (not http, https, or file; the Web Store; a `.pdf`), the worker opens the side panel right away, inside the user gesture.
2. Otherwise it runs a probe function in the tab. A live overlay toggles itself and returns `true`. A missing or orphaned one (the extension was reloaded) returns `false`, and the worker injects `overlay.js`. If injection throws, the worker tries the side panel as a fallback, which can fail once the gesture has expired.

### Overlay

A `<live-factcheck-overlay>` host, `position: fixed`, `z-index: 2147483647`, with a closed shadow root. `overlay.css` is the only stylesheet; it goes into a `<style>` inside the shadow root, never into the page, and carries its own tokens (dark in every page theme). Design: `design/FLOATING.md`. Key events stop at the widget so page shortcuts do not fire while typing. The mark in the header (and free header space) drags the box with pointer capture, and arrow keys on the mark move it by 10 px (40 with Shift). Collapse turns it into a 44 px pill (status, unread fact count, latest verdict symbol) anchored to the nearest screen corner, and expanding returns to that corner; the widget never expands by itself. Close hides it. Position and collapsed state are `overlay.position` and `overlay.collapsed` in `chrome.storage.local`. The selected lane, each lane's scroll anchor (first visible card id and offset) and the set of fact-check ids already seen live in the content script, so they survive hide and show. The box is clamped into the viewport (8 px inset) on resize and on size change. On `fullscreenchange` the host moves into `document.fullscreenElement` (unless that is a bare `<video>`, which renders no children) and back to `<html>` afterwards. Hiding unmounts React and drops the port; the session keeps running.

### State flow

Ports: views connect with name `lfc-ui`, the offscreen engine with `lfc-engine`. Only the service worker listens.

1. A view connects. The worker answers `{kind: "hello", tabId}` (the overlay's tab, or `null` for the side panel), creates the offscreen document if needed, and sends the engine `{cmd: "attach", to}`.
2. The engine replies `{kind: "snapshot", seq, state, to}`. The worker routes it to that view only. Attaching while offline also retries the socket.
3. Every state change in the engine is an `Action` (`event`, `panel.reset`, `panel.error`, `connection`, `url`, `capture`) folded by `applyAction`. The engine batches actions for 100 ms into `{kind: "actions", first, actions}` and the worker broadcasts the batch. Adjacent revisions of the same partial utterance collapse to the newest; `audio.ack` never leaves the engine. A view applies actions with `seq` above its own and asks for a new snapshot on a gap.
4. Commands go the other way: `capture`, `stop`, `replay`, `url`, `retry`, `snapshot`. The worker turns `capture` into `capture.start` (with a stream id) or `capture.fail`, and forwards the rest.

If the worker is stopped, both kinds of port drop. The engine reconnects at once (which wakes the worker) and broadcasts a snapshot; views reconnect after 400 ms and re-attach.

### Capture

1. A view sends `{cmd: "capture"}`. The worker picks the overlay's own tab, or the active tab for the side panel.
2. The worker calls `chrome.tabCapture.getMediaStreamId({targetTabId})` with no consumer tab, so the id is usable by the offscreen document. This needs the `activeTab` grant from an action click on that tab.
3. The engine calls `getUserMedia` with `chromeMediaSource: "tab"` and that id.
4. `MediaStreamSource` connects to `AudioContext.destination` (the tab stays audible) and to `AudioWorkletNode` `pcm-capture`.
5. The worklet downsamples to 16 kHz mono int16 and transfers the buffer.
6. The engine base64-encodes it and sends `audio.chunk` on the same socket after `session.status` says `listening`. Earlier chunks are queued (max 20).

One captured tab at a time. Capturing from another tab during a live session swaps the audio source and keeps the session. A view on a different tab than the captured one offers to move capture there. When the stream ends (the tab closed or capture was lost) or `tabs.onRemoved` fires for the captured tab, the engine releases the stream and sends `session.stop`. A dropped socket ends the session locally and releases the tab. A new session after one already ran always opens a fresh socket.

## Sample fixture

`backend/src/live_factcheck/fixtures/sample_debate.json`

| Id | Speaker | What the pipeline should do |
| --- | --- | --- |
| u1 | Periodista | Question. Transcript only. |
| u2 | Ministro | Numerical inflation claim, fictional. Fast verdict `supported`, escalated to `refuted`, source INDEC, `latency_ms` set. |
| u3 | Ministro | `strawman` card. |
| u4 | Periodista | Question, voseo: "¿Vas a publicar…?" |
| u5 | Ministro | `non_reply` and `whataboutism`. |
| u6 | Ministro | Joke ("unicornio"). Transcript only, even though gold contains a fallacy label. |
| u7 | speaker_3 | Numerical claim, stored under speaker_3. No contradiction yet. |
| merge | speaker_3 into speaker_1 | Then one `possible_contradiction` against u2. |

Gold on a fixture utterance is for the mock providers only.
