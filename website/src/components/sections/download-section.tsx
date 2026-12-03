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
        <div className="relative isolate overflow-hidden rounded-[32px] border border-black/10 bg-[#060913] px-6 py-16 text-center text-white shadow-[0_32px_90px_-30px_rgba(10,14,28,0.38)] sm:px-14 sm:py-20">
          <div className="pointer-events-none absolute inset-0 z-0">
            <ToriShaderStage variant="download-swirl" className="h-full w-full" />
            <div className="absolute inset-0 bg-[radial-gradient(ellipse_75%_65%_at_50%_45%,rgba(6,9,19,0.22)_0%,rgba(6,9,19,0.72)_100%)]" />
          </div>

          <div className="relative z-10 mx-auto max-w-xl space-y-6">
            <div className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/10 px-3.5 py-1 font-mono text-[11px] text-amber-300 backdrop-blur-md">
              <span>Release {TORI_VERSION}</span>
              <span className="text-white/40">·</span>
              <span className="text-white/85">Open Source</span>
            </div>

            <h2 className="text-4xl font-semibold tracking-[-0.04em] sm:text-5xl">
              Press{" "}
              <kbd className="inline-block rounded-xl border border-white/25 bg-white/12 px-3 py-1 font-mono text-2xl sm:text-3xl align-middle">
                Fn
              </kbd>{" "}
              and start speaking.
            </h2>

            <p className="text-sm leading-relaxed text-white/75 sm:text-base">
              Download the macOS installer, drag Tori into Applications, and pick
              Vertex AI, Gemini, or local Ollama in seconds.
            </p>

            <div className="flex flex-wrap items-center justify-center gap-3 pt-1">
              <a
                href={TORI_LINKS.dmgDownload}
                className="inline-flex h-12 items-center gap-2 rounded-full bg-white px-7 text-sm font-semibold text-[#0a0a0e] shadow-lg transition-transform hover:scale-[1.02] hover:bg-white/92"
              >
                <Download className="size-4" aria-hidden="true" />
                <span>Download for Mac</span>
              </a>

              <a
                href={TORI_LINKS.releaseTag}
                target="_blank"
                rel="noreferrer"
                className="inline-flex h-12 items-center gap-1.5 rounded-full border border-white/20 bg-white/8 px-5 text-sm font-medium text-white/90 backdrop-blur-md transition-colors hover:bg-white/15"
              >
                <span>Release Notes</span>
                <ArrowUpRight className="size-4" aria-hidden="true" />
              </a>
            </div>

            <div className="pt-2">
              <button
                type="button"
                onClick={() => setShowSource((s) => !s)}
                className="inline-flex items-center gap-1.5 font-mono text-xs text-white/65 transition-colors hover:text-white cursor-pointer"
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
              <div className="mt-4 rounded-2xl border border-white/15 bg-black/55 p-5 text-left backdrop-blur-xl">
                <div className="flex items-center justify-between gap-2 border-b border-white/10 pb-3">
                  <div className="inline-flex rounded-full bg-white/8 p-0.5 font-mono text-[11px]">
                    <button
                      type="button"
                      onClick={() => setTab("source")}
                      className={cn(
                        "rounded-full px-3 py-1 transition-colors cursor-pointer",
                        tab === "source" ? "bg-white text-black font-semibold" : "text-white/70"
                      )}
                    >
                      From Source
                    </button>
                    <button
                      type="button"
                      onClick={() => setTab("cli")}
                      className={cn(
                        "rounded-full px-3 py-1 transition-colors cursor-pointer",
                        tab === "cli" ? "bg-white text-black font-semibold" : "text-white/70"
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
                <pre className="mt-3 overflow-x-auto font-mono text-xs leading-6 text-white/85">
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
