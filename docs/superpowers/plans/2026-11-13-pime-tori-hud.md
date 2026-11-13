# PIME Tori Desktop HUD & Context Bridge Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Wire **Tori** (`src/clipagent/` + `native/companion.swift`) cleanly into the `PIME` Brain service (`127.0.0.1:8420`) as Desktop Client #1 — selectively injecting `L0/L1` + retrieved memory into `IntentRouter.route()`, logging explicit prompts/URLs/PDFs cleanly, polling proactive `open_loop` matches, and rendering interactive native Swift `watch_alert` cards (`Confirm Goal`, `Draft Plan`, `Not Relevant`, `Snooze 30d`).

**Architecture:** `src/clipagent/memory_client.py` talks to `http://127.0.0.1:8420` strictly over Python stdlib `urllib.request` with `0.15s` connect timeouts (`0.8s` read cap) and silent graceful degradation when Brain is offline. `companion_ipc.py` and `cli.py` enrich eligible prompts via `should_inject_memory(instruction)` and dispatch deduplicated `watch_alert` IPC frames over `~/.tori/companion.sock` into `native/companion.swift`'s `CompanionState` (`Confirm Goal` / `Draft Plan` / `Not Relevant` / `Snooze 30d`), returning actions via `watch_alert_response`.

**Tech Stack:** Python `3.14` stdlib (`urllib.request`, `json`, `threading`, `asyncio`), Swift `6.4` (`SwiftUI`, `AppKit`, `NSPanel`), Unix domain sockets (`~/.tori/companion.sock`), `unittest`, `bin/tori build-app`, `bin/tori-companion --self-test`.

**Spec:** `docs/superpowers/specs/2026-11-13-personal-intelligence-memory-design.md`

## Global Constraints

- Depends on Plan 1 endpoints (`POST /v1/events`, `POST /v1/context/retrieve`, `GET /v1/notifications`, `POST /v1/notifications/{id}/ack`, `POST /v1/intents/{id}/feedback`, `POST /v1/open_loops/{id}/draft`).
- Preserve **zero third-party pip dependencies** in `/Users/pawankumar/Downloads/clipagent/pyproject.toml` (`dependencies = []`) — `src/clipagent/` uses Python stdlib only.
- When `127.0.0.1:8420` is stopped or `~/.pime/auth_token` is absent/invalid (`401`/`403`), Tori (`watch`, inline prompt, clipboard actions, and all 56 existing unit tests) must run seamlessly with zero crashes or slowdowns.
- Selective injection only: skip memory lookup on short utility commands / conversions / syntax fixes (`should_inject_memory`) so irrelevant personal history doesn't pollute quick prompts.
- Preserve existing `Gatekeeper` privacy protections (`CONCEALED_PASTEBOARD_TYPES`, `DEFAULT_BLOCKED_APPS`) — never emit blocked-app or concealed clipboard payloads to `/v1/events`.
- Compiled Swift app must keep `bin/tori build-app` and `bin/tori-companion --self-test` passing on `arm64-apple-macos14.0`.

## Review Focus

1. Connection refused or slow Brain server (`>150ms` connect / offline socket) must return fallback defaults cleanly without blocking `IntentRouter.route()` or throwing into `_watch_loop` (tested in Task 1 & Task 2).
2. Utility/one-shot prompts (`"convert 50 usd to eur"`, `"format this json"`, `"git status"`) must skip `/v1/context/retrieve` cleanly while planning/research/career/project queries inject retrieved context cleanly (tested in Task 2).
3. Stale or missing `~/.pime/auth_token` returning HTTP `401`/`403` must swallow auth errors cleanly in background notification polling without flooding logs or breaking watch mode (tested in Task 1 & Task 3).
4. Repeated background notification polls before the user acts on a shown alert must deduplicate by `notification_id` so the capsule does not re-pop or re-steal focus (tested in Task 3).
5. Clicking `Draft Plan` on a `watch_alert` card must generate the Markdown draft via Brain (`~/.pime/drafts/*.md`) and open a readable summary in `OutputReaderPanel` cleanly without triggering `ActionExecutor` shell confirmation or getting lost if auto-collapse fires (tested in Task 3 & Task 4).

---

### Task 1: Stdlib `MemoryClient` Bridge (`src/clipagent/memory_client.py`)

**Files:**
- Create: `src/clipagent/memory_client.py`
- Test: `tests/test_memory_client.py`

