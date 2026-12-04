"use client";

import { useState, type MouseEvent } from "react";
import { ArrowUpRight } from "lucide-react";
import { ASK_AI_LINKS, TORI_LINKS, TORI_VERSION } from "@/data/tori";

interface FooterLink {
  label: string;
  href: string;
  external?: boolean;
}

interface FooterColumn {
  heading: string;
  links: FooterLink[];
}

const FOOTER_COLUMNS: FooterColumn[] = [
  {
    heading: "Product",
    links: [
      { label: "Point & Ask", href: "#point" },
      { label: "Copy & Snip", href: "#copy" },
      { label: "Voice & Apps", href: "#voice" },
      { label: "Local Memory", href: "#memory" },
      { label: "Privacy", href: "#privacy" },
    ],
  },
  {
    heading: "Install",
    links: [
      { label: "Download macOS .dmg", href: TORI_LINKS.dmgDownload, external: true },
      { label: "Build from Source", href: "#download" },
      { label: `Releases (${TORI_VERSION})`, href: TORI_LINKS.releaseTag, external: true },
      { label: "CLI Reference", href: "#download" },
    ],
  },
  {
    heading: "Backends",
    links: [
      { label: "Vertex AI", href: "#privacy" },
      { label: "Gemini API Key", href: "#privacy" },
      { label: "Local Ollama", href: "#privacy" },
      { label: "Offline Mode", href: "#privacy" },
    ],
  },
  {
    heading: "Open Source",
    links: [
      { label: "GitHub", href: TORI_LINKS.github, external: true },
      { label: "Issues", href: TORI_LINKS.issues, external: true },
      ...ASK_AI_LINKS.map((item) => ({
        label: item.label,
        href: item.href,
        external: true,
      })),
    ],
  },
];

const WORDMARK_LETTERS = ["T", "o", "r", "i"] as const;

function buildLetterCastShadow(letterOffset: number, lightX: number, lightY: number): string {
  // Direction vector pointing away from the owl lantern above the wordmark.
  const dx = letterOffset - lightX;
  const dy = 0.68 - lightY * 0.25;
  const layers: string[] = [];
  const steps = 11;

  for (let i = 1; i <= steps; i++) {
    const t = i / steps;
    const x = (dx * t * 34).toFixed(1);
    const y = (dy * t * 38 + i * 2.2).toFixed(1);
    const blur = (4 + t * 24).toFixed(1);
    const alpha = (0.48 * Math.pow(1 - t * 0.72, 1.35)).toFixed(3);
    layers.push(`${x}px ${y}px ${blur}px rgba(2, 3, 8, ${alpha})`);
  }

  // Subtle warm amber bounce directly beneath the lit top rim.
  const glowX = (dx * -4).toFixed(1);
  layers.push(`${glowX}px -2px 18px rgba(245, 158, 11, 0.24)`);
  layers.push(`0px 0px 38px rgba(217, 119, 6, 0.14)`);
  return layers.join(", ");
}

