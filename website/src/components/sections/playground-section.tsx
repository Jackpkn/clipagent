"use client";

import { useEffect, useRef, useState } from "react";
import {
  Check,
  CornerDownLeft,
  FolderOpen,
  Mail,
  Mic,
  Paperclip,
  RotateCcw,
  Square,
  Terminal,
  X,
} from "lucide-react";
import { CopyButton } from "@/components/shared/copy-button";
import { OwlMascot, type OwlMood } from "@/components/shared/owl-mascot";
import {
  PLAYGROUND_SCENARIOS,
  type PlaygroundScenario,
} from "@/data/tori";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { cn } from "@/lib/utils";

type ShellDecision = "pending" | "approved" | "cancelled";

export function PlaygroundSection() {
  const reducedMotion = useReducedMotion();
  const [scenarioId, setScenarioId] =
    useState<PlaygroundScenario["id"]>("point");
  const [customInput, setCustomInput] = useState("");
  const [isStreaming, setIsStreaming] = useState(false);
  const [visibleChars, setVisibleChars] = useState(9999);
  const [shellDecision, setShellDecision] = useState<ShellDecision>("pending");
  const timerRef = useRef<number | null>(null);

  const scenario =
    PLAYGROUND_SCENARIOS.find((s) => s.id === scenarioId) ??
    PLAYGROUND_SCENARIOS[0]!;

  const fullText = scenario.streamedLines.join("\n\n");

  const stopStream = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    setIsStreaming(false);
  };

  const runScenario = (nextId: PlaygroundScenario["id"]) => {
    stopStream();
    setScenarioId(nextId);
    setShellDecision("pending");
    setCustomInput("");

    const next =
      PLAYGROUND_SCENARIOS.find((s) => s.id === nextId) ??
      PLAYGROUND_SCENARIOS[0]!;
    const total = next.streamedLines.join("\n\n").length;

    if (reducedMotion) {
      setVisibleChars(total);
      setIsStreaming(false);
      return;
    }

    setVisibleChars(12);
    setIsStreaming(true);

    timerRef.current = window.setInterval(() => {
      setVisibleChars((prev) => {
        if (prev + 9 >= total) {
          if (timerRef.current !== null) {
            window.clearInterval(timerRef.current);
            timerRef.current = null;
          }
          setIsStreaming(false);
          return total;
        }
        return prev + 9;
      });
    }, 28);
  };

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearInterval(timerRef.current);
      }
    };
  }, []);

  const owlMood: OwlMood = customInput.trim().length > 0
    ? "typing"
    : isStreaming
      ? "thinking"
      : shellDecision === "approved" || (!isStreaming && visibleChars >= fullText.length)
        ? "done"
        : "idle";

  const moodLabel =
    owlMood === "typing"
      ? "Tracking your input at 60fps"
      : owlMood === "thinking"
        ? "Streaming SSE tokens (~300ms TTFT)"
        : owlMood === "done"
          ? "Ready for follow-up (5-turn thread)"
          : "Hovering quietly on desktop";

  const displayedParagraphs = fullText.slice(0, visibleChars).split("\n\n");
  const finishedStream = !isStreaming && visibleChars >= fullText.length;

  return (
    <section
      id="playground"
      className="relative isolate scroll-mt-16 overflow-hidden border-b border-hairline bg-lifted py-24 sm:py-28"
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 top-0 z-0 h-[420px] bg-[radial-gradient(ellipse_65%_55%_at_50%_0%,rgba(79,134,247,0.12),transparent_72%)]"
      />

      <div className="relative z-10 mx-auto max-w-6xl space-y-10 px-5 sm:px-8">
        <div className="flex flex-col justify-between gap-4 md:flex-row md:items-end">
          <div className="max-w-2xl space-y-2.5">
            <h2 className="text-3xl font-semibold tracking-[-0.035em] text-ink sm:text-4xl">
              Your cursor is the context. Just point and ask.
            </h2>
            <p className="text-sm leading-relaxed text-ink-muted sm:text-[15px]">
              Try a live workflow below — point at anything on screen, speak
              hands-free with Fn, find files across your Mac, or approve
              sensitive commands in one click.
            </p>
          </div>

          <div className="inline-flex items-center gap-2 font-mono text-[11px] text-ink-muted">
            <span
              className={cn(
                "h-2 w-2 rounded-full",
                owlMood === "thinking" && "bg-sapphire",
                owlMood === "done" && "bg-safe",
                owlMood === "typing" && "bg-amber-beak",
                owlMood === "idle" && "bg-ink-muted"
              )}
              aria-hidden="true"
            />
            <span>{moodLabel}</span>
          </div>
        </div>

        {/* Scenario Trigger Bar */}
        <div className="flex flex-wrap gap-2">
          {PLAYGROUND_SCENARIOS.map((item) => {
            const active = item.id === scenario.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => runScenario(item.id)}
                className={cn(
                  "inline-flex items-center gap-2 rounded-full border px-4 py-2 text-xs font-medium transition-all cursor-pointer",
                  active
                    ? "border-sapphire/60 bg-sapphire/15 text-ink"
                    : "border-hairline bg-card/85 text-ink-muted hover:border-hairline-strong hover:text-ink-secondary"
                )}
              >
                <span className="font-mono text-[10.5px] text-amber-beak">
                  {item.triggerBadge}
                </span>
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>

        {/* Interactive Tori Floating Companion + Capsule + Reader Stage */}
        <div className="grid items-start gap-6 rounded-3xl border border-hairline-strong bg-canvas/85 p-5 shadow-[0_36px_110px_-30px_rgba(0,0,0,0.9)] sm:p-7 lg:grid-cols-[240px_minmax(0,1fr)]">
          {/* Left: Living 3D Owl Perch */}
          <div className="flex flex-col items-center justify-center rounded-2xl border border-hairline bg-card/75 p-5 text-center">
            <OwlMascot mood={owlMood} size={156} />
            <div className="mt-3 space-y-1">
              <div className="font-mono text-xs font-medium text-ink">
                Mood: {owlMood}
              </div>
              <p className="text-[11.5px] leading-relaxed text-ink-muted">
                Floats over any macOS Space without stealing editor focus.
              </p>
            </div>
            <div className="mt-4 flex flex-wrap justify-center gap-1.5 font-mono text-[10px] text-ink-muted">
              <span className="rounded-md border border-hairline bg-elevated/80 px-2 py-0.5">
                Hold Fn
              </span>
              <span className="rounded-md border border-hairline bg-elevated/80 px-2 py-0.5">
                ⌥Space
              </span>
              <span className="rounded-md border border-hairline bg-elevated/80 px-2 py-0.5">
                ⌥⇧Space
              </span>
            </div>
          </div>

          {/* Right: Frosted Prompt Capsule + Streaming OutputReaderPanel */}
          <div className="min-w-0 space-y-4">
            {/* Frosted Prompt Capsule */}
            <form
              onSubmit={(e) => {
                e.preventDefault();
                runScenario(scenario.id);
              }}
              className="rounded-2xl border border-white/15 bg-card/95 p-3.5 shadow-[inset_0_1px_0_rgba(255,255,255,0.08)]"
            >
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 rounded-full border border-sapphire/35 bg-sapphire/10 px-2.5 py-0.5 font-mono text-[10.5px] text-sapphire">
                  <span>{scenario.contextChip}</span>
                </span>
                <span className="inline-flex items-center gap-1 font-mono text-[10.5px] text-ink-muted">
                  <Mic className="size-3 text-amber-beak" aria-hidden="true" />
                  <span>Push-to-talk Apple Speech</span>
                </span>
              </div>

              <div className="flex items-center gap-2.5">
                <input
                  type="text"
                  value={customInput}
                  onChange={(e) => setCustomInput(e.target.value)}
                  placeholder={scenario.prompt}
                  aria-label="Try typing into Tori's prompt capsule"
                  className="h-9 min-w-0 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-secondary/80 focus:outline-none"
                />

                {isStreaming ? (
                  <button
                    type="button"
                    onClick={stopStream}
                    className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border border-rose-400/40 bg-rose-500/15 px-3 font-mono text-[11px] font-medium text-rose-300 transition-colors hover:bg-rose-500/25 cursor-pointer"
                  >
                    <Square className="size-3 fill-current" aria-hidden="true" />
                    <span>Stop</span>
                  </button>
                ) : (
                  <button
                    type="submit"
                    className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full bg-sapphire px-3.5 font-mono text-[11px] font-medium text-white transition-opacity hover:opacity-90 cursor-pointer"
                  >
                    <span>Ask</span>
                    <CornerDownLeft className="size-3" aria-hidden="true" />
                  </button>
                )}
              </div>
            </form>

            {/* Auto-stretching Markdown OutputReaderPanel */}
            <div className="rounded-2xl border border-hairline bg-[#080d1a] p-5 space-y-4">
              <div className="flex items-center justify-between gap-3 border-b border-hairline pb-3">
                <div className="flex items-center gap-2">
                  <span className="font-mono text-xs font-semibold text-ink">
                    {scenario.streamedTitle}
                  </span>
                </div>
                <span className="font-mono text-[10.5px] text-ink-muted">
                  {isStreaming ? "Streaming SSE..." : "OutputReaderPanel · GFM"}
                </span>
              </div>

              <div className="space-y-3 text-sm leading-relaxed text-ink-secondary">
                {displayedParagraphs.map((para, idx) => (
                  <p key={idx}>
                    {para}
                    {isStreaming && idx === displayedParagraphs.length - 1 ? (
                      <span
                        aria-hidden="true"
                        className="ml-1 inline-block h-3.5 w-1.5 bg-amber-beak align-middle"
                      />
                    ) : null}
                  </p>
                ))}
              </div>

              {/* GFM Table (PDF Scenario) */}
              {finishedStream && scenario.table ? (
                <div className="overflow-x-auto rounded-xl border border-hairline bg-canvas/80">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-hairline bg-elevated/60 font-mono text-[11px] text-ink">
                      <tr>
                        {scenario.table.headers.map((head) => (
                          <th key={head} className="px-3.5 py-2.5 font-medium">
                            {head}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-hairline text-ink-secondary">
                      {scenario.table.rows.map((row) => (
                        <tr key={row[0]}>
                          <td className="px-3.5 py-2 font-mono text-ink">
                            {row[0]}
                          </td>
                          <td className="px-3.5 py-2">{row[1]}</td>
                          <td className="px-3.5 py-2 font-mono text-safe">
                            {row[2]}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}

              {/* Fenced Code Block with 1-Click Copy (Snip Scenario) */}
              {finishedStream && scenario.codeBlock ? (
                <div className="rounded-xl border border-hairline bg-canvas p-3.5">
                  <div className="mb-2 flex items-center justify-between border-b border-hairline pb-2">
                    <span className="font-mono text-[10.5px] text-ink-muted">
                      {scenario.codeBlock.lang}
                    </span>
                    <CopyButton
                      value={scenario.codeBlock.code}
                      label="Copy"
                      tooltip="Copy Swift fix"
                    />
                  </div>
                  <pre className="overflow-x-auto font-mono text-xs leading-relaxed text-ink">
                    <code>{scenario.codeBlock.code}</code>
                  </pre>
                </div>
              ) : null}

              {/* Interactive Shell Approval Pill (Shell Scenario) */}
              {finishedStream && scenario.shellApproval ? (
                <div className="space-y-3">
                  <div className="rounded-xl border border-hairline bg-canvas p-3.5 font-mono text-[11.5px]">
                    <div className="flex items-center gap-2 text-safe">
                      <Terminal className="size-3.5" aria-hidden="true" />
                      <span>$ {scenario.shellApproval.readOnlyStep}</span>
                    </div>
                    <div className="mt-1.5 text-ink-muted">
                      {scenario.shellApproval.readOnlyOutput}
                    </div>
                  </div>

                  <div className="rounded-xl border border-amber-beak/35 bg-amber-beak/8 p-4">
                    <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
                      <div className="space-y-1">
                        <div className="font-mono text-[10.5px] uppercase tracking-[0.12em] text-amber-beak">
                          Confirmation Required
                        </div>
                        <code className="block font-mono text-xs text-ink">
                          $ {scenario.shellApproval.approvalCommand}
                        </code>
                      </div>

                      {shellDecision === "pending" ? (
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => setShellDecision("approved")}
                            className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-safe px-3.5 font-mono text-xs font-semibold text-canvas transition-opacity hover:opacity-90 cursor-pointer"
                          >
                            <Check className="size-3.5" aria-hidden="true" />
                            <span>Run</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => setShellDecision("cancelled")}
                            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-hairline-strong bg-card px-3 font-mono text-xs text-ink-secondary hover:text-ink cursor-pointer"
                          >
                            <X className="size-3.5" aria-hidden="true" />
                            <span>Cancel</span>
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setShellDecision("pending")}
                          className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-hairline bg-card px-2.5 font-mono text-[11px] text-ink-muted hover:text-ink cursor-pointer"
                        >
                          <RotateCcw className="size-3" aria-hidden="true" />
                          <span>Reset</span>
                        </button>
                      )}
                    </div>

                    {shellDecision === "approved" ? (
                      <div className="mt-3 border-t border-white/10 pt-2.5 font-mono text-xs text-safe">
                        {scenario.shellApproval.approvedResult}
                      </div>
                    ) : null}

                    {shellDecision === "cancelled" ? (
                      <div className="mt-3 border-t border-white/10 pt-2.5 font-mono text-xs text-ink-muted">
                        Command cancelled. Nothing was modified.
                      </div>
                    ) : null}
                  </div>
                </div>
              ) : null}

              {/* Semantic Gmail Draft Card (Gmail Scenario) */}
              {finishedStream && scenario.gmailDraft ? (
                <div className="rounded-xl border border-hairline bg-canvas p-4 space-y-2.5 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline pb-2.5">
                    <span className="inline-flex items-center gap-1.5 font-medium text-ink">
                      <Mail
                        className="size-3.5 text-sapphire"
                        aria-hidden="true"
                      />
                      <span>To: {scenario.gmailDraft.to}</span>
                    </span>
                    <span className="inline-flex items-center gap-1 font-mono text-[10.5px] text-safe">
                      <FolderOpen className="size-3" aria-hidden="true" />
                      <span>Revealed in Finder</span>
                    </span>
                  </div>
                  <div className="font-medium text-ink">
                    {scenario.gmailDraft.subject}
                  </div>
                  <p className="leading-relaxed text-ink-muted">
                    {scenario.gmailDraft.body}
                  </p>
                  <div className="inline-flex items-center gap-1.5 rounded-lg border border-hairline bg-elevated/80 px-2.5 py-1 font-mono text-[11px] text-ink-secondary">
                    <Paperclip
                      className="size-3 text-amber-beak"
                      aria-hidden="true"
                    />
                    <span>{scenario.gmailDraft.attachment}</span>
                  </div>
                </div>
              ) : null}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
