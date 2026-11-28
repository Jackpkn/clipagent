import { ImageResponse } from "next/og";

export const alt = "Tori | Floating macOS AI Owl Companion";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

const CAPABILITIES = [
  "3D Eye-Tracking Owl",
  "Finder PDF & URL Q&A",
  "Streaming Markdown",
  "Safe Agentic Shell",
  "Vertex · Gemini · Ollama",
];

export default function OpenGraphImage() {
  return new ImageResponse(
    (
      <div
        style={{
          width: "100%",
          height: "100%",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          padding: "64px 72px",
          backgroundColor: "#060913",
          backgroundImage:
            "radial-gradient(circle at 80% 18%, rgba(79, 134, 247, 0.34), transparent 48%), radial-gradient(circle at 20% 85%, rgba(245, 184, 65, 0.22), transparent 42%)",
          color: "#f6efe4",
          fontFamily: "system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 18 }}>
            <div
              style={{
                width: 54,
                height: 54,
                borderRadius: 15,
                background: "linear-gradient(145deg, #1b2b57, #070b18)",
                border: "1.5px solid rgba(246,239,228,0.2)",
                display: "flex",
                flexDirection: "column",
                alignItems: "center",
                justifyContent: "center",
                gap: 4,
              }}
            >
              <div style={{ display: "flex", gap: 6 }}>
                <div
                  style={{
                    width: 14,
                    height: 14,
                    borderRadius: "9999px",
                    backgroundColor: "#f6efe4",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  <div
                    style={{
                      width: 7,
                      height: 7,
                      borderRadius: "9999px",
                      backgroundColor: "#0b1020",
                    }}
                  />
                </div>
                <div
                  style={{
                    width: 14,
                    height: 14,
                    borderRadius: "9999px",
                    backgroundColor: "#f6efe4",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  <div
                    style={{
                      width: 7,
                      height: 7,
                      borderRadius: "9999px",
                      backgroundColor: "#0b1020",
                    }}
                  />
                </div>
              </div>
              <div
                style={{
                  width: 8,
                  height: 8,
                  borderRadius: 2,
                  backgroundColor: "#f5b841",
                  transform: "rotate(45deg)",
                }}
              />
            </div>

            <span
              style={{
                fontSize: 32,
                fontWeight: 700,
                letterSpacing: "-0.03em",
              }}
            >
              Tori
            </span>
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              padding: "10px 18px",
              borderRadius: 9999,
              border: "1px solid rgba(246,239,228,0.16)",
              backgroundColor: "rgba(12,18,34,0.75)",
              fontSize: 18,
              color: "#f5b841",
            }}
          >
            v1.4.0 · macOS .dmg
          </div>
        </div>

        <div
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 20,
            maxWidth: 960,
          }}
        >
          <div
            style={{
              fontSize: 72,
              fontWeight: 700,
              lineHeight: 1.05,
              letterSpacing: "-0.04em",
            }}
          >
            A quiet owl that lives on your macOS desktop.
          </div>
          <div
            style={{
              fontSize: 27,
              lineHeight: 1.4,
              color: "#a5b0c7",
              maxWidth: 860,
            }}
          >
            Copy text, PDFs, or links, snip any screen region, stream Markdown
            answers, and run guarded shell or Gmail actions.
          </div>
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: 12,
            flexWrap: "wrap",
          }}
        >
          {CAPABILITIES.map((item) => (
            <div
              key={item}
              style={{
                padding: "9px 18px",
                borderRadius: 9999,
                border: "1px solid rgba(226,232,240,0.16)",
                backgroundColor: "rgba(12,18,34,0.82)",
                fontSize: 17,
                color: "#dce3f0",
              }}
            >
              {item}
            </div>
          ))}
        </div>
      </div>
    ),
    { ...size }
  );
}
