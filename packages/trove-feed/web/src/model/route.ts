/** The hash routes. trove-feed serves files only, so the path never changes. */

import { CHIP_LABELS, type Chip } from './search';

/** What the feed shows: the typed words and the chosen chip. */
export interface Search {
  q: string;
  chip: Chip;
}

export type FeedRoute = { view: 'feed' } & Search;
// The views with no search and no record in their address.
const LISTS = ['hidden', 'photos', 'sets', 'unsorted'] as const;

export type Route =
  | FeedRoute
  | { view: 'item'; ref: string }
  | { view: (typeof LISTS)[number] }
  | { view: 'set'; ref: string }
  | { view: 'bad' };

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
  const list = LISTS.find((view) => hash === `#/${view}`);
  if (list) return { view: list };
  const set = /^#\/sets\/(.*)$/.exec(hash);
  if (set) return isBlobRef(set[1]!) ? { view: 'set', ref: set[1]! } : { view: 'bad' };
  const item = /^#\/item(?:\/(.*))?$/.exec(hash);
  if (!item) return parseFeed(hash);
  const ref = item[1] ?? '';
  return isBlobRef(ref) ? { view: 'item', ref } : { view: 'bad' };
}

export function printRoute(route: Exclude<Route, { view: 'bad' }>): string {
  if (route.view === 'item') return `#/item/${route.ref}`;
  if (route.view === 'set') return `#/sets/${route.ref}`;
  if (route.view !== 'feed') return `#/${route.view}`;
  const params = new URLSearchParams();
  if (route.q) params.set('q', route.q);
  if (route.chip !== 'all') params.set('type', route.chip);
  return params.size ? `#/?${params}` : '#/';
}
