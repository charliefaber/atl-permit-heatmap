/** Fetches static exports with an in-memory cache keyed by URL. */
const cache = new Map<string, Promise<unknown>>();

export class DataError extends Error {}

export function fetchJson<T>(base: URL, path: string): Promise<T> {
  const url = new URL(path, base).href;
  let p = cache.get(url) as Promise<T> | undefined;
  if (!p) {
    p = fetch(url).then(async (r) => {
      if (!r.ok) throw new DataError(`${r.status} loading ${path}`);
      return (await r.json()) as T;
    });
    p.catch(() => cache.delete(url));
    cache.set(url, p);
  }
  return p;
}
