// After `vite build --mode public`: drop what only the custom-view builder needs (the DuckDB
// engine and the permit-level parquet), so the public site is the map and its aggregates.
import { rmSync, existsSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const out = join(dirname(fileURLToPath(import.meta.url)), "..", "dist-public");
for (const p of ["duckdb", "data/permits_public.parquet"]) rmSync(join(out, p), { recursive: true, force: true });
// GitHub Pages runs Jekyll unless told not to
writeFileSync(join(out, ".nojekyll"), "");

const size = (p) => (statSync(p).isDirectory() ? readdirSync(p).reduce((a, f) => a + size(join(p, f)), 0) : statSync(p).size);
if (existsSync(out)) console.log(`dist-public: ${(size(out) / 1e6).toFixed(1)} MB`);
