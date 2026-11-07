# ClipAgent — macOS Multimodal Clipboard AI Agent (v0.3.1)

**Zero Terminal Required.** Double-click **`ClipAgent.app`** in Finder (or click **`📋`** in your top-right macOS Menu Bar). From then on, ClipAgent watches your clipboard silently in the background:

- **Highlight any text + press `Cmd+C` twice (`Cmd+C, Cmd+C`)** -> floating pill appears next to your cursor -> opens **Gmail** / **Google Calendar** / **GitHub Issue**, saves a **Reminder**, or copies a ready-to-paste **`Cmd+V` Chat Reply**.
- **Take a clipboard screenshot (`Cmd+Ctrl+Shift+4`)** -> **Vertex AI `gemini-4-argon`** reads the screenshot -> schedules events or captures action items automatically.
- **Click `📋` in the Menu Bar** -> switch Email/Calendar/Bug apps, edit **Personal Style & Sign-off**, add **Contact Aliases**, toggle **Start at Mac Login**, view **Recent Actions**, or click **Undo Last Action (`⌘Z`)**.

## Everything You Can Do Without Touching Terminal

1. **Open `ClipAgent.app`** in Finder -> **`📋`** appears in the top-right macOS Menu Bar with a floating cursor confirmation pill.
2. **Configure inside `📋` Menu Bar**:
   - `📋 -> Email App` -> choose **Gmail**, **Apple Mail**, or **Both**.
   - `📋 -> Calendar App` -> choose **Google Calendar**, **Apple Calendar**, or **Both**.
   - `📋 -> Bug / Crash App` -> choose **GitHub Issues**, **Linear**, or **Set GitHub Repo / Linear Team…**.
   - `📋 -> Personal Style & Sign-off…` -> set your name, writing tone, and sign-off in a native macOS dialog.
   - `📋 -> Contacts -> Add Contact Alias…` -> map names like `Rahul Verma` -> `rahul@acme.io`.
   - `📋 -> Undo Last Action` -> revert the last Reminder, Calendar event, note, or draft.

## Developer / Build Reference (Optional)

```bash
cd /Users/pawankumar/Downloads/clipagent
./bin/clipagent build-app   # Rebuild ClipAgent.app bundle
./bin/clipagent doctor      # Check Swift binaries & Vertex gemini-4-argon status
python3 -m unittest discover -s tests -t . -v
```
