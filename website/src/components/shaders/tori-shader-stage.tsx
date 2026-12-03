"use client";

import { useEffect, useRef, useState } from "react";
import { Swirl } from "@paper-design/shaders-react";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { cn } from "@/lib/utils";

export type ToriShaderVariant =
  | "midnight-swirl"
  | "download-swirl"
  | "footer-swirl";

export interface ToriShaderStageProps {
  variant: ToriShaderVariant;
  speed?: number;
  paused?: boolean;
  className?: string;
}

const FALLBACKS: Record<ToriShaderVariant, string> = {
  "midnight-swirl":
    "linear-gradient(135deg, #1d4ed8 0%, #3b82f6 42%, #93c5fd 78%, #eff6ff 100%)",
  "download-swirl":
    "linear-gradient(135deg, #2563eb 0%, #60a5fa 48%, #c7d2fe 82%, #fef3c7 100%)",
  "footer-swirl":
    "linear-gradient(180deg, #eff6ff 0%, #dbeafe 55%, #bfdbfe 100%)",
};

const FULL_SIZE_STYLE = { width: "100%", height: "100%" } as const;

/**
 * Luminous Daylight Sky Paper Shaders wrapper for Tori.
 * Renders a vibrant sky-blue / cloud-white swirl with zero dark/black fallbacks.
 */
export function ToriShaderStage({
  variant,
  speed,
  paused = false,
  className,
}: ToriShaderStageProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [isVisible, setIsVisible] = useState(true);
  const reducedMotion = useReducedMotion();

  useEffect(() => {
    const node = containerRef.current;
    if (!node) return;
    const observer = new IntersectionObserver(
      (entries) => setIsVisible(Boolean(entries[0]?.isIntersecting)),
      { rootMargin: "160px 0px", threshold: 0.01 }
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  const active = isVisible && !paused && !reducedMotion;

  return (
    <div
      ref={containerRef}
      aria-hidden="true"
      className={cn(
        "pointer-events-none relative h-full w-full overflow-hidden",
        className
      )}
      style={{ background: FALLBACKS[variant] }}
    >
      {variant === "midnight-swirl" ? (
        <Swirl
          colorBack="#dbeafe"
          colors={["#1d4ed8", "#3b82f6", "#7dd3fc", "#f8fafc"]}
          bandCount={4}
          twist={0.48}
          center={0.18}
          proportion={0.52}
          softness={0.88}
          noise={0.16}
          noiseFrequency={0.32}
          scale={1.15}
          speed={active ? (speed ?? 0.3) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {variant === "download-swirl" ? (
        <Swirl
          colorBack="#eff6ff"
          colors={["#2563eb", "#60a5fa", "#a5b4fc", "#fde68a"]}
          bandCount={3}
          twist={0.38}
          center={0.22}
          proportion={0.48}
          softness={0.9}
          noise={0.14}
          noiseFrequency={0.28}
          scale={1.25}
          speed={active ? (speed ?? 0.24) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {variant === "footer-swirl" ? (
        <Swirl
          colorBack="#f8fafc"
          colors={["#60a5fa", "#93c5fd", "#c7d2fe", "#fef3c7"]}
          bandCount={3}
          twist={0.35}
          center={0.25}
          proportion={0.5}
          softness={0.92}
          noise={0.12}
          noiseFrequency={0.25}
          scale={1.3}
          speed={active ? (speed ?? 0.2) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}
    </div>
  );
}
