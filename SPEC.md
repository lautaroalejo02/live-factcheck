# Live Factcheck specification

A local tool for a person watching a debate, interview, or hearing. It transcribes the video's audio, separates speakers, and raises a small number of cards in three lanes: fact-check, rhetoric (a dodged question or one fallacy), and possible self-contradiction. The prototype runs on the viewer's machine. It is not a hosted site, a publishing product, or a claim that a card is a legal finding.

## Goals

- Show a live diarized transcript with timestamps. When the diarizer decides two speaker ids are one person, every earlier line and card from the old id updates.
- Fact-check turns that assert something checkable, and show the spoken words, not a paraphrase, next to the verdict.
- Flag a high-confidence dodge or one fallacy from a closed list, with the quote copied from the transcript.
- When a speaker's new claim conflicts with an earlier claim from that same speaker, show both quotes and both timestamps as a possible contradiction.
- Let engineers run the whole path with no API keys, by replaying a fixture through the same code as live audio.

## Non-goals

- A user account, a cloud deployment, or a public website.
- Settling what is true. Cards are leads, with a confidence and a source link when the fact lane has one.
- Open-ended fallacy detection. The list is fixed at eleven labels.
- The nine SemEval evasion strategies (dodging, deflection, partial answer, and the rest). Those are a different taxonomy. This product uses only the three clarity labels, and maps them to `clear`, `ambiguous`, and `non_reply`.
- Multi-label fallacies on one turn. The triage choice returns one primary label.
- A semantic embedder by default. The default vectors are a lexical hashing baseline so tests and replay need no key or download. `EMBEDDING_PROVIDER=perplexity` or `local` turns on a semantic embedder. See the failure modes.
- Perfect diarization, sarcasm detection, or cross-speaker contradiction ("you said the opposite of them").
- Contradictions across sessions in this build. The ledger can already search earlier sessions for a stable speaker key, but nothing assigns that key yet (speaker naming will) and no card is emitted across sessions. See Lane C.

## Weekend prototype

In scope for the first running demo:

- Floating widget over the video page, with a side-panel fallback for pages that take no injection. Both show the transcript, three lanes, replay, and tab-audio capture that the viewer can still hear.
- Backend WebSocket, rolling buffer, DuckDB cache and ledger, quote guard, escalation policy, and mock providers.
- Typed live adapters whose request builders and response parsers exist and are tested. The HTTP and the Scribe socket are the follow-on tracks in `TASKS.md`.

Out of scope until those tracks land: real audio in, real search, and a calibration score on a labeled debate set.

## Primary loop

1. The viewer clicks the toolbar icon on a tab that is playing video. The floating widget appears over the page. On pages Chrome will not inject into (`chrome://`, the Web Store, PDFs) the icon opens the side panel instead.
2. Arming capture takes a `tabCapture` stream. Chrome mutes that tab, so the extension connects the stream to `AudioContext.destination` and also to an `AudioWorklet` that emits 16 kHz mono PCM.
3. PCM goes to `ws://127.0.0.1:8787/ws/session` as `audio.chunk` messages.
4. The ASR provider emits turns and, later, speaker merges. The scaffold's replay provider emits the same internal events from `sample_debate.json`.
5. Each final turn is appended to a 60 second per-speaker window (configurable, 30–60 seconds is the intended range).
6. One triage call labels the turn. Noise returns to the transcript only.
7. Rhetoric cards and, when the turn is a claim, the fact lane and the contradiction ledger run.
8. The widget (or the side panel) renders transcript deltas immediately and files cards into the matching lane. The widget never expands by itself: a minimized widget shows a pill with the connection state, the count of unread fact-check cards and the latest verdict symbol.

Replay is the same loop from step 4, with no PCM.

## Stack

