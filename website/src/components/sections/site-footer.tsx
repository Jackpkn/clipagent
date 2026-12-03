import { ArrowUpRight } from "lucide-react";
import { WaveWordmark } from "@/components/shared/wave-wordmark";
import { ASK_AI_LINKS, NAV_LINKS, TORI_LINKS, TORI_VERSION } from "@/data/tori";

export function SiteFooter() {
  return (
    <footer className="border-t border-hairline bg-canvas px-5 pt-14 pb-8 sm:px-8">
      <div className="mx-auto max-w-5xl space-y-10">
        {/* VoiceOS-style "Still not sure? Ask your AI" */}
        <div className="flex flex-col items-center justify-between gap-4 rounded-2xl border border-hairline bg-lifted px-6 py-5 sm:flex-row">
          <span className="text-sm font-medium text-ink">
            Still not sure? Ask your AI.
          </span>
          <div className="flex flex-wrap items-center justify-center gap-2">
            {ASK_AI_LINKS.map((item) => (
              <a
                key={item.label}
                href={item.href}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-full border border-hairline bg-white px-3.5 py-1.5 text-xs font-medium text-ink-secondary shadow-2xs transition-all hover:border-hairline-strong hover:text-ink"
              >
                <span>{item.label}</span>
                <ArrowUpRight className="size-3" aria-hidden="true" />
              </a>
            ))}
          </div>
        </div>

        <div className="flex flex-col justify-between gap-4 border-b border-hairline pb-8 sm:flex-row sm:items-center">
          <div className="flex items-center gap-2.5">
            <span
              className="flex h-5 w-5 items-center justify-center rounded-full bg-ink"
              aria-hidden="true"
            >
              <span className="flex items-center gap-0.5">
                <span className="h-1 w-1 rounded-full bg-amber-400" />
                <span className="h-1 w-1 rounded-full bg-amber-400" />
              </span>
            </span>
            <span className="font-mono text-xs font-medium text-ink-secondary">
              Tori {TORI_VERSION} · Local-First macOS AI Assistant
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-xs font-medium text-ink-secondary">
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

        <WaveWordmark text="tori" letterRgb={[10, 10, 14]} liftPx={14} />
      </div>
    </footer>
  );
}
