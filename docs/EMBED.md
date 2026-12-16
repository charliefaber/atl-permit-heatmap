# Embedding the map

Build the site with `make web-build` (or `make docker`). It produces:

- `web/dist/`: the standalone site (`index.html`, `methodology.html`, `data/`, `duckdb/`)
- `web/dist/lib/atl-permit-map.js`: the web component as one ES module (plus lazy chunks)

Serve `web/dist/` anywhere static. For a subpath, build with
`BASE_PATH=/projects/permits/ make web-build`; the default (`./`) is relocatable too.

## 1. Web component (recommended)

```html
<script type="module" src="https://example.com/permits/lib/atl-permit-map.js"></script>
<atl-permit-map
  data-base-url="https://example.com/permits/data/"
  quarter="2024Q3"
  metric="change"
  height="560"
  theme="auto"
  controls="minimal"></atl-permit-map>
```

| attribute | values | default |
|---|---|---|
| `data-base-url` | URL of the `data/` folder | `data/` relative to the page |
| `quarter` | `2024Q3` | latest complete quarter |
| `metric` | `count`, `value`, `weighted`, `change`, `value_change` | `count` |
| `height` | pixels or any CSS length | `600px` |
| `theme` | `auto`, `light`, `dark` | `auto` |
| `controls` | `full`, `minimal` (hides views, chips, builder) | `full` |
| `engine-base-url` | folder with the DuckDB-WASM files | `../duckdb/` from the data URL |
| `methodology-url` | link in the detail panel | `../methodology.html` from the data URL |
| `share-url` | page URL used by "Copy link" | the current page |

It uses shadow DOM, so blog CSS doesn't leak in and its CSS doesn't leak out. It works in
Markdown/MDX wherever raw HTML is allowed. The data host must allow CORS for the page's
origin (the nginx config in `web/nginx.conf` sends `Access-Control-Allow-Origin: *` for `/data/`).

## 2. iframe

```html
<iframe id="atl-permits" src="https://example.com/permits/?embed=1#q=2024Q3&m=change"
        style="width:100%;height:560px;border:0" title="Atlanta development activity map"
        loading="lazy"></iframe>
```

`?embed=1` gives minimal controls, an "Open full map ↗" link and two-finger / Ctrl-scroll
map gestures so the page still scrolls. Add `&controls=full` for every control.
The frame reports its height; this listener resizes it:

```html
<script>
  addEventListener("message", (e) => {
    if (e.origin !== "https://example.com") return;
    const d = e.data;
    if (!d || d.type !== "atl-permit-map:height") return;
    const f = document.getElementById("atl-permits");
    if (f && e.source === f.contentWindow) f.style.height = Math.max(360, d.height) + "px";
  });
</script>
```

## 3. Standalone

`index.html` is the full explorer. The view state lives in the URL hash
(`#q=2024Q3&m=change&c=new,demo&z=13&lat=33.75&lng=-84.39&sel=<h3>`), so any view is a link.
