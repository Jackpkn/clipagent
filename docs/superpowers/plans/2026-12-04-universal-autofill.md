# Universal macOS Autofill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build fast, native OS-wide autofill inside Tori (zero browser extensions) with <15ms local suggestions floating below focused text fields, clipboard-preserving insertion, quiet canonical-field learning, and offline-first `⌥A` Smart Autofill with LLM fallback.

**Architecture:** Modular Swift components (`native/autofill_engine.swift`, `native/autofill_panel.swift`, launched from `native/main.swift` alongside `native/companion.swift`) observe focused macOS Accessibility text elements across all browsers and native apps and render a non-activating floating pill with a scoped `Tab`/`↑`/`↓`/`Esc` interceptor. Swift communicates over Tori's existing Unix socket (`companion_ipc.py`) directly to a low-latency IPC handler in `src/clipagent/cli.py` backed by a new SQLite + FTS5 vault in `src/clipagent/autofill.py` (`~/.tori/memory.db`) and `IntentRouter.generate_text()` for optional AI fills.

**Tech Stack:** Swift 5.9+ (AppKit, SwiftUI, ApplicationServices/AX, Carbon hotkeys, CoreGraphics), Python 3 stdlib (`sqlite3` + FTS5, `threading`, `json`, `urllib`), existing `CompanionIPCServer` Unix socket, existing `IntentRouter`.

