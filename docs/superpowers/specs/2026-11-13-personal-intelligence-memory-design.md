# Personal Intelligence Memory & Latent-Intent Runtime (`PIME`) — Design Spec

**Date:** 2026-11-13  
**Size:** Project (Standalone Local Memory & Watch Service + Browser/Laptop Collectors + MCP + Tori Native HUD Client #1)  
**Target Workspace:** `/Users/pawankumar/Downloads/clipagent` (`services/brain/`, `extensions/browser/`, `infra/`, `src/clipagent/`, and `native/companion.swift`)

---

## 1. Intent & Why

Current AI assistants (`ChatGPT`, `Claude`, `Gemini`, `Tori`, coding agents) act like stateless chatbots with fragmented vendor memories. Even modern RAG or key-value memory layers mostly store isolated text facts ("user uses Python"), failing at four hard problems:

1. **Cross-surface fragmentation:** Real user context spans Google searches, ChatGPT/Claude/Gemini tabs, local files/code repos, terminal workflows, and explicit desktop prompts.
2. **Observations vs. Hypotheses:** Stray clicks are not confirmed life goals. A trustworthy system must keep immutable raw **events/observations** strictly separate from probabilistic **intent hypotheses** that carry both supporting and contradictory evidence.
3. **Future relevance (Open Loops & Temporal Intelligence):** If a user researches a country's work visa today, the system should infer the **latent intent** (e.g., *affordable international tech relocation*), monitor external changes over months against the user's actual skills/CV from their laptop, and alert only when real opportunities or deadlines match (e.g., a free work visa program opening).
4. **Learning & Cognitive Style:** Rather than flat profile tags, memory must model how the user learns, thinks, works, and resolves contradictions without silently deleting historical truth.

The goal is one **user-owned, model-agnostic memory and reasoning runtime** that connects all permitted personal surfaces, preserves strict privacy boundaries on raw personal data, thinks asynchronously in two speeds, exposes deterministic context via MCP/HTTP to every AI tool, and upgrades **Tori** with native interactive watch cards as Desktop Client #1.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **Unified Multi-Surface Capture:** Ingest opt-in events from Chrome/Chromium (search queries, settled public web page snippets, ChatGPT/Claude/Gemini web conversations), permitted local laptop activity (initial folder/CV/PDF backfill + write updates, git metadata, secret-scrubbed `~/.zsh_history`, frontmost app bundle names), and Tori prompts/clipboard actions.
- **Privacy-Tier Partitioned Reasoning:** Tag every event and derived memory with an explicit `privacy_tier` (`local_only | sanitized_cloud | public`) so private laptop/chat telemetry defaults strictly to local Ollama consolidation unless explicitly opted in.
- **Four-Plane Cognitive + Bi-Temporal Memory Core:**
  - *Episodic Plane:* Immutable raw observations (`events`) with provenance.
  - *Bi-Temporal Knowledge & World Graph:* Personal entities, learning mastery, routines, and external claims connected by edges carrying `[valid_at, invalid_at, ingested_at]` so updates supersede edges without erasing history.
  - *Intent & Open-Loop Plane:* Weighted `intent_hypotheses` (`emerging -> active -> confirmed | dormant | completed | abandoned | rejected | expired`) linked to supporting/contradictory evidence and timed `open_loops` web watchers.
  - *Procedural & Brief Plane:* Human-editable `SKILL.md` procedural playbooks (how the user thinks/codes/writes) and token-budgeted `L0/L1/L2` Markdown briefs compiled asynchronously.
- **Two-Speed Execution:** Fast, cheap **System 1** local filtering/deduplication on ingestion; periodic asynchronous **System 2** reflection ("REM cycle") and scheduled external web checks.
- **Zero-LLM 4-Way Hybrid Retrieval (`TEMPR` + `HippoRAG 2` pattern):** Sub-150ms deterministic retrieval combining dense vector similarity, BM25/full-text search, deterministic entity-seed multi-hop graph traversal/PageRank expansion, and temporal/state filtering merged via Reciprocal Rank Fusion (RRF), plus a separate optional `/v1/ask` synthesis endpoint.
- **Cross-AI Context API & MCP:** Local REST API + MCP server (`127.0.0.1`) so Claude, Cursor, Antigravity, Tori, and external agents share one brain.
- **Tori Interactive Watch Cards + CLI/MCP/Markdown Inspection:** Surface proactive match cards (`Confirm Goal`, `Draft Plan`, `Not Relevant`, `Snooze 30d`) directly in Tori's native Swift HUD (`native/companion.swift`), while keeping full memory browsing/editing in CLI, MCP tools, and `~/.pime/` Markdown files.
- **Independent `ALLOW / ASK / DENY` Execution Policy:** Memory keeps drafting plans, updating hypotheses, and researching public sources (`ALLOW`) separate from side-effect execution; external emails, form submissions, purchases, or sensitive local commands require explicit human authorization (`ASK`) and route through Tori's `ActionExecutor` / MCP callers.

### Non-Goals (Explicitly Deferred Out of v1)
- Full native Swift Memory & Intent Explorer UI window inside Tori (handled via CLI, MCP, and `~/.pime/` Markdown files in v1).
- Hosted multi-tenant cloud backend, OAuth 2.0/OIDC login, or mobile sync server.
- Standalone Tauri + React web dashboard.
- Auth-gated, ToS-hostile, or security-recon OSINT scraping (`LinkedIn`, `Instagram`, `TikTok`, paid `X` streams, `Shodan`, `Maltego`, `SpiderFoot`).
- Full Temporal cluster orchestration on day one (start with an in-process Python async scheduler + DB-persisted trigger state designed to swap cleanly to Temporal later).
- macOS Accessibility window-title scraping, passive OS file-read hooking, keylogging, or continuous background screenshot recording.

### Anti-Goals
- Never run a frontier LLM call per browser click or file save.
- Never silently upload `local_only` events (`files`, `CVs`, `terminal`, private AI chats) to cloud LLMs when Ollama is offline.
- Never auto-promote an inferred hypothesis into a confirmed goal without explicit user feedback.
- Never interrupt the user with frequent unverified alerts (`<= 2` unprompted alerts/week default quietness budget).
- Never allow untrusted web/social text fetched during background research to act as instructions (`prompt-injection fencing`).
- Never break **Tori** (`bin/tori`, `Tori.app`, existing `clipagent` tests/zero-dep package runtime) when the memory brain service is stopped.

---

## 3. Constraints & Current Workspace Context

- **Runtime Host:** Apple Silicon macOS (`arm64`) with `Python 3.14.3` (`/opt/homebrew/bin/python3`), `Docker` + `docker-compose` (`/usr/local/bin/docker`, `/Applications/Docker.app`), `Node/npm` (`/opt/homebrew/bin/node`), and `Ollama` (`/opt/homebrew/bin/ollama`).
- **Tori Packaging Boundary:** Root [pyproject.toml](file:///Users/pawankumar/Downloads/clipagent/pyproject.toml) keeps `dependencies = []` so `clipagent` (`Tori.app`) builds and runs cleanly with stdlib Python + native Swift. Therefore:
  - The new Memory Brain backend (`services/brain/`) must live as an **isolated Python service with its own virtual environment/dependencies** (`fastapi`, `uvicorn`, `psycopg[binary]`, `pgvector`, `falkordb`, `mcp`, HTTP client, PDF parser) rather than adding third-party packages into `src/clipagent/`.
  - `src/clipagent/` integrates over localhost HTTP (`urllib.request`, stdlib only) with `<150ms` connect timeout and graceful fallback to existing `ConversationMemory(max_turns=5)` + `Gatekeeper` + `ActionExecutor`.
  - Extending `native/companion.swift` requires keeping `bin/tori build-app`, `bin/tori-companion --self-test`, and [appbundle.py](file:///Users/pawankumar/Downloads/clipagent/src/clipagent/appbundle.py) clean and passing.

---

## 4. Approaches Considered

1. **Approach 1 — Isolated Local Brain Service (`Postgres + pgvector + FalkorDB` in Docker + Python API/MCP + MV3 Extension + Tori HUD Watch Cards) *(Chosen)***
   - **Trade-offs:** Preserves Tori's existing capture/guardrails while giving the memory layer transactional integrity (`Postgres`), hybrid vector + FTS (`pgvector` + `tsvector`), and sub-millisecond multi-hop bi-temporal graph queries (`FalkorDB`). Local Docker containers migrate smoothly to hosted infra later if multi-device sync is added. Requires Docker running for the DB containers.
2. **Approach 2 — Zero-Docker Embedded Graph (`LadybugDB` / `Neo4j Relate`) *(Rejected)***
   - **Trade-offs:** Avoids Docker, but newer embedded graph engines are less mature under concurrent multi-worker access (`collector + reflection + watcher + MCP`) and require data migration to scale to cloud sync later.
3. **Approach 3 — Greenfield Go + Tauri + React + Temporal Platform *(Rejected)***
   - **Trade-offs:** Clean multi-user isolation, but adds months of multi-language boilerplate (`Go + Rust + React + Temporal`) before proving one live observe-remember-act loop on real daily activity.

---

## 5. Technical Architecture

### 5.1 System Topology

```
[ Chrome / Chromium MV3 Extension ] ──┐
  (search queries, >=8s public tabs,  │
   ChatGPT/Claude/Gemini turns)       │  POST /v1/events (localhost HTTP + Bearer)
                                      ▼
[ Laptop Collector Daemon ] ────────► [ Memory Brain API (`services/brain`, :8420) ]
  (folder backfill+writes, git, zsh,  │    ├── System 1 Gate (dedupe, blocklist, PII filter)
   frontmost app bundle name)         │    ├── Deterministic 4-Way Retrieval (/v1/context/retrieve)
                                      │    ├── System 2 Reflector & Watch Loop (privacy-tier routed)
[ Tori Mac HUD + Python Bridge ] ◄────┼──► ├── Policy & Action Proposal Audit Log (/v1/actions)
  (native/companion.swift +           │    └── MCP Server (`stdio` / HTTP for external AIs)
   src/clipagent/: watch_alert cards, │
   ActionExecutor handoff, fallback)  │
        ┌─────────────────────────────┼─────────────────────────────┐
        ▼                             ▼                             ▼
[ PostgreSQL 16 + pgvector ]   [ FalkorDB (GraphBLAS) ]   [ ~/.pime/ Markdown Plane ]
  Canonical events, vectors,     Bi-temporal entities,      skills/procedural/*.md
  intents, open_loops, claims    edges, world graph, PPR    briefs/L0-L2.md & drafts/
```

### 5.2 Capture & Privacy Boundary (Collectors)

1. **Browser Extension (`extensions/browser/`, TypeScript Manifest V3):**
   - **What it captures:**
     - Search queries from Google/Bing/DuckDuckGo/Perplexity URL parameters (`sanitized_cloud` eligible if user opts in, default `local_only`).
     - Settled non-incognito public web pages (`dwell_ms >= 8000`): `{url, title, domain, dwell_ms}` **plus capped readable text snippet** (client-side Readability extraction, max `4,000` chars scrubbed for auth tokens/emails/query secrets before queuing).
     - Conversation turns on explicitly supported AI hosts (`chatgpt.com`, `claude.ai`, `gemini.google.com`) captured via DOM observers (`privacy_tier = local_only` by default).
   - **Default Client-Side Denylist (Never Captured or Queued):**
     - Incognito windows, password/banking/medical domains, auth/SSO portals (`accounts.google.com`, `login.*`, `auth.*`, `okta.*`), personal/work webmail & collaboration SaaS (`mail.google.com`, `outlook.live.com`, `outlook.office.com`, `docs.google.com`, `sheets.google.com`, `slides.google.com`, `drive.google.com`, `calendar.google.com`, `slack.com`, `app.slack.com`, `discord.com`, `notion.so` unless explicitly allowlisted by user), `localhost` / RFC1918 private IPs, and custom user denylist patterns.
   - Local queue persisted in `chrome.storage.local` and flushed in batches to `http://127.0.0.1:8420/v1/events`.

2. **Laptop Collector (`services/brain/collectors/`):**
   - **Initial Backfill + Write Watcher:** On startup (and periodically/on change), scans explicitly configured allowlisted folders (`~/.pime/config.json`, e.g., `~/Documents/Resume`, selected project directories) to index existing documents (including CVs/PDFs, `.md`, `.txt`, code files with chunking + SHA256 content-hash dedupe) and incrementally watches filesystem writes/creations. Passive OS file *reads* are not tracked (`FSEvents` constraint).
   - **Git Context:** Extracts active branch, repo name, and commit messages/file categories in allowlisted repos.
   - **App Context (No Accessibility Prompt):** Logs active frontmost app bundle/name (`NSWorkspace.shared.frontmostApplication` style, excluding `DEFAULT_BLOCKED_APPS` from `clipagent.gatekeeper`), without window-title scraping.
   - **Terminal Activity:** Periodically tails `~/.zsh_history` by byte offset, strips/rejects lines matching secrets/tokens (`Bearer`, `API_KEY`, `.env`, passwords, URLs with credentials), and records normalized command metadata + context (`privacy_tier = local_only`).
   - Enforces path exclusions matching/extending `is_sensitive_file_path` (`.env`, `~/.ssh`, certificates, keychains, tax/bank docs).

3. **Tori (`src/clipagent/` + `native/companion.swift`) Integration:**
   - **Thin Python Bridge (`src/clipagent/memory_client.py`, stdlib `urllib` only):**
     - Sends explicit user prompts, summarized actions, and URL/PDF context as high-signal events when `127.0.0.1:8420` responds within `150ms`; fails over silently to local `ConversationMemory` when Brain is offline.
     - Calls `POST /v1/context/retrieve` selectively before `IntentRouter.route()` when query heuristics indicate open-ended personal/research/project/planning prompts (skipping pure utility conversions/one-line shell fixes so context doesn't pollute quick tasks).
     - Polls `/v1/notifications` for pending proactive watch matches and dispatches a new `watch_alert` IPC event over `~/.tori/companion.sock`.
   - **Native Swift HUD Watch Cards (`native/companion.swift` + `src/clipagent/companion_ipc.py`):**
     - Adds a compact interactive `watch_alert` card type in `companion.swift` displaying: concise opportunity/match title, matched evidence summary (`1–2` lines + source link), and 4 explicit buttons: **`Confirm Goal`**, **`Draft Plan`**, **`Not Relevant`**, and **`Snooze 30d`**.
     - Button clicks stream back over `companion.sock` to Python -> `POST /v1/notifications/{id}/ack` + `POST /v1/intents/{id}/feedback` (`Draft Plan` requests `POST /v1/open_loops/{id}/draft` -> writes Markdown draft to `~/.pime/drafts/` and displays clickable summary/path inside Tori's existing `OutputReaderPanel`).
     - Covered by Swift `--self-test` assertions and bundled cleanly into `Tori.app` via [appbundle.py](file:///Users/pawankumar/Downloads/clipagent/src/clipagent/appbundle.py).

### 5.3 Privacy Tiers & Model Routing (`Builder Call`)

Every `events`, `memories`, and `intent_hypotheses` record carries `privacy_tier`:
- **`local_only`** *(default for laptop files/CVs, `~/.zsh_history`, AI chat DOM logs, Tori prompts)*: Must ONLY be processed by **local Ollama** (`127.0.0.1:11434`). If Ollama is unreachable, events queue safely in `unconsolidated` state until Ollama returns — **never silently uploaded to Vertex/Gemini**.
- **`sanitized_cloud`** *(user-opted public browsing snippets, search topics, anonymized profile traits)*: May route to configured cloud LLMs (Vertex/Gemini) or Ollama fallback.
- **`public`** *(external world claims, open-loop web search results, government/company docs)*: Free to route to Vertex/Gemini (with Google Search grounding when available) or Ollama.
- Users may explicitly opt a source or category up to `sanitized_cloud` in `~/.pime/config.json`; by default, `local_only` guarantees personal life/laptop telemetry never leaves the machine for LLM consolidation.
- **L0/L1 & MCP Tier Filtering:** `POST /v1/context/retrieve` supports a `max_privacy_tier` request parameter (cloud callers/watches default to `sanitized_cloud`; local trusted callers like local Ollama/Claude Desktop/Cursor receive full local context as permitted).

### 5.4 Four-Plane Data Model

#### A. PostgreSQL 16 + `pgvector` (`infra/init.sql`)
- **`sources` / `source_permissions`**: Per-source allow/deny flags, default `privacy_tier`, retention TTL days, paused state.
- **`events`**: `id (uuid)`, `source`, `event_type`, `timestamp`, `ingested_at`, `dedupe_hash (unique)`, `privacy_tier`, `domain_or_app`, `title`, `raw_payload (jsonb)`, `content_text`, `consolidated_at`. Strictly immutable raw observations.
- **`memories`**: `id`, `plane` (`episodic|semantic|learning|cognitive|social`), `privacy_tier`, `summary`, `detail`, `status` (`active|dormant|outdated|corrected|deleted`), `confidence`, `embedding (vector(768))` *(explicit dimension matched to Ollama `nomic-embed-text` / aligned projection)*, `embedding_model`, `tsv (tsvector)`, `first_seen_at`, `last_seen_at`, `superseded_by`.
- **`memory_evidence`**: `(memory_id, event_id, relation 'supports'|'contradicts', weight)` — mandatory provenance tracing every memory back to real observations.
- **`intent_hypotheses`**: `id`, `title`, `latent_goal`, `privacy_tier`, `status` (`emerging|active|confirmed|dormant|completed|abandoned|rejected|expired`), `confidence (0..1)`, `supporting_evidence (jsonb)`, `contradictory_evidence (jsonb)`, `related_entities (text[])`, `first_observed_at`, `last_observed_at`, `reassessment_date`, `user_feedback_note`.
- **`open_loops` (Watch Triggers)**: `id`, `intent_id (nullable FK)`, `watch_type` (`web_search|page_diff|deadline`), `sanitized_query_or_url`, `match_criteria`, `cadence_hours`, `last_checked_at`, `next_check_at`, `last_content_hash`, `quiet_cooldown_until`, `status`.
- **`world_claims` & `claim_evidence`**: External claims (`claim_text`, `verification_status` `verified|unverified|contradicted`, `confidence`), source URL, source publication date, observed timestamp.
- **`learning_topics`**: `topic_slug`, `concept_name`, `mastery_estimate (0..1)`, `demonstrated_signals`, `gaps`, `last_practiced_at`.
- **`notifications`**: `id`, `open_loop_id`, `intent_id`, `title`, `summary`, `evidence_urls (jsonb)`, `status` (`pending|delivered|confirmed|dismissed|snoozed`), `created_at`, `acted_at`.
- **`action_proposals` & `audit_logs`**: Every proposed side-effect action logged with `ALLOW | ASK | DENY`, policy rule reason, `client_target` (`tori|mcp|internal`), status (`pending_approval|approved|rejected|executed|denied`), and audit timestamps.

#### B. FalkorDB Bi-Temporal Property Graph (`brain_graph`)
- **Nodes:** `:Person`, `:Project`, `:Skill`, `:Topic`, `:Organization`, `:Country`, `:Intent`, `:WorldClaim`, `:Document` (each carries `privacy_tier` + canonical slug/aliases).
- **Edges:** Typed relationships (`:INTERESTED_IN`, `:WORKING_ON`, `:STUDIED`, `:HAS_GAP_IN`, `:SUPPORTS`, `:CONTRADICTS`, `:QUALIFIES_FOR`, `:RELATES_TO`), each carrying `{edge_id, valid_at, invalid_at, ingested_at, confidence, source_event_id, privacy_tier}`.
- **Invalidation Rule:** Contradictory facts set `invalid_at = event.timestamp` on the older edge and create the replacement edge (`valid_at = event.timestamp`) instead of erasing history.
- **Graph Retrieval:** Multi-hop neighborhood lookup + deterministic Personalized PageRank (built via adjacency walk over entity seed nodes in Python/Cypher) connects indirect paths such as `(User)-[:HAS_SKILL]->(:Skill)-[:QUALIFIES_FOR]->(:WorldClaim)`.

#### C. Compiled Markdown & Procedural Plane (`~/.pime/`)
- **`skills/procedural/*.md`**: YAML frontmatter + structured procedural guidance (`coding-style.md`, `research-habits.md`, `communication-voice.md`), directly editable by the user; manual edits feed back as explicit high-authority corrections.
- **`briefs/L0_identity.md`**: Compact (~400–600 tokens) core summary (role, core stack, confirmed goals, key constraints).
- **`briefs/L1_active_state.md`**: Current active projects, top `Active`/`Confirmed` intents, active learning topics, near-term deadlines (~1,000–1,500 tokens).
- **`briefs/topics/<slug>.md`**: On-demand L2 topic dossiers linking memories, claims, and sources.
- **`drafts/*.md`**: Generated action drafts (e.g., visa checklist/application plan created when the user selects `Draft Plan`).

### 5.5 Processing Loops & Action Boundary

1. **System 1 Ingestion (`POST /v1/events`):**
   - Verify bearer token + source permission -> scrub secrets -> assign `privacy_tier` -> compute `dedupe_hash` -> insert immutable `events` row -> update heuristic recurrence counters -> return `202` immediately (zero LLM calls).
2. **System 2 Reflection Cycle (Async worker every `6h` or `POST /v1/consolidate`):**
   - Partitions unconsolidated events **strictly by `privacy_tier`** (`local_only` batches wait/run on Ollama only; `sanitized_cloud`/`public` may use configured cloud or Ollama).
   - Clusters noisy sessions locally before calling Reasoning Gateway with strict JSON schema extraction (`ConsolidationPatch`: candidate memories with event citations, learning signals, `intent_hypotheses` supporting/contradictory deltas, `open_loops` candidates, `procedural` skill patterns).
   - Heuristic gate enforces `>= 3` distinct sessions (or explicit AI chat/user prompt) before spawning a new `emerging` `intent_hypothesis`.
   - Deterministic Python validator verifies schema, citation IDs, and contradiction rules before committing to Postgres + FalkorDB and recompiling `L0`/`L1` briefs.
3. **Deterministic 4-Way Recall (`POST /v1/context/retrieve`) — Builder Call (`Zero-LLM Hot Path`):**
   - Strictly deterministic (`<150ms` budget, zero LLM round-trip): computes query embedding (`nomic-embed-text`) -> dispatches 4 concurrent queries respecting `max_privacy_tier`:
     1. `pgvector` cosine top-K over `memories` + `world_claims`
     2. Postgres `tsvector` full-text match
     3. Deterministic token/alias extraction matching FalkorDB entity seeds + 2-hop / PageRank expansion (`invalid_at IS NULL` unless historical timestamp specified)
     4. Active `intent_hypotheses` & temporal `reassessment_date` relevance match
   - Merges via RRF and returns structured sections: `L0/L1` briefs, **Confirmed Facts**, **Active Hypotheses (with confidence & evidence)**, and **Relevant Procedural Skills**.
   - Optional LLM-synthesized Q&A lives separately at `POST /v1/ask`.
4. **System 2 Future Watch Loop (Scheduled Worker):**
   - Queries `open_loops` where `next_check_at <= now()` and `status = 'active'`.
   - Runs scoped web searches / public doc diffing (`sanitized_query_or_url`, stripped of personal PII, guarded against SSRF).
   - Evaluates `<untrusted_web_evidence>` against user `skills` / constraints (evaluating `local_only` user constraints locally when required, or sanitized match constraints in cloud).
   - If materially new AND quietness budget allows (`notifications_last_7d < 2` default unless tied to confirmed deadline/goal), writes a `PendingNotification` surfaced on Tori's `watch_alert` card + MCP inbox.
5. **Policy & Execution Ownership (`services/brain/policy.py` vs. Tori / MCP) — Builder Call:**
   - `services/brain` executes ONLY memory writes, read-only public web watches, and local draft Markdown files (`~/.pime/drafts/`). It does **not** duplicate Tori's shell, AppleScript, Calendar, or Gmail runner.
   - `services/brain/policy.py` classifies proposed side effects (`ALLOW | ASK | DENY`), records proposals in `action_proposals` + `audit_logs`, and exposes `/v1/actions/pending` + `/v1/actions/{id}/resolve`.
   - Real-world executions (`send email`, `run command`, `calendar event`, `submit form`) always resolve to `ASK` or `DENY` and are executed solely by **Tori (`ActionExecutor` / `integrations.py`)** or authorized MCP clients after user confirmation.

### 5.6 API & MCP Contract

- **REST API (`127.0.0.1:8420`, Bearer token in `~/.pime/auth_token`):**
  - `POST /v1/events`, `POST /v1/consolidate`
  - `POST /v1/context/retrieve`, `POST /v1/ask`, `GET /v1/briefs/{level}`
  - `GET /v1/intents`, `POST /v1/intents/{id}/feedback` (`confirm|reject|snooze|correct`)
  - `POST /v1/open_loops/{id}/draft` (generates `ALLOW` Markdown plan draft)
  - `GET /v1/notifications`, `POST /v1/notifications/{id}/ack` (`confirmed|dismissed|snoozed`)
  - `GET /v1/memory`, `DELETE /v1/memory/{scope}` (cascading forget across Postgres `events`/`memories`/`evidence`, FalkorDB edges/orphans, and recompiled `L0/L1` briefs)
  - `GET /v1/actions/pending`, `POST /v1/actions/{id}/resolve`
  - `GET /v1/health`
- **MCP Server (`services/brain/mcp_server.py`):** Exposes `memory_retrieve`, `memory_record_note`, `intent_inspect`, `intent_feedback`, `open_loop_create`, `memory_forget` over stdio MCP for Claude Desktop, Cursor, and Antigravity.

---

## 6. Verification & Evaluation Harness

1. **Unit & Integration Suites (`services/brain/tests/` + Chrome extension checks + `tests/`):**
   - Bi-temporal invalidation tests (edge contradiction sets `invalid_at` on older edge cleanly without deleting history).
   - Privacy-tier routing tests (`local_only` events never invoke Vertex/Gemini mocks when Ollama is down; queue cleanly instead).
   - Contradiction & evidence separation tests (single casual visit never creates `confirmed` goal; supporting + contradicting evidence updates confidence monotonically).
   - Cascading forget tests (domain/date deletion wipes matching `events`, updates/deletes derived `memories`, prunes FalkorDB links, and rebuilds `L0/L1` Markdown).
   - **Synthetic Visa / Open-Loop End-to-End Test:** ingest simulated Chrome searches + AI chat + sample CV PDF -> reflection infers `active` relocation intent + registers `open_loop` -> simulated mock visa announcement triggers match -> `watch_alert` notification surfaces once -> `Draft Plan` produces `~/.pime/drafts/*.md` while repeat polls respect quietness budget.
   - **Tori HUD & Regression Checks:** `bin/tori build-app`, `bin/tori-companion --self-test` (covering new `watch_alert` card rendering & callbacks), and `python3 -m unittest discover -s tests -t . -v` passing both when Brain daemon is live and when stopped.

---

## 7. Builder Calls & Settled Decisions

The following choices were explicitly decided or settled as engineering defaults so implementation planning can proceed cleanly:

1. **Privacy Tier Routing *(Builder Call)*:** Added explicit `privacy_tier` (`local_only | sanitized_cloud | public`). Personal laptop files, `~/.zsh_history`, AI chat turns, and Tori prompts default to `local_only` (processed strictly via local Ollama, queueing if Ollama is offline rather than sending raw data to cloud LLMs). Public watch queries and opted-in external research use configured cloud LLMs or Ollama.
2. **Tori Native HUD Scope *(User Decided)*:** Extending `native/companion.swift` and `src/clipagent/companion_ipc.py` with compact interactive `watch_alert` cards (`Confirm Goal`, `Draft Plan`, `Not Relevant`, `Snooze 30d`), while keeping full memory inspection/editing in CLI, MCP, and `~/.pime/` Markdown files.
3. **Browser & Laptop Ingestion Depth *(User Decided)*:** Chrome extension captures AI chats (`chatgpt.com`, `claude.ai`, `gemini.google.com`), search queries, and settled public page readable snippets (up to `4,000` chars) while blocking webmail (`mail.google.com`, `outlook.*`), `docs/sheets/slides/drive/calendar.google.com`, `slack.com`, banking, auth, and incognito by default. Laptop collector runs an initial folder/CV/PDF backfill + write watch on opted-in folders, git metadata, frontmost app bundle name (`NSWorkspace`, no Accessibility prompt), and secret-scrubbed `~/.zsh_history`.
4. **Action Execution Ownership *(Builder Call)*:** `services/brain` executes only memory updates, read-only public web checks, and Markdown drafts (`~/.pime/drafts/`); external side-effect execution remains in Tori (`ActionExecutor` / `integrations.py`) or MCP callers behind `policy.py` `ALLOW/ASK/DENY` gating + audit logging.
5. **Deterministic Hot-Path Retrieval *(Builder Call)*:** `POST /v1/context/retrieve` is strictly zero-LLM (`<150ms` deterministic embedding + FTS + entity-seed graph PageRank + RRF); natural-language Q&A synthesis lives separately at `POST /v1/ask`. Tori applies relevance heuristics before injecting memory into `IntentRouter.route()`.
6. **Local Docker Ports & Embeddings *(Builder Call)*:** `infra/docker-compose.yml` binds `pgvector/pgvector:pg16` on `127.0.0.1:5433` and `falkordb/falkordb` on `127.0.0.1:6380`; default embeddings use Ollama `nomic-embed-text` (`768` dims).
7. **Left to Builder During Implementation Planning:** Exact SQL DDL column indexes, Python dependency pins/venv setup inside `services/brain/`, exact consolidation prompt JSON schemas, Chrome extension popup styling, and Swift card animations.
