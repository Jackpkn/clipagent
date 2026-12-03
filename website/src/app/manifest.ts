import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Tori | Floating macOS AI Owl Companion",
    short_name: "Tori",
    description:
      "Native macOS floating 3D owl AI companion with copy-to-ask PDF and URL Q&A, streaming Markdown, and safe shell actions.",
    start_url: "/",
    display: "standalone",
    background_color: "#ffffff",
    theme_color: "#ffffff",
    icons: [
      {
        src: "/icon.svg",
        sizes: "any",
        type: "image/svg+xml",
      },
      {
        src: "/apple-icon.png",
        sizes: "180x180",
        type: "image/png",
      },
    ],
  };
}
