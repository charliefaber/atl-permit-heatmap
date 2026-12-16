import { defineConfig } from "vite";
import { resolve } from "node:path";

// BASE_PATH sets the public path for a subpath deploy, e.g. BASE_PATH=/projects/permits/ npm run build.
// The default "./" makes the build relocatable.
export default defineConfig(({ mode }) => ({
  base: process.env.BASE_PATH ?? "./",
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
