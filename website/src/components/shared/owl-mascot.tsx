"use client";

import { cn } from "@/lib/utils";

export type OwlMood = "idle" | "typing" | "thinking" | "done";

const MOOD_ASSET: Record<OwlMood, { src: string; alt: string }> = {
  idle: {
    src: "/owl/companion.png",
    alt: "Tori 3D owl companion hovering in idle state",
  },
  typing: {
    src: "/owl/companion_typing.png",
    alt: "Tori 3D owl leaning in and tracking typed words",
  },
  thinking: {
    src: "/owl/companion_thinking.png",
    alt: "Tori 3D owl thinking while responding",
  },
  done: {
    src: "/owl/companion_done.png",
    alt: "Tori 3D owl smiling after completing an action",
  },
};

export interface OwlMascotProps {
  mood?: OwlMood;
  size?: number;
  floating?: boolean;
  className?: string;
}

/**
 * Renders Tori's animated 3D owl assets (.png APNG) via native <img> so every
 * frame plays reliably across Vercel CDN and all browsers with nosniff enabled.
 */
export function OwlMascot({
  mood = "idle",
  size = 160,
  floating = true,
  className,
}: OwlMascotProps) {
  const asset = MOOD_ASSET[mood];

  return (
    <div
      className={cn(
        "relative inline-flex items-center justify-center select-none",
        floating && "tori-float",
        className
      )}
      style={{ width: size, height: size }}
    >
      <div
        aria-hidden="true"
        className={cn(
          "pointer-events-none absolute inset-2 rounded-full blur-xl transition-colors duration-500",
          mood === "thinking" && "bg-sky-400/25",
          mood === "done" && "bg-amber-400/25",
          (mood === "idle" || mood === "typing") && "bg-blue-400/18"
        )}
      />
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        key={asset.src}
        src={asset.src}
        alt={asset.alt}
        width={size}
        height={size}
        decoding="async"
        className="relative z-10 h-full w-full object-contain drop-shadow-[0_12px_24px_rgba(30,64,175,0.18)]"
      />
    </div>
  );
}