**Spec:** [2026-12-04-universal-autofill-design.md](file:///Users/pawankumar/Downloads/clipagent/docs/superpowers/specs/2026-12-04-universal-autofill-design.md)

## Global Constraints

- **Platform & build:** macOS 14+ (`arm64-apple-macos14.0`), compiled with `/usr/bin/swiftc` via `src/clipagent/appbundle.py`.
- **Zero third-party Python dependencies:** Root `pyproject.toml` MUST keep `dependencies = []` (Python standard library + SQLite3 FTS5 only).
- **Zero browser extensions:** Do not require or modify `extensions/browser/`.
- **Zero hardcoded prose NLP heuristics:** Local matching uses structural W3C/HTML/AX metadata + SQLite FTS5 `unicode61` BM25 scoring against the user's entries; open-ended/unfamiliar fields defer to the LLM on demand (`⌥A`).
- **Existing Swift regression guard:** `tests/test_companion_binary.py` asserts specific symbols exist in `native/companion.swift` and forbids the literal string `"⌥Space"` and legacy symbols inside `native/companion.swift`. Keep those invariants intact.
- **Privacy & permissions:** Never prompt macOS Accessibility on launch (only when user triggers `⌥A` or Autofill settings/toggle); never read, suggest, fill, or learn from `AXSecureTextField`, password/OTP/card/SSN/secret fields, password managers, incognito windows, or `autofill_muted_apps`.
- **Zero AI attribution:** No AI authorship references in commits, code comments, or docs.

## Review Focus

1. **Clipboard preservation & race safety:** Rich clipboard items (images/RTF/URLs) must survive autofill insertion intact, a user copy arriving during the 180ms paste window (`changeCount` changed) must not be overwritten, and self-marked autofill pastes must never trigger Tori's clipboard watcher or copy-nudge.
2. **Multi-display & bottom-edge coordinate flipping:** Inputs near the bottom/right screen edge or on secondary monitors (including negative CG coordinates) must clamp the floating pill inside the containing screen's `visibleFrame` and flip above the field rather than going off-screen.
3. **Sensitive & lookalike field rejection:** Password, OTP/2FA, PIN, CVV, Luhn 13–19 digit card numbers, SSNs, API keys/tokens, password managers, incognito windows, and `autofill_muted_apps` must be rejected across query, save, blur-learn, and AI prompt/output paths.
4. **Stale async IPC / rapid `Tab` racing:** Out-of-order `autofill_suggestions` or `autofill_ai_result` responses carrying an older `request_id` must be dropped in Swift so a prior field's suggestion never appears on or fills the newly focused field.
5. **Unicode, FTS5 punctuation & multi-value profiles:** Non-ASCII labels/values (Devanagari, CJK, accented characters), FTS5-hostile punctuation (`"`, `*`, `()`, `AND`/`OR`), and multiple values for the same `(field_key, profile)` (e.g., personal + work emails) must never crash queries, never silently overwrite distinct values, and always rank domain-matching entries `#1`.

---

## File Structure

- **Modify:** `src/clipagent/settings.py` — persist `autofill_enabled`, `autofill_learn_prompts`, and `autofill_muted_apps` (independent of global `ignored_apps`).
- **Create:** `src/clipagent/autofill.py` — security filter, canonical W3C/profile field key resolver, `AutofillStore` (`autofill_entries`, `autofill_entries_fts`, `autofill_dismissals` in `~/.tori/memory.db`), deterministic matcher, blur-learning evaluator, and hybrid local-first + LLM `run_smart_autofill()`.
- **Modify:** `src/clipagent/router.py` — add `generate_text(...)` to router backends and `IntentRouter` for lightweight strict-JSON completions.
- **Modify:** `src/clipagent/cli.py` — wire low-latency autofill IPC commands directly from `_on_ipc_command`, cancellable `autofill_ai_fill` worker, updated `status` broadcast, and `tori autofill list|add|remove` CLI commands.
- **Modify:** `src/clipagent/appbundle.py` — compile multi-file companion Swift sources (`native/main.swift`, `native/companion.swift`, `native/autofill_engine.swift`, `native/autofill_panel.swift`) and check `max(mtime)`.
- **Create:** `native/main.swift` — minimal entry point invoking `runToriCompanionMain()`.
- **Create:** `native/autofill_engine.swift` — AX focus observer, quiet trust watcher, `AXEnhancedUserInterface` enablement, safety filter, bounded label/form inspector, and atomic clipboard-preserving insertion.
- **Create:** `native/autofill_panel.swift` — multi-display frame calculator, non-activating `AutofillFloatingPanel`, SwiftUI suggestion pill, 4s learn chip, multi-field preview, profile manager sheet, and scoped `CGEventTap` key interceptor.
- **Modify:** `native/companion.swift` — wrap startup into `runToriCompanionMain()`, register `⌥A` hotkey, wire ViewModel autofill state/events/menu items, and add `AUTOFILL_ENGINE_OK` self-tests.
- **Create:** `tests/test_autofill.py` — comprehensive unit & Unix-socket IPC tests for vault, matcher, security, smart AI fill, low-latency IPC, and CLI commands.
- **Modify:** `tests/test_appbundle.py` & `tests/test_companion_binary.py` — verify multi-file Swift compilation and `AUTOFILL_ENGINE_OK` self-test output.

---

### Task 1: Autofill Settings & Local SQLite FTS5 Vault + Matcher

**Files:**
- Modify: `src/clipagent/settings.py:12-127`
- Create: `src/clipagent/autofill.py`
- Create: `tests/test_autofill.py`

**Interfaces:**
- Consumes: `default_state_dir` from `clipagent.settings`; `scrub_local_secrets`, `_extract_search_tokens` from `clipagent.local_memory`.
- Produces:
  - `settings.py`: `DEFAULT_USER_SETTINGS` keys `autofill_enabled: True`, `autofill_learn_prompts: True`, `autofill_muted_apps: []`; `save_user_settings(..., autofill_enabled: bool | None = None, autofill_learn_prompts: bool | None = None, mute_autofill_app: str | None = None, unmute_autofill_app: str | None = None, clear_autofill_muted_apps: bool = False)`.
  - `autofill.py`:
    - `is_sensitive_field(field_ctx: dict[str, Any]) -> bool`
    - `is_sensitive_value(value: str) -> bool`
    - `resolve_canonical_field_key(field_ctx: dict[str, Any]) -> str`
    - `extract_url_host(url: str) -> str`
    - `AutofillStore(db_path: Path | str | None = None)` with methods:
      - `add_or_update(field_key: str, value: str, *, label: str = "", aliases: list[str] | None = None, profile: str = "personal", domain_hints: list[str] | None = None, source: str = "manual") -> dict[str, Any]`
      - `list_entries(*, profile: str | None = None) -> list[dict[str, Any]]`
      - `delete_entry(entry_id: int) -> bool`
      - `delete_by_key(field_key: str, *, profile: str | None = None) -> int`
      - `record_use(entry_id: int, *, domain_hint: str = "", is_private: bool = False) -> bool`
      - `dismiss_candidate(field_key: str, value: str) -> None`
      - `is_dismissed(field_key: str, value: str) -> bool`
      - `match_field(field_ctx: dict[str, Any], *, limit: int = 3, min_score: float = 0.55) -> list[dict[str, Any]]`
      - `evaluate_blur_learning(field_ctx: dict[str, Any], typed_value: str, *, session_suppressed: set[tuple[str, str]] | None = None) -> dict[str, Any] | None`

- [ ] **Step 1: Write failing tests in `tests/test_autofill.py`**

Write tests covering:
- `test_settings_persists_autofill_flags_and_separate_muted_apps`: verify `autofill_enabled=True`, `autofill_learn_prompts=True`, `autofill_muted_apps=[]` defaults, and muting `"Slack"` via `mute_autofill_app` leaves `ignored_apps` empty while `clear_autofill_muted_apps=True` clears only `autofill_muted_apps`.
- `test_vault_crud_multi_value_and_domain_lru`: verify adding two distinct emails (`pawan@personal.dev` under `personal`, `pawan@work.io` under `work`) inserts two rows; re-adding the same `(email, personal, pawan@personal.dev)` updates in place without duplicating; `record_use` increments `use_count` and caps `domain_hints` at 12 most-recent hosts while skipping `is_private=True`.
- `test_matcher_canonical_unicode_punctuation_and_domain_ranking`: verify matching an email field ranks the `work` email `#1` on `https://work.io/signup` and returns both with `profile` metadata; verify Unicode Devanagari/CJK custom labels and FTS5-hostile punctuation (`"Work (Primary)* OR NOT"`) match without SQLite syntax errors; verify blank metadata returns `[]`.
- `test_security_rejects_passwords_otps_luhn_cards_and_secrets`: verify `is_sensitive_field` rejects `AXSecureTextField`, `password`, `otp`, `2fa`, `cvv`, `ssn`, `api_key`; verify `is_sensitive_value` rejects a valid Luhn 16-digit card number (`4532015112830366`) and `sk-proj-` API keys; verify `add_or_update` raises `ValueError`, `match_field` returns `[]`, and `evaluate_blur_learning` returns `None` for all of them.
- `test_blur_learning_canonical_only_and_dismissals`: verify `evaluate_blur_learning` returns a learn prompt for an unseen value typed into an `email`/`github_url` field, returns `None` for non-canonical fields like `"Email Subject"` or `"Issue Title"`, returns `None` if already saved, and stays permanently suppressed after `dismiss_candidate(field_key, value)`.

- [ ] **Step 2: Run tests to verify failure**

Run: `PYTHONPATH=src python3 -m unittest tests/test_autofill.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'clipagent.autofill'`).

