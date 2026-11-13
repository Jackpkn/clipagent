# PIME Multi-Surface Collectors (Chrome MV3 Extension & Laptop Daemon) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the opt-in capture collectors feeding `PIME` Brain (`POST http://127.0.0.1:8420/v1/events`): a **Manifest V3 Chrome/Chromium extension (`extensions/browser/`)** for search queries, settled public web snippets, and ChatGPT/Claude/Gemini turns, plus a **macOS Laptop Collector (`services/brain/collectors/`)** for initial folder/CV backfill, file writes, git metadata, active app bundle names, and scrubbed `~/.zsh_history`.

**Architecture:** Both collectors apply client-side privacy filtering, secret scrubbing, and deduplication *before* batching normalized `EventIn` JSON payloads to `services/brain`'s `POST /v1/events` endpoint (`127.0.0.1:8420`). Chrome buffers offline events in `chrome.storage.local`; the laptop collector uses a lightweight Python CLI/worker inside `services/brain/.venv` requiring zero macOS Accessibility prompts.

**Tech Stack:** TypeScript (`node`/`npm`, `vitest` + `happy-dom`, `esbuild` MV3 bundle), Chrome Extension Manifest V3 APIs, Python `3.14` (`watchdog`, `pypdf` inside `services/brain`), macOS `AppKit`/`NSWorkspace` (or `lsappinfo`/Swift helper without Accessibility TCC prompts).

**Spec:** `docs/superpowers/specs/2026-11-13-personal-intelligence-memory-design.md`

## Global Constraints

- Depends on Plan 1 `POST /v1/events` (`EventIn` schema: `source`, `event_type`, `timestamp`, `domain_or_app`, `title`, `content_text`, `raw_payload`, `privacy_tier`).
- Default Chrome denylist MUST block: incognito windows, `mail.google.com`, `outlook.*`, `docs.google.com`, `sheets.google.com`, `slides.google.com`, `drive.google.com`, `calendar.google.com`, `slack.com`, `app.slack.com`, `discord.com`, `notion.so` (unless explicitly allowlisted), auth/SSO (`accounts.google.com`, `login.*`, `auth.*`, `okta.*`), banking/medical domains, `localhost`/RFC1918 IPs, and password input fields.
- Settled web pages require `dwell_ms >= 8000` and cap `content_text` at `4,000` chars after secret/token scrubbing.
- AI host captures (`chatgpt.com`, `claude.ai`, `gemini.google.com`), laptop folders/PDFs/CVs, and `~/.zsh_history` events MUST default to `privacy_tier = "local_only"`.
- Laptop collector captures active frontmost app bundle/name ONLY (no Accessibility window-title scraping) and avoids tracking OS passive file reads (`FSEvents` constraint).
- Reject/skip `.env`, `~/.ssh`, certificates, keychains, tax/bank docs, and `Gatekeeper.DEFAULT_BLOCKED_APPS` equivalents (`1Password`, `Bitwarden`, `Keychain Access`, `Passwords`).

## Review Focus

1. Incognito tabs, `mail.google.com`/`docs.google.com`/`slack.com`, auth pages, and password fields must be dropped BEFORE touching `chrome.storage.local` or `fetch` (tested in Task 1 & Task 2).
2. Rapid tab switching (`dwell_ms < 8000`) and temporary backend downtime (`127.0.0.1:8420` refused) must drop bounces silently and preserve queued events cleanly across service-worker sleep/restart (tested in Task 2).
3. Extracted AI chat turns and public web snippets must strip `Bearer ...`, `sk-...`, API keys, and sensitive URL query params (`token=`, `code=`, `key=`) and truncate cleanly to `4,000` chars (tested in Task 1).
4. Startup folder backfill containing corrupt/encrypted PDFs, `.env` files, or unchanged files must skip secrets, log corrupt PDFs without crashing, and avoid re-emitting unchanged files by SHA256 (tested in Task 3).
5. `~/.zsh_history` lines with extended timestamps (`: 1731500000:0;cmd`), multiline escaped commands, non-UTF-8 bytes, or inline secrets (`export GEMINI_API_KEY=...`) must parse incrementally by byte offset without crashing or leaking secrets (tested in Task 4).

---

### Task 1: Chrome Extension Privacy Filter, Query Extractor, Scrubber & DOM Extractors

**Files:**
- Create: `extensions/browser/package.json`
- Create: `extensions/browser/tsconfig.json`
- Create: `extensions/browser/src/privacy.ts`
- Create: `extensions/browser/src/extractors.ts`
- Test: `extensions/browser/tests/privacy_and_extractors.test.ts`

