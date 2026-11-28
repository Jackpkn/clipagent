import { ArrowUpRight, Download } from "lucide-react";
import { ToriShaderStage } from "@/components/shaders/tori-shader-stage";
import { CopyButton } from "@/components/shared/copy-button";
import { buttonVariants } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  CLI_REFERENCE_COMMANDS,
  INSTALL_SOURCE_COMMANDS,
  TORI_LINKS,
  TORI_VERSION,
} from "@/data/tori";
import { cn } from "@/lib/utils";

export function DownloadSection() {
  return (
    <section
      id="download"
      className="scroll-mt-16 bg-lifted py-24 sm:py-28"
    >
      <div className="mx-auto max-w-6xl px-5 sm:px-8">
        <div className="relative isolate overflow-hidden rounded-3xl border border-hairline-strong bg-card p-6 sm:p-10 lg:p-12">
          <div className="pointer-events-none absolute inset-0 z-0">
            <ToriShaderStage variant="download-swirl" className="h-full w-full" />
            <div className="absolute inset-0 bg-gradient-to-r from-canvas/88 via-canvas/72 to-canvas/78" />
          </div>

          <div className="relative z-10 grid items-center gap-8 lg:grid-cols-12">
            {/* Left: 1-Click .dmg Installer */}
            <div className="min-w-0 space-y-4 lg:col-span-5">
              <div className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-canvas/55 px-3 py-1 font-mono text-[11px] text-amber-beak">
                <span>Release {TORI_VERSION}</span>
                <span className="text-ink-muted">·</span>
                <span className="text-ink-secondary">macOS Installer</span>
              </div>

              <h2 className="text-3xl font-semibold tracking-[-0.035em] text-ink sm:text-4xl">
                Drag into Applications and ask.
              </h2>

              <p className="text-sm leading-relaxed text-ink-secondary/90">
                Download the signed disk image, drag Tori.app into Applications,
                and open AI Model &amp; API Key from the Menu Bar. Zero Terminal
                setup required.
              </p>

              <div className="flex flex-wrap items-center gap-3 pt-1">
                <a
                  href={TORI_LINKS.dmgDownload}
                  className={cn(
                    buttonVariants({ size: "lg" }),
                    "h-11 rounded-full bg-ink px-5 text-sm font-semibold text-canvas hover:bg-ink/90"
                  )}
                >
                  <Download className="size-4" aria-hidden="true" />
                  <span>Download Tori-{TORI_VERSION.slice(1)}.dmg</span>
                </a>

                <a
                  href={TORI_LINKS.releaseTag}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-mono text-xs text-ink-secondary transition-colors hover:text-ink"
                >
                  <span>Release notes</span>
                  <ArrowUpRight className="size-3.5" aria-hidden="true" />
                </a>
              </div>
            </div>

            {/* Right: Source Install & CLI Tabs */}
            <div className="min-w-0 rounded-2xl border border-white/14 bg-canvas/90 p-5 backdrop-blur-xl lg:col-span-7">
              <Tabs defaultValue="source" className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-hairline pb-3">
                  <TabsList className="h-8 rounded-full border border-hairline bg-card p-0.5">
                    <TabsTrigger
                      value="source"
                      className="rounded-full px-3 font-mono text-[11px] text-ink-muted data-active:bg-subtle data-active:text-ink cursor-pointer"
                    >
                      From Source
                    </TabsTrigger>
                    <TabsTrigger
                      value="cli"
                      className="rounded-full px-3 font-mono text-[11px] text-ink-muted data-active:bg-subtle data-active:text-ink cursor-pointer"
                    >
                      CLI Reference
                    </TabsTrigger>
                  </TabsList>

                  <CopyButton
                    value={INSTALL_SOURCE_COMMANDS}
                    label="Copy Install"
                    tooltip="Copy source build commands"
                  />
                </div>

                <TabsContent value="source">
                  <pre className="overflow-x-auto font-mono text-xs leading-6 text-ink-secondary">
                    <code>{INSTALL_SOURCE_COMMANDS}</code>
                  </pre>
                  <p className="mt-3 border-t border-hairline pt-2.5 font-mono text-[11px] text-ink-muted">
                    Builds standalone /Applications/Tori.app with bundled Python
                    runtime &amp; Launch at Login.
                  </p>
                </TabsContent>

                <TabsContent value="cli">
                  <pre className="overflow-x-auto font-mono text-[11.5px] leading-6 text-ink-secondary">
                    <code>{CLI_REFERENCE_COMMANDS}</code>
                  </pre>
                </TabsContent>
              </Tabs>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