- [ ] **Step 3: Update `src/clipagent/settings.py`**

Add `"autofill_enabled": True`, `"autofill_learn_prompts": True`, and `"autofill_muted_apps": []` to `DEFAULT_USER_SETTINGS`, load them in `load_user_settings`, and add `autofill_enabled`, `autofill_learn_prompts`, `mute_autofill_app`, `unmute_autofill_app`, and `clear_autofill_muted_apps` parameters to `save_user_settings`.

- [ ] **Step 4: Implement `src/clipagent/autofill.py`**

Implement:
- `CANONICAL_FIELD_ALIASES` mapping W3C/HTML/profile structural keys (`email`, `full_name`, `first_name`, `last_name`, `phone`, `username`, `organization`, `job_title`, `street_address`, `address_line2`, `city`, `state`, `postal_code`, `country`, `website`, `github_url`, `linkedin_url`, `twitter_url`, `bio`) and clean display labels.
- `_passes_luhn_card_check(text: str) -> bool`, `is_sensitive_value(value: str) -> bool`, `is_sensitive_field(field_ctx: dict[str, Any]) -> bool` (checks `is_secure`, `AXSecureTextField`, sensitive tokens, incognito window titles).
- `AutofillStore` using SQLite WAL (`~/.tori/memory.db`, chmod `0600` when created) with `autofill_entries`, `autofill_entries_fts` (`unicode61`), sync triggers, and `autofill_dismissals` (storing `sha256` of normalized value so dismissed raw strings are never stored in plaintext).
- Deterministic `<15ms` `match_field` scoring: exact canonical key (+0.78), exact normalized label/alias (+0.75), FTS5 BM25 normalized (+0.55..0.72), domain/bundle_id boost (+0.15), recency & `log1p(use_count)` tie-breaker (+0.05 max); returns top `limit` unique values with `score >= min_score`.
- `evaluate_blur_learning`: requires `3 <= len(val) <= 180`, non-multiline, passes security filters, resolves to a canonical key via `resolve_canonical_field_key`, not already saved, not permanently dismissed, and not in `session_suppressed`.

- [ ] **Step 5: Run tests to verify pass**

Run: `PYTHONPATH=src python3 -m unittest tests/test_autofill.py -v`
Expected: PASS (all Task 1 tests green).

- [ ] **Step 6: Commit**

```bash
/opt/homebrew/bin/git add src/clipagent/settings.py src/clipagent/autofill.py tests/test_autofill.py
/opt/homebrew/bin/git commit -m "feat(autofill): add settings, local SQLite FTS5 vault, matcher, and security gates"
```

---

### Task 2: Hybrid Local-First + LLM Smart Fill (`router.py` + `autofill.py`)