export function SiteFooter() {
  // Normalized light offset (-1..1 horizontally, -1..1 vertically) centered on the perched owl.
  const [light, setLight] = useState({ x: 0, y: 0, active: false });

  function handlePointerMove(e: MouseEvent<HTMLElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const nx = ((e.clientX - rect.left) / rect.width) * 2 - 1;
    const ny = ((e.clientY - rect.top) / rect.height) * 2 - 1;
    setLight({
      x: Math.max(-1, Math.min(1, nx)),
      y: Math.max(-1, Math.min(1, ny)),
      active: true,
    });
  }

  function handlePointerLeave() {
    setLight({ x: 0, y: 0, active: false });
  }

  const lanternShiftX = light.x * 38;
  const lanternShiftY = light.y * 10;
  const beamCenterX = 50 + light.x * 18;

  return (
    <footer
      onMouseMove={handlePointerMove}
      onMouseLeave={handlePointerLeave}
      className="relative overflow-hidden border-t border-white/10 bg-[#08090f] px-5 pt-16 pb-10 text-white sm:px-8 sm:pt-20"
    >
      {/* Ambient twilight sky rim + cursor-reactive warm owl lantern */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          background: [
            `radial-gradient(64% 48% at ${beamCenterX}% 54%, rgba(245, 158, 11, 0.20) 0%, rgba(217, 119, 6, 0.08) 38%, rgba(8, 9, 15, 0) 76%)`,
            "radial-gradient(52% 40% at 50% 0%, rgba(37, 99, 235, 0.16) 0%, rgba(8, 9, 15, 0) 70%)",
          ].join(", "),
          transition: light.active ? "none" : "background 450ms ease",
        }}
      />

      <div className="relative z-10 mx-auto max-w-5xl">
        {/* Top high-contrast 4-column editorial link grid */}
        <div className="grid grid-cols-2 gap-x-8 gap-y-10 pb-16 sm:grid-cols-4 sm:pb-20">
          {FOOTER_COLUMNS.map((col) => (
            <div key={col.heading} className="space-y-4">
              <h3 className="font-mono text-[11px] font-semibold tracking-[0.16em] text-amber-300/75 uppercase">
                {col.heading}
              </h3>
              <ul className="space-y-2.5">
                {col.links.map((link) => (
                  <li key={link.label}>
                    <a
                      href={link.href}
                      target={link.external ? "_blank" : undefined}
                      rel={link.external ? "noreferrer" : undefined}
                      className="group inline-flex items-center gap-1 text-sm text-slate-300/85 transition-colors hover:text-amber-100"
                    >
                      <span>{link.label}</span>
                      {link.external && (
                        <ArrowUpRight
                          className="size-3 text-slate-500 transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-amber-300"
                          aria-hidden="true"
                        />
                      )}
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        {/* Centerpiece: Perched Tori Owl lantern + radial-lit Fraunces wordmark */}
        <div className="relative flex flex-col items-center pt-4 pb-10 sm:pt-6 sm:pb-14">
          {/* Faint moonlight horizon branch behind the owl */}
          <div
            aria-hidden="true"
            className="pointer-events-none absolute top-[104px] h-px w-full max-w-xl"
            style={{
              background:
                "linear-gradient(90deg, rgba(255,255,255,0) 0%, rgba(148,163,184,0.16) 28%, rgba(251,191,36,0.42) 50%, rgba(148,163,184,0.16) 72%, rgba(255,255,255,0) 100%)",
            }}
          />

          {/* Glowing Owl as physical light source */}
          <div
            className="relative z-20 mb-[-1.15rem] flex items-center justify-center sm:mb-[-1.75rem]"
            style={{
              transform: `translate3d(${(lanternShiftX * 0.28).toFixed(1)}px, ${(lanternShiftY * 0.25).toFixed(1)}px, 0)`,
              transition: light.active ? "transform 110ms linear" : "transform 500ms cubic-bezier(0.22,1,0.36,1)",
            }}
          >
            {/* Outer warm amber halo */}
            <div
              aria-hidden="true"
              className="pointer-events-none absolute h-40 w-40 rounded-full blur-3xl sm:h-48 sm:w-48"
              style={{
                background:
                  "radial-gradient(circle, rgba(251, 191, 36, 0.42) 0%, rgba(217, 119, 6, 0.16) 52%, rgba(8, 9, 15, 0) 76%)",
              }}
            />
            {/* Cool sapphire moon rim behind halo */}
            <div
              aria-hidden="true"
              className="pointer-events-none absolute -top-4 h-28 w-52 rounded-full bg-blue-500/15 blur-2xl"
            />
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src="/owl/companion.png"
              alt="Tori owl perched in twilight lantern light"
              width={112}
              height={112}
              decoding="async"
              className="tori-float relative z-10 h-24 w-24 object-contain drop-shadow-[0_0_26px_rgba(245,158,11,0.55)] sm:h-28 sm:w-28"
            />
          </div>

          {/* Massive Fraunces wordmark lit from the owl above with radial cast shadows */}
          <div className="relative z-10 select-none text-center" aria-label="Tori">
            {/* Soft lantern light cone washing down across the top of the letters */}
            <div
              aria-hidden="true"
              className="pointer-events-none absolute -top-8 left-1/2 h-44 w-[min(92vw,52rem)] -translate-x-1/2 blur-3xl"
              style={{
                background: `radial-gradient(50% 60% at ${50 + light.x * 16}% 15%, rgba(251, 191, 36, 0.24) 0%, rgba(217, 119, 6, 0.08) 46%, rgba(8, 9, 15, 0) 78%)`,
              }}
            />

            <div className="relative inline-flex items-baseline justify-center font-serif leading-[0.86] tracking-[-0.045em]">
              {WORDMARK_LETTERS.map((letter, idx) => {
                // Symmetric horizontal positions across the 4 letters: -1.35, -0.45, +0.45, +1.35
                const letterPos = (idx - 1.5) * 0.9;
                const castShadow = buildLetterCastShadow(letterPos, light.x * 0.75, light.y * 0.5);
                return (
                  <span
                    key={`${letter}-${idx}`}
                    className="relative inline-block"
                    style={{
                      fontSize: "clamp(5.2rem, 19vw, 15.2rem)",
                      fontVariationSettings: '"SOFT" 40, "opsz" 144',
                    }}
                  >
                    {/* Cast shadow layer */}
                    <span
                      aria-hidden="true"
                      className="pointer-events-none absolute inset-0 text-transparent"
                      style={{
                        textShadow: castShadow,
                        transition: light.active ? "none" : "text-shadow 450ms ease",
                      }}
                    >
                      {letter}
                    </span>
                    {/* Lit metallic Fraunces glyph */}
                    <span
                      className="relative bg-clip-text text-transparent"
                      style={{
                        backgroundImage:
                          "linear-gradient(180deg, #fffbeb 0%, #fde68a 22%, #c98636 58%, #473222 88%, #1d181c 100%)",
                      }}
                    >
                      {letter}
                    </span>
                  </span>
                );
              })}
            </div>
          </div>
        </div>

        {/* Minimal bottom meta row */}
        <div className="flex flex-col items-center justify-between gap-3 border-t border-white/10 pt-6 text-xs text-slate-400 sm:flex-row">
          <div className="flex items-center gap-2.5">
            <span
              className="flex h-5 w-5 items-center justify-center rounded-full border border-amber-400/30 bg-white/[0.06]"
              aria-hidden="true"
            >
              <span className="flex items-center gap-0.5">
                <span className="h-1 w-1 rounded-full bg-amber-400 shadow-[0_0_6px_rgba(251,191,36,0.9)]" />
                <span className="h-1 w-1 rounded-full bg-amber-400 shadow-[0_0_6px_rgba(251,191,36,0.9)]" />
              </span>
            </span>
            <span className="font-mono">
              © 2026 Tori · Local-First macOS AI Assistant
            </span>
          </div>
          <span className="font-mono text-slate-400/90">
            Open Source · Local-Only Privacy
          </span>
        </div>
      </div>
    </footer>
  );
}