| Piece | Choice | Why this skeleton uses it |
| --- | --- | --- |
| Extension | Manifest V3, TypeScript, React, Vite | An injected overlay content script, an offscreen engine, a side-panel fallback and a module service worker. Vite builds a stable `background.js` and copies the manifest. |
| Capture | `chrome.tabCapture.getMediaStreamId` + `AudioWorklet` | The service worker mints the stream id. The offscreen document calls `getUserMedia` and downsamples to 16 kHz PCM, so capture outlives the widget and the panel. |
| Backend | Python 3.11+, FastAPI, WebSockets, Pydantic v2 | One process, typed JSON, pytest with `TestClient`. |
| Store | DuckDB, one local file | Claim cache and per-speaker ledger without a server. Embeddings are JSON so the VSS extension is not required. |
| ASR | ElevenLabs Scribe v3 Live, `diarize=true`, `language_code=es` | Streaming diarization. Spanish is the default session language. Other language codes stay available; emptying `ELEVENLABS_LANGUAGE` omits the pin. If Argentine Spanish diarization is weak on a given broadcast, Speechmatics streaming Spanish is an optional fallback behind the same ASR interface. It is not a weekend track. |
| Triage | Jev 1.16 (`jev-1.16.0`), primary | One non-generative call with Choice and Noul questions. |
| Triage alternate | Perplexity Decider v1.3 | Same questions, plus `locate` for a verbatim span. |
| Search | Perplexity Fast | Sub-second documents, re-ranked official-first. An evidence judge then labels them: Decider when triage is Decider or no TypeSafe key is set, Jev otherwise. |
| Rewrite | Anthropic, OpenAI, or Perplexity (Orchestrator API), small fast model, id set by the operator | Standalone claim from the 60 second window, in the speaker's Spanish. |
| Escalation | Anthropic, OpenAI, or Perplexity (Orchestrator API), reasoning-tier model, id set by the operator | Reviews the fast verdict before a card is shown in the cases below. `CHAT_PROVIDER` picks the vendor. |
| Default embedder | Hashing trick, 64 dimensions | Offline tests and a working ledger. Not semantic. |
| Semantic embedder | Perplexity `pplx-embed-v2-context-0.6b` (1024 dimensions, `EMBEDDING_PROVIDER=perplexity`), or `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` on the CPU through fastembed (384 dimensions, `EMBEDDING_PROVIDER=local`, optional extra) | Finds a self-contradiction said in other words. Perplexity needs only the key the two-key setup already has. The local model needs no key and is trained on multilingual paraphrase, Spanish included. |
| Contradiction judge | Perplexity Decider v1.3, one Noul (`CONTRADICTION_PROVIDER=decider`) | Non-generative yes/no over both quotes and both standalone claims. |

Live model ids that are pinned in code: `scribe_v3_live`, `jev-1.16.0`, `pplx-decider-v1.3`, `pplx-embed-v2-context-0.6b` (default for `EMBEDDING_MODEL`). Anthropic snapshot ids are not guessed.

## Lane A — triage

One request, five questions, on the current turn plus the rolling window and the previous question:

| Question id | Type | Meaning |
| --- | --- | --- |
| `verifiable_claim` | Noul | The turn asserts a checkable fact. A Noul at or above 0.7 is yes. |
| `numerical_or_temporal` | Noul | A number, quantity, date, or duration matters. |
| `noise` | Choice | `none`, `irony`, `joke`, `hypothetical`, `quotation`. Anything but `none` stops the lanes. |
| `clarity` | Choice | `not_applicable`, `clear`, `ambiguous`, `non_reply`. Used only when a prior question is in the buffer. |
| `fallacy` | Choice | `none` or one of the eleven labels below. |

Decider may add `claim_span` (`locate`). A span is used as the displayed quote only if `quote_verbatim` accepts it. Locate mixed with decision questions costs a second forward pass on Decider v1.3; that latency is accepted for the quote.

Questions are not fact-checked, even if they mention a number. In the sample, the journalist's "¿la inflación interanual está debajo del tres por ciento ahora?" is a question. The minister's answer is the claim.

Triage, rewrite, and escalation prompts tell the model the speech is Spanish, Argentine Rioplatense by default. Voseo and local words (plata, laburo, emisión, cepo) are ordinary speech. Rewrite keeps voseo. Explanations for the viewer are in that Spanish. Verdict enums on the wire stay English (`supported`, `refuted`, and the rest). The side panel translates the badges.

