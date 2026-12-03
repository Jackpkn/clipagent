import { Download } from "lucide-react";
import { NAV_LINKS, TORI_LINKS } from "@/data/tori";

export function SiteHeader() {
  return (
    <header className="pointer-events-none fixed inset-x-0 top-4 z-50 flex justify-center px-4">
      <div className="pointer-events-auto flex items-center gap-2 rounded-full border border-black/[0.08] bg-white/88 py-1.5 pr-1.5 pl-4 shadow-[0_8px_32px_-8px_rgba(10,14,28,0.12)] backdrop-blur-xl sm:gap-6">
        <a
          href="#top"
          className="inline-flex items-center gap-2 text-sm font-semibold tracking-tight text-ink"
        >
          <span
            className="flex h-6 w-6 items-center justify-center rounded-full bg-ink"
            aria-hidden="true"
          >
            <span className="flex items-center gap-1">
              <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
              <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
            </span>
          </span>
          <span>Tori</span>
        </a>

        <nav
          aria-label="Primary"
          className="hidden items-center gap-5 text-[13px] font-medium text-ink-secondary md:flex"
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
          <a
            href={TORI_LINKS.github}
            target="_blank"
            rel="noreferrer"
            className="transition-colors hover:text-ink"
          >
            GitHub
          </a>
        </nav>

        <a
          href={TORI_LINKS.dmgDownload}
          className="inline-flex h-8.5 items-center gap-1.5 rounded-full bg-ink px-4 text-xs font-semibold text-white transition-transform hover:scale-[1.02] hover:bg-ink/90"
        >
          <Download className="size-3.5" aria-hidden="true" />
          <span>Download</span>
        </a>
      </div>
    </header>
  );
}
