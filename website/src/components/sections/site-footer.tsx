import { ArrowUpRight } from "lucide-react";
import { ToriShaderStage } from "@/components/shaders/tori-shader-stage";
import { WaveWordmark } from "@/components/shared/wave-wordmark";
import { ASK_AI_LINKS, NAV_LINKS, TORI_LINKS, TORI_VERSION } from "@/data/tori";

export function SiteFooter() {
  return (
    <footer className="relative isolate overflow-hidden border-t border-hairline bg-canvas px-5 pt-14 pb-8 sm:px-8">
      {/* Bottom-rising Midnight Swirl Paper Shader matching the hero */}
      <div className="pointer-events-none absolute inset-0 z-0">
        <ToriShaderStage
          variant="footer-swirl"
          className="h-full w-full opacity-75"
        />
        <div className="absolute inset-0 bg-gradient-to-b from-canvas via-canvas/72 to-transparent" />
      </div>

      <div className="relative z-10 mx-auto max-w-6xl space-y-8">
        <div className="flex flex-col justify-between gap-4 border-b border-white/10 pb-8 sm:flex-row sm:items-center">
          <div className="flex items-center gap-2.5">
            <span
              className="flex h-5 w-5 items-center justify-center rounded-md border border-white/15 bg-card"
              aria-hidden="true"
            >
              <span className="flex items-center gap-0.5">
                <span className="h-1 w-1 rounded-full bg-amber-beak" />
                <span className="h-1 w-1 rounded-full bg-amber-beak" />
              </span>
            </span>
            <span className="font-mono text-xs font-medium text-ink">
              Tori {TORI_VERSION} · Floating macOS AI Companion
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-xs text-ink-secondary">
            {NAV_LINKS.map((item) => (
              <a
                key={item.href}
                href={item.href}
                className="transition-colors hover:text-ink"
              >
                {item.label}
              </a>
            ))}
            <a
              href={TORI_LINKS.github}
              target="_blank"
              rel="noreferrer"
              className="transition-colors hover:text-ink"
            >
              GitHub
            </a>
            <a
              href={TORI_LINKS.releaseTag}
              target="_blank"
              rel="noreferrer"
              className="transition-colors hover:text-ink"
            >
              Releases
            </a>
            <a
              href={TORI_LINKS.issues}
              target="_blank"
              rel="noreferrer"
              className="transition-colors hover:text-ink"
            >
              Issues
            </a>
          </div>
        </div>

        <div className="flex flex-col items-start justify-between gap-3 rounded-2xl border border-white/10 bg-card/60 px-5 py-4 backdrop-blur-md sm:flex-row sm:items-center">
          <span className="text-xs text-ink-secondary">
            Still deciding? Ask your AI about Tori.
          </span>
          <div className="flex flex-wrap items-center gap-2">
            {ASK_AI_LINKS.map((item) => (
              <a
                key={item.label}
                href={item.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-full border border-white/14 bg-canvas/65 px-3 py-1.5 font-mono text-[11px] text-ink-secondary transition-colors hover:border-sapphire/60 hover:text-ink"
              >
                <span>{item.label}</span>
                <ArrowUpRight className="size-3" aria-hidden="true" />
              </a>
            ))}
          </div>
        </div>

        <WaveWordmark text="tori" liftPx={16} />
      </div>
    </footer>
  );
}