Fallacy labels: `strawman`, `ad_hominem`, `false_dilemma`, `whataboutism`, `goalpost_moving`, `cherry_picking`, `appeal_to_authority`, `appeal_to_popularity`, `slippery_slope`, `hasty_generalization`, `equivocation`.

Clarity comes from SemEval-2026 Task 6 (CLARITY). Official names are Clear Reply, Ambivalent, and Clear Non-Reply. Human agreement is near-perfect between Clear Reply and Clear Non-Reply, and weaker for Ambivalent (about 0.65–0.71 pairwise kappa in the task overview). So `non_reply` alerts at 0.75 confidence and `ambiguous` alerts only at 0.85. `clear` never alerts. A whataboutism can also be a `non_reply`; both cards may show. Calibration can later suppress one.

## Lane B — fact-check

1. Extract the turn's checkable claims, one per fact, using the window. A political turn often packs several ("la inflación bajó al 2%, la pobreza cayó 10 puntos y creamos 200 mil empleos"); each becomes its own job and its own card. This is the rewrite call itself, not an extra one: the rewriter returns `{"claims":[{"quote","standalone_claim"}]}`, at most `MAX_CLAIMS_PER_TURN` (4) items, skipping opinions, promises, and value judgments. Each `quote` must pass the verbatim guard against the turn, or the item is dropped. Items whose rewrite normalizes to one already kept for the turn are dropped. If nothing survives (plain-text reply, invalid JSON, every quote paraphrased, an empty list), the turn falls back to one claim: the first rewrite, or the spoken text, quoted by the triage span when it is verbatim and by the whole turn otherwise. If rewrite is not configured, the spoken text is the claim. Steps 2 to 7 run once per claim, at the same time in live mode.
2. Normalize (lowercase, strip punctuation, collapse whitespace) and look up the SHA-256 in `claim_cache`.
3. On a miss, call the fact checker. Perplexity Fast returns documents, the results are ranked by source tier, then a Decider or Jev Choice over the snippets (`supported`, `refuted`, `misleading`, `uncertain`). See "Source priority" below.
4. Escalate before display when any of these hold: the claim is numerical or temporal; the fast verdict is `supported`; the fast verdict is `uncertain`; confidence is below 0.6. `FACTCHECK_ESCALATE_ALL=true` escalates every verdict and treats a cached row that never went through escalation as a miss. It is off for the live socket (latency); the offline clip tool (`clip/`) turns it on, because a video card needs a reasoned explanation, not the fast lane's placeholder.
5. If escalation is unavailable, drop a fast `supported` verdict. Do not show it and do not cache it. A fast `refuted` or `misleading` verdict may still show, and it is cached, with `escalated` left false.
6. Show a card when confidence is at least `FACTCHECK_MIN_CONFIDENCE` (0.40). The quote is the spoken words, or a span that passes the verbatim guard. `standalone_claim` is the rewritten sentence, shown apart from the quote. `latency_ms` is how long the fact-check lane took (rewrite, search, escalation), not ASR. The side panel badges it. Fact-check is the default lane. Rhetoric and contradictions are secondary tabs.
7. Store the normalized claim, the verbatim quote, and an embedding on the speaker ledger. Each claim of a turn is its own row (`session:utterance`, then `session:utterance#2`, `#3`).

### Statement context (optional)

A session may carry who is speaking and when: speaker, role, date of the statement, event, country, when the speaker's term began, and a free note (`StatementContext`, `statement_context.py`). The offline clip tool sets it with `--speaker`, `--speaker-role`, `--date`, `--event`, `--country`, `--term-start` and `--context`; `Pipeline(context=...)` is where the live socket can set the same object later, with no wire change. It is always optional: without it every prompt and request body is what it was before (a test compares them with bodies captured from the earlier code).

With a context:

- Claim extraction resolves "nuestra gestión", "este gobierno", "hoy", "el año pasado" and similar into an explicit subject and date ("Durante la presidencia de <nombre>, iniciada en <inicio>, ..."), only from what the context says. It does not invent a start date: without `--term-start` the claim names the person and role and no start date. The `quote` stays verbatim from the turn.
- The evidence judge and the escalation step get the statement date and one rule: evidence about another period or another government neither supports nor refutes the claim; data published after the statement date may be cited only as later context, dated, never as what was known when it was said; if the only evidence is from another period the verdict is `uncertain`. Search snippets whose date is after the statement date carry `POSTERIOR A LA DECLARACIÓN` in the judge's input.
- The claim cache key carries the statement date, so a verdict is never reused for the same sentence said on another day.

