import { ImageResponse } from "next/og";

export const alt = "Tori | Your Mac assistant at your fingertips";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

const CAPABILITIES = [
  "Point & Ask",
  "Hold Fn Voice & Dictation",
  "Copy PDF & Snip",
  "Local Memory",
  "Cloud or 100% Offline",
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
          backgroundColor: "#ffffff",
          backgroundImage:
            "radial-gradient(circle at 82% 18%, rgba(59, 130, 246, 0.24), transparent 46%), radial-gradient(circle at 18% 88%, rgba(251, 191, 36, 0.22), transparent 42%)",
          color: "#0a0a0e",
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
          <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
            <div
              style={{
                width: 48,
                height: 48,
                borderRadius: 9999,
                backgroundColor: "#0a0a0e",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                gap: 7,
              }}
            >
              <div
                style={{
                  width: 10,
                  height: 10,
                  borderRadius: 9999,
                  backgroundColor: "#fbbf24",
                }}
              />
              <div
                style={{
                  width: 10,
                  height: 10,
                  borderRadius: 9999,
                  backgroundColor: "#fbbf24",
                }}
              />
            </div>
            <span style={{ fontSize: 32, fontWeight: 700, letterSpacing: "-0.03em" }}>
              Tori
            </span>
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              padding: "10px 18px",
              borderRadius: 9999,
              border: "1px solid rgba(10,10,14,0.12)",
              backgroundColor: "#f7f8fa",
              fontSize: 18,
              color: "#464c58",
            }}
          >
            Open Source · macOS
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 20, maxWidth: 940 }}>
          <div
            style={{
              fontSize: 72,
              fontWeight: 700,
              lineHeight: 1.04,
              letterSpacing: "-0.045em",
            }}
          >
            Your Mac assistant at your fingertips.
          </div>
          <div style={{ fontSize: 27, lineHeight: 1.4, color: "#464c58", maxWidth: 820 }}>
            Point anywhere on screen, hold Fn to speak or dictate, and let Tori
            remember your work privately on your Mac.
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
          {CAPABILITIES.map((item) => (
            <div
              key={item}
              style={{
                padding: "9px 18px",
                borderRadius: 9999,
                border: "1px solid rgba(10,10,14,0.1)",
                backgroundColor: "#f7f8fa",
                fontSize: 17,
                color: "#0a0a0e",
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
