"use client";

import { useState } from "react";
import { Eye, EyeOff, FileText, Mail, MousePointer2, Search } from "lucide-react";
import { OwlMascot, type OwlMood } from "@/components/shared/owl-mascot";

const QUICK_JUMPS = [
  { label: "Point & Ask", href: "#point", icon: MousePointer2 },
  { label: "Copy PDF / Snip", href: "#copy", icon: FileText },
  { label: "Email & Voice", href: "#voice", icon: Mail },
  { label: "Find Files & Memory", href: "#memory", icon: Search },
] as const;

export function FloatingOwl() {
  const [hidden, setHidden] = useState(false);
  const [open, setOpen] = useState(false);
  const [mood, setMood] = useState<OwlMood>("idle");

  if (hidden) {
    return (
      <button
        type="button"
        onClick={() => setHidden(false)}
        className="fixed right-5 bottom-5 z-40 hidden items-center gap-1.5 rounded-full border border-black/10 bg-white/92 px-3.5 py-2 text-xs font-medium text-ink shadow-lg backdrop-blur-xl transition-transform hover:scale-105 cursor-pointer sm:inline-flex"
      >
        <Eye className="size-3.5 text-ink-secondary" />
        <span>Show Tori</span>
      </button>
    );
  }

  return (
    <div className="fixed right-5 bottom-5 z-40 hidden flex-col items-end gap-2.5 sm:flex">
      {open ? (
        <div className="w-60 rounded-2xl border border-black/10 bg-white/95 p-3.5 text-ink shadow-[0_24px_60px_-15px_rgba(15,23,42,0.2)] backdrop-blur-2xl">
          <div className="flex items-center justify-between border-b border-hairline pb-2.5">
            <span className="text-xs font-semibold text-ink">
              Tori floats over any app
            </span>
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                setHidden(true);
              }}
              className="inline-flex items-center gap-1 rounded-full bg-lifted px-2 py-0.5 text-[10px] font-medium text-ink-secondary transition-colors hover:bg-subtle hover:text-ink cursor-pointer"
            >
              <EyeOff className="size-2.5" />
              <span>Hide</span>
            </button>
          </div>

          <div className="mt-2.5 space-y-1">
            {QUICK_JUMPS.map(({ label, href, icon: Icon }) => (
              <a
                key={href}
                href={href}
                onClick={() => setOpen(false)}
                className="flex items-center gap-2 rounded-xl px-2.5 py-2 text-xs font-medium text-ink-secondary transition-colors hover:bg-lifted hover:text-ink"
              >
                <Icon className="size-3.5 text-blue-600" />
                <span>{label}</span>
              </a>
            ))}
          </div>
        </div>
      ) : null}

      <button
        type="button"
        onClick={() => {
          setOpen((v) => !v);
          setMood((m) => (m === "thinking" ? "done" : "thinking"));
        }}
        onPointerEnter={() => setMood("done")}
        onPointerLeave={() => setMood("idle")}
        aria-label="Toggle floating Tori owl preview"
        className="group relative flex items-center gap-2 rounded-full border border-black/10 bg-white/90 p-1.5 pr-3.5 shadow-[0_12px_36px_-10px_rgba(10,14,28,0.28)] backdrop-blur-xl transition-all hover:-translate-y-0.5 cursor-pointer"
      >
        <OwlMascot mood={mood} size={42} />
        <div className="text-left leading-tight">
          <div className="text-[11px] font-semibold text-ink">Tori</div>
          <div className="text-[10px] text-ink-muted">Floats on screen</div>
        </div>
      </button>
    </div>
  );
}
