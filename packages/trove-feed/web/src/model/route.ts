/** The hash routes. trove-feed serves files only, so the path never changes. */

export type Route = { view: 'feed' } | { view: 'item'; ref: string } | { view: 'bad' };

// Perkeep v0.12 makes sha224 refs and still reads sha1 ones.
const BLOB_REF = /^(sha224-[0-9a-f]{56}|sha1-[0-9a-f]{40})$/;

export function isBlobRef(value: string): boolean {
  return BLOB_REF.test(value);
}

export function parseRoute(hash: string): Route {
  const item = /^#\/item(?:\/(.*))?$/.exec(hash);
  if (!item) return { view: 'feed' };
  const ref = item[1] ?? '';
  return isBlobRef(ref) ? { view: 'item', ref } : { view: 'bad' };
}

export function printRoute(route: Exclude<Route, { view: 'bad' }>): string {
  return route.view === 'item' ? `#/item/${route.ref}` : '#/';
}
