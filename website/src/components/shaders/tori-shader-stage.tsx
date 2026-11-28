"use client";

import { useEffect, useRef, useState } from "react";
import { Swirl } from "@paper-design/shaders-react";
// Alternative Paper Shaders kept commented out for easy swapping later:
// import { GodRays, GrainGradient, NeuroNoise } from "@paper-design/shaders-react";
import { useReducedMotion } from "@/hooks/use-reduced-motion";
import { cn } from "@/lib/utils";

export type ToriShaderVariant =
  | "midnight-swirl"
  | "download-swirl"
  | "footer-swirl";
// Commented-out alternative variants:
// | "twilight-rays"
// | "neural-night"
// | "moonlit-grain"

export interface ToriShaderStageProps {
  variant: ToriShaderVariant;
  speed?: number;
  paused?: boolean;
  className?: string;
}

const FALLBACKS: Record<ToriShaderVariant, string> = {
  "midnight-swirl":
    "radial-gradient(circle at 50% 35%, rgba(59, 130, 246, 0.36), rgba(129, 140, 248, 0.18) 50%, #060913 85%)",
  "download-swirl":
    "radial-gradient(ellipse 80% 70% at 50% 50%, rgba(79, 134, 247, 0.24), #090e1c 80%)",
  "footer-swirl":
    "radial-gradient(ellipse 90% 65% at 50% 100%, rgba(59, 130, 246, 0.34), rgba(99, 102, 241, 0.18) 48%, #060913 85%)",
};

const FULL_SIZE_STYLE = { width: "100%", height: "100%" } as const;

/**
 * Nocturnal Midnight Swirl Paper Shaders wrapper for Tori.
 * Mount inside an `isolate` container at `z-0` with foreground content at `z-10`.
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
      (entries) => {
        setIsVisible(Boolean(entries[0]?.isIntersecting));
      },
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
          colorBack="#060913"
          colors={["#1d4ed8", "#4f86f7", "#6366f1", "#f5b841"]}
          bandCount={4}
          twist={0.55}
          center={0.18}
          proportion={0.5}
          softness={0.85}
          noise={0.22}
          noiseFrequency={0.35}
          scale={1.18}
          speed={active ? (speed ?? 0.34) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {variant === "download-swirl" ? (
        <Swirl
          colorBack="#080d1a"
          colors={["#172554", "#1d4ed8", "#4f86f7", "#f5b841"]}
          bandCount={3}
          twist={0.42}
          center={0.25}
          proportion={0.46}
          softness={0.9}
          noise={0.18}
          noiseFrequency={0.3}
          scale={1.35}
          speed={active ? (speed ?? 0.22) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {variant === "footer-swirl" ? (
        <Swirl
          colorBack="#060913"
          colors={["#1e3a8a", "#4f86f7", "#6366f1", "#f5b841"]}
          bandCount={4}
          twist={0.48}
          center={0.22}
          proportion={0.48}
          softness={0.88}
          noise={0.2}
          noiseFrequency={0.32}
          offsetY={0.45}
          scale={1.3}
          speed={active ? (speed ?? 0.24) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {/* Commented-out alternative shader presets:
      {variant === "twilight-rays" ? (
        <GodRays
          colorBack="#060913"
          colorBloom="#4f86f7"
          colors={["#4f86f7", "#818cf8", "#f5b841"]}
          density={0.46}
          spotty={0.32}
          midSize={0.34}
          midIntensity={0.48}
          intensity={0.72}
          bloom={0.5}
          offsetY={-0.38}
          scale={1.15}
          speed={active ? (speed ?? 0.36) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {variant === "neural-night" ? (
        <NeuroNoise
          colorFront="#f6efe4"
          colorMid="#4f86f7"
          colorBack="#060913"
          brightness={0.14}
          contrast={0.28}
          scale={1.1}
          speed={active ? (speed ?? 0.42) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}

      {variant === "moonlit-grain" ? (
        <GrainGradient
          colorBack="#060913"
          colors={["#1e3a8a", "#4f86f7", "#f5b841", "#0c1222"]}
          shape="blob"
          softness={0.76}
          intensity={0.48}
          noise={0.32}
          scale={1.15}
          speed={active ? (speed ?? 0.32) : 0}
          maxPixelCount={1440 * 900}
          style={FULL_SIZE_STYLE}
        />
      ) : null}
      */}
    </div>
  );
}
