"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useReducedMotion } from "@/hooks/use-reduced-motion";

export interface WaveWordmarkProps {
  text?: string;
  letterRgb?: [number, number, number];
  liftPx?: number;
  className?: string;
}

interface CharState {
  intensity: number;
  tilt: number;
}

/**
 * Transparent interactive Gaussian wave wordmark for Tori's twilight footer.
 */
export function WaveWordmark({
  text = "tori",
  letterRgb = [246, 239, 228],
  liftPx = 16,
  className = "",
}: WaveWordmarkProps) {
  const letters = Array.from(text);
  const reducedMotion = useReducedMotion();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const letterRefs = useRef<Array<HTMLSpanElement | null>>([]);
  const metricsRef = useRef<Array<{ centerX: number; width: number }>>([]);
  const [states, setStates] = useState<CharState[]>(() =>
    letters.map(() => ({ intensity: 0, tilt: 0 }))
  );

  const measure = useCallback(() => {
    const box = containerRef.current?.getBoundingClientRect();
    if (!box) return;
    metricsRef.current = Array.from(text).map((_, i) => {
      const el = letterRefs.current[i];
      if (!el) return { centerX: 0, width: 90 };
      const r = el.getBoundingClientRect();
      return { centerX: r.left - box.left + r.width / 2, width: r.width };
    });
  }, [text]);

  useEffect(() => {
    measure();
    window.addEventListener("resize", measure, { passive: true });
    return () => window.removeEventListener("resize", measure);
  }, [measure]);

  const handleMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const box = containerRef.current?.getBoundingClientRect();
    if (!box) return;
    if (metricsRef.current.length !== letters.length) measure();
    const x = e.clientX - box.left;

    setStates(
      letters.map((_, i) => {
        const m = metricsRef.current[i];
        if (!m || m.width <= 0) return { intensity: 0, tilt: 0 };
        const dx = x - m.centerX;
        const radius = Math.max(m.width * 1.9, 130);
        const sigma = radius * 0.52;
        const intensity = Math.exp(-(dx * dx) / (2 * sigma * sigma));
        const tilt = reducedMotion
          ? 0
          : Math.max(-1, Math.min(1, dx / radius)) * 4.5 * intensity;
        return { intensity, tilt };
      })
    );
  };

  const [r, g, b] = letterRgb;

  return (
    <div
      ref={containerRef}
      onPointerEnter={measure}
      onPointerMove={handleMove}
      onPointerLeave={() =>
        setStates(letters.map(() => ({ intensity: 0, tilt: 0 })))
      }
      className={`relative select-none overflow-hidden py-6 text-center leading-[0.88] ${className}`}
    >
      <div className="relative z-10 inline-flex items-baseline justify-center">
        {letters.map((ch, idx) => {
          const st = states[idx] ?? { intensity: 0, tilt: 0 };
          const alpha = 0.28 + st.intensity * 0.72;
          return (
            <span
              key={`${ch}-${idx}`}
              ref={(el) => {
                letterRefs.current[idx] = el;
              }}
              className="inline-block cursor-default px-[0.02em] text-[clamp(4.4rem,14vw,11rem)] font-bold tracking-[-0.055em] will-change-transform"
              style={{
                color: `rgba(${r}, ${g}, ${b}, ${alpha.toFixed(3)})`,
                transform: `translate3d(0, ${(-st.intensity * liftPx).toFixed(2)}px, 0) scale(${(
                  1 +
                  st.intensity * 0.06
                ).toFixed(3)}) rotate(${st.tilt.toFixed(2)}deg)`,
                transition:
                  "transform 220ms cubic-bezier(0.22, 1, 0.36, 1), color 180ms ease",
              }}
            >
              {ch === " " ? "\u00A0" : ch}
            </span>
          );
        })}
      </div>
    </div>
  );
}
