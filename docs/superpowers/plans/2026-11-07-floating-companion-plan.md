# Floating 3D Owl Companion & Glass Capsule Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Build `ClipAgent.app`, a borderless macOS floating 3D owl companion + ChatGPT-style dark frosted-glass capsule connected over a bidirectional local Unix domain socket to ClipAgent's core clipboard/vision engine.

**Architecture:** A lightweight newline-delimited JSON Unix socket bridge (`src/clipagent/companion_ipc.py`) connects the Python `watch` engine (`cli.py` + `actions.py`) with a compiled native Swift 6 (`SwiftUI` + `AppKit` `NSPanel`) app (`native/companion.swift` → `bin/clipagent-companion` → `ClipAgent.app`). The transparent `NSPanel` renders the animated 3D owl GIF (`CGAnimateImageAtURLWithBlock` + smooth state motion) directly above a spring-morphing `.ultraThinMaterial` dark glass capsule (`Idle`, `Prompt`, `Thinking`, `Approval`, `Done`).

**Tech Stack:** Python 3.14 (`socket`, `asyncio`, `threading`, `plistlib`), Swift 6.4 (`SwiftUI`, `AppKit`, `ImageIO`), CoreGraphics animated GIF (`companion.gif`).

**Spec:** `docs/superpowers/specs/2026-11-07-floating-companion-design.md`

## Global Constraints

- Must run on macOS Apple Silicon (`arm64`) compiled with `/usr/bin/swiftc` with zero external Swift package downloads.
- No emojis (`📋`), no `NSAlert` or AppleScript `display dialog` / `display notification` popups, no visible rectangular window frame around the owl.
- Reuse the 50-test Python core engine (`src/clipagent/`) without duplicating routing, `Gatekeeper`, or integration logic.
- Default placement: bottom-right (`28 pt` inset above Dock), draggable anywhere with position persisted in `~/.clipagent/ui_state.json`.
- Minimal right-click context menu with only 3 items: `Undo Last Action`, `Show / Hide Owl`, and `Quit ClipAgent`.

## Review Focus

1. Stale `~/.clipagent/companion.sock` file left behind after a crash must be unlinked cleanly before binding so startup never raises `Address already in use`.
2. When no UI client is connected to `companion.sock`, `watch` and `ActionExecutor` must still work headlessly without blocking or crashing.
3. Inline prompt submissions from the `✎` capsule bar when the clipboard is empty must still route the user's typed instruction cleanly rather than getting dropped by `Gatekeeper`'s `empty` check.
4. Approval timeouts (user walks away while `Schedule` / `Open` is shown) must resolve cleanly to `"cancel"` (or `"draft"` for email) without hanging the watcher loop forever.
5. Rebuilding `ClipAgent.app` on Apple Silicon must unlink existing Mach-O binaries before copying so macOS `cs_blob` cache never sends `SIGKILL (-9)`.

---

### Task 1: Bidirectional Unix Socket IPC Bridge & Inline Prompt Support

**Files:**
- Create: `src/clipagent/companion_ipc.py`
- Modify: `src/clipagent/cli.py`
- Test: `tests/test_companion_ipc.py`

**Interfaces:**
- Produces: `CompanionIPCServer(sock_path: Path, on_command: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None)` with `.start()`, `.close()`, `.broadcast(event: dict[str, Any]) -> None`, `.request_approval(decision: RouteDecision, timeout: float = 30.0) -> str`
- Produces: `run_inline_prompt(instruction: str, *, probe: ClipboardProbe, stitcher: ScreenpipeContextStitcher, router: IntentRouter, executor: ActionExecutor) -> dict[str, Any]`

- [x] **Step 1: Write failing tests in `tests/test_companion_ipc.py`** covering stale socket recovery, headless fallback when zero clients are connected, round-trip `approval_request` → `approve` / `cancel` over `companion.sock`, and `prompt_submit` when clipboard is empty or populated.
- [x] **Step 2: Run `python3 -m unittest tests/test_companion_ipc.py -v` and verify RED.**
- [x] **Step 3: Implement `CompanionIPCServer` in `src/clipagent/companion_ipc.py` and wire `--companion-sock` + `run_inline_prompt` in `src/clipagent/cli.py`.**
- [x] **Step 4: Run `python3 -m unittest tests/test_companion_ipc.py -v` and verify GREEN.**

### Task 2: Transparent 3D Animated Owl GIF Asset & `.app` Bundle Packager

**Files:**
- Create: `assets/companion.gif`
- Create: `src/clipagent/appbundle.py`
- Test: `tests/test_appbundle.py`

**Interfaces:**
- Consumes: compiled `bin/clipagent-companion` and `assets/companion.gif`
- Produces: `build_companion_app_bundle(app_path: Path | None = None, *, companion_bin: Path | None = None, clipagent_bin: Path | None = None, gif_asset: Path | None = None) -> Path`

- [x] **Step 1: Extract RGBA owl from chroma-key render and assemble multi-frame looping transparent `assets/companion.gif` (natural hover + blink frames).**
- [x] **Step 2: Write failing tests in `tests/test_appbundle.py`** asserting `Contents/Info.plist` (`LSUIElement=True`, `ClipAgentBinPath`), bundled `Contents/Resources/companion.gif`, and double-rebuild inode safety.
- [x] **Step 3: Implement `src/clipagent/appbundle.py` and wire `clipagent build-app` in `src/clipagent/cli.py`.**
- [x] **Step 4: Run `python3 -m unittest tests/test_appbundle.py -v` and verify GREEN.**

### Task 3: Native SwiftUI Floating 3D Owl + Frosted Glass Capsule (`native/companion.swift`)

**Files:**
- Create: `native/companion.swift`
- Modify: `.gitignore`, `README.md`
- Test: `tests/test_companion_binary.py`

**Interfaces:**
- Consumes: `~/.clipagent/companion.sock`, `Contents/Resources/companion.gif` (or `~/.clipagent/companion.gif` override), `~/.clipagent/ui_state.json`
- Produces: `bin/clipagent-companion` supporting `--self-test`, `--no-spawn`, `--state-dir <dir>`, and `--clipagent-bin <path>`

- [x] **Step 1: Write failing binary self-test in `tests/test_companion_binary.py`** checking `--self-test` exit code `0`, `ui_state.json` persistence, and GIF resource loading.
- [x] **Step 2: Implement `native/companion.swift`** with:
  - Borderless transparent `KeyablePanel` (`NSPanel` subclass with `canBecomeKey = true` for inline prompt typing while keeping `.nonactivatingPanel` + `.floating` + `.canJoinAllSpaces`).
  - `AnimatedGIFView` (`NSViewRepresentable` wrapping `CGAnimateImageAtURLWithBlock`) + smooth `Idle` / `Thinking` / `Done` spring motion above the capsule.
  - Dark frosted-glass SwiftUI `Capsule` (`.ultraThinMaterial` + `#171723` dark tint + `1px` top-lit specular `LinearGradient` stroke) morphing smoothly across `Idle` (`[ square.and.pencil | waveform ]`), `Prompt` (`TextField` + submit/Esc + `⌥Space` global shortcut), `Thinking`, and `Result / Approval` pills.
  - 3-item right-click context menu (`Undo Last Action`, `Show / Hide Owl`, `Quit ClipAgent`) and child `clipagent watch --double-copy --companion-sock` lifecycle management.
- [x] **Step 3: Compile `native/companion.swift` to `bin/clipagent-companion` and verify full test suite GREEN.**
- [x] **Step 4: Package `ClipAgent.app`, commit atomic tasks on `main`, and launch `ClipAgent.app` live.**
