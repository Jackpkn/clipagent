import type { Metadata, Viewport } from "next";
import {
  Bricolage_Grotesque,
  Fraunces,
  JetBrains_Mono,
} from "next/font/google";
import { TooltipProvider } from "@/components/ui/tooltip";
import { getSiteUrl } from "@/lib/site-url";
import "./globals.css";

const bricolage = Bricolage_Grotesque({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-bricolage",
  display: "swap",
});

const fraunces = Fraunces({
  subsets: ["latin"],
  weight: ["400", "500"],
  style: ["normal", "italic"],
  variable: "--font-fraunces",
  display: "swap",
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["400", "500", "600"],
  variable: "--font-jetbrains",
  display: "swap",
});

const siteUrl = getSiteUrl();

export const metadata: Metadata = {
  metadataBase: new URL(siteUrl),
  applicationName: "Tori",
  title: {
    default: "Tori | Floating macOS AI Owl Companion",
    template: "%s | Tori",
  },
  description:
    "Native macOS floating 3D owl AI companion with 60fps eye tracking, copy-to-ask PDF and URL reader, streaming Markdown output, safe agentic shell, and Vertex AI, Gemini, or local Ollama support.",
  keywords: [
    "Tori",
    "macOS AI companion",
    "floating owl assistant",
    "SwiftUI macOS app",
    "Gemini macOS",
    "Ollama macOS",
    "screen snip AI",
    "agentic shell macOS",
  ],
  alternates: {
    canonical: "/",
  },
  openGraph: {
    type: "website",
    url: "/",
    siteName: "Tori",
    title: "Tori | Floating macOS AI Owl Companion",
    description:
      "Copy any text, PDF, or link, snip any screen region, stream Markdown answers, and approve shell actions with a floating 3D owl on macOS.",
  },
  twitter: {
    card: "summary_large_image",
    title: "Tori | Floating macOS AI Owl Companion",
    description:
      "Floating 3D owl AI companion for macOS with streaming Markdown, PDF/URL Q&A, Gatekeeper privacy, and Vertex AI, Gemini, or local Ollama.",
  },
};

export const viewport: Viewport = {
  themeColor: "#060913",
  colorScheme: "dark",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html
      lang="en"
      className={`dark ${bricolage.variable} ${fraunces.variable} ${jetbrainsMono.variable}`}
      suppressHydrationWarning
    >
      <body className="min-h-dvh bg-canvas text-ink antialiased selection:bg-sapphire/30 selection:text-ink">
        <TooltipProvider delay={150}>{children}</TooltipProvider>
      </body>
    </html>
  );
}