This is prompt guidance plus a date tag, not a proof: a model can still read a snippet's period wrongly. The clip tool therefore records each card's evidence dates and flags cards whose period it could not confirm (`clip/README.md`).

### Source priority

Argentine claims are mostly about numbers that an agency publishes (inflation, poverty, reserves, laws). A news article quoting INDEC is weaker evidence than INDEC, and a blog is weaker still. The fact lane therefore ranks what search returns and tells the judge which snippets are official:

1. One Fast Search, as before, with no domain filter. Results from the curated domains are ranked first, in this order: `official` (INDEC, BCRA, argentina.gob.ar and its ministries, Boletín Oficial, datos.gob.ar, Infoleg, Congress, courts), `international` (World Bank, IMF, CEPAL, OECD, UN agencies), `fact_checker` (Chequeado, AFP Factual, LatamChequea), custom `priority` entries, `government_statement` (see below), reference media, and every other domain last. Inside a tier the vendor's order is kept. Duplicate URLs and blocked domains are dropped. The card's `sources` and the judge's snippets use this order.
2. The judge's input marks snippets from the first three tiers in Spanish (`FUENTE OFICIAL`, `ORGANISMO INTERNACIONAL`, `VERIFICADOR`), marks government statements `COMUNICACIÓN DEL GOBIERNO`, and begins with one note: when sources disagree, the official one prevails over media, blogs and fact-checkers, newer over older; a government statement shows what the government says and is not independent evidence for a claim by the government about its own results. The Decider request is still exactly `model`, `state`, `questions`. The escalator reads the same text.
3. If none of the results is `official`, `international`, `fact_checker` or a custom `priority` entry (reference media does not count), the lane runs ONE more search restricted to those domains with Perplexity's `search_domain_filter`. It is capped at `SOURCE_PRIORITY_SECOND_SEARCH_TIMEOUT_S` (1 second). If it is slow, fails, or finds nothing, the first results are used; a slow second search adds at most about a second. Its results are merged with the first, ranked, and cut to `PERPLEXITY_SEARCH_MAX_RESULTS`. `SOURCE_PRIORITY_SECOND_SEARCH=false` turns it off.
4. `SOURCE_PRIORITY_DOMAINS` replaces the curated list and `SOURCE_BLOCKED_DOMAINS` adds a blocklist. Blocked wins over priority. The blocklist is empty by default.

Matching is on the host: a host matches a domain when it equals it or is a subdomain of it. `www.indec.gob.ar` is official; `notindec.gob.ar.example.com` and `indec.gob.ar@evil.test` are not.

Official statistics are evidence; the government's press releases and speeches are the claimant's own statements. So one rule looks at the path: on the executive hosts (`argentina.gob.ar`, `economia.gob.ar`, `trabajo.gob.ar`, `anses.gob.ar`, `arca.gob.ar`, `afip.gob.ar`) a URL with a path segment such as `noticias`, `prensa`, `discursos` or `comunicados` is `government_statement`, and all of `casarosada.gob.ar` is. That tier ranks below fact-checkers and custom entries, does not count as authoritative (a press release alone still triggers the second search), and is never in the second search's allowlist. Statistical and legal hosts (INDEC, BCRA, Boletín Oficial, datos.gob.ar, Infoleg) stay `official` whatever their path. A minister quoted by a newspaper is still a newspaper result; the judge's note covers it only as text.

Limits. This ranks by where a page lives, not by whether it answers the claim: an official page that is off-topic outranks an on-topic article. It sees a path only for the government-statement rule above; every other page of a host shares its tier. The judge is told to prefer official sources, which is a nudge, not a guarantee; escalation still runs before `supported` is shown. The curated list is a judgment call about institutions, not an audit, and the reference-media tier lists outlets across editorial lines on purpose.

### Primary source (slow path)