**Files:**
- Modify: `src/clipagent/router.py:97-115, 546-1329`
- Modify: `src/clipagent/autofill.py`
- Modify: `tests/test_autofill.py`

**Interfaces:**
- Consumes: `AutofillStore`, `is_sensitive_field`, `is_sensitive_value`, `extract_url_host` from `clipagent.autofill`; `LocalMemoryStore.recall_context` from `clipagent.local_memory`; `IntentRouter` backends from `clipagent.router`.
- Produces:
  - `IntentRouter.generate_text(system_prompt: str, user_prompt: str, *, json_mode: bool = True, cancel_event: threading.Event | None = None) -> str` (delegating to backend `generate_text`; `RuleBasedRouterBackend.generate_text` returns `""`).
  - `run_smart_autofill(store: AutofillStore, field_ctx: dict[str, Any], *, router: IntentRouter | None = None, memory_store: LocalMemoryStore | None = None, cancel_event: threading.Event | None = None) -> dict[str, Any]` returning:
    `{"request_id": str, "fills": [{"field_index": int, "label": str, "value": str, "source": "local"|"ai", "confidence": float, "entry_id": int|None, "profile": str}], "mode": "single"|"multi"|"none", "notice": str}`.

- [ ] **Step 1: Write failing tests in `tests/test_autofill.py`**

Add tests:
- `test_smart_autofill_offline_rules_backend_runs_local_first_single_and_multi`: with `IntentRouter(backend=RuleBasedRouterBackend())` and a form containing focused `Email` + surrounding `GitHub` and open-ended `Why this role?`, verify Phase 1 fills `Email` and `GitHub` locally (`source="local"`) with zero error, and when nothing matches locally returns `fills=[]` with a clear non-error `notice`.
- `test_smart_autofill_llm_fills_unmatched_and_scrubs_secrets`: with a stub LLM backend returning JSON fills for an open-ended field plus an injected `sk-proj-...` secret on another field and a fill targeting a secure field, verify local matches keep `source="local"`, open-ended field gets `source="ai"`, and both the secret value and secure field are filtered out.
- `test_smart_autofill_respects_cancel_event`: with `cancel_event.set()`, verify LLM backend is never invoked and returns empty fills.

- [ ] **Step 2: Run tests to verify failure**

Run: `PYTHONPATH=src python3 -m unittest tests/test_autofill.py -v`
Expected: FAIL (`ImportError: cannot import name 'run_smart_autofill'`).

- [ ] **Step 3: Add `generate_text(...)` to `src/clipagent/router.py`**

Add `generate_text(self, system_prompt: str, user_prompt: str, *, json_mode: bool = True, cancel_event: threading.Event | None = None) -> str` to `VertexRouterBackend` (reusing `_call_adc_endpoint` / `_call_express_endpoint` with `responseMimeType: "application/json"` when `json_mode=True`), `GeminiRouterBackend`, `OllamaRouterBackend` (`format: "json"` when `json_mode=True`), `RuleBasedRouterBackend` (returns `""`), and `IntentRouter`.

- [ ] **Step 4: Implement `run_smart_autofill(...)` in `src/clipagent/autofill.py`**

Phase 1 iterates over `[focused_field] + surrounding_empty_fields` (indexed `0..N`, skipping sensitive fields) and calls `store.match_field(..., limit=1, min_score=0.58)`.
Phase 2 runs only when `router is not None`, `router.backend_name != "rules"`, `cancel_event` is not set, and unmatched eligible fields remain. Sends sanitized host, unmatched field metadata, vault entries, and `memory_store.recall_context(...)` (capped to ~1800 chars) to `router.generate_text(...)`, parses `{"fills": [...]}` robustly (handling optional markdown code fences), filters out sensitive values/targets, and merges with Phase 1 fills ordered by `field_index`.

- [ ] **Step 5: Run tests to verify pass**

Run: `PYTHONPATH=src python3 -m unittest tests/test_autofill.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
/opt/homebrew/bin/git add src/clipagent/router.py src/clipagent/autofill.py tests/test_autofill.py
/opt/homebrew/bin/git commit -m "feat(autofill): add hybrid local-first and LLM smart autofill orchestration"
```

---

### Task 3: Low-Latency Daemon IPC Dispatch & `tori autofill` CLI

**Files:**
- Modify: `src/clipagent/cli.py:595-865, 1020-1240, 1325-1425`
- Modify: `tests/test_autofill.py`

