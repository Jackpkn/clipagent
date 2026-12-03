import { DownloadSection } from "@/components/sections/download-section";
import { FeatureStories } from "@/components/sections/feature-stories";
import { HeroSection } from "@/components/sections/hero-section";
import { PrivacySection } from "@/components/sections/privacy-section";
import { SiteFooter } from "@/components/sections/site-footer";
import { SiteHeader } from "@/components/sections/site-header";
import { FloatingOwl } from "@/components/shared/floating-owl";

export default function HomePage() {
  return (
    <div className="min-h-dvh bg-canvas text-ink">
      <SiteHeader />
      <main>
        <HeroSection />
        <FeatureStories />
        <PrivacySection />
        <DownloadSection />
      </main>
      <SiteFooter />
      <FloatingOwl />
    </div>
  );
}
