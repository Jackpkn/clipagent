import type { ToriShaderVariant } from "@/components/shaders/tori-shader-stage";

export interface NavLink {
  label: string;
  href: string;
}

export interface HeroShaderPreset {
  id: Extract<ToriShaderVariant, "midnight-swirl">;
  label: string;
  swatch: string;
}

export interface PlaygroundScenario {
  id: "pdf" | "snip" | "shell" | "gmail";
  triggerBadge: string;
  label: string;
  contextChip: string;
  prompt: string;
  streamedTitle: string;
  streamedLines: string[];
  table?: {
    headers: [string, string, string];
    rows: Array<[string, string, string]>;
  };
  codeBlock?: {
    lang: string;
    code: string;
  };
  shellApproval?: {
    readOnlyStep: string;
    readOnlyOutput: string;
    approvalCommand: string;
    approvedResult: string;
  };
  gmailDraft?: {
    to: string;
    subject: string;
    attachment: string;
    body: string;
  };
}

export interface ModelBackendOption {
  id: "vertex" | "gemini" | "ollama";
  name: string;
  model: string;
  badge: string;
  detail: string;
  latency: string;
}

export const TORI_LINKS = {
  github: "https://github.com/Jackpkn/clipagent",
  dmgDownload:
    "https://github.com/Jackpkn/clipagent/releases/latest/download/Tori-1.4.0.dmg",
  releaseTag: "https://github.com/Jackpkn/clipagent/releases/tag/v1.4.0",
  readme: "https://github.com/Jackpkn/clipagent#readme",
  issues: "https://github.com/Jackpkn/clipagent/issues",
} as const;

export const TORI_VERSION = "v1.4.0";

export const NAV_LINKS: NavLink[] = [
  { label: "Playground", href: "#playground" },
  { label: "Features", href: "#features" },
  { label: "Download", href: "#download" },
];

export const HERO_SHADERS: HeroShaderPreset[] = [
  { id: "midnight-swirl", label: "Midnight Swirl", swatch: "#818cf8" },
  // Commented-out alternative presets:
  // { id: "twilight-rays", label: "Twilight Rays", swatch: "#4f86f7" },
  // { id: "neural-night", label: "Neural Night", swatch: "#f6efe4" },
  // { id: "moonlit-grain", label: "Moonlit Grain", swatch: "#f5b841" },
];

export const PLAYGROUND_SCENARIOS: PlaygroundScenario[] = [
  {
    id: "pdf",
    triggerBadge: "Finder ⌘C",
    label: "Summarize PDF",
    contextChip: "PDFKit · Q4_Architecture.pdf (14 pages)",
    prompt: "Summarize the key latency wins and open risks in this PDF",
    streamedTitle: "Q4 Architecture Review Summary",
    streamedLines: [
      "Streaming SSE reduced perceived answer latency by 68% while moving document parsing onto Apple PDFKit locally.",
      "Two remaining rollout items require macOS permission onboarding and local Ollama streaming parity.",
    ],
    table: {
      headers: ["Subsystem", "Change", "Impact"],
      rows: [
        ["SSE Reader", "Word-by-word token stream", "~300ms TTFT"],
        ["PDF Reader", "On-device Apple PDFKit", "0 cloud upload"],
        ["Gatekeeper", "Secret & password filter", "Auto-withheld"],
      ],
    },
  },
  {
    id: "snip",
    triggerBadge: "⌥⇧Space",
    label: "Snip Screen Error",
    contextChip: "Screen Snip · Xcode Console (840×260)",
    prompt: "Why is this SwiftUI panel stealing focus from my editor?",
    streamedTitle: "Fix Non-Activating NSPanel Focus",
    streamedLines: [
      "Your floating window omits .nonactivatingPanel in styleMask, causing AppKit to activate the companion app on click.",
      "Add .nonactivatingPanel and override canBecomeKey only while the prompt capsule is actively open.",
    ],
    codeBlock: {
      lang: "swift",
      code: `styleMask: [.borderless, .nonactivatingPanel]
override var canBecomeKey: Bool { isPromptOpen }`,
    },
  },
  {
    id: "shell",
    triggerBadge: "Agentic Shell",
    label: "Free Port 3000",
    contextChip: "Safe Read-Only Probe + 1-Click Approval",
    prompt: "Find what is holding port 3000 and stop it",
    streamedTitle: "Port 3000 Diagnostic",
    streamedLines: [
      "Ran read-only lsof check automatically and found a stale Next.js dev worker (PID 48210) bound to :3000.",
      "Stopping a process is a mutating action, so Tori pauses for your 1-click confirmation below.",
    ],
    shellApproval: {
      readOnlyStep: "lsof -nP -iTCP:3000 -sTCP:LISTEN",
      readOnlyOutput: "node  48210  pawankumar  24u  IPv6  *:3000 (LISTEN)",
      approvalCommand: "kill -15 48210",
      approvedResult: "Process 48210 terminated cleanly. Port 3000 is now free.",
    },
  },
  {
    id: "gmail",
    triggerBadge: "Semantic Gmail",
    label: "Draft Email + File",
    contextChip: "Matched ~/Documents/Tori_Release_Deck.pdf",
    prompt: "Email alex@acme.dev the v1.4.0 notes and attach the release deck",
    streamedTitle: "Gmail Draft Ready & Attachment Revealed",
    streamedLines: [
      "Located Tori_Release_Deck.pdf in ~/Documents, revealed it in Finder (open -R), and prepared a pre-filled Gmail compose draft.",
    ],
    gmailDraft: {
      to: "alex@acme.dev",
      subject: "Tori v1.4.0 Release Notes & Deck",
      attachment: "~/Documents/Tori_Release_Deck.pdf",
      body: "Hi Alex, sharing the v1.4.0 deck with the new Finder PDF reader, permissions health check, and live Ollama streaming.",
    },
  },
];

