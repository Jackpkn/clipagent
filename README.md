# ClipAgent — macOS Clipboard AI Agent Harness

**LLM + Harness = Agent.** ClipAgent watches your macOS clipboard (`Cmd+C` or rapid `Cmd+C, Cmd+C`), filters out passwords and noise locally, attaches optional [Screenpipe](https://github.com/screenpipe/screenpipe) screen context, classifies intent (`email_draft`, `email_send`, `todo_task`, `calendar_event`, `note`, `ignore`), and dispatches actions with **tiered autonomy**.

## Architecture

```text
[Cmd+C anywhere on macOS]
       │
       ▼
1. Native Swift Probe (bin/clipprobe)
   Reads NSPasteboard changeCount, ConcealedType flags, and NSWorkspace frontmost app
       │
       ▼
2. Local Gatekeeper (src/clipagent/gatekeeper.py)
   Drops 1Password/Keychain ConcealedType, Mail draft self-loops, API keys/JWTs/OTPs, & short noise
       │
       ▼
3. Context Stitcher (src/clipagent/context.py)
   Attaches recent Screenpipe OCR/window frames (localhost:3030) to resolve pronouns ("send him...")
       │
       ▼
4. Pluggable Brain / Harness (src/clipagent/router.py & antigravity_harness.py)
   • Vertex AI (`gemini-4-argon` via ADC or Vertex Express API key — default when `.env` / ADC is present)
   • Google Antigravity SDK (triggers + MCP servers + policy.allow / policy.ask_user)
   • Local Ollama (OpenAI-compatible JSON mode, zero cloud API key)
   • Hosted AI Studio Gemini + Offline Smart Rules fallback
       │
       ▼
5. Tiered Action Executor (src/clipagent/actions.py)
   • Tier 1 (Auto): Apple Reminders To-Do, Notes, unsent Apple Mail Draft + toast notification
   • Tier 2 (Human Gate): Native macOS Approval HUD before sending emails or scheduling invites
```

## Quick Start (Works Immediately — Zero Extra Setup)

```bash
cd /Users/pawankumar/Downloads/clipagent

# 1. Check environment readiness
./bin/clipagent doctor

# 2. Dry-run test sample copies across intents & privacy filters
./bin/clipagent simulate "Hi Pawan, please email the signed NDA to legal@acme.io by Friday." --app Slack
./bin/clipagent simulate "Remind me to renew staging SSL certificates tomorrow morning" --app WhatsApp
./bin/clipagent simulate "sk-proj-abcdef1234567890abcdef1234567890" --app Slack

# 3. Start watching your live macOS clipboard (double Cmd+C mode recommended!)
./bin/clipagent watch --double-copy
```

## Upgrading to Full LLM / Google Antigravity SDK Mode

### Option A: Local On-Device with Ollama (100% Private, No API Key)
```bash
ollama serve &
ollama pull gemma4:26b
./bin/clipagent watch --double-copy --backend ollama --ollama-model gemma4:26b
```

### Option B: Hosted Gemini API
1. Create an API key at https://aistudio.google.com/app/api-keys
2. Run:
```bash
export GEMINI_API_KEY="your-api-key"
./bin/clipagent watch --double-copy --backend gemini
```

### Option C: Full Google Antigravity SDK + MCP Harness (Screenpipe + Todoist)
```bash
/opt/homebrew/bin/python3 -m venv .venv
.venv/bin/pip install -e ".[antigravity,dev]"

export GEMINI_API_KEY="your-api-key"           # or use --ag-mode ollama / litert
export TODOIST_API_TOKEN="your-todoist-token"  # optional: attaches https://ai.todoist.net/mcp

.venv/bin/clipagent watch --double-copy --backend antigravity --ag-mode gemini --screenpipe-mcp
```

## Rebuilding the Native Swift Pasteboard Probe

```bash
/usr/bin/swiftc -O native/clipprobe.swift -o bin/clipprobe
```

## Running Tests

```bash
/opt/homebrew/bin/python3 -m unittest discover -s tests -t . -v
```