A fact is credited to whoever produced it, not to whoever reported it. "Subió de 5,7% a 6,6%" comes from INDEC's Encuesta Permanente de Hogares even when the search found it in a Chequeado article; "Fuente: Chequeado" would make viewers ask "Chequeado según quién?". So, after the verdict and only on the slow path, `providers/primary_source.py` resolves each card's primary source:

1. Identification. One chat call (`CHAT_PROVIDER` with `PRIMARY_SOURCE_MODEL`, else `ESCALATION_MODEL`, else `REWRITE_MODEL`; reasoning off, strict JSON `institution`, `document`, `period`, `figure`) reads the claim, the explanation and the snippets the verdict was judged on. The reply is validated against the snippets: the institution must be mentioned in them (or own one of their URLs), the figure and the period must be written in them (a quarter must match as a quarter, not just its year), and the document title must be copied from them. A value that fails is dropped. A fact-checker, a medium or the government's own press is never accepted as the producer. Without a model, or with an unusable reply, rules read the explanation for a known institution (`INSTITUTIONS`: INDEC, BCRA, Boletín Oficial, ministries, Congress, World Bank, IMF, CEPAL, ...), an attributed one ("según el INDEC") first, and fall back to the best official or international result of the evidence.
2. The primary document. First the evidence itself: a result on the institution's own domain whose snippet contains the figure. Otherwise ONE Fast Search with `search_domain_filter` set to that institution's domains (`PRIMARY_SOURCE_SEARCH_TIMEOUT_S`, 5 s). A result is kept only when its host really is on those domains, it is not a government press page, and its snippet contains the decisive figure (`verified: true`) or at least the exact period (link kept, `verified: false`).
3. Record: `name`, `document`, `program` ("EPH"), `period` as stated, `period_short` ("3er trim. 2025"), `figure`, `url`, `verified`, the page `date` and `after_statement`, and `cited_via`: the evidence items off the primary domain that name the institution or carry the figure, best tier first.

Never invented: `url` and a found `document` come only from a search result on the primary domain. When no primary document is found, the institution is still named, marked as cited via the intermediaries, whose URLs are kept. When no producer can be identified, the card says so and the intermediary is credited as such ("Según Chequeado").

The existing rules hold: fact-checkers and media remain valid evidence (they become `cited_via`); official statistics outrank them; a government press page or speech is the claimant's own communication and is never the primary document; a primary page dated after the statement is flagged as later context only.

`PRIMARY_SOURCE_RESOLUTION` defaults to false. The live socket never runs the step: it would add a chat call and a search per card, and the wire protocol has no field for it. The offline clip tool turns it on (`--no-primary-source` turns it off). Cost per card: one small chat call (about 1-2k input tokens, under 100 output) and at most one Fast Search (USD 0.001); latency about 1-3 s for the call plus at most 5 s for the search, with cards resolved concurrently.

Limits. Verification reads search snippets (`max_tokens_per_page` 512), not whole documents: a PDF whose text the snippet does not expose, or a figure in a table, yields "period matches, figure not confirmed" or "not found" even when the document has it. Only institutions in `INSTITUTIONS` get a domain search; another producer (a university, a consultancy) is named but cited via the intermediary. The rules take the end value of "de X a Y" as the decisive figure, which is a heuristic.

A repeated normalized claim does not call search again. A card is still emitted for the new timestamp, using the cached verdict.

## Lane C — rhetoric and contradictions

Rhetoric runs only after the noise gate. The dodge quote is the answer turn. The fallacy quote is the model's span when it is verbatim, otherwise the whole turn. Both must pass `quote_verbatim` against that turn. The guard is case-sensitive, collapses whitespace, and rejects quotes under 12 characters.

Contradictions:

- After the fact card is sent, embed the standalone claim (with accents, not the normalized ledger key), store it, and take the top 5 earlier claims from the same canonical speaker whose cosine clears the embedder's floor, skipping the same normalized text and claims from the same turn (siblings split from one sentence share its words and would cost a judge call per pair). The floor is 0.20 for hashing, 0.35 for Perplexity, 0.45 for the local model. `EMBEDDING_MIN_COSINE` overrides it. The semantic floors are starting points, not calibrated values. One spot check of the local model on Rioplatense pairs (18 Dec 2026, five pairs, not a benchmark): contradictions and period changes scored 0.55 to 0.77, an unrelated claim on the same topic 0.03 to 0.14, an unrelated topic below 0. One spot check of Perplexity's `pplx-embed-v2-context-0.6b` (18 Dec 2026, four pairs, not a benchmark): a paraphrased contradiction scored 0.47, a period change 0.52, an unrelated claim on the same topic 0.41, an unrelated topic 0.23, so its floor is 0.35 and the judge does the separating.
- Only vectors from the same embedding space (provider, model, dimension) are compared. Every stored vector carries its space. A row from another embedder, or from a ledger written before spaces were recorded, is never ranked against a new claim, so switching `EMBEDDING_PROVIDER` on an existing DuckDB file is safe.
- Embedding and judging run on the slow fact-check path, after the fact card. They never delay a transcript delta or a fact card. If the embedder fails, the lane reports one error, the claim is not stored, and the session goes on.
- A judge (mock hints in replay; live, one Decider Noul over both verbatim quotes and both standalone claims) must clear `CONTRADICTION_MIN_CONFIDENCE` (0.70). The question says that a number that changed because it refers to another year, month, period, or date is a change over time, not a contradiction, and neither is a refinement, a different quantity (monthly against yearly, total against per capita), or a quoted third party. Non-contradictions and neighbors under the floor emit nothing.
- The card kind is `possible_contradiction`. It carries both verbatim quotes and both time ranges.
- On `speakers_merged`, rewrite ledger rows to the canonical id and judge the moved claims against that speaker's other claims. A split speaker does not contradict themselves until the merge says they are one person. The sample fixture is this case: "two percent" and "fifteen percent" alert only after `speaker_3` merges into `speaker_1`.

Across sessions (prepared, not on):

- Speaker ids are per-session diarization labels. Matching a speaker across sessions needs a stable identity, and none exists until speaker naming lands. Nothing infers one from voice or wording.
- The ledger keeps an optional stable key per session speaker (`Ledger.set_speaker_key`). When the current speaker has one, `Ledger.nearest_in_earlier_sessions` returns that key's claims from other sessions, in the same embedding space, each with the time it was stored, so a card can say when it was said. With no key it returns nothing.
- The judge already accepts the earlier claim's date and puts it in `state`, which matters most across sessions, where numbers legitimately move.
- Still missing before a cross-session card: something that sets the key (speaker naming), a wire field for the earlier session and its date (a protocol change), and a verbatim check for the earlier quote against that session's stored quote, since the current buffer does not hold it.

## Latency budget

These are planning numbers, not measurements of this scaffold. The replay path is instant and does not call vendors.

| Stage | Figure to plan around | Source |
| --- | --- | --- |
| Scribe v3 Live, end of speech to final transcript | 81 ms, 2.86% WER, $0.22 per audio hour | Artificial Analysis streaming index, as compiled in the Krisp real-time tracker (December 2026). ElevenLabs' own page quotes about 150 ms for a different measurement. Coval, 19 Nov 2026, measured 2.1% WER and 94 ms. Do not mix those clocks. |
| Jev 1.16 triage | about 110 ms median | Sulat's 17 Dec 2026 note: 107 ms median on a small test. OpenRouter lists about 120 ms p50 for the TypeSafe host. |
| Perplexity Fast | 165 ms p50, 263 ms p95, $1 per 1,000 requests | NEEDLE web-search benchmark, 18 Dec 2026, and Perplexity's Fast Search pricing page. |
| Rewrite | a short fast-model call, only after triage says the turn is a claim | Anthropic or OpenAI. Not on the path for chit-chat. One call returns every claim of the turn, so a multi-claim turn adds output tokens, not a round trip. |
| Contradiction lane (live, semantic) | one embedding call per stored claim, then one Decider call per neighbor over the floor (at most 5, in order, stopping at the first card) | Local model: about 3 ms per claim on a laptop CPU after a one-time load of about 6.5 s (first claim of the process, plus the first download). Perplexity embedding and Decider calls are not measured here; plan around a few hundred ms each. It runs after the fact card, inside the claim's fact-check slot. |
| Escalation | seconds, off to the side of transcript forwarding | Do not block later transcript deltas on it once Track H lands. The scaffold still runs a replay command to completion before reading the next client message. |