**Interfaces:**
- Produces: `read_pime_auth_token(pime_dir: Path | None = None) -> str | None`, `should_inject_memory(instruction: str) -> bool`, `MemoryClient(base_url: str = "http://127.0.0.1:8420", pime_dir: Path | None = None, connect_timeout: float = 0.15, read_timeout: float = 0.8)` with `.retrieve_context(query: str, *, max_privacy_tier: str = "local_only", token_budget: int = 1200) -> str | None`, `.record_event_async(source: str, event_type: str, title: str, content_text: str, domain_or_app: str = "tori") -> None`, `.poll_notifications() -> list[dict[str, Any]]`, `.respond_watch_alert(notification_id: str, intent_id: str | None, open_loop_id: str | None, action: str) -> dict[str, Any] | None`.

- [ ] **Step 1: Write failing tests in `tests/test_memory_client.py`** against an ephemeral `http.server.HTTPServer` verifying: (a) **Review Focus #1** — unreachable port fails silently in `<0.25s` returning `None` / `[]`, (b) **Review Focus #3** — `401`/`403` responses fail gracefully returning `[]` / `None`, (c) `should_inject_memory` returns `False` for `"convert 50 usd to eur"` / `"format json"` and `True` for `"what should i focus on for germany visa prep?"`, and (d) `respond_watch_alert(..., action="draft_plan")` calls `/notifications/{id}/ack` + `/open_loops/{id}/draft` and returns formatted summary + draft path.
- [ ] **Step 2: Run `python3 -m unittest tests/test_memory_client.py -v` and verify FAIL.**
- [ ] **Step 3: Implement `src/clipagent/memory_client.py` using stdlib `urllib.request`, `threading` daemon posts for fire-and-forget telemetry, and clean JSON error handling.**
- [ ] **Step 4: Run `python3 -m unittest tests/test_memory_client.py -v` and verify PASS.**
- [ ] **Step 5: Commit stdlib `MemoryClient`:**
  `git add src/clipagent/memory_client.py tests/test_memory_client.py && git commit -m "feat(tori): add zero-dependency stdlib PIME memory client"`

### Task 2: Selective Memory Grounding & Telemetry Hooks in `companion_ipc.py`

**Files:**
- Modify: `src/clipagent/companion_ipc.py`
- Modify: `src/clipagent/cli.py`
- Test: `tests/test_companion_ipc.py`

**Interfaces:**
- Consumes: `MemoryClient` (Task 1), existing `run_inline_prompt` / `execute_agentic_route` / `EnrichedEvent` (`companion_ipc.py`).
- Produces: Optional `memory_client: MemoryClient | None = None` keyword param on `run_inline_prompt(...)` and `execute_agentic_route(...)`, formatting retrieved `L0/L1` + top evidence cleanly inside the routed prompt context when `should_inject_memory(instruction)` is true, plus fire-and-forget `record_event_async` on permitted prompts/URLs/copied PDFs (respecting `Gatekeeper` blocks — never emitting blocked apps/concealed pasteboard).

