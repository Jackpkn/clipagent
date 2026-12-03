"use client";

import { useState } from "react";
import {
  Brain,
  Check,
  Crop,
  FileSearch,
  FileText,
  Globe,
  Link2,
  Mail,
  Mic,
  MousePointer2,
  Paperclip,
  Terminal,
} from "lucide-react";
import { FeatureStage } from "@/components/shared/feature-stage";
import { DEMO_VIDEOS, VOICE_ACTION_CHIPS } from "@/data/tori";
import { cn } from "@/lib/utils";

const POINT_CASES = [
  {
    id: "profile",
    label: "Hover on a Name",
    app: "Chrome · X",
    pointed: "Alex Rivera — Founder",
    ask: "“Find his LinkedIn and draft an intro”",
    steps: ["Read what you pointed at", "Pulled your saved bio from memory"],
    reply:
      "Found linkedin.com/in/alexrivera and opened a ready-to-send Gmail draft in your voice.",
  },
  {
    id: "chart",
    label: "Hover on a Chart",
    app: "Safari · Market Dashboard",
    pointed: "Gold futures down 3.8% today",
    ask: "“Why did this drop today?”",
    steps: ["Saw the chart under your cursor", "Checked live market news"],
    reply:
      "Gold slipped 3.8% after stronger jobs data pushed bond yields up and cooled rate-cut bets.",
  },
] as const;

const COPY_CASES = [
  {
    id: "pdf",
    label: "Copy PDF (⌘C)",
    icon: FileText,
    source: "Q4_Strategy_Deck.pdf · 14 pages",
    ask: "“Give me the 3 takeaways”",
    output:
      "1. Onboarding time dropped by half. 2. Mobile signups led Q4 growth. 3. Two launch blockers remain for Friday.",
    foot: "Read directly on your Mac — nothing uploaded until you ask.",
  },
  {
    id: "link",
    label: "Copy Link (⌘C)",
    icon: Link2,
    source: "Article link copied from Slack",
    ask: "“TL;DR this in 2 lines”",
    output:
      "The release cuts startup latency in half and adds offline local models with a single toggle in Settings.",
    foot: "Reads the page cleanly without opening another browser tab.",
  },
  {
    id: "snip",
    label: "Snip Screen (⌥⇧Space)",
    icon: Crop,
    source: "Selected region on screen",
    ask: "“Explain what looks off here”",
    output:
      "Checkout conversion dipped right after the pricing modal changed on Tuesday — mobile spacing hides the continue button.",
    foot: "Drag over anything on screen without touching your clipboard.",
  },
] as const;

const ACTION_MODES = [
  {
    id: "email",
    label: "Email + Attach",
    badge: "Gmail + Finder",
    prompt: "“Email Maya the launch notes and attach the deck”",
    detailTitle: "Draft opened · Attachment found",
    detailBody:
      "Located Launch_Deck.pdf on your Mac, revealed it in Finder, and pre-filled Gmail to maya@company.com.",
    icon: Mail,
  },
  {
    id: "dictate",
    label: "Dictate Anywhere",
    badge: "Hold Fn + Shift",
    prompt: "Speak naturally into Slack, Mail, Docs, or VS Code",
    detailTitle: "Typed straight into your active app",
    detailBody:
      "Shipped the new release today — everything is tested and ready whenever you want to review it.",
    icon: Mic,
  },
  {
    id: "files",
    label: "Files, Notes & Messages",
    badge: "Create & Edit",
    prompt: "“Save a launch checklist to Notes and text Mom I'm on my way”",
    detailTitle: "Done in the right apps",
    detailBody:
      "Created your note in Apple Notes, opened a Messages draft for review, and logged 1-click Undo.",
    icon: FileText,
  },
  {
    id: "shell",
    label: "Safe Commands",
    badge: "1-Click Approval",
    prompt: "“Find what's blocking port 3000 and stop it”",
    detailTitle: "Checks first · Asks before acting",
    detailBody:
      "Found a leftover dev server on port 3000. Paused with Allow / Cancel before stopping it.",
    icon: Terminal,
  },
] as const;

