# Universal macOS Autofill — Design Specification

**Date:** 2026-12-04
**Status:** Ready for Approval
**Scope:** Native OS-wide autofill across all macOS apps and browsers (zero browser extensions)

---

## 1. Intent & Why

Users repeatedly type the same personal, professional, and contextual details across dozens of surfaces: Safari, Chrome, Arc, Brave, Firefox, Electron apps (Slack, Notion, Linear, Figma), native macOS apps, and system dialogs. Browser-built-in autofill (like Chrome Autofill) is locked inside one browser, breaks on custom fields, and cannot draw from a user's broader personal memory.

Tori already runs natively on macOS with Accessibility permissions, a sub-10ms local SQLite + FTS5 memory store (`~/.tori/memory.db`), an instant Unix-socket IPC bridge, and an on-demand AI router. Adding **Universal Autofill** directly into Tori gives users a fast, Chrome-like inline suggestion experience everywhere on macOS — instant and offline for known facts, with AI stepping in only when a field is unfamiliar, multilingual, or open-ended.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Works everywhere with zero browser extensions:** Uniform behavior across Safari, Chrome, Arc, Brave, Firefox, Electron apps, native Cocoa/SwiftUI apps, and system sheets via macOS Accessibility (`AXUIElement` + `AXObserver`).
- **Instant local suggestions (<15ms):** Focusing an empty recognized input field immediately floats a subtle, non-focus-stealing suggestion pill directly beneath the box.
- **Effortless keyboard & mouse UX:** `Tab` accepts the top match, `↑`/`↓` cycles up to 3 suggestions, clicking any row inserts immediately, and typing any character, clicking elsewhere, or pressing `Esc` dismisses instantly.
- **Reliable text insertion everywhere:** Preserves and restores the user's real clipboard atomically while using self-marked paste (`CGEvent` `⌘V`) so React, Vue, Next.js, Google Forms, Workday, and native macOS inputs all receive proper change events without triggering Tori's clipboard watcher.
- **On-demand AI Smart Fill (`⌥A` or clicking `AI Fill`):** Handles unfamiliar field labels, non-English forms, open-ended text areas, and multi-field forms by combining surrounding form labels with Tori's local memory (`~/.tori/memory.db`) and active LLM backend.
- **Low-friction profile growth:**
  - Manage entries via a built-in **Autofill Profile** sheet in Tori's menu bar and via CLI (`tori autofill list/add/remove`).
  - Quiet passive learning (canonical profile fields only): when a user finishes typing a new non-sensitive value into a field that resolves to a standard reusable profile key (name, email, phone, address, links, company, username, etc.) and leaves the field, Tori offers a 4-second auto-dismissing `Save to Tori Autofill?` chip (with `[Save]`, `[Dismiss]`, and `[Mute App]`). Custom fields are added explicitly via the Autofill Profile sheet or CLI rather than passively prompted, avoiding spam on email subjects or issue titles and avoiding any unconfirmed-input staging table.
- **Strict privacy & security:** Hard refusal to observe, suggest, insert into, or learn from password/secure fields, OTP/2FA/PIN/CVV/payment/SSN fields, password managers, incognito/private browser windows (best-effort), or apps in the dedicated `autofill_muted_apps` list.
- **Quiet Accessibility onboarding:** On fresh installs where `AXIsProcessTrusted()` is false, Tori stays silent at launch (no unexpected permission popups) and prompts Accessibility only when the user explicitly presses `⌥A` or toggles/opens Autofill. A lightweight runtime trust watcher automatically attaches `AXObserver` the moment Accessibility is granted — no restart required.

### Non-Goals
- **Not a password manager or payment vault:** Explicitly refuses passwords, passkeys, API keys, OTP codes, credit card numbers, CVVs, and government IDs.
- **No browser extension dependency:** Do not require or modify `extensions/browser/`.
- **No cloud sync in v1:** All autofill entries remain strictly local inside `~/.tori/memory.db` (`0600` file permissions).
- **No automatic form submission:** Autofill only inserts text into fields; it never automatically presses `Return` or clicks submit buttons.