Target for a non-escalated fact card: under about 1.5 seconds after the committed transcript. Escalated cards wait for the reasoning model on purpose. Transcript deltas must not wait for them once the live socket is concurrent.

## Cost budget for one hour of debate

Order of magnitude, not a quote.

- ASR: $0.22. Diarization is part of `diarize=true` on Scribe v3 Live; confirm whether the account adds a separate diarization fee before a long recording. The Krisp tracker says its hourly price excludes add-ons.
- Triage: on the order of a cent. 450 committed turns times roughly a thousand tokens, at Jev's published input price of $0.042 per million tokens ($0.021 through 31 Dec 2026 00:00 UTC). Output tokens are free.
- Search: if about 70 turns pass the claim gate, Perplexity Fast is about $0.07. Multi-claim turns multiply this by claims per turn (at most `MAX_CLAIMS_PER_TURN`), so plan on two to three times that, still well under a dollar. Escalation scales the same way.
- Contradictions: negligible. A claim is about 30 tokens; `pplx-embed-v2-context-0.6b` is $0.02 per million, about $0.0000006 per claim. Each judged pair is about 350 Decider input tokens at $0.02 per million (output free), about $0.000007, at most five per claim. Seventy claims cost well under a cent. The local embedder costs nothing per call.
- Rewrite and escalation dominate and depend on the snapshot the operator sets. Log tokens. Cap concurrent escalations when Track H adds a queue.

## Failure modes and mitigations

| Failure | What we do |
| --- | --- |
| A fast model calls an unsupported claim "supported". On a 495-claim RAG study, jev-1.13.0's false-verification rate was 23.23% of 198 unsupported claims (arXiv:2610.20634, Table 1). That study is evidence-entailment, not open-web fact checking, and it is not a Jev 1.16 measurement. | Never show `supported` until a reasoning model reviews it. Re-measure on `jev-1.16.0` and on this product's own clips before relaxing the rule. |
| Numbers and multi-step comparisons. Decision models are the wrong tool for arithmetic. A financial-evidence study (arXiv:2610.08675) treats numerical correctness and source-role support as different questions, and shows Jev missing some same-number, wrong-role citations. Published Jev scores on other suites (workflow dashboard around 68%, DecisionBench Ledger 88.3% for 1.16) are not this task. The brief's "74% multi-step accuracy" does not match a single published Jev cell; the closest public 74% figures are other models on other sets. | Always escalate numerical and temporal claims. Do not let triage do the arithmetic. |
| Speaker split, then a late merge. | Alias chain, retroactive UI rewrite, contradiction recheck on merge. Ids are never reused. Apply merges in order. |
| A model invents a quote. | `quote_verbatim`. Decider spans must also satisfy `state[start:end] == text` before we trust the offsets. |
| Joke, irony, hypothetical, or quoted speech. | Noise gate. The sample joke includes a high-confidence fallacy label and still produces no card. |
| Ambivalent clarity is a low-agreement class. | Higher threshold. Prefer `non_reply` for the demo. |
| Repeated claims burn search credits. | Normalized cache. |
| The first search returns only blogs and news. | Rank by source tier, tag official snippets for the judge, and run one capped search on the priority domains when no authoritative result came back. |
| A slow or failing priority search. | One-second cap. The first results stand and the lane does not fail. |
| Alert spam. | One fallacy, confidence floors, questions are not claims. |
| The ASR mishears a number. | The card quotes the transcript the model saw, so the viewer can reject the card. |
| A wrong verdict is cached. | Cache the post-escalation verdict. Do not cache an unreviewed `supported`. Delete the DuckDB file to reset. Include the model id in the cache key when more than one judge is live (not in the scaffold schema yet). |
| Hashing "similarity" is lexical overlap. | It is the default only so tests and replay run offline. Live sessions should set `EMBEDDING_PROVIDER=perplexity` or `local`. The two inflation sentences in the Spanish fixture overlap on purpose so the offline test exercises retrieval. |
| The embedder changes and the DuckDB file still holds old vectors. | Every vector is tagged with its embedding space; retrieval ranks only the current space. Old rows stay for the cache and are simply not compared. |
| A semantic floor that is too low sends every claim on the topic to the judge. | Per-embedder floor, top 5, and the judge's 0.70 bar. Calibrate the floor on labeled pairs (Track G). |
| A figure changed because time passed ("211 % in 2023", "30 % this year"). | The judge's question excludes changes across periods or dates. The card still says *possible* and shows both quotes. |
| `tabCapture` silence. | Passthrough to `AudioContext.destination`. |
| A slow lane stalls the socket. | Known scaffold limit. Track H splits transcript forwarding from escalation. |
| Cross-speaker contradictions and ordinary disagreement. | Out of scope. The ledger is per canonical speaker. |

