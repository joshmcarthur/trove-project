import { describe, expect, it } from 'vitest';

import { claimDates, planSet, planUndo, resolveSet } from '../src/model/changes';

const NOW = new Date(2026, 11, 22, 9, 30);

describe('resolveSet', () => {
  it('fills the variables', () => {
    expect(resolveSet({ a: '$today', b: '$now', c: 'x' }, NOW)).toEqual({
      a: '2026-12-22',
      b: NOW.toISOString(),
      c: 'x',
    });
  });

  it('refuses what an element can send past the manifest check', () => {
    const bad = [
      undefined,
      'x',
      [],
      {},
      { tag: 'x' },
      { camliDefVis: 'hide' },
      { camliContent: 'sha224-x' },
      { 'trove-consider': 'true' },
      { '': 'x' },
      { a: '' },
      { a: 1 },
      { a: '$user' },
      { a: 'fine', tag: 'x' },
    ];
    for (const set of bad) expect(() => resolveSet(set, NOW), JSON.stringify(set)).toThrow();
  });
});

describe('planSet and planUndo', () => {
  it('restores an old value', () => {
    const changes = planSet({ a: ['old'] }, { a: 'new' });
    expect(planUndo({ a: ['new'] }, changes)).toEqual([{ type: 'set-attribute', attr: 'a', value: 'old' }]);
  });

  it('removes an attribute only when the record did not have it', () => {
    const changes = planSet({}, { a: 'new', constructor: 'c' });
    expect(planUndo({ a: ['new'], constructor: ['c'] }, changes)).toEqual([
      { type: 'del-attribute', attr: 'a' },
      { type: 'del-attribute', attr: 'constructor' },
    ]);
    // An empty old value is still a value.
    expect(planUndo({ a: ['new'] }, planSet({ a: [''] }, { a: 'new' }))[0]?.type).toBe('set-attribute');
  });

  it('refuses to overwrite several values', () => {
    expect(() => planSet({ a: ['one', 'two'] }, { a: 'new' })).toThrow('several values');
  });

  it('undoes nothing when any value has changed since', () => {
    const changes = planSet({ a: ['1'], b: ['2'] }, { a: 'x', b: 'y' });
    for (const b of [['z'], ['y', 'z'], []]) {
      expect(() => planUndo({ a: ['x'], b }, changes)).toThrow('changed since');
    }
  });
});

describe('claimDates', () => {
  it('follows the newest claim when the clock is behind it, and rises', () => {
    const later = new Date(NOW.getTime() + 60_000);
    const dates = claimDates([{ date: later.toISOString() }, { date: '2020-01-01T00:00:00Z' }], NOW, 2);
    expect(dates.map((date) => date.getTime() - later.getTime())).toEqual([1, 2]);
    expect(claimDates([{ date: '2020-01-01T00:00:00Z' }], NOW, 1)).toEqual([NOW]);
  });
});
