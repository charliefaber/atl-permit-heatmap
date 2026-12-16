// Copies the DuckDB-WASM engine into public/duckdb so it is self-hosted (no CDN) and loaded
// only when a reader opens the custom-view builder. Runs before dev and build.
import { copyFileSync, mkdirSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const src = join(root, "node_modules", "@duckdb", "duckdb-wasm", "dist");
const out = join(root, "public", "duckdb");
mkdirSync(out, { recursive: true });
for (const f of ["duckdb-mvp.wasm", "duckdb-eh.wasm", "duckdb-browser-mvp.worker.js", "duckdb-browser-eh.worker.js"]) {
  const dst = join(out, f);
  if (!existsSync(dst)) copyFileSync(join(src, f), dst);
}
