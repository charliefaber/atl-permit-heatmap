// Renders docs/METHODOLOGY.md (copied into data/ by `make export`).
import { marked } from "marked";

const el = document.getElementById("doc")!;
fetch(new URL("data/METHODOLOGY.md", document.baseURI))
  .then((r) => {
    if (!r.ok) throw new Error(String(r.status));
    return r.text();
  })
  .then(async (md) => {
    // The markdown is our own committed file; still drop raw HTML for safety.
    el.innerHTML = await marked.parse(md.replace(/<\/?[a-z][^>]*>/gi, ""));
  })
  .catch((e) => {
    el.textContent = `Couldn't load the methodology (${e}).`;
  });