**Interfaces:**
- Consumes: `AutofillStore`, `run_smart_autofill`, `extract_url_host` from `clipagent.autofill`; `save_user_settings`, `load_user_settings` from `clipagent.settings`; `CompanionIPCServer` from `clipagent.companion_ipc`.
- Produces:
  - Helper `AutofillIPCDispatcher` (in `src/clipagent/autofill.py` or imported by `cli.py`) handling all autofill IPC messages synchronously on the socket reader thread (and spawning cancellable background thread for `autofill_ai_fill`), so both `cli.py` and unit tests can exercise it directly over a real Unix socket:
    - Commands accepted: `autofill_query`, `autofill_record_use`, `autofill_save`, `autofill_delete`, `autofill_list`, `autofill_observe_blur`, `autofill_dismiss`, `autofill_mute_app`, `autofill_unmute_app`, `autofill_unmute_apps`, `toggle_autofill`, `toggle_autofill_learn_prompts`, `autofill_ai_fill`.
    - Events broadcast: `autofill_suggestions`, `autofill_entries`, `autofill_learn_prompt`, `autofill_ai_result`, plus updated `status` including `autofill_enabled`, `autofill_learn_prompts`, `autofill_muted_apps`.
  - CLI commands in `src/clipagent/cli.py`:
    - `tori autofill list [--profile PROFILE] [--json]`
    - `tori autofill add KEY VALUE [--label LABEL] [--aliases a,b] [--profile personal] [--domains h1,h2]`
    - `tori autofill remove ID_OR_KEY [--profile PROFILE]`

- [ ] **Step 1: Write failing tests in `tests/test_autofill.py`**

Add tests:
- `test_ipc_dispatcher_low_latency_query_save_dismiss_mute_and_ai_cancel`: spin up a real `CompanionIPCServer` on a temp Unix socket wired to `AutofillIPCDispatcher` (without running `_watch_loop`), send `autofill_save`, `autofill_query` (assert response returns in `<100ms` with matching `request_id`), `autofill_observe_blur` -> `autofill_learn_prompt`, `autofill_dismiss` -> subsequent blur returns no prompt, `autofill_mute_app` -> broadcasts updated `status` with `autofill_muted_apps` and leaves `muted_apps` unchanged, and back-to-back `autofill_ai_fill` requests drop the stale `request_id`.
- `test_cli_autofill_add_list_remove`: invoke `clipagent.cli.main(["--state-dir", tmp, "autofill", ...])` for `add`, `list --json`, and `remove` (by integer ID and by key with `--profile`) and verify output and SQLite persistence.

- [ ] **Step 2: Run tests to verify failure**

Run: `PYTHONPATH=src python3 -m unittest tests/test_autofill.py -v`
Expected: FAIL (`ImportError: cannot import name 'AutofillIPCDispatcher'`).

- [ ] **Step 3: Implement `AutofillIPCDispatcher` in `src/clipagent/autofill.py` and wire into `src/clipagent/cli.py`**

- Add `AutofillIPCDispatcher(store, state_dir, ipc, get_router, get_memory_store, on_status_change)` with `handle_message(msg: dict[str, Any]) -> bool` returning `True` if it consumed the message immediately (so `_on_ipc_command` in `cli.py` skips `cmd_queue.put(msg)` completely for instant autofill commands!).
- Maintain a per-session `session_suppressed` set and monotonic `latest_ai_request_id` + `threading.Event` cancel handle so a newer `autofill_ai_fill` or `cancel_request` cancels any in-flight AI autofill thread.
- Update `_broadcast_status` in `cli.py` to include `autofill_enabled`, `autofill_learn_prompts`, and `autofill_muted_apps`.
- Register the `autofill` subparser (`list`, `add`, `remove`) in `build_parser()` and handle `args.command == "autofill"` in `main()`.

- [ ] **Step 4: Run tests to verify pass**

Run: `PYTHONPATH=src python3 -m unittest tests/test_autofill.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
/opt/homebrew/bin/git add src/clipagent/autofill.py src/clipagent/cli.py tests/test_autofill.py
/opt/homebrew/bin/git commit -m "feat(autofill): wire low-latency IPC dispatcher and tori autofill CLI"
```

---

### Task 4: Multi-File Swift Compilation & Native `AutofillEngine`

**Files:**
- Modify: `src/clipagent/appbundle.py:50-79`
- Create: `native/main.swift`
- Create: `native/autofill_engine.swift`
- Modify: `native/companion.swift:5805-6466` (wrap top-level startup into `func runToriCompanionMain()`)
- Modify: `tests/test_appbundle.py`

