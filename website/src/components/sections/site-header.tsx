import { ArrowUpRight, Download } from "lucide-react";
import { buttonVariants } from "@/components/ui/button";
import { NAV_LINKS, TORI_LINKS, TORI_VERSION } from "@/data/tori";
import { cn } from "@/lib/utils";

export function SiteHeader() {
  return (
    <header className="fixed inset-x-0 top-0 z-50 border-b border-white/10 bg-canvas/55 backdrop-blur-xl">
      <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-5 sm:px-8">
        <a
          href="#top"
          className="inline-flex items-center gap-2.5 text-sm font-semibold tracking-tight text-ink"
        >
          <span
            className="flex h-6 w-6 items-center justify-center rounded-lg border border-white/15 bg-card"
            aria-hidden="true"
          >
            <span className="flex items-center gap-1">
              <span className="h-1.5 w-1.5 rounded-full bg-amber-beak" />
              <span className="h-1.5 w-1.5 rounded-full bg-amber-beak" />
            </span>
          </span>
          <span>Tori</span>
          <span className="hidden rounded-full border border-hairline bg-card/80 px-2 py-0.5 font-mono text-[10px] text-ink-muted sm:inline">
            {TORI_VERSION}
          </span>
        </a>

        <nav
          aria-label="Primary"
          className="hidden items-center gap-7 text-[13px] text-ink-secondary/85 sm:flex"
        >
          {NAV_LINKS.map((item) => (
            <a
              key={item.href}
              href={item.href}
              className="transition-colors hover:text-ink"
            >
              {item.label}
            </a>
          ))}
        </nav>

        <div className="flex items-center gap-2">
          <a
            href={TORI_LINKS.github}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 rounded-full px-3 py-1.5 text-[13px] text-ink-secondary/85 transition-colors hover:text-ink"
          >
            <span>GitHub</span>
            <ArrowUpRight className="size-3.5" aria-hidden="true" />
          </a>

          <a
            href={TORI_LINKS.dmgDownload}
            className={cn(
              buttonVariants({ size: "sm" }),
              "h-8 rounded-full bg-ink px-3.5 text-xs font-semibold text-canvas hover:bg-ink/90"
            )}
          >
            <Download className="size-3.5" aria-hidden="true" />
            <span>Download</span>
          </a>
        </div>
      </div>
    </header>
  );
}
