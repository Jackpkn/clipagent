# ClipAgent — macOS Multimodal Clipboard AI Agent Harness (v0.3.0)

**LLM + Harness = Agent.** ClipAgent watches your macOS clipboard (`Cmd+C, Cmd+C` for text and `Cmd+Ctrl+Shift+4` for screenshots), blocks passwords/API keys locally, attaches optional [Screenpipe](https://github.com/screenpipe/screenpipe) OCR context + your **Personal Style Memory**, classifies intent via **Vertex AI `gemini-4-argon`**, and dispatches actions with a **Raycast-style floating cursor pill HUD**, **native Menu Bar app (`📋`)**, and **1-click Undo**.

## What ClipAgent Handles

1. **Screenshot Clipboard (`Cmd+Ctrl+Shift+4`)** -> `gemini-4-argon` vision reads flyers, invites, invoices, or whiteboards -> schedules Google/Apple Calendar events or Reminders.
2. **Instant `Cmd+V` Chat Reply (`chat_reply`)** -> Double-copy a Slack/WhatsApp/Discord ping -> ready-to-paste reply copied back onto your clipboard (loop-safe via `Gatekeeper.mark_self_write`).
3. **Email Draft / Send (`email_draft`, `email_send`)** -> Resolves names (`"Rahul"`) via `~/.clipagent/contacts.json` & macOS **Contacts.app** -> opens **Gmail** compose or **Apple Mail** draft.
4. **Calendar Scheduling (`calendar_event`)** -> Parses natural dates (*"tomorrow at 3:30pm"*) -> opens **Google Calendar** or **Apple Calendar**.
5. **Stack Trace -> Bug Ticket (`issue_ticket`)** -> Double-copy a crash traceback from Terminal/Cursor -> opens a pre-filled **GitHub Issue** or **Linear Ticket** after HUD confirmation.
6. **Raycast-Style Floating Cursor Pill (`bin/clipagent-hud`)** -> Non-activating translucent pill right next to your mouse cursor.
7. **Personal Style Memory (`~/.clipagent/profile.md`) & Login Auto-Start (`LaunchAgent`)** -> Drafts sound like *you*, and `📋` launches automatically when your Mac logs in.

## Quick Start

```bash
cd /Users/pawankumar/Downloads/clipagent

# 1. Check all 3 native Swift binaries + Vertex gemini-4-argon readiness
./bin/clipagent doctor

# 2. Save your personal writing tone & preferred apps
./bin/clipagent profile set --name "Pawan" --tone "concise, friendly, direct" --signoff "Best, Pawan"
./bin/clipagent settings --email-target gmail --calendar-target gcal --issue-target github --github-repo owner/repo

# 3. Launch the 📋 macOS Menu Bar app (and optionally enable auto-start at login)
./bin/clipagent menubar
./bin/clipagent autostart enable
```

## Testing Every Feature

```bash
# Instant Slack/WhatsApp Cmd+V chat reply
./bin/clipagent simulate "Hey are you free for a quick sync at 4pm?" --app Slack --execute

# Stack trace -> GitHub Issue draft
./bin/clipagent simulate $'Traceback (most recent call last):\n  File "api.py", line 19\nValueError: bad token' --app Terminal --execute

# Multimodal screenshot routing
./bin/clipagent simulate-image /path/to/screenshot.png --execute

# Undo last action anytime
./bin/clipagent undo
```

## Rebuilding Native Swift Binaries

```bash
/usr/bin/swiftc -O native/clipprobe.swift -o bin/clipprobe
/usr/bin/swiftc -O native/hud.swift -o bin/clipagent-hud
/usr/bin/swiftc -O native/menubar.swift -o bin/clipagent-menubar
```

## Running Tests

```bash
/opt/homebrew/bin/python3 -m unittest discover -s tests -t . -v
```