**Interfaces:**
- Produces: `DEFAULT_DENY_PATTERNS: string[]`, `isUrlBlocked(url: string, userAllowlist?: string[], userDenylist?: string[]) -> boolean`, `sanitizeUrlAndExtractSearchQuery(rawUrl: string) -> { cleanUrl: string; domain: string; searchQuery: string | null }`, `scrubSnippet(text: string, maxChars?: number) -> string` (max `4000`), `extractReadableSnippet(doc: Document) -> string`, `extractAiChatTurn(host: string, doc: Document) -> list[{ role: "user" | "assistant", text: string }]`.

- [ ] **Step 1: Write failing unit tests in `extensions/browser/tests/privacy_and_extractors.test.ts`** covering: (a) **Review Focus #1** — blocking `mail.google.com`, `docs.google.com`, `slack.com`, `127.0.0.1`, `accounts.google.com`, banking domains, while honoring explicit user allowlist override for `notion.so`, (b) extracting clean Google/Bing/DuckDuckGo/Perplexity search queries while stripping `token=`, `code=`, `password=` params, (c) **Review Focus #3** — masking `Bearer ...`, `sk-...`, `AIza...` keys and capping snippets at `4000` chars, and (d) parsing mock DOM turns from `chatgpt.com`, `claude.ai`, and `gemini.google.com`.
- [ ] **Step 2: Initialize `extensions/browser/package.json` + dev deps via `npm --prefix extensions/browser install`, run `npm --prefix extensions/browser test`, and verify FAIL.**
- [ ] **Step 3: Implement `privacy.ts` and `extractors.ts` with pure, DOM-testable TypeScript modules.**
- [ ] **Step 4: Run `npm --prefix extensions/browser test` and verify PASS.**
- [ ] **Step 5: Commit Chrome privacy and extractor core:**
  `git add extensions/browser/package.json extensions/browser/tsconfig.json extensions/browser/src/{privacy,extractors}.ts extensions/browser/tests/privacy_and_extractors.test.ts && git commit -m "feat(extension): add domain denylist, secret scrubber, and AI/page extractors"`

### Task 2: Chrome MV3 Background Worker, Dwell Gate, Offline Batch Queue & Options UI

**Files:**
- Create: `extensions/browser/manifest.json`
- Create: `extensions/browser/src/queue.ts`
- Create: `extensions/browser/src/background.ts`
- Create: `extensions/browser/src/content.ts`
- Create: `extensions/browser/src/options.html`
- Create: `extensions/browser/src/options.ts`
- Test: `extensions/browser/tests/queue_and_dwell.test.ts`

**Interfaces:**
- Consumes: `privacy.ts`, `extractors.ts` (Task 1), `POST http://127.0.0.1:8420/v1/events` (`Bearer <token>` configured in options UI).
- Produces: `EventBatchQueue` (backed by `chrome.storage.local` adapter: `.enqueue(...)`, `.flush(fetchFn)` retaining events cleanly when offline/5xx and pruning acked batches), `DwellTracker` (`recordFocus`, `recordBlur`, `recordUnload` emitting settled visit ONLY when `dwellMs >= 8000`), compiled `extensions/browser/dist/` Chrome loadable unpacked bundle.

- [ ] **Step 1: Write failing tests in `extensions/browser/tests/queue_and_dwell.test.ts`** verifying: (a) **Review Focus #1** — `incognito: true` tabs and blocked domains never enter `EventBatchQueue`, (b) **Review Focus #2** — tabs closed in `7999ms` emit nothing while `8000ms+` tabs emit `{event_type: "page_visit"}`, and failed network `flush()` keeps batches intact in storage until next retry succeeds (`202 Accepted`), and (c) pause toggle halts capture immediately.
- [ ] **Step 2: Run `npm --prefix extensions/browser test` and verify FAIL.**
- [ ] **Step 3: Implement `queue.ts`, `background.ts`, `content.ts`, `options.html`, `options.ts`, and `manifest.json` + build script (`npm run build`).**
- [ ] **Step 4: Run `npm --prefix extensions/browser test && npm --prefix extensions/browser run build` and verify PASS (and clean unpacked `dist/manifest.json`).**
- [ ] **Step 5: Commit Chrome MV3 extension bundle:**
  `git add extensions/browser && git commit -m "feat(extension): add Chrome MV3 dwell gate, offline batch queue, and options UI"`

### Task 3: Laptop Folder Backfill, File Watcher, PDF/CV Indexer & Git Context Collector

**Files:**
- Create: `services/brain/src/pime_brain/collectors/__init__.py`
- Create: `services/brain/src/pime_brain/collectors/files.py`
- Create: `services/brain/src/pime_brain/collectors/git_ctx.py`
- Test: `services/brain/tests/test_laptop_files_and_git.py`

