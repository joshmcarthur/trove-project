import { describe, expect, it } from 'vitest';

import { parseRoute, printRoute } from '../src/model/route';

const ref = `sha224-${'a1'.repeat(28)}`;

describe('routes', () => {
  it('reads back what it prints, and reads an empty hash as the feed', () => {
    expect(parseRoute(printRoute({ view: 'item', ref }))).toEqual({ view: 'item', ref });
    const feed = { view: 'feed', q: '', chip: 'all' } as const;
    for (const hash of ['', '#', '#/', '#/?type=toString', printRoute(feed)]) {
      expect(parseRoute(hash)).toEqual(feed);
    }
    for (const view of ['hidden', 'photos', 'sets', 'unsorted'] as const) {
      expect(parseRoute(printRoute({ view }))).toEqual({ view });
    }
    expect(parseRoute(printRoute({ view: 'set', ref }))).toEqual({ view: 'set', ref });
    expect(parseRoute('#/sets/../x')).toEqual({ view: 'bad' });
    const search = { view: 'feed', q: ' a&b=#"% é ', chip: 'media' } as const;
    expect(parseRoute(printRoute(search))).toEqual(search);
  });

  it('refuses a ref that is not a blob ref', () => {
    const bad = ['', 'sha224-abc', `${ref}/..`, `${ref}?x=1`, `${ref}a`, '../../ui/', 'javascript:alert(1)'];
    for (const value of bad) expect(parseRoute(`#/item/${value}`)).toEqual({ view: 'bad' });
    expect(parseRoute('#/item')).toEqual({ view: 'bad' });
  });
});
