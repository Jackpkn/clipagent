"use client";

import Image from "next/image";
import { cn } from "@/lib/utils";

export type OwlMood = "idle" | "typing" | "thinking" | "done";

const MOOD_ASSET: Record<OwlMood, { src: string; alt: string }> = {
  idle: {
    src: "/owl/companion.apng",
    alt: "Tori 3D owl companion hovering in idle state",
  },
  typing: {
    src: "/owl/companion_typing.apng",
    alt: "Tori 3D owl leaning in and tracking typed words",
  },
  thinking: {
    src: "/owl/companion_thinking.apng",
    alt: "Tori 3D owl thinking while streaming an answer",
  },
  done: {
    src: "/owl/companion_done.apng",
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
 * Renders Tori's real animated 3D owl APNG assets with unoptimized delivery
 * so all native APNG animation frames play smoothly across modern browsers.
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
          "pointer-events-none absolute inset-4 rounded-full blur-2xl transition-colors duration-500",
          mood === "thinking" && "bg-sapphire/35",
          mood === "done" && "bg-amber-beak/30",
          (mood === "idle" || mood === "typing") && "bg-sapphire/25"
        )}
      />
      <Image
        key={asset.src}
        src={asset.src}
        alt={asset.alt}
        width={size}
        height={size}
        unoptimized
        priority={mood === "idle"}
        className="relative z-10 h-full w-full object-contain drop-shadow-[0_18px_36px_rgba(6,9,19,0.75)]"
      />
    </div>
  );
}
