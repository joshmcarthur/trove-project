import { describe, expect, it } from 'vitest';

import { parseRoute, printRoute } from '../src/model/route';

const ref = `sha224-${'a1'.repeat(28)}`;

describe('routes', () => {
  it('reads back what it prints, and reads an empty hash as the feed', () => {
    expect(parseRoute(printRoute({ view: 'item', ref }))).toEqual({ view: 'item', ref });
    for (const hash of ['', '#', '#/', printRoute({ view: 'feed' })]) {
      expect(parseRoute(hash)).toEqual({ view: 'feed' });
    }
  });

  it('refuses a ref that is not a blob ref', () => {
    const bad = ['', 'sha224-abc', `${ref}/..`, `${ref}?x=1`, `${ref}a`, '../../ui/', 'javascript:alert(1)'];
    for (const value of bad) expect(parseRoute(`#/item/${value}`)).toEqual({ view: 'bad' });
    expect(parseRoute('#/item')).toEqual({ view: 'bad' });
  });
});
