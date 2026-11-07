# ClipAgent — macOS Clipboard AI Agent Harness (v0.2.0)

**LLM + Harness = Agent.** ClipAgent watches your macOS clipboard (`Cmd+C` or rapid `Cmd+C, Cmd+C`), blocks passwords/API keys locally, attaches optional [Screenpipe](https://github.com/screenpipe/screenpipe) OCR screen context, resolves names via **Contacts**, classifies intent (`email_draft`, `email_send`, `todo_task`, `calendar_event`, `note`, `ignore`) using **Vertex AI `gemini-4-argon`**, and dispatches actions to **Gmail / Apple Mail**, **Google Calendar / Apple Calendar**, and **Apple Reminders** with a **native macOS Menu Bar app (`📋`)** and **1-click Undo**.

## Architecture

```text
[Cmd+C, Cmd+C anywhere on macOS]  ◄── Managed by Native Menu Bar App (bin/clipagent-menubar)
       │
       ▼
1. Native Swift Probe (bin/clipprobe)
   Reads NSPasteboard changeCount, ConcealedType flags, and NSWorkspace frontmost app
       │
       ▼
2. Local Gatekeeper (src/clipagent/gatekeeper.py)
   Drops 1Password/Keychain ConcealedType, Mail self-loops, API keys/JWTs/OTPs, & short noise
       │
       ▼
3. Context Stitcher + Contacts Resolver (context.py & contacts.py)
   • Attaches recent Screenpipe OCR frames (localhost:3030) to resolve pronouns
   • Resolves names ("Rahul") -> email addresses via ~/.clipagent/contacts.json & macOS Contacts.app
       │
       ▼
4. Pluggable Brain / Harness (router.py & antigravity_harness.py)
   • Vertex AI (`gemini-4-argon` via ADC or Vertex Express API key)
   • Google Antigravity SDK (triggers + MCP servers + policy.allow / policy.ask_user)
   • Local Ollama (OpenAI-compatible JSON mode) + Offline Smart Rules fallback
       │
       ▼
5. Tiered Action Executor + Undo (actions.py & integrations.py)
   • Tier 1 (Auto): Apple Reminders To-Do, Notes, Gmail Web Compose / Apple Mail Draft
   • Tier 2 (Human Gate): Native macOS Approval HUD before sending emails or creating Google/Apple Calendar events
   • 1-Click Undo (`./bin/clipagent undo` or `⌘Z` in Menu Bar)
```

## Quick Start

```bash
cd /Users/pawankumar/Downloads/clipagent

# 1. Check environment readiness
./bin/clipagent doctor

# 2. Launch the native macOS Menu Bar app (📋 icon in your top bar — starts watching Double Cmd+C!)
./bin/clipagent menubar

# 3. Switch default apps to Gmail + Google Calendar (or pick them inside the 📋 Menu Bar dropdown)
./bin/clipagent settings --email-target gmail --calendar-target gcal

# 4. Save quick contact aliases (also auto-searches macOS Contacts.app!)
./bin/clipagent contacts add "Rahul Verma" "rahul@acme.io"

# 5. Test end-to-end or undo the last action anytime
./bin/clipagent simulate "Please email Rahul the signed NDA by Friday" --email-target gmail --execute
./bin/clipagent undo
```

## CLI Reference

```bash
./bin/clipagent menubar                                   # Launch native macOS 📋 Menu Bar app
./bin/clipagent watch --double-copy                       # Run clipboard watcher in terminal
./bin/clipagent settings --email-target gmail --calendar-target gcal
./bin/clipagent contacts add "Priya Sharma" "priya@acme.io"
./bin/clipagent contacts list
./bin/clipagent contacts resolve "Priya"
./bin/clipagent undo                                      # Revert most recent To-Do / Calendar / Draft / Note
./bin/clipagent history                                   # Inspect recent ~/.clipagent/audit.jsonl records
```

## Rebuilding Native Swift Binaries

```bash
/usr/bin/swiftc -O native/clipprobe.swift -o bin/clipprobe
/usr/bin/swiftc -O native/menubar.swift -o bin/clipagent-menubar
```

## Running Tests

```bash
/opt/homebrew/bin/python3 -m unittest discover -s tests -t . -v
```
