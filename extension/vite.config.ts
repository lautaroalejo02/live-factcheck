import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { build, type Plugin as EsbuildPlugin } from "esbuild";
import { defineConfig, type Plugin } from "vite";

const root = fileURLToPath(new URL(".", import.meta.url));

function stripModuleCrossorigin(): Plugin {
  return {
    name: "strip-module-crossorigin",
    transformIndexHtml(html) {
      return html.replaceAll(" crossorigin", "");
    },
  };
}

/** Mirror Vite's `?inline` CSS import for the esbuild-built overlay: the file text as a string. */
function inlineCss(): EsbuildPlugin {
  return {
    name: "inline-css",
    setup(pluginBuild) {
      pluginBuild.onResolve({ filter: /\.css\?inline$/ }, (args) => ({
        path: resolve(args.resolveDir, args.path.replace(/\?inline$/, "")),
        namespace: "inline-css",
      }));
      pluginBuild.onLoad({ filter: /.*/, namespace: "inline-css" }, (args) => ({
        contents: readFileSync(args.path, "utf8"),
        loader: "text",
      }));
    },
  };
}

/**
 * The overlay is injected with `chrome.scripting.executeScript({ files })`, which runs
 * classic scripts only. Rollup would split it into ES chunks shared with the side
 * panel, so it is bundled on its own as one IIFE with React inside.
 */
async function buildOverlay(): Promise<string> {
  const result = await build({
    entryPoints: [resolve(root, "src/overlay/main.tsx")],
    bundle: true,
    format: "iife",
    write: false,
    target: "chrome120",
    platform: "browser",
    jsx: "automatic",
    minify: true,
    legalComments: "none",
    define: { "process.env.NODE_ENV": JSON.stringify("production") },
    plugins: [inlineCss()],
  });
  const file = result.outputFiles[0];
  if (!file) {
    throw new Error("overlay bundle was empty");
  }
  return file.text;
}

function extensionAssets(): Plugin {
  return {
    name: "extension-assets",
    async generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "manifest.json",
        source: readFileSync(resolve(root, "manifest.json"), "utf8"),
      });
      const worklet = await build({
        entryPoints: [resolve(root, "src/capture/pcm-worklet.ts")],
        bundle: true,
        format: "iife",
        write: false,
        target: "chrome120",
        platform: "browser",
        legalComments: "none",
      });
      const file = worklet.outputFiles[0];
      if (!file) {
        throw new Error("pcm worklet bundle was empty");
      }
      this.emitFile({ type: "asset", fileName: "pcm-worklet.js", source: file.text });
      this.emitFile({ type: "asset", fileName: "overlay.js", source: await buildOverlay() });
    },
  };
}

export default defineConfig({
  base: "./",
  plugins: [react(), stripModuleCrossorigin(), extensionAssets()],
  build: {
    outDir: "dist",
    emptyOutDir: true,
    target: "chrome120",
    modulePreload: { polyfill: false },
    rollupOptions: {
      input: {
        sidepanel: resolve(root, "sidepanel.html"),
        offscreen: resolve(root, "offscreen.html"),
        background: resolve(root, "src/background/service-worker.ts"),
      },
      output: {
        entryFileNames: "[name].js",
        chunkFileNames: "chunks/[name].js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});
