# Tori — Floating macOS AI Companion

Native macOS floating AI companion (`Tori.app`) pairing an animated 3D owl mascot with a compact frosted-glass prompt capsule and a dedicated, auto-stretching Markdown Reader window (`SwiftUI` + `AppKit` `NSPanel`) powered by `gemini-4-argon` on Vertex AI.

## Quick Launch

```bash
./bin/tori build-app
open Tori.app
```

## Key Capabilities

- **Click Owl or `⌥Space` Instant Prompt**: Click the floating 3D owl or press `⌥Space` to open a minimal prompt bar with immediate keyboard focus and push-to-talk voice dictation (`mic.fill`).
- **Gentle Ask-First Clipboard & Screenshot Nudges**: Copying text or capturing a screenshot shows a lightweight *"Copied in <App>"* prompt (`Explain` / `Remind me`) without unsolicited popups, while `Gatekeeper` automatically blocks password managers (`1Password`, `Bitwarden`, `Keychain Access`, `Passwords`) and concealed pasteboard types.
- **Auto-Stretching Markdown Reader Window (`OutputReaderPanel`)**:
  - Automatically hugs short answers compactly, stretches smoothly for medium explanations, widens automatically when fenced code blocks are present, and caps/scrolls cleanly on long outputs while staying anchored to the top-right corner.
  - Native structured Markdown rendering (headings, `**bold**`, inline `` `code` ``, lists, quotes, and fenced code blocks with 1-click `Copy`), `⤢` expand toggle, `–` minimize-to-Owl (`Answer` pill), and in-place follow-up bar (`Ask a follow-up…`).
- **Semantic Local File Discovery + Gmail Compose**:
  - Scans recent files across `~/Downloads`, `~/Documents`, and `~/Desktop` (filenames only) with a macOS Spotlight (`mdfind`) fallback so Gemini 4 Argon can semantically pick any requested attachment (CVs, diagrams, decks, PDFs) regardless of filename.
  - Reveals the matched file in Finder (`open -R`) and opens Gmail Compose pre-filled with **To**, **Subject**, and **Body** for human review before sending.
- **Reminders, Calendar, Clipboard Replies & Safe Shell Commands**:
  - Creates timed Apple Reminders (`todo_task`), schedules Apple/Google Calendar events (`calendar_event`), copies ready-to-paste replies with 1-click `Insert` (`chat_reply`), and runs guarded macOS `zsh` / `osascript` commands (`run_command`).

## Architecture

- `native/companion.swift` → `bin/clipagent-companion` (`Tori.app`): Non-activating `KeyableFloatingPanel` + movable/resizable `OutputReaderPanel`, native Markdown parser/renderer, Apple Speech dictation, and Unix domain socket client.
- `src/clipagent/companion_ipc.py`: Bidirectional JSON-lines Unix socket bridge (`CompanionIPCServer`) and `run_inline_prompt` orchestrator.
- `src/clipagent/router.py`: Multimodal `gemini-4-argon` Vertex AI router with Google Search grounding and `Available Local Files` context.
- `src/clipagent/integrations.py` & `src/clipagent/actions.py`: Gmail compose URL builder, semantic/Spotlight local attachment resolver, Calendar/Reminders AppleScript integrations, destructive-command guardrails, and `undo`.
- `src/clipagent/appbundle.py`: Builds `Tori.app` (`LSUIElement = true`, `app.tori.companion`).
