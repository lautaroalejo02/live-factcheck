import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { build } from "esbuild";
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
