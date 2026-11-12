# Tori — Floating macOS AI Companion

Native macOS floating AI companion (`Tori.app`) pairing a stabilized 3D owl mascot (with live 60fps eye-tracking) with a frosted-glass prompt capsule and an auto-stretching, live-streaming Markdown Reader window (`SwiftUI` + `AppKit` `NSPanel`) powered by `gemini-4-argon` on Vertex AI.

## Install & Quick Launch

```bash
# Build standalone Tori.app, install into /Applications, and enable Launch at Login
./bin/tori install
open /Applications/Tori.app

# Or build a shareable drag-to-Applications macOS disk image (dist/Tori-1.1.0.dmg)
./bin/tori package-dmg
```

For local development without installing to `/Applications`:

```bash
./bin/tori build-app
open Tori.app
```

## Key Capabilities

- **Live 60fps 3D Owl + Copy → Ask, Click → Ask & Region Snip (`⌥⇧Space`)**:
  - Click the floating 3D owl or press `⌥Space` to open a clean prompt bar with immediate keyboard focus and push-to-talk Apple Speech dictation (`mic.fill`).
  - Press `⌥⇧Space` (or right-click Owl → **Snip Screen Region**) to drag a crosshair over any error, chart, or UI region on screen and ask Tori about it without touching your clipboard.
  - Copying text or capturing a screenshot opens a passive, non-stealing *"Ask about what you copied…"* bar while Tori's pupils track your typed words left-to-right at 60fps.
  - `Gatekeeper` blocks password managers (`1Password`, `Bitwarden`, `Keychain Access`, `Passwords`), concealed pasteboard types, and muted apps (`~/.tori/settings.json`).
- **Live SSE Token Streaming + Multi-Turn Session Memory (`OutputReaderPanel`)**:
  - Streams Gemini `answer` tokens word-by-word (`streamGenerateContent?alt=sse`) directly into `OutputReaderPanel` (~300ms time-to-first-token) while keeping structured JSON routing intact.
  - Maintains a rolling 5-turn conversation thread across in-place follow-ups (`Ask a follow-up…`), resetting cleanly when the Reader window closes (`✕` / `Esc`).
  - Auto-hugs short replies, widens for fenced code blocks with 1-click `Copy`, and supports `⤢` zoom and `–` minimize-to-Owl (`Answer` pill).
- **Multi-Step Agentic Shell Loop + 1-Click Approval Pill**:
  - Safe read-only commands (`ls`, `find`, `mdfind`, `git status`, `ps`, `lsof`, `open -R`) execute and feed stdout/stderr + exit codes back to Gemini so Tori verifies and explains what actually returned.
  - Catastrophic commands (`rm -rf /`, `mkfs`, `shutdown`) are hard-blocked; sensitive/mutating commands (`rm`, `mv`, `kill`, `sudo`, `chmod`, `git push/reset`, `brew/pip/npm install`, file overwrites) pause with a 1-click `[Run]` / `[Cancel]` confirmation card inside Tori's capsule.
- **Noise-Free Semantic File Discovery + Gmail Compose**:
  - Scans real user files across `~/Downloads`, `~/Documents`, and `~/Desktop` (filtering `.DS_Store`, `.venv`, `node_modules`, `__pycache__`, `.git`) with a Spotlight (`mdfind`) fallback, reveals matched attachments in Finder (`open -R`), and opens pre-filled Gmail drafts.
- **Reminders, Calendar, Clipboard Replies & Undo**:
  - Creates timed Apple Reminders (`todo_task`), schedules Apple/Google Calendar events (`calendar_event`), copies ready-to-paste replies with 1-click `Insert` (`chat_reply`), and supports instant `Undo` (`~/.tori/audit.jsonl`).

## CLI Commands

```bash
./bin/tori install            # Build standalone Tori.app -> /Applications/Tori.app + LaunchAgent
./bin/tori package-dmg        # Package shareable drag-to-Applications dist/Tori-1.1.0.dmg
./bin/tori uninstall          # Remove /Applications/Tori.app + LaunchAgent
./bin/tori build-app          # Build local standalone ./Tori.app bundle with Tori.icns
./bin/tori doctor             # Check clipprobe, Vertex AI, installed app, and Launch at Login
./bin/tori settings           # View or update ~/.tori/settings.json (syncs live over IPC)
./bin/tori history            # Inspect recent actions in ~/.tori/audit.jsonl
./bin/tori undo               # Undo most recent Calendar/Reminder/Clipboard action
```

## Architecture

- `native/companion.swift` → `bin/tori-companion` (`Tori.app`): Non-activating `KeyableFloatingPanel` + movable/resizable `OutputReaderPanel`, 60fps CoreGraphics 3D owl eye-tracking, live SSE Markdown streaming, command approval card (`PendingCommandPrompt`), Apple Speech dictation, and Unix domain socket client.
- `src/tori/` & `src/clipagent/cli.py`: `tori` package entrypoint, `watch` daemon, live `reload_settings` & `confirm_command_response` IPC handlers, and `install` / `uninstall` commands.
- `src/clipagent/companion_ipc.py`: Bidirectional JSON-lines Unix socket bridge (`CompanionIPCServer`), multi-step `execute_agentic_route`, and `resume_pending_command`.
- `src/clipagent/router.py`: Multimodal `gemini-4-argon` Vertex AI & Gemini API router with SSE token streaming (`consume_vertex_sse_stream`) and noise-free local file context.
- `src/clipagent/actions.py` & `src/clipagent/integrations.py`: Sensitive shell command detector (`requires_shell_confirmation`), Gmail compose URL builder, Spotlight attachment resolver, Calendar/Reminders AppleScript integrations, and `undo`.
- `src/clipagent/appbundle.py` & `src/clipagent/autostart.py`: Generates multi-resolution `assets/Tori.icns`, packages `Tori.app` (`LSUIElement = true`, `app.tori.companion`), and manages `~/Library/LaunchAgents/app.tori.companion.plist`.
