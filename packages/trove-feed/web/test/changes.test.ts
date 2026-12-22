import { describe, expect, it } from 'vitest';

import { claimDates, planEdit, planSet, planUndo, resolveSet, said, writeOf } from '../src/model/changes';
import type { PerkeepClient } from '../src/perkeep/client';
import { WriteError, applyEdit, applyEdits } from '../src/perkeep/write';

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

describe('planEdit', () => {
  const tags = { tag: ['one', 'two'] };

  it('adds or removes one tag and leaves the others alone', () => {
    expect(planEdit(tags, { addTag: ' three ' }).map(writeOf)).toEqual([
      { type: 'add-attribute', attr: 'tag', value: 'three' },
    ]);
    expect(planEdit(tags, { removeTag: 'one' }).map(writeOf)).toEqual([
      { type: 'del-attribute', attr: 'tag', value: 'one' },
    ]);
    expect(planEdit(tags, { addTag: 'two' })).toEqual([]);
    expect(planEdit(tags, { removeTag: 'gone' })).toEqual([]);
    expect(() => planEdit(tags, { addTag: '  ' })).toThrow('needs a name');
  });

  it('undoes a tag edit, also after other tags changed, but not after its own did', () => {
    const added = planEdit(tags, { addTag: 'three' });
    expect(planUndo({ tag: ['two', 'three', 'four'] }, added)).toEqual([
      { type: 'del-attribute', attr: 'tag', value: 'three' },
    ]);
    expect(() => planUndo(tags, added)).toThrow('changed since');
    const removed = planEdit(tags, { removeTag: 'one' });
    expect(planUndo({ tag: ['two'] }, removed)).toEqual([{ type: 'add-attribute', attr: 'tag', value: 'one' }]);
    expect(() => planUndo(tags, removed)).toThrow('changed since');
  });

  it('writes only what differs, and removes an emptied attribute', () => {
    const changes = planEdit({ title: ['t'], description: ['c'] }, { set: { title: 't', description: '' } });
    expect(changes.map(writeOf)).toEqual([{ type: 'del-attribute', attr: 'description' }]);
    expect(planUndo({}, changes)).toEqual([{ type: 'set-attribute', attr: 'description', value: 'c' }]);
    expect(() => planUndo({ description: ['newer'] }, changes)).toThrow('changed since');
    expect(said(changes)).toBe('caption removed');
  });

  it('unhides by removing the attribute', () => {
    const changes = planEdit({ camliDefVis: ['hide'] }, { set: { camliDefVis: '' } });
    expect(changes.map(writeOf)).toEqual([{ type: 'del-attribute', attr: 'camliDefVis' }]);
    expect(said(changes)).toBe('visible again');
  });
});

describe('set membership', () => {
  it('adds only new members, removes one value, and undoes each', () => {
    const attrs = { camliMember: ['a', 'b'] };
    const added = planEdit(attrs, { addMembers: ['b', 'c', 'c', 'd'] });
    expect(added.map(writeOf)).toEqual([
      { type: 'add-attribute', attr: 'camliMember', value: 'c' },
      { type: 'add-attribute', attr: 'camliMember', value: 'd' },
    ]);
    expect(said(added)).toBe('2 records added to the set');
    expect(planUndo({ camliMember: ['a', 'b', 'c', 'd'] }, added).map(({ type, value }) => [type, value])).toEqual([
      ['del-attribute', 'c'],
      ['del-attribute', 'd'],
    ]);

    const removed = planEdit(attrs, { removeMember: 'a' });
    expect(removed.map(writeOf)).toEqual([{ type: 'del-attribute', attr: 'camliMember', value: 'a' }]);
    expect(said(removed)).toBe('1 record removed from the set');
    expect(planEdit(attrs, { removeMember: 'z' })).toEqual([]);
  });
});

/** Records with one tag each. A claim fails for the record or value named. */
function fake(failing: string): PerkeepClient {
  return {
    describe: async (ref: string) => ({ [ref]: { permanode: { attr: { tag: ref === 'held' ? ['x'] : ['y'] } } } }),
    claims: async () => [],
    claim: async (ref: string, _type: string, _attr: string, value: string) => {
      if (ref === failing || value === failing) throw new Error('offline');
    },
  } as unknown as PerkeepClient;
}

describe('a write on many records', () => {
  it('says which were saved, leaves out the unchanged, and goes past a failure', async () => {
    const { saved, failed } = await applyEdits(fake('bad'), ['a', 'held', 'bad', 'b'], { addTag: 'x' });
    expect(saved.map(({ ref }) => ref)).toEqual(['a', 'b']);
    expect(saved[0]!.changes).toEqual([{ attr: 'tag', after: 'x', one: true }]);
    expect(failed.map(({ ref }) => ref)).toEqual(['bad']);
  });

  it('keeps apart the members that were added and those that were not', async () => {
    const error = await applyEdit(fake('m2'), 'set', { addMembers: ['m1', 'm2', 'm3'] }).catch((thrown) => thrown);
    expect(error).toBeInstanceOf(WriteError);
    expect(error.written.map(({ after }: { after: string }) => after)).toEqual(['m1']);
    expect(error.unwritten.map(({ after }: { after: string }) => after)).toEqual(['m2', 'm3']);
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
