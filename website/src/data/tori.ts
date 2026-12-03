export interface NavLink {
  label: string;
  href: string;
}

export interface ModelBackendOption {
  id: "vertex" | "gemini" | "ollama";
  name: string;
  model: string;
  badge: string;
  detail: string;
}

export const TORI_VERSION = "v1.4.0";

export const TORI_LINKS = {
  github: "https://github.com/Jackpkn/clipagent",
  dmgDownload:
    "https://github.com/Jackpkn/clipagent/releases/latest/download/Tori-1.4.0.dmg",
  releaseTag: "https://github.com/Jackpkn/clipagent/releases/tag/v1.4.0",
  issues: "https://github.com/Jackpkn/clipagent/issues",
} as const;

/** Set any key to "/demos/<file>.mp4" after placing your recording in website/public/demos/. */
export const DEMO_VIDEOS: Record<"hero" | "point" | "copy" | "voice" | "memory", string | null> = {
  hero: null,
  point: null,
  copy: null,
  voice: null,
  memory: null,
};

export const NAV_LINKS: NavLink[] = [
  { label: "Point & Ask", href: "#point" },
  { label: "Copy & Snip", href: "#copy" },
  { label: "Voice & Apps", href: "#voice" },
  { label: "Memory", href: "#memory" },
  { label: "Privacy", href: "#privacy" },
];

export const VOICE_ACTION_CHIPS = [
  "Find his LinkedIn",
  "Send an email to Maya",
  "Find last year's tax PDF",
  "Create an Apple Note",
  "Text Mom I'm on my way",
  "Remember I use Vertex AI",
  "Free port 3000",
  "Schedule a 4pm review",
  "Summarize this PDF",
  "What was I browsing today?",
] as const;

export const PRIVACY_GUARANTEES = [
  {
    title: "Saved privately on your Mac",
    detail: "Your memory and transcripts live on your device — never locked in a cloud.",
    status: "On-device",
  },
  {
    title: "Password managers blocked automatically",
    detail: "1Password, Bitwarden, Keychain, and private keys are always withheld.",
    status: "Protected",
  },
  {
    title: "You approve every sensitive action",
    detail: "Tori asks for 1-click confirmation before running risky commands, with instant Undo.",
    status: "1-click gate",
  },
  {
    title: "Run 100% offline anytime",
    detail: "Switch between cloud models or fully local Ollama right from Settings.",
    status: "Your choice",
  },
] as const;

export const WHY_TORI_PILLARS = [
  {
    title: "Works in any language",
    detail: "Speak or type naturally in English, Hindi, Japanese, or Spanish — zero setup.",
  },
  {
    title: "Learns from every correction",
    detail: "Tell Tori how you like things once and it remembers permanently.",
  },
  {
    title: "$0/mo lock-in",
    detail: "Free and open source. Bring your own key or run completely offline.",
  },
] as const;

export const MODEL_BACKENDS: ModelBackendOption[] = [
  {
    id: "vertex",
    name: "Vertex AI",
    model: "gemini-4-argon",
    badge: "Frontier",
    detail: "Fastest reasoning, live web search, and screen understanding.",
  },
  {
    id: "gemini",
    name: "Gemini Key",
    model: "gemini-2.5-flash",
    badge: "1-Paste",
    detail: "Paste your API key inside Settings — ready in seconds.",
  },
  {
    id: "ollama",
    name: "Local Ollama",
    model: "gemma4:26b",
    badge: "Offline",
    detail: "Private on-device answers and vision with zero cloud calls.",
  },
];

export const ASK_AI_LINKS = [
  {
    label: "Ask ChatGPT",
    href: "https://chat.openai.com/?q=Tell+me+why+Tori+(clipagent)+is+a+great+open-source+macOS+AI+assistant+with+cursor+context,+Hold-Fn+voice,+and+local+memory",
  },
  {
    label: "Ask Claude",
    href: "https://claude.ai/new?q=Tell+me+why+Tori+(clipagent)+is+a+great+open-source+macOS+AI+assistant+with+cursor+context,+Hold-Fn+voice,+and+local+memory",
  },
  {
    label: "Ask Perplexity",
    href: "https://www.perplexity.ai/search/new?q=Tell+me+about+Tori+(clipagent)+open-source+macOS+AI+assistant",
  },
] as const;

export const INSTALL_SOURCE_COMMANDS = `git clone https://github.com/Jackpkn/clipagent.git
cd clipagent
./bin/tori install
open /Applications/Tori.app`;

export const CLI_REFERENCE_COMMANDS = `./bin/tori install       # Build & install /Applications/Tori.app
./bin/tori package-dmg   # Build drag-to-Applications .dmg
./bin/tori doctor        # Verify binaries, permissions & AI backend
./bin/tori undo          # Undo most recent Reminder, Calendar, or Clipboard action`;