export const DESKTOP_TRIGGERS = [
  {
    shortcut: "⌥Space",
    title: "Ask Tori + Voice",
    detail: "Opens the frosted prompt capsule with instant focus and Apple Speech dictation.",
  },
  {
    shortcut: "⌥⇧Space",
    title: "Snip Screen Region",
    detail: "Drag a crosshair over any chart, UI, or error without touching your clipboard.",
  },
  {
    shortcut: "⌘C",
    title: "Copy File, Text, or URL",
    detail: "Reads Finder PDFs via PDFKit or strips readable text from copied links safely.",
  },
  {
    shortcut: "Menu Bar",
    title: "Hide / Pause Anytime",
    detail: "1-click hide owl for screen sharing, permissions health, and update checks.",
  },
] as const;

export const GATEKEEPER_RULES = [
  { label: "1Password, Bitwarden, Keychain & Passwords", status: "Blocked" as const },
  { label: ".env files, SSH keys & credential bundles", status: "Withheld" as const },
  { label: "Private IPs & localhost URL fetches (SSRF)", status: "Blocked" as const },
  { label: "Secrets stored in ~/.tori/.env (chmod 0600)", status: "Local only" as const },
] as const;

export const SHELL_TIERS = [
  {
    tier: "Auto-Run Read-Only",
    tone: "safe" as const,
    commands: "ls · find · mdfind · git status · ps · lsof · open -R",
    note: "Feeds stdout, stderr, and exit codes back so Tori verifies real output.",
  },
  {
    tier: "1-Click Approval Pill",
    tone: "amber" as const,
    commands: "rm · mv · kill · sudo · git push · brew / npm install",
    note: "Pauses inside the capsule with [Run] and [Cancel] buttons before executing.",
  },
  {
    tier: "Hard-Blocked",
    tone: "danger" as const,
    commands: "rm -rf / · mkfs · shutdown · disk wipe patterns",
    note: "Rejected unconditionally before any shell invocation occurs.",
  },
] as const;

export const MODEL_BACKENDS: ModelBackendOption[] = [
  {
    id: "vertex",
    name: "Vertex AI",
    model: "gemini-4-argon",
    badge: "Default",
    detail: "Multimodal frontier reasoning with Google Search grounding and SSE token streaming.",
    latency: "~300ms TTFT",
  },
  {
    id: "gemini",
    name: "Gemini API Key",
    model: "gemini-2.5-flash",
    badge: "1-Paste Setup",
    detail: "Paste GEMINI_API_KEY directly in-app (⌘,). Saved locally at 0600 and hot-swapped live.",
    latency: "Live SSE",
  },
  {
    id: "ollama",
    name: "Local Ollama",
    model: "gemma4:26b",
    badge: "100% Local",
    detail: "Full word-by-word streaming and multimodal vision running privately on your Mac.",
    latency: "Offline Ready",
  },
];

export const PERMISSION_PILLS = [
  { name: "Screen", pane: "Screen Recording" },
  { name: "Voice", pane: "Mic & Apple Speech" },
  { name: "Control", pane: "Accessibility" },
] as const;

export const INSTALL_SOURCE_COMMANDS = `git clone https://github.com/Jackpkn/clipagent.git
cd clipagent
./bin/tori install
open /Applications/Tori.app`;

export const CLI_REFERENCE_COMMANDS = `./bin/tori install       # Build & install /Applications/Tori.app + LaunchAgent
./bin/tori package-dmg   # Build drag-to-Applications dist/Tori-1.4.0.dmg
./bin/tori doctor        # Verify clipprobe, AI backend & Launch at Login
./bin/tori history       # Inspect recent actions in ~/.tori/audit.jsonl
./bin/tori undo          # Undo most recent Calendar, Reminder, or Clipboard action`;
