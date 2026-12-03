# Tori

A local-first macOS floating 3D owl AI assistant built with SwiftUI, AppKit, and Python. Point anywhere on screen, hold `Fn` to speak or dictate into any app, search local files via Spotlight, remember past conversations and browsing privately, and act across Gmail, Notes, Messages, Calendar, Reminders, and Terminal using Vertex AI, a Gemini API key, or offline local Ollama.

## Install

Download [Tori-1.5.0.dmg](https://github.com/Jackpkn/clipagent/releases/latest/download/Tori-1.5.0.dmg), move `Tori.app` into `Applications`, open it, and pick your backend in **AI Model & API Key…** from the menu bar icon.

Website: https://tori-phi.vercel.app/

To build from source (macOS 14+ on Apple Silicon, Xcode Command Line Tools, Python 3.11+):

```bash
./bin/tori install      # build Tori.app, install to /Applications, enable launch at login
./bin/tori build-app    # build ./Tori.app locally
./bin/tori package-dmg  # build dist/Tori-1.5.0.dmg
```

## Usage

- **Point & Speak (`Hold Fn`):** Hover your cursor over any name, link, chart, or error, hold `Fn`, and speak — Tori reads the element under your cursor without copying or dragging.
- **Dictate Anywhere (`Hold Fn + Shift`):** Speak naturally and release to paste clean text straight into Slack, Mail, Docs, or VS Code without stealing focus.
- **Ask or Snip (`Option+Space` / `Option+Shift+Space`):** Open the frosted capsule, search Mac files via Spotlight, recall Chrome history & past chats, or snip any screen region.
- **Copy Anything (`⌘C`):** Copy text, a public URL, or a Finder PDF/file and ask about it. Password managers (1Password, Bitwarden, Keychain, Passwords) and `.env`/SSH keys are blocked automatically.
- **Safe Actions & Online Learning:** Creates/edits local files with backups, drafts Gmail (with attachment finder), Apple Notes, Messages, Reminders, Calendar events, runs safe read-only shell commands with 1-click confirmation for mutating commands, and permanently learns rules when you say *"remember this"* or correct it.

## CLI

```bash
./bin/tori doctor     # check native binaries, model setup, and PIME status
./bin/tori settings   # view or update backend, model, API key, and ignored apps
./bin/tori history    # show recent actions
./bin/tori undo       # undo the last action
./bin/tori uninstall  # remove /Applications/Tori.app and launch agent
```

## Optional: PIME Memory & Browser Extension

`services/brain` runs an optional local memory server backed by Postgres (`pgvector`) and FalkorDB:

```bash
docker compose -f infra/docker-compose.yml up -d
pip install -e services/brain
pime-brain serve
```

`extensions/browser` is a Chrome extension that sends privacy-filtered page and search context to PIME:

```bash
cd extensions/browser && npm install && npm run build
```

Load `extensions/browser/dist` as an unpacked extension in Chrome.
