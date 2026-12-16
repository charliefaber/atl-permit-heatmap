// After `vite build`: the site ships the map's aggregates only, not the permit-level parquet
// that `make export` also writes (kept locally for analysis).
import { rmSync, existsSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const out = join(dirname(fileURLToPath(import.meta.url)), "..", "dist");
for (const p of ["data/permits_public.parquet"]) rmSync(join(out, p), { recursive: true, force: true });
// GitHub Pages runs Jekyll unless told not to
writeFileSync(join(out, ".nojekyll"), "");

const size = (p) => (statSync(p).isDirectory() ? readdirSync(p).reduce((a, f) => a + size(join(p, f)), 0) : statSync(p).size);
if (existsSync(out)) console.log(`dist: ${(size(out) / 1e6).toFixed(1)} MB`);
