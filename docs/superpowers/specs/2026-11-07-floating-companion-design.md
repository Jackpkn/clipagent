# ClipAgent Floating 3D Companion & Glass Capsule — Design Spec

**Date:** 2026-11-07  
**Size:** Scoped UI Layer (`ClipAgent.app` + IPC bridge over existing core engine)

## 1. Intent & Why

Replace all legacy menus and popup dialogs with a modern, minimal macOS floating companion modeled after the ChatGPT macOS Companion Bar paired with an animated 3D owl character. ClipAgent should feel alive, native, and effortless—zero Terminal usage, zero Dock icon, and zero settings bloat.

## 2. Goals, Non-Goals & Anti-Goals

- **Goals:**
  - Single borderless, transparent, always-on-top `NSPanel` (`ClipAgent.app`, `LSUIElement = true`) floating across Spaces and draggable anywhere on screen.
  - **Animated 3D Owl Companion** hovering seamlessly in thin air above the capsule (transparent alpha, no bounding box) with smooth GIF/frame animations for **Idle** (gentle bob + blink), **Thinking** (curious tilt + wing motion), and **Done** (happy bounce), plus drop-in custom `~/.clipagent/companion.gif` support.
  - **ChatGPT-Style Dark Frosted Glass Capsule** (`SwiftUI` `.ultraThinMaterial` + deep charcoal-indigo tint + `1px` specular white-gradient border) that spring-expands **in place** across four clean states:
    1. **Idle (`[ ✎ | waveform ]`):** Two crisp white SF Symbol buttons separated by a subtle hairline divider (`✎` opens inline prompt; `waveform` toggles live watching / pause).
    2. **Inline Prompt (`✎` click or `⌥Space`):** Capsule widens smoothly into a single-line prompt bar (*"Tell ClipAgent what to do with your clipboard…"*) routed with your current clipboard text/screenshot to `gemini-4-argon`.
    3. **Thinking (`Cmd+C, Cmd+C` or screenshot):** Owl switches to thinking animation while the capsule shows a compact `Thinking…` / `Reading screenshot…` pulse.
    4. **Action / Approval:** Capsule widens in place to show either one-click approval pills (`Schedule` / `Open` + `✕`) or a crisp completion pill (`Gmail opened`, `Copied — ⌘V`, `Added Reminder` + `Undo`), then collapses back to `[ ✎ | waveform ]` after ~3 seconds.
- **Non-Goals:** Multi-tab settings windows, contact management tables, or developer diagnostic menus.
- **Anti-Goals:** No emojis (`📋`), no `NSAlert` or AppleScript `display dialog` / `display notification` popups, no visible rectangular frame behind the owl, and no cluttered dropdown menus.

## 3. Constraints

- Must run on macOS Apple Silicon (`arm64`) compiled with `/usr/bin/swiftc` (Swift 6 + AppKit + SwiftUI) with zero third-party Swift package downloads required.
- Must reuse the existing 50-test Python core engine (`src/clipagent/`) without duplicating routing, privacy (`Gatekeeper`), or integration logic.

## 4. Approaches Considered

1. **Native SwiftUI Glass Capsule + Animated 3D Owl Frames/GIF over Local Socket IPC (Chosen):** Delivers real macOS desktop vibrancy blur, `120Hz` spring morphing, soft Pixar/plush 3D owl visuals, custom `.gif` override, and low memory usage.
2. **SwiftUI Capsule + Real-Time `SceneKit` Procedural 3D Mesh:** Rejected because procedural primitives look geometric/robotic without a sculpted `.usdz` asset and cannot play custom `.gif` files.
3. **Transparent Electron / Webview Overlay:** Rejected because macOS webviews cannot blur the real desktop behind a transparent window and add ~200 MB RAM overhead.

## 5. Decisions & Builder Calls

- **Decided with User:** Floating ChatGPT-style 2-icon dark glass capsule (`compose` | `waveform`), animated 3D owl companion hovering above it like a transparent GIF, zero legacy menu clutter.
- **Builder Calls (Defaults You Can Override):**
  - Default screen placement: bottom-right above the Dock (`28 pt` inset), draggable anywhere with position saved in `~/.clipagent/ui_state.json`.
  - Global shortcut `⌥Space` toggles the inline clipboard prompt bar alongside clicking `✎`.
  - Minimal right-click context menu on the capsule with only **3 items**: `Undo Last Action`, `Show / Hide Owl`, and `Quit ClipAgent`.
  - Bidirectional Unix domain socket (`~/.clipagent/companion.sock`) connects `ClipAgent.app` and `bin/clipagent watch --double-copy` so state changes and approvals happen in `<10ms`.
