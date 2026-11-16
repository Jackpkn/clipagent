# Tori

A macOS floating AI assistant built with SwiftUI, AppKit, and Python. It answers questions from copied text, screenshots, Finder files, or direct prompts using Vertex AI, a Gemini API key, or local Ollama models.

## Install

Download [Tori-1.4.0.dmg](https://github.com/Jackpkn/clipagent/releases/latest/download/Tori-1.4.0.dmg), move `Tori.app` into `Applications`, open it, and pick your backend in **AI Model & API Key…** from the menu bar icon.

To build from source (macOS 14+ on Apple Silicon, Xcode Command Line Tools, Python 3.11+):

```bash
./bin/tori install      # build Tori.app, install to /Applications, enable launch at login
./bin/tori build-app    # build ./Tori.app locally
./bin/tori package-dmg  # build dist/Tori-1.4.0.dmg
```

## Usage

- Press `Option+Space` (or click the floating owl / menu bar icon) to ask a question, or `Option+Shift+Space` to capture a screen region.
- Copy text, a public URL, or a file/PDF in Finder and ask about it. Credential files (`.env`, private keys) and password managers (1Password, Bitwarden, Keychain Access, Passwords) are skipped automatically.
- Streams Markdown responses and keeps a 5-turn follow-up thread while the reader window is open.
- Runs safe read-only shell commands and asks for confirmation before mutating commands. Supports Gmail drafts, Apple Reminders, Calendar events, and `undo`.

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
