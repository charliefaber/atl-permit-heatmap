import { defineConfig, transformWithEsbuild, type Plugin } from "vite";
import { resolve } from "node:path";
import { readFileSync } from "node:fs";

// Vite leaves whitespace in ES library builds (for re-bundlers); this one is loaded by browsers
// directly from a <script type="module">, so minify it fully.
const minifyLib: Plugin = {
  name: "minify-lib",
  renderChunk: (code, chunk) => transformWithEsbuild(code, chunk.fileName, { minify: true, format: "esm", target: "es2022" }),
};

// Library mode would inline MapLibre's 520 KB worker as base64 inside the component; ship it as
// a sibling file instead (loaded in parallel, cached on its own).
const WORKER_ID = "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
const workerFile: Plugin = {
  name: "maplibre-worker-file",
  enforce: "pre",
  resolveId: (id) => (id === WORKER_ID ? "\0maplibre-worker" : null),
  load(id) {
    if (id !== "\0maplibre-worker") return null;
    this.emitFile({
      type: "asset",
      fileName: "maplibre-gl-worker.mjs",
      source: readFileSync(resolve(__dirname, "node_modules/maplibre-gl/dist/maplibre-gl-worker.mjs")),
    });
    return `export default new URL("./maplibre-gl-worker.mjs", import.meta.url).href;`;
  },
};

// BASE_PATH sets the public path for a subpath deploy, e.g. BASE_PATH=/projects/permits/ npm run build.
// The default "./" makes the build relocatable.
export default defineConfig(({ mode }) => ({
  base: process.env.BASE_PATH ?? "./",
  plugins: mode === "lib" ? [workerFile, minifyLib] : [],
  build:
    mode === "lib"
      ? {
          outDir: "dist/lib",
          emptyOutDir: true,
          copyPublicDir: false,
          minify: true,
          lib: { entry: resolve(__dirname, "src/lib.ts"), formats: ["es"], fileName: () => "atl-permit-map.js" },
        }
      : {
          outDir: "dist",
          emptyOutDir: true,
          rollupOptions: {
            input: { main: resolve(__dirname, "index.html"), methodology: resolve(__dirname, "methodology.html") },
          },
        },
  server: { port: 5173 },
}));
