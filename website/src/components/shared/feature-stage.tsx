"use client";

import type { ReactNode } from "react";
import { ToriShaderStage, type ToriShaderVariant } from "@/components/shaders/tori-shader-stage";
import { cn } from "@/lib/utils";

export interface FeatureStageProps {
  /** Drop a recording into website/public/demos/<name>.mp4 and set DEMO_VIDEOS.<key> to auto-play it here. */
  videoSrc?: string | null;
  shader?: ToriShaderVariant;
  badge?: string;
  children: ReactNode;
  className?: string;
}

export function FeatureStage({
  videoSrc,
  shader,
  badge,
  children,
  className,
}: FeatureStageProps) {
  return (
    <div
      className={cn(
        "relative isolate overflow-hidden rounded-[28px] border border-hairline shadow-[0_30px_90px_-36px_rgba(10,14,28,0.22)]",
        shader ? "bg-[#060913]" : "bg-lifted",
        className
      )}
    >
      {shader ? (
        <div className="pointer-events-none absolute inset-0 z-0">
          <ToriShaderStage variant={shader} className="h-full w-full" />
          <div className="absolute inset-0 bg-[radial-gradient(ellipse_78%_68%_at_50%_46%,rgba(6,9,19,0.28)_0%,rgba(6,9,19,0.58)_100%)]" />
        </div>
      ) : null}

      {badge ? (
        <div className="pointer-events-none absolute top-4 left-4 z-20 inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-black/50 px-3 py-1 font-mono text-[11px] text-white/90 backdrop-blur-md">
          <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
          <span>{badge}</span>
        </div>
      ) : null}

      <div className="relative z-10 w-full">
        {videoSrc ? (
          <video
            src={videoSrc}
            autoPlay
            loop
            muted
            playsInline
            className="aspect-[16/10] w-full object-cover"
          />
        ) : (
          children
        )}
      </div>
    </div>
  );
}