## Calibration plan

Do this on real debates and interviews before trusting thresholds. Do not tune on `sample_debate.json`; that file is a demo and a regression test.

1. Pick 3–5 hours of already-public hearings or interviews with a transcript you can align. Keep the audio local.
2. Label a slice twice: checkable claim or not, numerical or not, clarity (`clear` / `ambiguous` / `non_reply`), primary fallacy or none, and pairs that the same speaker contradicted. Report agreement, especially on `ambiguous` and on fallacies.
3. Run replay-style fixtures exported from those labels through the pipeline with the live providers, keys in the environment, network allowed only for that harness (`eval/`, Track G).
4. Report, per lane: precision of shown cards, how often a `supported` card survived escalation and was actually unsupported, and how often a numerical card was wrong. The escalation rule stays until `supported` false-shows are acceptable on this set.
5. Sweep the three confidence floors on a dev slice and freeze them on a held-out slice. Record the Jev model id (`jev-1.16.0`, not an alias) next to the floors.
6. Separately count diarization damage: cards whose speaker changed after a merge, and contradictions that appeared only after a merge. A merge that arrives late should still be correct, not a duplicate card (`emitted_pairs` in the pipeline).

## Privacy

Audio, transcripts, and the DuckDB file stay on the machine that runs the backend. API keys stay in the environment. The extension's host permission is `http://127.0.0.1:8787/*` only. Do not add a public host. The side panel footer states the same boundary.

## Success criteria for the skeleton

- `python3 -m pytest` in `backend/` passes with no API keys.
- `npx tsc --noEmit` and `npm run build` in `extension/` pass.
- Replay produces at least one card in each lane, the joke produces none, the "dos por ciento" card is `refuted` and `escalated` with an INDEC link and `latency_ms`, and the contradiction card is ordered after `speakers.merged`.
- A live PCM chunk without an ElevenLabs key returns `provider_not_configured` and leaves the socket open.

## Alternatives

Exa Decisions can attach a typed verdict to a search, but it is not a provider or a track in this demo.

## Sources

- ElevenLabs realtime diarization: https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/diarization and the realtime event reference.
- Scribe v3 Live price and Artificial Analysis latency/WER, via the Krisp real-time tracker (updated 13 Dec 2026): https://voice-ai-newsletter.krisp.ai/p/real-time-speech-to-text-tracker
- TypeSafe model page for `jev-1.16.0`, prices, and question types: https://docs.typesafe.ai/models and https://docs.typesafe.ai/api/system-one
- Jev false-verification rate: arXiv:2610.20634
- Numerical evidence versus source role: arXiv:2610.08675
- Perplexity Fast Search: https://docs.perplexity.ai/docs/search/fast-search
- Perplexity Search domain filter (`search_domain_filter`): https://docs.perplexity.ai/docs/search/filters/domain-filter.md
- NEEDLE latency and price table, 18 Dec 2026: https://keenableai.github.io/needle/results/
- Decider v1.3 and locate: https://www.perplexity.ai/hub/blog/perplexity-decider and https://huggingface.co/perplexity-ai/pplx-decider-v1.3
- SemEval-2026 Task 6 CLARITY: the task overview paper on ACL Anthology, 2026.semeval-1.449