**Interfaces:**
- Consumes: IPC socket commands defined in Task 3; `appbundle.ensure_companion_binary`.
- Produces:
  - `src/clipagent/appbundle.py`: `COMPANION_SWIFT_SOURCES = ("main.swift", "companion.swift", "autofill_engine.swift")` (extended with `"autofill_panel.swift"` in Task 5); `ensure_companion_binary()` checks `max(mtime)` across all listed files and compiles them together with `/usr/bin/swiftc`.
  - `native/autofill_engine.swift`:
    - Data structs: `AutofillSuggestion`, `AutofillEntryRecord`, `AutofillLearnPrompt`, `AutofillMultiFillItem`, `AutofillFieldSnapshot`.
    - `PasteboardSnapshot` helper supporting injected `NSPasteboard` (for isolated self-tests) with `capture(from:)`, `restore(to:expectedChangeCount:) -> Bool`.
    - `AutofillSafetyFilter`: `isHardBlockedApp(appName:bundleId:autofillMutedApps:)`, `isQuietApp(appName:bundleId:ignoredApps:)`, `isIncognitoWindowTitle(_:)`, `isSensitiveElement(role:subrole:signals:)`.
    - `AutofillEngine` (`@MainActor`):
      - `start()`, `stop()`, `updateConfiguration(enabled:learnPrompts:paused:autofillMutedApps:ignoredApps:)`
      - `requestAccessibilityTrustIfNeeded(promptIfUntrusted: Bool) -> Bool`
      - `triggerSmartFill()` (for `⌥A` / `AI Fill` button — captures focused field + up to 12 `surrounding_fields` handles and emits `autofill_ai_fill`)
      - `insertTextIntoFocusedField(_ text: String, replaceExisting: Bool = false)` (atomic `PasteboardSnapshot` -> self-marked `app.tori.self-copy` write -> `CGEvent` `⌘V` -> conditional restore after 180ms only if `changeCount` unchanged -> `AXValue` fallback)
      - `applyMultiFieldFills(_ items: [AutofillMultiFillItem]) -> Int` (single clipboard snapshot before batch, focuses each retained `AXUIElement`, pastes, restores clipboard once at end).
      - Callbacks: `onEmitIPC: (([String: Any]) -> Void)?`, `onDismissUI: (() -> Void)?`, `onStatusNotice: ((String) -> Void)?`, `onCurrentRequestIDChanged: ((String) -> Void)?`.

- [ ] **Step 1: Write failing test in `tests/test_appbundle.py`**

Add `test_companion_swift_sources_list_includes_modular_autofill_files` asserting `COMPANION_SWIFT_SOURCES` in `clipagent.appbundle` contains `"main.swift"`, `"companion.swift"`, and `"autofill_engine.swift"` and all exist under `native/`.

- [ ] **Step 2: Run test to verify failure**

Run: `PYTHONPATH=src python3 -m unittest tests/test_appbundle.py -v`
Expected: FAIL (`ImportError: cannot import name 'COMPANION_SWIFT_SOURCES'`).

- [ ] **Step 3: Update `src/clipagent/appbundle.py`, create `native/main.swift`, and wrap `runToriCompanionMain()` in `native/companion.swift`**

- Add `COMPANION_SWIFT_SOURCES = ("main.swift", "companion.swift", "autofill_engine.swift")` to `appbundle.py` and update `ensure_companion_binary()` to check `max(p.stat().st_mtime for p in swift_srcs)` and pass all paths to `/usr/bin/swiftc`.
- Wrap lines `5808..end` of `native/companion.swift` inside `func runToriCompanionMain() { ... }` and invoke it from the 3-line `native/main.swift`.

- [ ] **Step 4: Create `native/autofill_engine.swift`**

Implement:
- `PasteboardSnapshot` preserving all `NSPasteboardItem` types/data and restoring only when `pb.changeCount == expectedChangeCount`.
- `AutofillSafetyFilter` matching the exact hard-blocked password managers, `autofillMutedApps`, quiet terminals/IDEs, incognito titles, `AXSecureTextField`, browser omnibox/search exclusions, and sensitive field tokens from spec §5.1.
- `AutofillEngine`:
  - Silent startup when `!AXIsProcessTrusted()`; 3-second polling timer attaches observer automatically once user grants Accessibility (stopped immediately after attach).
  - `NSWorkspace.didActivateApplicationNotification` sets `AXEnhancedUserInterface = true` (best-effort) on Chromium/Electron/Firefox PIDs and attaches `AXObserver` for `kAXFocusedUIElementChangedNotification`, `kAXValueChangedNotification`, `kAXWindowMovedNotification`, and `kAXWindowResizedNotification`.
  - 60ms debounce on focus changes; bounded sibling `AXStaticText` discovery (left/above within 160pt, max 24 siblings); tracks focused empty single-line field for blur-learning (`autofill_observe_blur`) when focus leaves with 3–180 chars.
  - Full-UTI `PasteboardSnapshot` save/restore around `app.tori.self-copy` + `CGEvent` `⌘V` insertion, with `changeCount` race guard and `AXValue` fallback.
  - Multi-field capture (up to 12 empty editable siblings in nearest form/group/web-area) and sequential focus+paste batch apply.

