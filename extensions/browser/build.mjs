import * as esbuild from "esbuild";
import { cpSync, mkdirSync, existsSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const distDir = resolve(__dirname, "dist");

if (!existsSync(distDir)) {
  mkdirSync(distDir, { recursive: true });
}

async function build() {
  console.log("Building PIME Browser Extension bundles...");

  // 1. Bundle Background Worker (ESM for MV3 service worker)
  await esbuild.build({
    entryPoints: [resolve(__dirname, "src/background.ts")],
    outfile: resolve(distDir, "background.js"),
    bundle: true,
    format: "esm",
    target: "chrome120",
    platform: "browser",
    sourcemap: true,
  });

  // 2. Bundle Content Script (IIFE for isolated content world)
  await esbuild.build({
    entryPoints: [resolve(__dirname, "src/content.ts")],
    outfile: resolve(distDir, "content.js"),
    bundle: true,
    format: "iife",
    target: "chrome120",
    platform: "browser",
    sourcemap: true,
  });

  // 3. Bundle Options Script (ESM for options.html)
  await esbuild.build({
    entryPoints: [resolve(__dirname, "src/options.ts")],
    outfile: resolve(distDir, "options.js"),
    bundle: true,
    format: "esm",
    target: "chrome120",
    platform: "browser",
    sourcemap: true,
  });

  // 4. Copy static assets (manifest.json, options.html)
  cpSync(resolve(__dirname, "manifest.json"), resolve(distDir, "manifest.json"));
  cpSync(resolve(__dirname, "src/options.html"), resolve(distDir, "options.html"));

  console.log("Build complete! Output in extensions/browser/dist/");
}

build().catch((err) => {
  console.error("Build failed:", err);
  process.exit(1);
});
