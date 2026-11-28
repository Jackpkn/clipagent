"use client";

import { useState } from "react";
import { ArrowDown, ArrowUpRight, Download } from "lucide-react";
import { ToriShaderStage } from "@/components/shaders/tori-shader-stage";
import { OwlMascot, type OwlMood } from "@/components/shared/owl-mascot";
import { buttonVariants } from "@/components/ui/button";
import { TORI_LINKS, TORI_VERSION } from "@/data/tori";
import { cn } from "@/lib/utils";

export function HeroSection() {
  const [owlMood, setOwlMood] = useState<OwlMood>("idle");

  return (
    <section
      id="top"
      className="relative isolate flex min-h-dvh flex-col justify-center overflow-hidden border-b border-hairline pt-14"
    >
      {/* Full-viewport Midnight Swirl Paper Shader backdrop */}
      <div className="pointer-events-none absolute inset-0 z-0">
        <ToriShaderStage variant="midnight-swirl" className="h-full w-full" />
        <div className="absolute inset-0 bg-[radial-gradient(ellipse_72%_60%_at_50%_46%,rgba(6,9,19,0.44)_0%,rgba(6,9,19,0.3)_60%,rgba(6,9,19,0.78)_100%)]" />
        <div className="absolute inset-x-0 bottom-0 h-52 bg-gradient-to-t from-canvas via-canvas/80 to-transparent" />
      </div>

      {/* Centered full-height hero */}
      <div className="relative z-10 mx-auto flex w-full max-w-5xl flex-col items-center justify-center px-5 py-16 text-center sm:px-8">
        {/* Live 3D animated Owl Mascot */}
        <button
          type="button"
          onPointerEnter={() => setOwlMood("done")}
          onPointerLeave={() => setOwlMood("idle")}
          onClick={() =>
            setOwlMood((m) => (m === "thinking" ? "done" : "thinking"))
          }
          aria-label="Interact with Tori 3D owl mascot"
          className="mb-5 rounded-full focus-visible:outline-2 focus-visible:outline-sapphire cursor-pointer"
        >
          <OwlMascot mood={owlMood} size={172} />
        </button>

        <h1 className="max-w-4xl text-5xl font-semibold tracking-[-0.04em] text-ink sm:text-7xl lg:text-[5rem] lg:leading-[1.03]">
          A quiet owl that lives on your{" "}
          <span className="font-serif font-normal italic tracking-[-0.015em] text-amber-beak">
            macOS desktop.
          </span>
        </h1>

        <p className="mt-6 max-w-xl text-base leading-relaxed text-ink-secondary sm:text-lg">
          Copy any text, Finder PDF, or link, snip any screen region, stream
          rich Markdown answers in ~300ms, and approve safe shell or Gmail
          actions without switching windows.
        </p>

        <div className="mt-9 flex flex-wrap items-center justify-center gap-3">
          <a
            href={TORI_LINKS.dmgDownload}
            className={cn(
              buttonVariants({ size: "lg" }),
              "h-11 rounded-full bg-ink px-6 text-sm font-semibold text-canvas hover:bg-ink/90"
            )}
          >
            <Download className="size-4" aria-hidden="true" />
            <span>Download Tori {TORI_VERSION} (.dmg)</span>
          </a>

          <a
            href="#playground"
            className={cn(
              buttonVariants({ variant: "outline", size: "lg" }),
              "h-11 rounded-full border-white/20 bg-canvas/50 px-6 text-sm font-medium text-ink backdrop-blur-xl hover:bg-canvas/75"
            )}
          >
            <span>Try Live Capsule</span>
            <ArrowDown
              className="size-4 text-ink-secondary"
              aria-hidden="true"
            />
          </a>

          <a
            href={TORI_LINKS.github}
            target="_blank"
            rel="noreferrer"
            className={cn(
              buttonVariants({ variant: "ghost", size: "lg" }),
              "h-11 rounded-full px-4 text-sm text-ink-secondary hover:bg-canvas/40 hover:text-ink"
            )}
          >
            <span>GitHub</span>
            <ArrowUpRight className="size-4" aria-hidden="true" />
          </a>
        </div>
      </div>
    </section>
  );
}
