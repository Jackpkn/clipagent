import { DownloadSection } from "@/components/sections/download-section";
import { FeaturesSection } from "@/components/sections/features-section";
import { HeroSection } from "@/components/sections/hero-section";
import { PlaygroundSection } from "@/components/sections/playground-section";
import { SiteFooter } from "@/components/sections/site-footer";
import { SiteHeader } from "@/components/sections/site-header";

export default function HomePage() {
  return (
    <div className="min-h-dvh bg-canvas text-ink">
      <SiteHeader />
      <main>
        <HeroSection />
        <PlaygroundSection />
        <FeaturesSection />
        <DownloadSection />
      </main>
      <SiteFooter />
    </div>
  );
}