- [ ] **Step 1: Add failing tests in `tests/test_companion_ipc.py`** covering: (a) `run_inline_prompt` with utility instruction `"format this json"` skips `memory_client.retrieve_context` (**Review Focus #2**), (b) open-ended planning instruction injects mock retrieved context into `EnrichedEvent` passed to `IntentRouter.route()` and logs high-signal prompt event via `record_event_async`, and (c) passing `memory_client=None` or an unreachable `MemoryClient` preserves exact existing behavior (`Review Focus #1`).
- [ ] **Step 2: Run `python3 -m unittest tests/test_companion_ipc.py -v` and verify FAIL.**
- [ ] **Step 3: Update `companion_ipc.py` (`run_inline_prompt`, `execute_agentic_route`) and pass `MemoryClient()` cleanly in `cli.py`'s `_watch_loop` & inline handlers.**
- [ ] **Step 4: Run `python3 -m unittest tests/test_companion_ipc.py -v` and verify PASS.**
- [ ] **Step 5: Commit Tori memory grounding hooks:**
  `git add src/clipagent/companion_ipc.py src/clipagent/cli.py tests/test_companion_ipc.py && git commit -m "feat(tori): wire selective PIME context injection and event logging"`

### Task 3: Background Notification Polling & `watch_alert` / `watch_alert_response` Python IPC

**Files:**
- Modify: `src/clipagent/companion_ipc.py`
- Modify: `src/clipagent/cli.py`
- Test: `tests/test_watch_alert_ipc.py`

**Interfaces:**
- Consumes: `MemoryClient.poll_notifications()`, `MemoryClient.respond_watch_alert(...)` (Task 1), `CompanionIPCServer` (`companion_ipc.py`), `format_done_event` (`companion_ipc.py`).
- Produces: `format_watch_alert_event(notification: dict[str, Any]) -> dict[str, Any]` (`{"type": "watch_alert", "notification_id": ..., "intent_id": ..., "open_loop_id": ..., "title": ..., "summary": ..., "evidence_urls": [...]}`), background poller loop inside `_watch_loop` (`cli.py`) keeping an `active_watch_ids: set[str]` cache so duplicates are suppressed (**Review Focus #4**), and `elif cmd_type == "watch_alert_response"` command handler in `cli.py` handling `confirm_goal`, `draft_plan`, `not_relevant`, and `snooze_30d` (broadcasting clean `done` card with Markdown body/path on `draft_plan`).

- [ ] **Step 1: Write failing tests in `tests/test_watch_alert_ipc.py`** verifying: (a) polling the same `notification_id` three times broadcasts `watch_alert` only once (**Review Focus #4**), (b) handling `watch_alert_response` with `action="confirm_goal"` acks Brain and broadcasts concise `done` pill, (c) `action="draft_plan"` calls Brain draft generator and broadcasts expandable `done` card containing clickable Markdown link to `~/.pime/drafts/*.md` (**Review Focus #5**), and (d) `not_relevant` / `snooze_30d` cleanly clear `notification_id` from active display.
- [ ] **Step 2: Run `python3 -m unittest tests/test_watch_alert_ipc.py -v` and verify FAIL.**
- [ ] **Step 3: Implement `format_watch_alert_event` in `companion_ipc.py` and notification polling + `watch_alert_response` dispatch in `cli.py`.**
- [ ] **Step 4: Run `python3 -m unittest tests/test_watch_alert_ipc.py tests/test_companion_ipc.py -v` and verify PASS.**
- [ ] **Step 5: Commit Python `watch_alert` IPC loop:**
  `git add src/clipagent/companion_ipc.py src/clipagent/cli.py tests/test_watch_alert_ipc.py && git commit -m "feat(tori): add deduplicated watch_alert polling and feedback IPC"`

### Task 4: Native Swift `watch_alert` Card UI (`native/companion.swift`), `--self-test` & `Tori.app` Bundle

**Files:**
- Modify: `native/companion.swift`
- Modify: `tests/test_companion_binary.py`

**Interfaces:**
- Consumes: IPC event `"type": "watch_alert"` emitted by `cli.py` (Task 3).
- Produces: `PendingWatchAlert` struct + `CapsuleMode.watchAlert(PendingWatchAlert)`, `CompanionState.respondWatchAlert(notificationId: String, intentId: String?, openLoopId: String?, action: String)` emitting `watch_alert_response`, dark frosted-glass `WatchAlertCapsuleView` featuring **`Confirm Goal`**, **`Draft Plan`**, **`Not Relevant`**, and **`Snooze 30d`** pills + clickable evidence link, plus self-test assertions in `native/companion.swift --self-test` and updated `bin/tori build-app`.

- [ ] **Step 1: Extend `tests/test_companion_binary.py`** to assert `bin/tori-companion --self-test` passes `WATCH_ALERT_CARD_OK` and `python3 -m unittest discover -s tests -t . -v` verifies rebuilt `Tori.app`. Run `python3 -m unittest tests/test_companion_binary.py -v` and confirm FAIL before Swift edit.
- [ ] **Step 2: Implement `PendingWatchAlert`, `.watchAlert` case in `CompanionState.handleEvent(_:)`, `respondWatchAlert(...)`, `WatchAlertCapsuleView` inside `native/companion.swift` (cancelling `autoCollapseTask` so interactive alert cards don't vanish mid-read — Review Focus #5), and add `--self-test` checks verifying `watch_alert` enters `.watchAlert` mode and `Draft Plan` transitions cleanly to `.thinking` and opens `done` reader card.**
- [ ] **Step 3: Compile & bundle via `bin/tori build-app` (`arm64-apple-macos14.0`).**
- [ ] **Step 4: Run `bin/tori-companion --self-test` (confirm `COMPANION_SELF_TEST_OK` + `WATCH_ALERT_CARD_OK`), run full `python3 -m unittest discover -s tests -t . -v` (all tests PASS cleanly with Brain daemon stopped), and test live smoke launch against running Brain daemon from Plan 1.**
- [ ] **Step 5: Commit Swift HUD `watch_alert` cards and verify clean tree:**
  `git add native/companion.swift tests/test_companion_binary.py && git commit -m "feat(hud): render interactive PIME watch_alert cards in native Swift capsule"`

