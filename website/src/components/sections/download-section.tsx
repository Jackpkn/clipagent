"use client";

import { useState } from "react";
import { ArrowUpRight, ChevronDown, Download } from "lucide-react";
import { ToriShaderStage } from "@/components/shaders/tori-shader-stage";
import { CopyButton } from "@/components/shared/copy-button";
import {
  CLI_REFERENCE_COMMANDS,
  INSTALL_SOURCE_COMMANDS,
  TORI_LINKS,
  TORI_VERSION,
} from "@/data/tori";
import { cn } from "@/lib/utils";

export function DownloadSection() {
  const [showSource, setShowSource] = useState(false);
  const [tab, setTab] = useState<"source" | "cli">("source");

  return (
    <section id="download" className="scroll-mt-24 bg-canvas px-5 py-24 sm:px-8 sm:py-28">
      <div className="mx-auto max-w-5xl">
        <div className="relative isolate overflow-hidden rounded-[32px] border border-black/[0.08] bg-[#eff6ff] px-6 py-14 text-center shadow-[0_32px_90px_-34px_rgba(30,64,175,0.22)] sm:px-14 sm:py-18">
          <div className="pointer-events-none absolute inset-0 z-0">
            <ToriShaderStage variant="download-swirl" className="h-full w-full" />
            <div className="absolute inset-0 bg-white/30" />
          </div>

          <div className="relative z-10 mx-auto max-w-xl rounded-[26px] border border-white/80 bg-white/90 px-6 py-10 text-ink shadow-[0_20px_50px_-20px_rgba(15,23,42,0.18)] backdrop-blur-2xl sm:px-10">
            <div className="inline-flex items-center gap-2 rounded-full border border-hairline bg-lifted px-3.5 py-1 font-mono text-[11px] font-medium text-ink-secondary">
              <span>Release {TORI_VERSION}</span>
              <span className="text-ink-muted">·</span>
              <span>Open Source</span>
            </div>

            <h2 className="mt-5 text-4xl font-semibold tracking-[-0.04em] text-ink sm:text-5xl">
              Press{" "}
              <kbd className="inline-block rounded-xl border border-hairline-strong bg-lifted px-3 py-1 font-mono text-2xl text-ink sm:text-3xl align-middle">
                Fn
              </kbd>{" "}
              and start speaking.
            </h2>

            <p className="mt-4 text-sm leading-relaxed text-ink-secondary sm:text-base">
              Download the macOS installer, drag Tori into Applications, and pick
              cloud AI or local Ollama in seconds.
            </p>

            <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
              <a
                href={TORI_LINKS.dmgDownload}
                className="inline-flex h-12 items-center gap-2 rounded-full bg-ink px-7 text-sm font-semibold text-white shadow-md transition-transform hover:scale-[1.02] hover:bg-ink/90"
              >
                <Download className="size-4" aria-hidden="true" />
                <span>Download for Mac</span>
              </a>

              <a
                href={TORI_LINKS.releaseTag}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-12 items-center gap-1.5 rounded-full border border-hairline-strong bg-white px-5 text-sm font-medium text-ink transition-colors hover:bg-lifted"
              >
                <span>Release Notes</span>
                <ArrowUpRight className="size-4" aria-hidden="true" />
              </a>
            </div>

            <div className="mt-6">
              <button
                type="button"
                onClick={() => setShowSource((s) => !s)}
                className="inline-flex items-center gap-1.5 font-mono text-xs text-ink-muted transition-colors hover:text-ink cursor-pointer"
              >
                <span>Build from source or view CLI</span>
                <ChevronDown
                  className={cn(
                    "size-3.5 transition-transform",
                    showSource && "rotate-180"
                  )}
                />
              </button>
            </div>

            {showSource ? (
              <div className="mt-4 rounded-2xl border border-hairline bg-lifted p-5 text-left">
                <div className="flex items-center justify-between gap-2 border-b border-hairline pb-3">
                  <div className="inline-flex rounded-full border border-hairline bg-white p-0.5 font-mono text-[11px]">
                    <button
                      type="button"
                      onClick={() => setTab("source")}
                      className={cn(
                        "rounded-full px-3 py-1 transition-colors cursor-pointer",
                        tab === "source" ? "bg-ink text-white font-semibold" : "text-ink-secondary"
                      )}
                    >
                      From Source
                    </button>
                    <button
                      type="button"
                      onClick={() => setTab("cli")}
                      className={cn(
                        "rounded-full px-3 py-1 transition-colors cursor-pointer",
                        tab === "cli" ? "bg-ink text-white font-semibold" : "text-ink-secondary"
                      )}
                    >
                      CLI
                    </button>
                  </div>
                  <CopyButton
                    value={tab === "source" ? INSTALL_SOURCE_COMMANDS : CLI_REFERENCE_COMMANDS}
                    label="Copy"
                    tooltip="Copy commands"
                  />
                </div>
                <pre className="mt-3 overflow-x-auto font-mono text-xs leading-6 text-ink-secondary">
                  <code>
                    {tab === "source" ? INSTALL_SOURCE_COMMANDS : CLI_REFERENCE_COMMANDS}
                  </code>
                </pre>
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </section>
  );
}
