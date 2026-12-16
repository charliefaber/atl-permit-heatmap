// Standalone page and iframe embed (?embed=1).
import "./element";

const params = new URLSearchParams(location.search);
const el = document.querySelector("atl-permit-map")!;
if (params.get("embed") === "1") {
  document.documentElement.classList.add("embed");
  el.setAttribute("embed", "");
  el.setAttribute("controls", params.get("controls") ?? "minimal");
  const post = () =>
    window.parent.postMessage({ type: "atl-permit-map:height", height: document.documentElement.scrollHeight }, "*");
  new ResizeObserver(post).observe(document.body);
  addEventListener("load", post);
}
for (const k of ["theme", "metric", "quarter", "height"]) {
  const v = params.get(k);
  if (v) el.setAttribute(k, v);
}
