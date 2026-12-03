"use client";

import { useState } from "react";
import { ShieldCheck } from "lucide-react";
import {
  MODEL_BACKENDS,
  PRIVACY_GUARANTEES,
  WHY_TORI_PILLARS,
  type ModelBackendOption,
} from "@/data/tori";
import { cn } from "@/lib/utils";

export function PrivacySection() {
  const [backendId, setBackendId] = useState<ModelBackendOption["id"]>("vertex");
  const active = MODEL_BACKENDS.find((b) => b.id === backendId) ?? MODEL_BACKENDS[0]!;

  return (
    <section
      id="privacy"
      className="scroll-mt-24 border-t border-hairline bg-canvas px-5 py-24 sm:px-8 sm:py-28"
    >
      <div className="mx-auto max-w-4xl space-y-12">
        <div className="mx-auto max-w-xl space-y-3 text-center">
          <div className="inline-flex items-center gap-1.5 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-700">
            <ShieldCheck className="size-3.5" />
            <span>Private by design</span>
          </div>
          <h2 className="text-4xl font-semibold tracking-[-0.04em] text-ink sm:text-5xl">
            What you say stays yours.
          </h2>
          <p className="text-base text-ink-secondary sm:text-lg">
            Your memory lives on your Mac, passwords stay blocked, and you decide
            what ever leaves your device.
          </p>
        </div>

        <div className="overflow-hidden rounded-[26px] border border-hairline bg-white shadow-[0_24px_70px_-36px_rgba(10,14,28,0.14)]">
          <div className="divide-y divide-hairline">
            {PRIVACY_GUARANTEES.map((item) => (
              <div
                key={item.title}
                className="flex items-center justify-between gap-4 px-6 py-5"
              >
                <div className="space-y-0.5">
                  <div className="text-sm font-semibold text-ink">{item.title}</div>
                  <div className="text-xs leading-relaxed text-ink-muted">
                    {item.detail}
                  </div>
                </div>
                <span className="inline-flex shrink-0 items-center gap-2 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-3 py-1 text-xs font-medium text-emerald-700">
                  <span className="h-2 w-2 rounded-full bg-emerald-500" />
                  {item.status}
                </span>
              </div>
            ))}
          </div>

          <div className="border-t border-hairline bg-lifted/70 px-6 py-5">
            <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
              <div className="space-y-0.5">
                <div className="text-xs font-semibold text-ink">
                  Pick your AI engine anytime
                </div>
                <div className="text-xs text-ink-muted">{active.detail}</div>
              </div>

              <div className="inline-flex shrink-0 rounded-full border border-hairline bg-white p-1">
                {MODEL_BACKENDS.map((b) => (
                  <button
                    key={b.id}
                    type="button"
                    onClick={() => setBackendId(b.id)}
                    className={cn(
                      "rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer",
                      b.id === active.id
                        ? "bg-ink text-white"
                        : "text-ink-secondary hover:text-ink"
                    )}
                  >
                    {b.name}
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>

        {/* Clean 3-pillar "Why Tori" strip */}
        <div className="grid gap-4 sm:grid-cols-3">
          {WHY_TORI_PILLARS.map((p) => (
            <div
              key={p.title}
              className="rounded-2xl border border-hairline bg-lifted/60 p-5"
            >
              <div className="text-sm font-semibold text-ink">{p.title}</div>
              <p className="mt-1.5 text-xs leading-relaxed text-ink-secondary">
                {p.detail}
              </p>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}
