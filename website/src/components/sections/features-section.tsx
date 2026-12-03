"use client";

import { useState } from "react";
import {
  CheckCircle2,
  Cpu,
  Keyboard,
  ShieldAlert,
  ShieldCheck,
  Terminal,
} from "lucide-react";
import {
  DESKTOP_TRIGGERS,
  GATEKEEPER_RULES,
  MODEL_BACKENDS,
  PERMISSION_PILLS,
  SHELL_TIERS,
  type ModelBackendOption,
} from "@/data/tori";
import { cn } from "@/lib/utils";

export function FeaturesSection() {
  const [selectedTriggerIdx, setSelectedTriggerIdx] = useState(0);
  const [selectedBackendId, setSelectedBackendId] =
    useState<ModelBackendOption["id"]>("vertex");

  const activeTrigger =
    DESKTOP_TRIGGERS[selectedTriggerIdx] ?? DESKTOP_TRIGGERS[0]!;
  const activeBackend =
    MODEL_BACKENDS.find((b) => b.id === selectedBackendId) ??
    MODEL_BACKENDS[0]!;

  return (
    <section
      id="features"
      className="scroll-mt-16 border-b border-hairline bg-canvas py-24 sm:py-28"
    >
      <div className="mx-auto max-w-6xl space-y-12 px-5 sm:px-8">
        <div className="max-w-2xl space-y-2.5">
          <h2 className="text-3xl font-semibold tracking-[-0.035em] text-ink sm:text-4xl">
            Voice-to-action that remembers your world — privately.
          </h2>
          <p className="text-sm leading-relaxed text-ink-muted sm:text-[15px]">
            Point at anything on screen, dictate into any app, find local files
            instantly, and learn from every correction — while keeping passwords,
            transcripts, and local models strictly on your Mac.
          </p>
        </div>

        {/* Strictly symmetrical 2x2 grid with uniform card widths and 232px interactive stages */}
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
          {/* Card 1: Desktop Triggers */}
          <div className="flex h-full min-w-0 flex-col justify-between gap-5 rounded-2xl border border-hairline bg-card/85 p-6">
            <div className="space-y-1.5">
              <div className="inline-flex items-center gap-2 font-mono text-[11px] text-sapphire">
                <Keyboard className="size-3.5" aria-hidden="true" />
                <span>Point &amp; Speak</span>
              </div>
              <h3 className="text-lg font-semibold tracking-tight text-ink">
                No explaining — point, hold Fn, and go
              </h3>
              <p className="text-sm leading-relaxed text-ink-muted">
                Hold Fn to speak with live cursor context, hold Fn+Shift to
                dictate directly into any app, or summon Tori with ⌥Space to
                search files, Chrome history, and past conversations.
              </p>
            </div>

            <div className="flex h-[232px] w-full shrink-0 flex-col justify-between rounded-xl border border-hairline bg-canvas/90 p-4">
              <div className="grid grid-cols-2 gap-2">
                {DESKTOP_TRIGGERS.map((item, idx) => {
                  const selected = idx === selectedTriggerIdx;
                  return (
                    <button
                      key={item.shortcut}
                      type="button"
                      onClick={() => setSelectedTriggerIdx(idx)}
                      className={cn(
                        "rounded-xl border px-3 py-2.5 text-left transition-colors cursor-pointer",
                        selected
                          ? "border-sapphire/65 bg-sapphire/14 text-ink"
                          : "border-hairline bg-card/70 text-ink-muted hover:border-hairline-strong hover:text-ink-secondary"
                      )}
                    >
                      <div className="font-mono text-xs font-semibold text-amber-beak">
                        {item.shortcut}
                      </div>
                      <div className="mt-0.5 truncate text-xs font-medium text-ink">
                        {item.title}
                      </div>
                    </button>
                  );
                })}
              </div>

              <div className="rounded-lg border border-hairline bg-card/75 px-3.5 py-2.5 text-xs leading-relaxed text-ink-secondary">
                {activeTrigger.detail}
              </div>
            </div>

            <div className="flex items-center justify-between border-t border-hairline pt-3 font-mono text-[11px] text-ink-muted">
              <span>NSStatusBar · Floating NSPanel</span>
              <span className="text-ink-secondary">Non-stealing focus</span>
            </div>
          </div>

          {/* Card 2: Gatekeeper & Privacy */}
          <div className="flex h-full min-w-0 flex-col justify-between gap-5 rounded-2xl border border-hairline bg-card/85 p-6">
            <div className="space-y-1.5">
              <div className="inline-flex items-center gap-2 font-mono text-[11px] text-safe">
                <ShieldCheck className="size-3.5" aria-hidden="true" />
                <span>Privacy First</span>
              </div>
              <h3 className="text-lg font-semibold tracking-tight text-ink">
                What you say and remember stays yours
              </h3>
              <p className="text-sm leading-relaxed text-ink-muted">
                Memories and transcripts stay in a local owner-only database on
                your Mac, password managers are blocked automatically, and you
                decide whether anything ever leaves your device.
              </p>
            </div>

            <div className="flex h-[232px] w-full shrink-0 flex-col justify-center rounded-xl border border-hairline bg-canvas/90 px-4">
              <ul className="divide-y divide-hairline">
                {GATEKEEPER_RULES.map((rule) => (
                  <li
                    key={rule.label}
                    className="flex items-center justify-between gap-3 py-3 text-xs"
                  >
                    <span className="text-ink-secondary">{rule.label}</span>
                    <span className="shrink-0 rounded-full border border-safe/35 bg-safe/10 px-2.5 py-0.5 font-mono text-[10px] font-medium text-safe">
                      {rule.status}
                    </span>
                  </li>
                ))}
              </ul>
            </div>

            <div className="flex items-center justify-between border-t border-hairline pt-3 font-mono text-[11px] text-ink-muted">
              <span>~/.tori/settings.json muted apps</span>
              <span className="text-ink-secondary">4s SSRF-safe reader</span>
            </div>
          </div>

          {/* Card 3: Multi-Step Agentic Shell */}
          <div className="flex h-full min-w-0 flex-col justify-between gap-5 rounded-2xl border border-hairline bg-card/85 p-6">
            <div className="space-y-1.5">
              <div className="inline-flex items-center gap-2 font-mono text-[11px] text-amber-beak">
                <Terminal className="size-3.5" aria-hidden="true" />
                <span>Files, Apps &amp; Safe Actions</span>
              </div>
              <h3 className="text-lg font-semibold tracking-tight text-ink">
                Finds files, acts across apps, verifies every step
              </h3>
              <p className="text-sm leading-relaxed text-ink-muted">
                Locate PDFs via Spotlight, edit files, draft Gmail, Notes,
                Messages, Reminders, or run shell checks — pausing for 1-click
                approval before any risky action.
              </p>
            </div>

            <div className="flex h-[232px] w-full shrink-0 flex-col justify-center gap-2.5 rounded-xl border border-hairline bg-canvas/90 p-4">
              {SHELL_TIERS.map((tier) => (
                <div
                  key={tier.tier}
                  className="rounded-lg border border-hairline bg-card/80 px-3.5 py-2"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span
                      className={cn(
                        "inline-flex items-center gap-1.5 font-mono text-[11px] font-semibold",
                        tier.tone === "safe" && "text-safe",
                        tier.tone === "amber" && "text-amber-beak",
                        tier.tone === "danger" && "text-rose-400"
                      )}
                    >
                      {tier.tone === "danger" ? (
                        <ShieldAlert className="size-3" aria-hidden="true" />
                      ) : (
                        <CheckCircle2 className="size-3" aria-hidden="true" />
                      )}
                      <span>{tier.tier}</span>
                    </span>
                  </div>
                  <div className="mt-0.5 truncate font-mono text-[10.5px] text-ink-muted">
                    {tier.commands}
                  </div>
                </div>
              ))}
            </div>

            <div className="flex items-center justify-between border-t border-hairline pt-3 font-mono text-[11px] text-ink-muted">
              <span>~/.tori/audit.jsonl</span>
              <span className="text-ink-secondary">Instant Undo</span>
            </div>
          </div>

          {/* Card 4: In-App Model Setup & Permissions */}
          <div className="flex h-full min-w-0 flex-col justify-between gap-5 rounded-2xl border border-hairline bg-card/85 p-6">
            <div className="space-y-1.5">
              <div className="inline-flex items-center gap-2 font-mono text-[11px] text-sapphire">
                <Cpu className="size-3.5" aria-hidden="true" />
                <span>In-App AI Setup (⌘,)</span>
              </div>
              <h3 className="text-lg font-semibold tracking-tight text-ink">
                Switch cloud or local models without Terminal
              </h3>
              <p className="text-sm leading-relaxed text-ink-muted">
                Pick Vertex AI, paste a Gemini API key, or stream local Ollama
                models directly inside Settings. Live permission pills open the
                exact macOS Privacy panes in one click.
              </p>
            </div>

            <div className="flex h-[232px] w-full shrink-0 flex-col justify-between rounded-xl border border-hairline bg-canvas/90 p-4">
              <div className="grid grid-cols-3 gap-1.5 rounded-lg border border-hairline bg-card p-1">
                {MODEL_BACKENDS.map((backend) => {
                  const selected = backend.id === activeBackend.id;
                  return (
                    <button
                      key={backend.id}
                      type="button"
                      onClick={() => setSelectedBackendId(backend.id)}
                      className={cn(
                        "rounded-md px-2 py-1.5 font-mono text-[11px] font-medium transition-colors cursor-pointer",
                        selected
                          ? "bg-sapphire text-white"
                          : "text-ink-muted hover:text-ink-secondary"
                      )}
                    >
                      {backend.name}
                    </button>
                  );
                })}
              </div>

              <div className="space-y-1.5 rounded-lg border border-hairline bg-card/75 px-3.5 py-3">
                <div className="flex items-center justify-between gap-2 font-mono text-xs">
                  <span className="font-semibold text-ink">
                    {activeBackend.model}
                  </span>
                  <span className="text-amber-beak">
                    {activeBackend.latency}
                  </span>
                </div>
                <p className="text-xs leading-relaxed text-ink-muted">
                  {activeBackend.detail}
                </p>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-mono text-[10.5px] text-ink-muted">
                  macOS Permissions
                </span>
                <div className="flex items-center gap-1.5">
                  {PERMISSION_PILLS.map((perm) => (
                    <span
                      key={perm.name}
                      className="inline-flex items-center gap-1 rounded-full border border-safe/35 bg-safe/10 px-2.5 py-0.5 font-mono text-[10px] text-safe"
                    >
                      <span className="h-1.5 w-1.5 rounded-full bg-safe" />
                      <span>{perm.name}</span>
                    </span>
                  ))}
                </div>
              </div>
            </div>

            <div className="flex items-center justify-between border-t border-hairline pt-3 font-mono text-[11px] text-ink-muted">
              <span>Live hot-swap · No restart</span>
              <span className="text-ink-secondary">In-app update check</span>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
