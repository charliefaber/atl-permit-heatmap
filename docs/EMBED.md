# Embedding the map

Build the site with `make web-build` (or `make docker`). It produces:

- `web/dist/`: the standalone site (`index.html`, `methodology.html`, `data/`, `duckdb/`)
- `web/dist/lib/atl-permit-map.js`: the web component as one ES module (plus lazy chunks)

Serve `web/dist/` anywhere static. For a subpath, build with
`BASE_PATH=/projects/permits/ make web-build`; the default (`./`) is relocatable too.

## GitHub Pages (or any static blog host)

`make site` builds the public version into `web/dist-public/`: the map without the
custom-view builder, so neither the 77 MB DuckDB engine nor the permit-level parquet ships
(about 13 MB in all). It adds `.nojekyll` so Pages serves every file as is. Paths are
relative, so the folder works under any subpath:

1. `make site`, then copy `web/dist-public/` into your Pages repository as, for example,
   `atl-permits/`, and push.
2. In the post (Markdown allows raw HTML):

```html
<iframe id="atl-permits" src="/atl-permits/?embed=1" style="width:100%;height:600px;border:0"
        title="Atlanta development activity map" loading="lazy"></iframe>
```

Add the resize listener from section 2 to let the frame take the map's height. To refresh the
data, rerun `make export site` and copy the folder again. Pages can't set cache headers, so
returning readers revalidate files (cheap: the data file names change only when the data does).

## 1. Web component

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
| `month` | `2024-07` | latest full month (the map plays up to it on load) |
| `quarter` | `2024Q3` (shows its last month) | |
| `metric` | `count`, `value`, `weighted`, `teardown`, `units`, `change`, `value_change` | `count` |
| `window` | `1`, `3`, `12` (months ending at the date shown) | `12` |
| `geo` | `hex`, `neighborhood`, `npu` | `hex` (resolution follows zoom) |
| `height` | pixels or any CSS length | `600px` |
| `theme` | `auto`, `light`, `dark` | `auto` |
| `controls` | `full`, `minimal` (hides views, chips, builder) | `full` |
| `engine-base-url` | folder with the DuckDB-WASM files | `../duckdb/` from the data URL |
| `methodology-url` | link in the detail panel | `../methodology.html` from the data URL |
| `share-url` | page URL used by "Copy link" | the current page |
| `intro` | `off` skips the load-time animation | plays, unless a date is given or the reader prefers reduced motion |

It uses shadow DOM, so blog CSS doesn't leak in and its CSS doesn't leak out. It works in
Markdown/MDX wherever raw HTML is allowed. The data host must allow CORS for the page's
origin (the nginx config in `web/nginx.conf` sends `Access-Control-Allow-Origin: *` for `/data/`).

## 2. iframe (recommended for blogs)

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
(`#t=2024-07&w=3&m=change&c=new,demo&g=neighborhood&z=13&lat=33.75&lng=-84.39&sel=<h3>&ly=b,t`),
so any view is a link. `q=2024Q3` is still accepted, and links made before time windows existed
(no `w`) open with the one-month (`t=`) or three-month (`q=`) window they showed then. A link
with a date opens there without the intro animation.

## Caching

The data files the map reads are `data/cube/*.bin`, named by a hash of their contents, so they
can be cached forever (`Cache-Control: public, max-age=31536000, immutable`); `manifest.json`
names the current ones and must always be revalidated (`no-cache`). The cube files are
gzip-compressed by the export and the map unpacks them itself, so they work whether or not the
host compresses them again. The component needs `DecompressionStream` (Chrome 80, Firefox 113,
Safari 16.4 and later).
