# ClipAgent — Core Clipboard AI Engine

Core clipboard + multimodal vision engine for macOS (UI layer removed for redesign).

## Core Engine Modules (`src/clipagent/`)

- `clipboard.py` & `native/clipprobe.swift` — Reads `NSPasteboard` text, concealed types, active app, and `.png`/`.tiff` clipboard screenshots.
- `gatekeeper.py` — Local privacy filter blocking API keys, OTPs, password managers, bare URLs, and self-write loops.
- `context.py` & `profile.py` & `contacts.py` — Stitches optional Screenpipe OCR context, personal style memory (`~/.clipagent/profile.md`), and Contacts resolution.
- `router.py` — Multimodal intent router (`Vertex AI gemini-4-argon`, Ollama, Gemini API, and offline rules).
- `actions.py` & `integrations.py` — Gmail / Apple Mail drafts, Google / Apple Calendar scheduling, instant `Cmd+V` chat replies, GitHub / Linear issue URLs, Reminders, and Undo.