- [ ] **Step 5: Compile `bin/tori-companion` and run `tests/test_appbundle.py` + `tests/test_companion_binary.py`**

Run: `PYTHONPATH=src python3 -c "from clipagent.appbundle import ensure_companion_binary; print(ensure_companion_binary())"`
Run: `PYTHONPATH=src python3 -m unittest tests/test_appbundle.py tests/test_companion_binary.py -v`
Expected: Compiles cleanly with 0 warnings; all tests PASS.

- [ ] **Step 6: Commit**

```bash
/opt/homebrew/bin/git add src/clipagent/appbundle.py native/main.swift native/companion.swift native/autofill_engine.swift tests/test_appbundle.py
/opt/homebrew/bin/git commit -m "feat(macos): add native AX AutofillEngine and multi-file Swift build"
```

---

### Task 5: Floating Autofill Pill, Learn Chip, Key Interceptor, Profile Sheet & Integration

**Files:**
- Create: `native/autofill_panel.swift`
- Modify: `src/clipagent/appbundle.py` (append `"autofill_panel.swift"` to `COMPANION_SWIFT_SOURCES`)
- Modify: `native/companion.swift` (ViewModel properties, `handleServerEvent`, `⌥A` hotkey `id: 3`, menu bar items, panel controller wiring, `--self-test` checks)
- Modify: `tests/test_appbundle.py` & `tests/test_companion_binary.py`

**Interfaces:**
- Consumes: `AutofillEngine`, `AutofillSafetyFilter`, and model structs from `native/autofill_engine.swift`; `CompanionViewModel` & `CompanionAppController` in `native/companion.swift`.
- Produces:
  - `computeAutofillPanelFrame(fieldCGFrame: CGRect, panelSize: CGSize, screens: [(frame: CGRect, visibleFrame: CGRect)], primaryHeight: CGFloat) -> CGRect`
  - `AutofillUIState` (`ObservableObject`) holding active suggestions, selected index, learn prompt, multi-field preview, profile entries, and active `request_id`.
  - `AutofillOverlayController` managing non-activating `AutofillFloatingPanel` (suggestion pill, 4s auto-fading learn chip, multi-field confirmation card), scoped `CGEventTap` keyboard interceptor (active ONLY while suggestion pill is visible), and `AutofillProfilePanel` management sheet.
  - Self-test marker `AUTOFILL_ENGINE_OK` emitted by `bin/tori-companion --self-test`.

- [ ] **Step 1: Write failing assertion in `tests/test_companion_binary.py`**

Add `self.assertIn("AUTOFILL_ENGINE_OK", proc.stdout)` inside `test_companion_binary_executable_and_self_test` and verify `native/autofill_engine.swift` and `native/autofill_panel.swift` exist.

- [ ] **Step 2: Run test to verify failure**

Run: `PYTHONPATH=src python3 -m unittest tests/test_companion_binary.py -v`
Expected: FAIL (`'AUTOFILL_ENGINE_OK' not found`).

- [ ] **Step 3: Create `native/autofill_panel.swift`**

Implement:
- `computeAutofillPanelFrame(...)` converting CG top-left coordinates to AppKit bottom-left coordinates, finding the screen containing the field center (supporting secondary displays & negative X/Y offsets), flipping above the field when `minY < visibleFrame.minY`, and clamping horizontally/vertically within `visibleFrame`.
- `AutofillFloatingPanel`: `NSPanel` subclass with `[.borderless, .nonactivatingPanel]`, `canBecomeKey = false`, `canBecomeMain = false`, `level = .floating`, `collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]`, `ignoresMouseEvents = false`.
- SwiftUI daylight frosted-glass views:
  - `AutofillSuggestionPillView` (max 3 rows, profile badge when multiple profiles present, `Tab` pill on active row, `AI Fill` button).
  - `AutofillLearnChipView` (`Save "<Label>" to Tori?`, `[Save]`, `[Dismiss]`, `[Mute App]`, 4s auto-fade task).
  - `AutofillMultiPreviewView` (lists `Label → Value` pairs, `[Fill N Fields]`, `[Cancel]`).
  - `AutofillProfileSheetView` (list entries, add new entry form with key/label/value/profile, delete row button, view & unmute `autofillMutedApps`, toggle `Universal Autofill` and `Learn Prompts`).
