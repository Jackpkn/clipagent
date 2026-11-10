# ClipAgent — Floating 3D Owl Companion & macOS Glass Capsule

Native macOS floating AI companion (`ClipAgent.app`) pairing an animated 3D royal-blue owl mascot with a ChatGPT-style dark frosted-glass capsule (`SwiftUI` + `AppKit` `NSPanel`) connected over a local Unix socket (`~/.clipagent/companion.sock`) to ClipAgent's multimodal clipboard engine.

## Quick Launch

```bash
./bin/clipagent build-app
open ClipAgent.app
```

## Floating Companion Controls

- **`✎` (`square.and.pencil`) or `⌥Space`**: Expands the dark glass capsule into an inline prompt bar (*"Ask ClipAgent…"*), routing your instruction alongside safe clipboard text, `AXSelectedText` selections, dropped files, or screenshots to `gemini-4-argon`.
- **Context-Aware Quick Action Chips**: One-click contextual pills (`Draft Reply`, `Summarize`, `Explain Error`, `Explain Code`, `Extract Text`) appear automatically above the prompt bar based on your clipboard, selection, or screenshot.
- **Push-to-Talk Voice Dictation (`mic.fill`)**: Speak instructions directly into the capsule using native macOS Speech & AVAudioEngine recognition while the owl listens attentively.
- **In-Place Multi-Turn Refinement**: Iterate on any generated response directly inside the expanded result card using one-click presets (`Shorter`, `More Formal`, `Bullet Points`) or a follow-up refinement prompt before clicking `Insert` or `Copy`.
- **Searchable & Pinnable Time-Machine Drawer (`clock.arrow.circlepath`)**: Filter recent actions and clipboard copies in real time and pin favorite snippets to the top (`~/.clipagent/pins.json`).
- **On-Device Apple Vision OCR (`clipprobe`)**: Automatically extracts text from clipboard screenshots via `VNRecognizeTextRequest` for local secret redaction in `Gatekeeper` and offline screenshot routing.
- **Autonomous `run_command` Execution (`gemini-4-argon`)**: Executes macOS `zsh` commands, CLI tools, and `osascript` automations (`IntentType.RUN_COMMAND`), streaming live command output directly into the expandable frosted-glass result card and `~/.clipagent/commands.jsonl`.
- **Richer Note Export Targets**: Save notes to `~/.clipagent/notes.md`, Apple `Notes.app`, or an Obsidian vault (`--note-target obsidian --obsidian-vault <path>`).
- **Drag anywhere**: Drag either the 3D owl or the glass capsule anywhere on screen; position is saved to `~/.clipagent/ui_state.json`.
- **Right-click menu**: `Time-Machine History`, `Undo Last Action`, `Hide Owl` / `Show Owl`, and `Quit ClipAgent`.
- **Custom mascot override**: Drop any transparent GIF into `~/.clipagent/companion.gif` (or APNG into `~/.clipagent/companion.apng`) to customize the companion.

## Architecture

- `native/companion.swift` → `bin/clipagent-companion` (`ClipAgent.app`): Borderless non-activating `NSPanel`, `CGAnimateImageAtURLWithBlock` 3D owl animation, `.hudWindow` frosted glass `Capsule`, global `⌥Space` hotkey, and Unix socket client.
- `src/clipagent/companion_ipc.py`: Bidirectional newline-delimited JSON Unix socket bridge (`CompanionIPCServer`) and inline prompt runner (`run_inline_prompt`).
- `src/clipagent/appbundle.py`: Packages `ClipAgent.app` (`LSUIElement = true`) with bundled `companion.apng` and `companion.gif`.
- `src/clipagent/` (`clipboard.py`, `gatekeeper.py`, `context.py`, `router.py`, `actions.py`, `integrations.py`): Privacy-filtered clipboard + vision engine (`gemini-4-argon` on Vertex AI, Gmail/Mail, Google/Apple Calendar, Reminders, instant `Cmd+V` chat replies, GitHub/Linear issues, and Undo).
