# ClipAgent — Floating 3D Owl Companion & macOS Glass Capsule

Native macOS floating AI companion (`ClipAgent.app`) pairing an animated 3D royal-blue owl mascot with a ChatGPT-style dark frosted-glass capsule (`SwiftUI` + `AppKit` `NSPanel`) connected over a local Unix socket (`~/.clipagent/companion.sock`) to ClipAgent's multimodal clipboard engine.

## Quick Launch

```bash
./bin/clipagent build-app
open ClipAgent.app
```

## Floating Companion Controls

- **`✎` (`square.and.pencil`) or `⌥Space`**: Expands the dark glass capsule into an inline prompt bar (*"Ask ClipAgent…"*), routing your instruction alongside safe clipboard text or screenshots to `gemini-4-argon`.
- **`waveform` / `waveform.slash`**: Toggles live clipboard watching (`Cmd+C, Cmd+C` for text, `Cmd+Ctrl+Shift+4` single-copy for screenshots).
- **Drag anywhere**: Drag either the 3D owl or the glass capsule anywhere on screen; position is saved to `~/.clipagent/ui_state.json`.
- **Right-click menu**: `Undo Last Action`, `Hide Owl` / `Show Owl`, and `Quit ClipAgent`.
- **Custom mascot override**: Drop any transparent GIF into `~/.clipagent/companion.gif` (or APNG into `~/.clipagent/companion.apng`) to customize the companion.

## Architecture

- `native/companion.swift` → `bin/clipagent-companion` (`ClipAgent.app`): Borderless non-activating `NSPanel`, `CGAnimateImageAtURLWithBlock` 3D owl animation, `.hudWindow` frosted glass `Capsule`, global `⌥Space` hotkey, and Unix socket client.
- `src/clipagent/companion_ipc.py`: Bidirectional newline-delimited JSON Unix socket bridge (`CompanionIPCServer`) and inline prompt runner (`run_inline_prompt`).
- `src/clipagent/appbundle.py`: Packages `ClipAgent.app` (`LSUIElement = true`) with bundled `companion.apng` and `companion.gif`.
- `src/clipagent/` (`clipboard.py`, `gatekeeper.py`, `context.py`, `router.py`, `actions.py`, `integrations.py`): Privacy-filtered clipboard + vision engine (`gemini-4-argon` on Vertex AI, Gmail/Mail, Google/Apple Calendar, Reminders, instant `Cmd+V` chat replies, GitHub/Linear issues, and Undo).
