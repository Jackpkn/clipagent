"use client";

import { useState } from "react";
import { Download, Mic, MousePointer2, Sparkles } from "lucide-react";
import { FeatureStage } from "@/components/shared/feature-stage";
import { OwlMascot, type OwlMood } from "@/components/shared/owl-mascot";
import { DEMO_VIDEOS, TORI_LINKS, TORI_VERSION } from "@/data/tori";

export function HeroSection() {
  const [owlMood, setOwlMood] = useState<OwlMood>("idle");

  return (
    <section
      id="top"
      className="relative bg-canvas px-5 pt-28 pb-16 sm:px-8 sm:pt-36 sm:pb-24"
    >
      <div className="mx-auto flex max-w-5xl flex-col items-center text-center">
        <div className="inline-flex items-center gap-2 rounded-full border border-hairline bg-lifted px-3.5 py-1 text-xs font-medium text-ink-secondary">
          <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
          <span>Open Source · Native macOS · {TORI_VERSION}</span>
        </div>

        <h1 className="mt-6 max-w-3xl text-5xl font-semibold tracking-[-0.045em] text-ink sm:text-7xl sm:leading-[1.02]">
          Your Mac assistant
          <br />
          at your fingertips.
        </h1>

        <p className="mt-5 max-w-lg text-base leading-relaxed text-ink-secondary sm:text-lg">
          Point anywhere on screen, hold{" "}
          <kbd className="rounded-md border border-hairline-strong bg-lifted px-1.5 py-0.5 font-mono text-xs font-semibold text-ink">
            Fn
          </kbd>{" "}
          to speak or dictate, and let Tori remember your work privately on your Mac.
        </p>

        <div className="mt-8 flex flex-col items-center gap-2.5">
          <a
            href={TORI_LINKS.dmgDownload}
            className="inline-flex h-12 items-center gap-2 rounded-full border border-black/12 bg-white px-7 text-sm font-semibold text-ink shadow-[0_6px_24px_-6px_rgba(10,14,28,0.14)] transition-all hover:-translate-y-0.5 hover:border-black/22 hover:shadow-[0_12px_30px_-8px_rgba(10,14,28,0.2)]"
          >
            <Download className="size-4" aria-hidden="true" />
            <span>Download for Mac</span>
          </a>
          <span className="text-xs text-ink-muted">
            Free &amp; open source · macOS 14+ · Cloud or 100% local Ollama
          </span>
        </div>

        {/* Luminous Daylight Sky Swirl Stage with Prominent 3D Owl & Frosted Glass HUD */}
        <FeatureStage
          videoSrc={DEMO_VIDEOS.hero}
          shader="midnight-swirl"
          className="mt-12 w-full sm:mt-14"
        >
          <div className="flex min-h-[390px] flex-col items-center justify-between px-5 pt-6 pb-9 sm:min-h-[460px] sm:px-10">
            <div className="w-full max-w-lg rounded-[26px] border border-white/80 bg-white/92 p-5 text-left text-ink shadow-[0_24px_64px_-16px_rgba(15,23,42,0.24)] backdrop-blur-2xl sm:p-6">
              <div className="flex items-center justify-between gap-4">
                <button
                  type="button"
                  onClick={() =>
                    setOwlMood((m) =>
                      m === "idle" ? "thinking" : m === "thinking" ? "done" : "idle"
                    )
                  }
                  aria-label="Interact with Tori owl"
                  className="flex items-center gap-3.5 text-left cursor-pointer"
                >
                  <OwlMascot mood={owlMood} size={82} className="shrink-0" />
                  <div>
                    <div className="inline-flex items-center gap-1.5 rounded-full bg-blue-50 px-2.5 py-0.5 text-[11px] font-medium text-blue-700">
                      <MousePointer2 className="size-3" />
                      <span>Pointer · Chrome</span>
                    </div>
                    <p className="mt-1.5 text-sm font-semibold text-ink sm:text-base">
                      “Find his LinkedIn &amp; draft an intro”
                    </p>
                  </div>
                </button>

                <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-blue-600/10 text-blue-700">
                  <Mic className="size-4" />
                </span>
              </div>

              <div className="mt-4 rounded-2xl border border-black/[0.06] bg-lifted/90 px-4 py-3.5 text-xs leading-relaxed text-ink-secondary sm:text-sm">
                <div className="mb-1 inline-flex items-center gap-1.5 text-[11px] font-semibold text-emerald-700">
                  <Sparkles className="size-3.5" />
                  <span>Read cursor · Used your saved bio · Gmail draft ready</span>
                </div>
                <p>
                  Found <strong className="text-ink">linkedin.com/in/alexrivera</strong> and
                  opened a Gmail intro tailored from your local memory.
                </p>
              </div>
            </div>

            <div className="mt-8 flex flex-wrap items-center justify-center gap-2 text-xs font-medium text-ink">
              {["Point & Ask", "Hold Fn · Voice & Dictation", "Copy PDF & Snip", "Local Memory"].map(
                (item) => (
                  <span
                    key={item}
                    className="rounded-full border border-white/75 bg-white/82 px-3.5 py-1.5 shadow-xs backdrop-blur-md"
                  >
                    {item}
                  </span>
                )
              )}
            </div>
          </div>
        </FeatureStage>
      </div>
    </section>
  );
}