const MEMORY_CASES = [
  {
    id: "file",
    label: "“Find last year's tax PDF”",
    icon: FileSearch,
    source: "Instant Mac Search",
    resultTitle: "2025_Tax_Return_Signed.pdf",
    resultMeta: "Documents / Finance · 1.4 MB",
    note: "Finds files across Documents, Downloads, and Desktop in milliseconds — private folders stay untouched.",
  },
  {
    id: "browse",
    label: "“What was I reading earlier?”",
    icon: Globe,
    source: "Chrome History · Privacy-Filtered",
    resultTitle: "3 pages from the last few hours",
    resultMeta: "Andi Docs · GitHub · Market News",
    note: "Banking, email, and login pages are filtered out automatically before anything is read.",
  },
  {
    id: "learn",
    label: "“Remember I prefer short answers”",
    icon: Brain,
    source: "Learned Rule · Saved Locally",
    resultTitle: "Remembered permanently on your Mac",
    resultMeta: "Applied automatically on every future turn",
    note: "Tell Tori once and it adapts — fast recall without slowing down your chat.",
  },
] as const;

export function FeatureStories() {
  const [pointIdx, setPointIdx] = useState(0);
  const [copyIdx, setCopyIdx] = useState(0);
  const [actionId, setActionId] = useState<(typeof ACTION_MODES)[number]["id"]>("email");
  const [shellState, setShellState] = useState<"pending" | "allowed">("pending");
  const [memoryIdx, setMemoryIdx] = useState(0);

  const activePoint = POINT_CASES[pointIdx] ?? POINT_CASES[0]!;
  const activeCopy = COPY_CASES[copyIdx] ?? COPY_CASES[0]!;
  const activeAction = ACTION_MODES.find((a) => a.id === actionId) ?? ACTION_MODES[0]!;
  const activeMemory = MEMORY_CASES[memoryIdx] ?? MEMORY_CASES[0]!;
  const CopyIcon = activeCopy.icon;
  const ActionIcon = activeAction.icon;
  const MemoryIcon = activeMemory.icon;

  return (
    <div className="divide-y divide-hairline">
      {/* 1. Point Anywhere — Cursor is Context */}
      <section id="point" className="scroll-mt-24 bg-canvas px-5 py-24 sm:px-8 sm:py-28">
        <div className="mx-auto max-w-5xl space-y-9 text-center">
          <div className="mx-auto max-w-xl space-y-3">
            <h2 className="text-4xl font-semibold tracking-[-0.04em] text-ink sm:text-5xl">
              Point anywhere on your screen.
            </h2>
            <p className="text-base text-ink-secondary sm:text-lg">
              Your cursor is the context. Just point and ask — no explaining.
            </p>
          </div>

          <div className="flex justify-center gap-2">
            {POINT_CASES.map((item, idx) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setPointIdx(idx)}
                className={cn(
                  "rounded-full border px-4 py-1.5 text-xs font-medium transition-all cursor-pointer",
                  idx === pointIdx
                    ? "border-ink bg-ink text-white"
                    : "border-hairline bg-white text-ink-secondary hover:border-hairline-strong hover:text-ink"
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          <FeatureStage videoSrc={DEMO_VIDEOS.point} className="text-left">
            <div className="grid gap-6 p-6 sm:p-10 md:grid-cols-12 md:items-center">
              <div className="rounded-2xl border border-hairline bg-white p-5 shadow-sm md:col-span-6">
                <div className="flex items-center gap-1.5 border-b border-hairline pb-3">
                  <span className="h-2.5 w-2.5 rounded-full bg-black/15" />
                  <span className="h-2.5 w-2.5 rounded-full bg-black/15" />
                  <span className="h-2.5 w-2.5 rounded-full bg-black/15" />
                  <span className="ml-2 text-xs text-ink-muted">{activePoint.app}</span>
                </div>

                <div className="mt-5 rounded-xl border-2 border-dashed border-sapphire/45 bg-sapphire/[0.04] p-4">
                  <span className="inline-flex items-center gap-1 rounded-full bg-sapphire px-2.5 py-0.5 text-[10.5px] font-medium text-white">
                    <MousePointer2 className="size-3" />
                    Under cursor
                  </span>
                  <p className="mt-2.5 text-sm font-semibold text-ink">
                    {activePoint.pointed}
                  </p>
                </div>
              </div>

              <div className="rounded-2xl border border-blue-200/70 bg-gradient-to-br from-blue-50/90 via-white to-sky-50/80 p-5 text-ink shadow-sm md:col-span-6">
                <div className="text-xs font-semibold text-blue-700">
                  Hold Fn · Point &amp; Ask
                </div>
                <p className="mt-2 text-base font-semibold text-ink">
                  {activePoint.ask}
                </p>
                <div className="mt-3.5 space-y-1.5">
                  {activePoint.steps.map((s) => (
                    <div
                      key={s}
                      className="flex items-center gap-2 text-xs font-medium text-emerald-700"
                    >
                      <Check className="size-3.5 shrink-0" />
                      <span>{s}</span>
                    </div>
                  ))}
                </div>
                <div className="mt-4 rounded-xl border border-black/[0.06] bg-white p-3.5 text-xs leading-relaxed text-ink-secondary shadow-2xs">
                  {activePoint.reply}
                </div>
              </div>
            </div>
          </FeatureStage>
        </div>
      </section>

      {/* 2. Copy Anything or Snip Any Screen */}
      <section id="copy" className="scroll-mt-24 bg-lifted px-5 py-24 sm:px-8 sm:py-28">
        <div className="mx-auto max-w-5xl space-y-9 text-center">
          <div className="mx-auto max-w-xl space-y-3">
            <h2 className="text-4xl font-semibold tracking-[-0.04em] text-ink sm:text-5xl">
              Copy anything. Snip any screen.
            </h2>
            <p className="text-base text-ink-secondary sm:text-lg">
              Copy a PDF, link, or code — or snip any chart. Tori floats right
              over your screen so you never switch windows.
            </p>
          </div>

          <div className="flex flex-wrap justify-center gap-2">
            {COPY_CASES.map((item, idx) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setCopyIdx(idx)}
                className={cn(
                  "rounded-full border px-4 py-1.5 text-xs font-medium transition-all cursor-pointer",
                  idx === copyIdx
                    ? "border-ink bg-ink text-white"
                    : "border-hairline bg-white text-ink-secondary hover:border-hairline-strong hover:text-ink"
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          <FeatureStage videoSrc={DEMO_VIDEOS.copy} className="bg-white text-left">
            <div className="p-6 sm:p-10">
              <div className="mx-auto max-w-2xl rounded-2xl border border-hairline bg-lifted/60 p-6">
                <div className="flex items-center justify-between gap-3">
                  <span className="inline-flex items-center gap-2 text-xs font-semibold text-ink">
                    <CopyIcon className="size-4 text-sapphire" />
                    <span>{activeCopy.source}</span>
                  </span>
                  <span className="rounded-full bg-white px-2.5 py-0.5 text-[11px] text-ink-muted shadow-2xs">
                    Instant
                  </span>
                </div>
                <p className="mt-4 text-base font-medium text-ink">
                  {activeCopy.ask}
                </p>
                <div className="mt-3 rounded-xl border border-hairline bg-white p-4 text-sm leading-relaxed text-ink-secondary shadow-2xs">
                  {activeCopy.output}
                </div>
                <p className="mt-3 text-xs text-ink-muted">{activeCopy.foot}</p>
              </div>
            </div>
          </FeatureStage>
        </div>
      </section>

      {/* 3. Voice-to-Action, Email & Dictation */}
      <section id="voice" className="scroll-mt-24 bg-canvas px-5 py-24 sm:px-8 sm:py-28">
        <div className="mx-auto max-w-5xl space-y-9 text-center">
          <div className="mx-auto max-w-xl space-y-3">
            <h2 className="text-4xl font-semibold tracking-[-0.04em] text-ink sm:text-5xl">
              Say it once. Done in the right app.
            </h2>
            <p className="text-base text-ink-secondary sm:text-lg">
              Hold{" "}
              <kbd className="rounded-md border border-hairline-strong bg-lifted px-1.5 py-0.5 font-mono text-xs font-semibold text-ink">
                Fn
              </kbd>{" "}
              to email, write files, or take notes — or{" "}
              <kbd className="rounded-md border border-hairline-strong bg-lifted px-1.5 py-0.5 font-mono text-xs font-semibold text-ink">
                Fn + Shift
              </kbd>{" "}
              to dictate anywhere.
            </p>
          </div>

          <div className="flex flex-wrap justify-center gap-2">
            {ACTION_MODES.map((m) => (
              <button
                key={m.id}
                type="button"
                onClick={() => {
                  setActionId(m.id);
                  setShellState("pending");
                }}
                className={cn(
                  "rounded-full border px-4 py-1.5 text-xs font-medium transition-all cursor-pointer",
                  m.id === actionId
                    ? "border-ink bg-ink text-white"
                    : "border-hairline bg-white text-ink-secondary hover:border-hairline-strong hover:text-ink"
                )}
              >
                {m.label}
              </button>
            ))}
          </div>

          <div className="relative overflow-hidden py-1 [mask-image:linear-gradient(to_right,transparent,black_10%,black_90%,transparent)]">
            <div className="tori-marquee gap-2.5">
              {[...VOICE_ACTION_CHIPS, ...VOICE_ACTION_CHIPS].map((chip, i) => (
                <span
                  key={`${chip}-${i}`}
                  className="shrink-0 rounded-full border border-hairline bg-lifted px-4 py-2 text-xs font-medium text-ink-secondary"
                >
                  {chip}
                </span>
              ))}
            </div>
          </div>

          <FeatureStage
            videoSrc={DEMO_VIDEOS.voice}
            shader="download-swirl"
            className="text-left"
          >
            <div className="flex min-h-[300px] items-center justify-center p-6 sm:p-12">
              <div className="w-full max-w-xl rounded-2xl border border-white/80 bg-white/94 p-6 text-ink shadow-[0_24px_64px_-16px_rgba(15,23,42,0.22)] backdrop-blur-2xl">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-2 text-xs font-semibold text-blue-700">
                    <ActionIcon className="size-3.5" />
                    <span>{activeAction.badge}</span>
                  </span>
                  {actionId === "email" ? (
                    <span className="inline-flex items-center gap-1 rounded-full bg-lifted px-2.5 py-0.5 text-[11px] font-medium text-ink-secondary">
                      <Paperclip className="size-3" />
                      Launch_Deck.pdf
                    </span>
                  ) : null}
                </div>

                <p className="mt-3 text-lg font-semibold text-ink">
                  {activeAction.prompt}
                </p>

                <div className="mt-4 rounded-xl border border-black/[0.06] bg-lifted/85 p-4">
                  <div className="text-xs font-semibold text-emerald-700">
                    {activeAction.detailTitle}
                  </div>
                  <p className="mt-1.5 text-sm leading-relaxed text-ink-secondary">
                    {activeAction.detailBody}
                  </p>

                  {actionId === "shell" ? (
                    <div className="mt-3.5 flex items-center gap-2">
                      {shellState === "pending" ? (
                        <>
                          <button
                            type="button"
                            onClick={() => setShellState("allowed")}
                            className="rounded-full bg-ink px-3.5 py-1 text-xs font-semibold text-white transition-transform hover:scale-105 cursor-pointer"
                          >
                            Allow
                          </button>
                          <span className="rounded-full border border-hairline bg-white px-3.5 py-1 text-xs text-ink-secondary">
                            Cancel
                          </span>
                        </>
                      ) : (
                        <span className="inline-flex items-center gap-1.5 text-xs font-medium text-emerald-700">
                          <Check className="size-3.5" />
                          Port 3000 is free now.
                        </span>
                      )}
                    </div>
                  ) : null}
                </div>
              </div>
            </div>
          </FeatureStage>
        </div>
      </section>

      {/* 4. Spotlight Files + Persistent Memory */}
      <section id="memory" className="scroll-mt-24 bg-lifted px-5 py-24 sm:px-8 sm:py-28">
        <div className="mx-auto max-w-5xl space-y-9 text-center">
          <div className="mx-auto max-w-xl space-y-3">
            <h2 className="text-4xl font-semibold tracking-[-0.04em] text-ink sm:text-5xl">
              Stop looking for that file, chat, or tab.
            </h2>
            <p className="text-base text-ink-secondary sm:text-lg">
              Ask once. Tori pulls up local files, remembers past chats and
              browsing, and learns your preferences.
            </p>
          </div>

          <div className="flex flex-wrap justify-center gap-2">
            {MEMORY_CASES.map((item, idx) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setMemoryIdx(idx)}
                className={cn(
                  "rounded-full border px-4 py-1.5 text-xs font-medium transition-all cursor-pointer",
                  idx === memoryIdx
                    ? "border-ink bg-ink text-white"
                    : "border-hairline bg-white text-ink-secondary hover:border-hairline-strong hover:text-ink"
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          <FeatureStage videoSrc={DEMO_VIDEOS.memory} className="bg-white text-left">
            <div className="p-6 sm:p-10">
              <div className="mx-auto max-w-2xl rounded-2xl border border-hairline bg-lifted/60 p-6">
                <span className="inline-flex items-center gap-2 text-xs font-semibold text-sapphire">
                  <MemoryIcon className="size-4" />
                  <span>{activeMemory.source}</span>
                </span>
                <h3 className="mt-3 text-xl font-semibold tracking-tight text-ink">
                  {activeMemory.resultTitle}
                </h3>
                <p className="mt-1 text-xs text-ink-muted">
                  {activeMemory.resultMeta}
                </p>
                <p className="mt-4 border-t border-hairline pt-4 text-sm leading-relaxed text-ink-secondary">
                  {activeMemory.note}
                </p>
              </div>
            </div>
          </FeatureStage>
        </div>
      </section>
    </div>
  );
}