### Anti-Goals (Failure Conditions)
- **Never steal focus:** Showing or dismissing the floating pill must never deactivate the frontmost app or interrupt typing.
- **Never hijack `Tab` when coding or when hidden:** The keyboard interceptor is active *only* while the pill is visibly open. Auto-popups on focus are disabled by default in terminals and code editors so coding `Tab` indentation is never affected (users can still explicitly press `⌥A` if wanted).
- **Never clobber the clipboard or trigger a copy nudge:** Inserting an autofill value must leave the user's clipboard contents intact afterward and never fire Tori's own clipboard copy-nudge popup.
- **Never spam low-confidence guesses:** If local matching confidence is below threshold on focus, show nothing at all. Never pop up over non-empty fields or browser address/search bars.
- **Never block the daemon loop:** Autofill IPC queries must never wait behind Tori's clipboard polling interval or an active chat request.

---

## 3. Approaches Considered

| Approach | Summary | Tradeoffs | Decision |
|---|---|---|---|
| **1. Hybrid Native Swift Observer + Local SQLite Vault + On-Demand AI** | Modular Swift AX observer & floating pill inside `tori-companion` communicating over Tori's existing Unix socket to a new `autofill_entries` SQLite FTS5 store in `~/.tori/memory.db`, with on-demand AI fill via `IntentRouter`. | Most components across Swift + Python, relies on Accessibility permission (already used by Tori). Gives true <15ms Chrome-like UX everywhere *plus* memory-backed AI fallback. | **Selected** |
| **2. Hotkey-Only Autofill (No Live Observer)** | Skip `AXObserver` and auto-popups; only inspect and fill when user presses `⌥A`. | Simpler Swift code with zero focus callbacks, but loses the automatic "click a field → suggestion is already there" smoothness. | Rejected |
| **3. Pure Swift Local-Only Vault** | Store entries and matching completely inside `tori-companion` in Swift with no Python IPC or AI. | Sub-5ms even without the daemon, but isolated from Tori's `memory.db`, learning loop, and AI router for unfamiliar or open-ended fields. | Rejected |

**Why Approach 1:** Matches Tori's exact existing Swift + Python architecture (`companion.swift` ↔ `companion_ipc.py` ↔ `local_memory.py` + `router.py`), requires zero extensions, keeps common fields instantaneous offline, and seamlessly escalates to Tori's memory + AI whenever a form goes beyond standard profile fields.

---

## 4. Constraints

- **Platform:** macOS 14+ (`arm64-apple-macos14.0`), compiled with `/usr/bin/swiftc` via `src/clipagent/appbundle.py`.
- **Zero third-party Python runtime dependencies:** Root `pyproject.toml` keeps `dependencies = []` (Python stdlib + SQLite3 FTS5 only).
- **Modular file layout:** New native code goes into focused files (`native/autofill_engine.swift`, `native/autofill_panel.swift`) compiled alongside `native/companion.swift`; `ensure_companion_binary()` checks `max(mtime)` across all companion `.swift` sources. New Python vault/matching/AI logic lives in `src/clipagent/autofill.py`.
- **Zero hardcoded prose NLP heuristics:** Local matching relies on W3C/AX structural metadata + SQLite FTS5 `unicode61` BM25 scoring against the user's own stored labels/aliases (works across scripts and languages). Open-ended or ambiguous fields delegate natively to the LLM on demand (`⌥A`).
- **Accessibility & Signing:** Uses existing macOS Accessibility trust; benefits automatically from `resolve_codesign_identity()` in `appbundle.py`.

---

## 5. System Architecture & Component Contracts

### 5.1 Native Focus Observer & Field Inspector (`native/autofill_engine.swift`)
- **Accessibility Trust Lifecycle (User Decision):**
  - If `AXIsProcessTrusted()` is `false` on launch, `AutofillEngine` stays completely silent (never auto-prompts macOS Accessibility dialog on startup).
  - A low-cost periodic trust check (e.g., every 3s while untrusted and `autofillEnabled == true`, stopped immediately once trusted) attaches `AXObserver` automatically the moment the user grants Accessibility — zero restart needed.
  - Explicitly pressing `⌥A` or clicking `Universal Autofill` / `Autofill Profile…` while untrusted triggers a single polite `AXIsProcessTrustedWithOptions` prompt + clear inline guidance.