- `AutofillKeyInterceptor`: `CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .defaultTap, ...)` enabled **only** while suggestion pill is shown and disabled immediately on hide:
  - `Tab` (keyCode 48): swallow & accept selected suggestion.
  - `↓` (125) / `↑` (126): swallow & move selection (marking `didArrowNavigate = true`).
  - `Return` (36): swallow & accept ONLY if `didArrowNavigate == true`; otherwise hide pill and pass through.
  - `Esc` (53): swallow & dismiss (suppressing re-show for current element).
  - Any other keyDown: hide pill immediately and pass event untouched.

- [ ] **Step 4: Integrate into `native/companion.swift`**

- Add `@Published` autofill state on `CompanionViewModel` (`autofillEnabled`, `autofillLearnPrompts`, `autofillMutedApps`, `autofillEntries`, `isAutofillProfileVisible`), IPC handlers (`autofill_suggestions`, `autofill_learn_prompt`, `autofill_ai_result`, `autofill_entries`, and `status` autofill keys), and stale `request_id` filtering.
- Wire `AutofillEngine` + `AutofillOverlayController` inside `CompanionAppController` (`applicationDidFinishLaunching` and `applicationWillTerminate`).
- Register global hotkey `⌥A` (`kVK_ANSI_A`, `optionKey`, `id: 3`) calling `triggerAutofillFromHotkey()` (which prompts Accessibility politely if untrusted, otherwise invokes `autofillEngine.triggerSmartFill()`).
- Add menu bar items in `populateStatusMenu`: `Universal Autofill` toggle, `Smart Autofill (⌥A)`, and `Autofill Profile…`.
- Add `AUTOFILL_ENGINE_OK` verification block to `--self-test` testing:
  1. `computeAutofillPanelFrame` normal placement, bottom-edge flip above field, and negative-X secondary monitor clamping.
  2. `AutofillSafetyFilter` rejection of `AXSecureTextField`, `"password"`, `"otp"`, `1Password`, incognito title, muted app, and quiet app classification for `Cursor`/`Terminal`.
  3. `AutofillUIState` dropping stale `request_id` suggestions and resetting `didArrowNavigate`.
  4. `PasteboardSnapshot` on an isolated named `NSPasteboard` preserving multi-UTI rich data (`public.utf8-plain-text` + `public.rtf` / custom binary data) on restore AND skipping restore (`returns false`) when `changeCount` advances externally during the settle window.

- [ ] **Step 5: Add `"autofill_panel.swift"` to `COMPANION_SWIFT_SOURCES`, compile `bin/tori-companion`, and run tests**

Run: `PYTHONPATH=src python3 -c "from clipagent.appbundle import ensure_companion_binary; print(ensure_companion_binary())"`
Run: `PYTHONPATH=src python3 -m unittest tests/test_companion_binary.py tests/test_appbundle.py -v`
Expected: compiles cleanly with 0 warnings; both test files PASS (`AUTOFILL_ENGINE_OK` printed).

- [ ] **Step 6: Commit**

```bash
/opt/homebrew/bin/git add src/clipagent/appbundle.py native/autofill_panel.swift native/companion.swift tests/test_appbundle.py tests/test_companion_binary.py
/opt/homebrew/bin/git commit -m "feat(macos): add floating autofill pill, key interceptor, and profile manager UI"
```

---

### Task 6: Full Test Suite, Install `/Applications/Tori.app` & Live Verification

**Files:**
- No new product files (rebuilds `bin/tori-companion`, `bin/clipprobe`, `/Applications/Tori.app`).

- [ ] **Step 1: Run full Python test suite**

Run: `PYTHONPATH=src python3 -m unittest discover -s tests -q`
Expected: All unit tests PASS (`OK`).

- [ ] **Step 2: Rebuild & reinstall `/Applications/Tori.app` and relaunch**

1. Quit running Tori cleanly (`/usr/bin/osascript -e 'quit app "Tori"'`).
2. Run `/Users/pawankumar/Downloads/clipagent/bin/tori install`.
3. Relaunch `/Applications/Tori.app` and verify `tori autofill add/list/remove` CLI round-trip against a temp state dir (leaving user's live `~/.tori/memory.db` untouched unless user adds entries).
4. Verify live running `Tori.app` health via `apexuse` / process check and `bin/tori-companion --self-test`.

- [ ] **Step 3: Push commits to `origin/main`**

```bash
/opt/homebrew/bin/git status -sb
/opt/homebrew/bin/git push origin main
```
Expected: Clean working tree, all commits pushed to `origin/main`.