**Interfaces:**
- Consumes: `BrainConfig`, `EventIn` (Plan 1 Task 1), `scrub_secrets` (Plan 1 Task 2).
- Produces: `is_excluded_local_path(path: Path) -> bool` (blocks `.env`, `.ssh`, private keys, tax/bank docs, `node_modules`, `.venv`, `.git`), `LocalFileCollector(allowlisted_dirs: list[Path], state_file: Path, emit_fn: Callable[[EventIn], None])` with `.run_backfill() -> int`, `.process_path(path: Path) -> bool`, `.watch_loop(stop_event: threading.Event)` (`watchdog` observer), and `collect_git_snapshots(repo_dirs: list[Path], state_file: Path, emit_fn: Callable[[EventIn], None]) -> int`.

- [ ] **Step 1: Write failing tests in `services/brain/tests/test_laptop_files_and_git.py`** verifying: (a) **Review Focus #4** — initial backfill scans existing CV PDF + Markdown notes inside an allowlisted dir once, skips `.env`, `~/.ssh/id_rsa`, `bank_statement.pdf`, and corrupt/unreadable PDFs cleanly without crashing, (b) re-running backfill with unchanged SHA256 hashes emits zero duplicate events while editing the Markdown file emits an updated `laptop_file` event (`privacy_tier="local_only"`), and (c) `collect_git_snapshots` records current branch + latest non-empty commit subjects + file extensions without re-emitting already-seen HEAD SHAs.
- [ ] **Step 2: Run `services/brain/.venv/bin/pytest services/brain/tests/test_laptop_files_and_git.py -v` and verify FAIL.**
- [ ] **Step 3: Implement `files.py` (using `pypdf` + SHA256 hash cache + `watchdog`) and `git_ctx.py` (`git rev-parse` / `git log` subprocess wrapper).**
- [ ] **Step 4: Run `pytest services/brain/tests/test_laptop_files_and_git.py -v` and verify PASS.**
- [ ] **Step 5: Commit laptop folder backfill & git collector:**
  `git add services/brain/src/pime_brain/collectors/__init__.py services/brain/src/pime_brain/collectors/{files,git_ctx}.py services/brain/tests/test_laptop_files_and_git.py && git commit -m "feat(collectors): add allowlisted folder backfill, PDF indexer, and git observer"`

### Task 4: Frontmost App Bundle Observer, `~/.zsh_history` Tailer & Collector Daemon Runner

**Files:**
- Create: `services/brain/src/pime_brain/collectors/apps_and_shell.py`
- Create: `services/brain/src/pime_brain/collectors/daemon.py`
- Modify: `services/brain/src/pime_brain/cli.py`
- Test: `services/brain/tests/test_apps_and_shell_collector.py`

**Interfaces:**
- Consumes: `scrub_secrets` (Plan 1 Task 2), `LocalFileCollector` + `collect_git_snapshots` (Task 3), Brain HTTP `/v1/events`.
- Produces: `DEFAULT_BLOCKED_APP_NAMES = frozenset({"1Password", "1Password 7", "Bitwarden", "Keychain Access", "Passwords"})`, `FrontmostAppMonitor(probe_fn, blocked_apps, emit_fn)` (bundle/app name only via `lsappinfo`/`NSWorkspace`, zero Accessibility permission), `ZshHistoryTailer(history_path: Path, state_file: Path, emit_fn)` with `.poll_new_commands() -> int`, and CLI entry `pime-brain collect` orchestrating folder/git/app/zsh collectors posting to `http://127.0.0.1:8420/v1/events`.

- [ ] **Step 1: Write failing tests in `services/brain/tests/test_apps_and_shell_collector.py`** verifying: (a) **Review Focus #5** — `~/.zsh_history` containing extended timestamps (`: 1731500000:0;git status`), multiline `\`-continued commands, non-UTF-8 bytes, and `export OPENAI_API_KEY=sk-secret123` advances incremental byte offset cleanly, drops/masks secrets via `scrub_secrets`, and emits `privacy_tier="local_only"` `terminal_command` events, (b) `FrontmostAppMonitor` drops `1Password` / `Passwords` / `Keychain Access` silently and emits coarse dwell transitions for allowed apps without scraping window titles, and (c) `CollectorDaemon` handles Brain `/v1/events` offline gracefully by holding retry state cleanly.
- [ ] **Step 2: Run `services/brain/.venv/bin/pytest services/brain/tests/test_apps_and_shell_collector.py -v` and verify FAIL.**
- [ ] **Step 3: Implement `apps_and_shell.py`, `daemon.py`, and wire `pime-brain collect` subcommand in `services/brain/src/pime_brain/cli.py`.**
- [ ] **Step 4: Run `services/brain/.venv/bin/pytest services/brain/tests -v` and verify all Brain + Collector tests pass.**
- [ ] **Step 5: Commit app/shell collectors and collector CLI:**
  `git add services/brain/src/pime_brain/collectors/{apps_and_shell,daemon}.py services/brain/src/pime_brain/cli.py services/brain/tests/test_apps_and_shell_collector.py && git commit -m "feat(collectors): add app-bundle monitor, zsh history tailer, and collector daemon"`
