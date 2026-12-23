/** The hash routes. trove-feed serves files only, so the path never changes. */

import { CHIP_LABELS, type Chip } from './search';

/** What the feed shows: the typed words and the chosen chip. */
export interface Search {
  q: string;
  chip: Chip;
}

export type FeedRoute = { view: 'feed' } & Search;
export type Route = FeedRoute | { view: 'item'; ref: string } | { view: 'hidden' } | { view: 'bad' };

// Perkeep v0.12 makes sha224 refs and still reads sha1 ones.
const BLOB_REF = /^(sha224-[0-9a-f]{56}|sha1-[0-9a-f]{40})$/;

export function isBlobRef(value: string): boolean {
  return BLOB_REF.test(value);
}

function parseFeed(hash: string): FeedRoute {
  const params = new URLSearchParams(/^#\/\?(.*)$/s.exec(hash)?.[1]);
  const type = params.get('type') ?? '';
  const chip = Object.hasOwn(CHIP_LABELS, type) ? (type as Chip) : 'all';
  return { view: 'feed', q: params.get('q') ?? '', chip };
}

export function parseRoute(hash: string): Route {
  if (hash === '#/hidden') return { view: 'hidden' };
  const item = /^#\/item(?:\/(.*))?$/.exec(hash);
  if (!item) return parseFeed(hash);
  const ref = item[1] ?? '';
  return isBlobRef(ref) ? { view: 'item', ref } : { view: 'bad' };
}

export function printRoute(route: Exclude<Route, { view: 'bad' }>): string {
  if (route.view === 'item') return `#/item/${route.ref}`;
  if (route.view === 'hidden') return '#/hidden';
  const params = new URLSearchParams();
  if (route.q) params.set('q', route.q);
  if (route.chip !== 'all') params.set('type', route.chip);
  return params.size ? `#/?${params}` : '#/';
}