- **App Activation Tracking & Muting Scope (*Design Call*):** Subscribes to `NSWorkspace.didActivateApplicationNotification`.
  - **Hard-blocked apps (refuse observation, passive suggestions, learning, AND `⌥A`):**
    1. Built-in password managers (`1Password`, `Bitwarden`, `Keychain Access`, `Passwords`, `KeePassXC`, `Dashlane`, `LastPass`) and Tori itself (`app.tori.companion`).
    2. Dedicated **`autofill_muted_apps`** list in `~/.tori/settings.json` (populated when clicking `[Mute App]` on the learn chip; completely independent of Tori's global `ignored_apps` so muting autofill in Slack or Chrome never breaks Ask Tori clipboard features).
  - **Auto-popup quiet apps (skip focus auto-popup and passive learning, still allow explicit `⌥A`):**
    - Terminals and code editors (`Terminal`, `iTerm2`, `Warp`, `Ghostty`, `Alacritty`, `kitty`, `Xcode`, `Visual Studio Code`, `Cursor`, `Windsurf`, `Zed`, `Sublime Text`, JetBrains IDEs) plus Tori's global `ignored_apps`.
  - **Browser Accessibility Enablement:** On activation of Chromium/Electron/Gecko apps (`Google Chrome`, `Arc`, `Brave Browser`, `Microsoft Edge`, `Chromium`, `Vivaldi`, `Opera`, `Firefox`, `Zen`, `Notion`, `Slack`, `Linear`, `Discord`), sets `AXEnhancedUserInterface = true` on the `AXUIElementCreateApplication(pid)` (best-effort, ignored if unsupported) so web DOM text inputs expose roles, labels, and screen coordinates without any browser extension.
- **Focus & Change Observation:** Registers an `AXObserver` on the active app PID for:
  - `kAXFocusedUIElementChangedNotification` (debounced ~60ms to avoid jitter during rapid Tab traversal).
  - `kAXValueChangedNotification` on the focused element (immediately hides the suggestion pill once the user types anything; tracks non-empty final values for passive learning on blur).
  - `kAXWindowMovedNotification` / `kAXWindowResizedNotification` (hides active pill to prevent detached floating UI).
- **Element Eligibility & Safety Gate:**
  - Reject immediately if `role == "AXSecureTextField"` or `subrole == "AXSecureTextField"`.
  - Accept only editable text roles: `AXTextField`, `AXTextArea`, `AXComboBox` (and skip browser URL/omnibox bars and generic search fields `AXSearchField`, or fields whose title/description indicates an address/search bar).
  - Reject if focused window title indicates Private/Incognito browsing (e.g., contains `Incognito`, `Private Browsing`, `InPrivate`).
  - Reject immediately if any extracted label/placeholder/DOM ID/class contains sensitive security tokens (`password`, `passwd`, `passcode`, `pin`, `otp`, `totp`, `2fa`, `mfa`, `verification code`, `cvv`, `cvc`, `csc`, `card number`, `cc-number`, `cc-csc`, `credit card`, `ssn`, `social security`, `routing`, `iban`, `secret`, `api key`, `token`).
- **Extracted `FieldContext` Payload:**
  - `request_id`: unique monotonic ID
  - `app`, `bundle_id`, `window_title`, `url` (walk parent chain up to 8 levels for `AXURL` / `AXDocument`)
  - `role`, `subrole`, `is_multiline` (`AXTextArea`)
  - `title`, `placeholder` (`AXPlaceholderValue`), `description` (`AXDescription`), `help` (`AXHelp`), `dom_id` (`AXDOMIdentifier`), `dom_classes` (`AXDOMClassList`)
  - `linked_label`: text from `AXTitleUIElement`, `AXLinkedUIElements`, or nearest `AXStaticText` sibling positioned directly left or above the input within a tight bounding distance (fast bounded traversal)
  - `current_value`, `is_empty` (trimmed value empty)
  - `frame`: `{x, y, width, height}` in CG global coordinates
  - `surrounding_fields` *(populated on explicit `⌥A` only)*: up to 12 editable sibling fields within the nearest form/group/web-area container (each with `field_index`, label signals, `is_empty`, `is_multiline`, and retained in-memory `AXUIElement` handle for multi-field fill).
- **Focus Query Behavior:**
  - On focus of an eligible **empty** single-line field (while `autofillEnabled && !isPaused`), emit `autofill_query` over the IPC socket.
  - Multiline `AXTextArea` fields only show a passive suggestion if there is an exact high-confidence local match (e.g. a saved `bio` or `address` entry matching explicit label signals); otherwise stay silent until `⌥A`.

### 5.2 Floating Autofill Pill, Learn Chip & Key Intercept (`native/autofill_panel.swift`)
- **Non-Activating Floating Panel:**
  - `NSPanel` subclass with `.borderless` and `.nonactivatingPanel`, `canBecomeKey = false`, `canBecomeMain = false`, `level = .floating`, `collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient]`.
  - Positioned cleanly below the focused field (`frame.minX`, `frame.maxY + 4` converted from CG top-left origin to AppKit bottom-left screen coordinates), clamped to the active `NSScreen.visibleFrame` (flips above the field if insufficient space below).
- **Suggestion Pill UI:**
  - Compact frosted-glass card matching Tori's daylight visual language.
  - Displays up to 3 ranked matches: bold compact field `label` + single-line preview of `value` + subtle `Tab` badge on the active row (selected index defaults to `0`).
  - Subtle `AI Fill` (`⌥A`) icon button in the pill footer/header for one-click smart generation.
- **Scoped Keyboard Interceptor:**
  - Lightweight `CGEventTap` (or global key monitor) enabled **strictly while the pill is visible** and disabled/pass-through immediately when hidden:
    - `Tab`: swallows keystroke, hides pill, inserts selected suggestion.
    - `↓` / `↑`: moves selection within pill without moving caret in target app.
    - `Return`: inserts selected suggestion *only* if the user explicitly navigated with `↑`/`↓` (so hitting Enter in normal single-line forms isn't unexpectedly trapped).
    - `Esc`: dismisses pill (and suppresses re-showing on the same focused element until focus moves away).
    - Any printable keystroke, `Delete`/`Backspace`, or external mouse click: immediately hides pill and passes the event through untouched.
- **Passive Learning Chip ("Save to Tori?"):**
  - When focus leaves a previously observed empty single-line non-secure `AXTextField`/`AXComboBox` where the user typed 3–180 characters (and the field had a recognizable label/placeholder/DOM hint), Swift emits `autofill_observe_blur`.
  - The Python daemon checks whether the field resolves cleanly to a **canonical reusable profile key** (name, email, phone, address, links, company, username, etc. — User Decision), whether the value is non-secret, not already stored, not permanently dismissed, and not session-suppressed. Only then does it reply with `autofill_learn_prompt`.
  - Displays a quiet non-activating chip near the field for 4 seconds: `Save "<Label>" to Tori?` with `[Save]`, `[Dismiss]`, and `[Mute App]`.
  - **Dismissal semantics (*Design Call*):**
    - Clicking `[Dismiss]` sends `autofill_dismiss` and persists `(field_key, normalized_value)` in `autofill_dismissals` so Tori never asks again for that pair.
    - Letting the 4-second chip auto-fade without clicking suppresses re-prompting only in-memory for the current session.
    - Clicking `[Mute App]` sends `autofill_mute_app` and adds the app to `autofill_muted_apps` (hard-blocking autofill for that app without touching global `ignored_apps`).
- **Multi-Field AI Fill Preview:**
  - When `⌥A` returns fills for 2+ fields in a form, shows a compact confirmation card listing the matched `Label → Value` pairs with `[Fill N Fields]` and `[Cancel]` before writing across multiple inputs.
  - When `⌥A` returns a single-field fill, inserts directly (or shows 1-row preview if replacing existing text) with a subtle `Filled · ⌘Z to undo` status pulse.

### 5.3 Clipboard-Preserving Text Insertion (`native/autofill_engine.swift`)
1. Verify target `AXUIElement` still belongs to the frontmost app and is focused (for multi-field batch, explicitly set `kAXFocusedAttribute = true` on each target element in sequence).
2. Snapshot **all items and all UTI representations (`Data`)** currently in `NSPasteboard.general` before writing.
3. Write the target string to `NSPasteboard.general` with Tori's `app.tori.self-copy` marker (existing `writeSelfMarkedStringToPasteboard` mechanism so Tori's clipboard watcher ignores it completely).
4. Record `changeCountAfterWrite = NSPasteboard.general.changeCount`.
5. Synthesize `⌘V` via `CGEvent` (if replacing existing text during explicit `⌥A`, issue `⌘A` first).
6. After a ~180ms settle delay (once for single insert, or once after the final field in a multi-field batch), restore the snapshotted `NSPasteboardItem` array **only if** `NSPasteboard.general.changeCount == changeCountAfterWrite` (never overwrite if the user copied something new during that 180ms window).
7. Fallback: if `AXUIElement` reports the value remained unchanged after paste on a native Cocoa text field, attempt direct `AXUIElementSetAttributeValue(el, kAXValueAttribute, value as CFTypeRef)`.

### 5.4 Local Autofill Vault & Matcher (`src/clipagent/autofill.py` + `local_memory.py`)
- **SQLite Schema (inside existing `~/.tori/memory.db`, chmod `0600`):**
  ```sql
  CREATE TABLE IF NOT EXISTS autofill_entries (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      field_key TEXT NOT NULL,
      label TEXT NOT NULL,
      value TEXT NOT NULL,
      aliases TEXT NOT NULL DEFAULT '[]',
      profile TEXT NOT NULL DEFAULT 'personal',
      domain_hints TEXT NOT NULL DEFAULT '[]',
      use_count INTEGER NOT NULL DEFAULT 0,
      last_used_at TEXT,
      source TEXT NOT NULL DEFAULT 'manual',
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
  );

  CREATE TABLE IF NOT EXISTS autofill_dismissals (
      field_key TEXT NOT NULL,
      value_hash TEXT NOT NULL,
      dismissed_at TEXT NOT NULL,
      PRIMARY KEY (field_key, value_hash)
  );
  ```
  Plus `autofill_entries_fts` (FTS5 `unicode61` over `field_key, label, aliases, domain_hints, value`) with `AFTER INSERT/UPDATE/DELETE` sync triggers.
- **Multi-Profile & Multi-Value Semantics (*Design Call*):**
  - All profiles (`personal`, `work`, custom) are queried together — no manual profile switcher required. When multiple matching entries exist (e.g., personal email + work email), the 3-row pill displays a compact profile badge (`Personal` / `Work`) on each row, and `domain_hints` + recency naturally float the most relevant one to `#1`.
  - Saving an entry deduplicates on `(field_key, profile, normalized_value)`: saving a *different* value for the same `(field_key, profile)` inserts an additional candidate rather than silently overwriting the existing one; saving the same value updates `label`/`aliases`/`domain_hints`/`updated_at` in place.
  - `domain_hints` auto-learns the current URL host (or `bundle_id` for native apps) whenever a user accepts a suggestion (`autofill_record_use`) or clicks `[Save]` on the learn chip — capped at 12 most-recent hosts per entry (LRU pruned) and never recorded in incognito/muted/blocked apps. CLI also accepts optional `--domains` for manual hints.
- **Security Filter (always first):**
  - Rejects both queries and saves matching sensitive field markers (password/OTP/card/SSN/token/secret) OR values that `scrub_local_secrets()` modifies OR credit-card-like Luhn 13–19 digit strings.
- **Deterministic Local Matching Pipeline (<15ms):**
  1. Combine field metadata (`dom_id`, `dom_classes`, `placeholder`, `title`, `description`, `linked_label`, `help`). If completely blank (no semantic signal at all), return no passive suggestions.
  2. Resolve standard W3C/HTML `autocomplete` canonical keys (structural spec tokens like `email`, `tel`, `given-name`, `family-name`, `name`, `organization`, `job-title`, `street-address`, `address-line1`, `address-line2`, `city`, `state`, `postal-code`, `country`, `username`, `url`, plus common profile platforms `github`, `linkedin`, `twitter`, `website`, `portfolio`).
  3. Query `autofill_entries` via exact canonical `field_key` match **and** FTS5 BM25 match over `(field_key, label, aliases, domain_hints)` using Unicode-safe tokens (handles custom keys and non-English labels natively).
  4. Rank candidates by weighted score:
     - Exact canonical `field_key` or exact normalized `label`/alias match (high confidence)
     - FTS5 token match normalized score
     - Bonus for `domain_hints` matching current URL host or `bundle_id`
     - Small recency + `log1p(use_count)` tie-breaker
  5. Return top 3 unique values meeting the minimum confidence threshold (`>= 0.55`). Return `[]` if none qualify.
- **On-Demand Smart Fill (`⌥A` / `AI Fill` — *Design Call: Local-First + LLM-for-Remaining*):**
  - Triggered explicitly by `⌥A` or clicking `AI Fill`.
  - **Phase 1 (Instant Local Pass — works offline even when `backend == "rules"` and inside quiet apps like VS Code/Terminal):** Runs the deterministic local matcher across the focused field and any empty `surrounding_fields`.
    - If invoked on a single focused field in a quiet app (or offline `rules` backend) and local matches exist, returns them immediately (either showing the local pill or filling the top match).
  - **Phase 2 (LLM Pass for remaining unmatched/open-ended fields when an LLM backend is configured):**
    - Only runs if an LLM backend (`gemini` / `vertex` / `ollama`) is active AND either the focused field had no confident local match (e.g., open-ended question / unfamiliar or non-English label) or unmatched empty `surrounding_fields` remain.
    - Builds a compact JSON prompt containing target app, window title, URL host (stripped of query tokens/secrets), remaining unmatched fields, user's `autofill_entries`, and relevant compact context from `LocalMemoryStore.recall_context()`.
    - Calls Tori's active `IntentRouter` model requesting strict JSON output:
      `{"fills": [{"field_index": 0, "label": "...", "value": "...", "confidence": 0.92}]}`.
    - Merges Phase 1 local fills + Phase 2 LLM fills (filtering out anything triggering the secret scrubber or targeting a secure field).
    - If `backend == "rules"` and Phase 1 found zero matches, returns a clean non-intrusive status message (`No local match — configure AI in Tori to smart-fill custom fields`).

### 5.5 Low-Latency IPC, Settings, UI & CLI Integration
- **Low-Latency Dispatch (`src/clipagent/cli.py` + `companion_ipc.py`):**
  - Local fast autofill commands (`autofill_query`, `autofill_record_use`, `autofill_save`, `autofill_delete`, `autofill_list`, `autofill_observe_blur`, `autofill_dismiss`, `autofill_mute_app`, `autofill_unmute_apps`, `toggle_autofill`) execute immediately in a lightweight handler invoked directly from `_on_ipc_command` (using thread-safe `LocalMemoryStore` / `AutofillStore` RLock), bypassing the clipboard poll `cmd_queue` completely for <15ms end-to-end latency.
  - `autofill_ai_fill` runs local Phase 1 immediately and, if needed, spawns a cancellable daemon worker thread tracked by `latest_autofill_request_id` for Phase 2 LLM completion; newer requests or `cancel_request` immediately drop stale AI responses.
- **Settings (`src/clipagent/settings.py`):**
  - Add `autofill_enabled: True`, `autofill_learn_prompts: True`, and `autofill_muted_apps: []` to `DEFAULT_USER_SETTINGS`, broadcast inside the existing `status` IPC event.
- **Native UI & Shortcut (`native/companion.swift`):**
  - Register global hotkey `⌥A` (`kVK_ANSI_A` + `optionKey`, `id: 3`) for **Smart Autofill**.
  - Menu bar additions:
    - `Universal Autofill` toggle (mirrors `autofill_enabled`)
    - `Autofill Profile…` floating management sheet (list, add, edit, delete entries by label/key/value/profile + view/clear `autofill_muted_apps` — same clean pattern as the existing `AI Model & API Key…` config panel)
    - `Smart Autofill (⌥A)` action item
- **CLI Commands (`src/clipagent/cli.py`):**
  - `tori autofill list [--profile ...]`
  - `tori autofill add <key> <value> [--label ...] [--aliases a,b] [--profile personal] [--domains host1,host2]`
  - `tori autofill remove <id_or_key> [--profile ...]` (integer ID deletes that exact row; key deletes matching rows for that key/optional profile and prints how many entries were removed)
- **Build System (`src/clipagent/appbundle.py`):**
  - `ensure_companion_binary()` compiles `[native/companion.swift, native/autofill_engine.swift, native/autofill_panel.swift]` together and compares `target.mtime` against the newest source file.

---

## 6. Verification Plan (High-Level)

- **Python unit tests (`tests/test_autofill.py`):**
  - SQLite FTS5 CRUD, canonical key + custom Unicode alias matching, confidence threshold rejection, domain/recency ranking.
  - Security gate: strict rejection of password/OTP/CVV/SSN/API-key/Luhn card fields on query, save, passive blur, and AI output.
  - Low-latency IPC dispatch tests over real Unix socket (`autofill_query`, `autofill_save`, `autofill_observe_blur`, `autofill_ai_fill` cancellation).
- **Swift native tests (`tori-companion --self-test`):**
  - Verify pill positioning math (including bottom-edge screen flip & multi-display clamping), security element rejection (`AXSecureTextField`, blocked bundle IDs), and autofill profile UI view model state transitions.
- **Live macOS verification:**
  - Rebuild and reinstall `/Applications/Tori.app` via `./bin/tori install`, test live focus pill + `Tab` insertion + clipboard preservation across Safari, Chrome, and a native macOS app (e.g. Notes/TextEdit), plus `⌥A` AI fill.

---

## 7. Left to the Builder

- Exact SwiftUI visual styling tokens (font weights, padding, corner radius, spring curve) consistent with Tori's existing frosted-glass components in `native/companion.swift`.
- Exact AX tree traversal depth/distance constants for discovering nearby `AXStaticText` sibling labels while staying under 5ms per focus event.
- Exact schema migration/idempotency helpers inside `local_memory.py` / `autofill.py`.
- Exact wording of CLI output formatting and empty-state hints in the Autofill Profile sheet.
