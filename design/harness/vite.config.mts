// Dev-only. Builds the panel components with hand-made state for screenshots.
// Run from extension/: npx vite build --config ../design/harness/vite.config.mts
// The config lives outside extension/, so it borrows the plugin from extension/node_modules.
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const extension = resolve(here, "../../extension");
const requireFromExtension = createRequire(resolve(extension, "package.json"));
const react = (await import(pathToFileURL(requireFromExtension.resolve("@vitejs/plugin-react")).href)).default;

export default {
  root: here,
  base: "./",
  plugins: [react()],
  resolve: {
    alias: {
      react: resolve(extension, "node_modules/react"),
      "react-dom": resolve(extension, "node_modules/react-dom"),
    },
  },
  build: {
    outDir: process.env["HARNESS_OUT"] ?? resolve(here, "dist"),
    emptyOutDir: true,
    rollupOptions: { input: { index: resolve(here, "index.html"), overlay: resolve(here, "overlay.html") } },
  },
};
