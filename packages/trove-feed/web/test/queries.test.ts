import { describe, expect, it } from 'vitest';

import type { Item } from '../src/handlers/contract';
import {
  IMPORTANT,
  SETS,
  UNSORTED,
  groupMonths,
  isOnThisDay,
  isUnsorted,
  membersOf,
  onThisDayConstraint,
  zipFiles,
} from '../src/model/queries';
import { PerkeepClient } from '../src/perkeep/client';
import { applyEdit, applyEdits, createSet, undoSet } from '../src/perkeep/write';

const item = (ref: string, date?: string, attrs: Item['attrs'] = {}, file?: string): Item => ({
  ref,
  date,
  attrs,
  file: file ? { ref: file, size: 1 } : undefined,
});

/** Local noon, so the day does not depend on the time zone. */
const noon = (year: number, month: number, day: number) => new Date(year, month - 1, day, 12);

/** The local days a constraint asks for. */
function days(constraint: unknown): string[] {
  return [...JSON.stringify(constraint).matchAll(/"before":"([^"]+)"/g)].map((found) => {
    const last = new Date(Date.parse(found[1]!) - 1);
    return `${last.getFullYear()}-${last.getMonth() + 1}-${last.getDate()}`;
  });
}

describe('on this day', () => {
  it('asks for the same day of the ten years before', () => {
    const asked = days(onThisDayConstraint(noon(2026, 12, 22)));
    expect(asked).toHaveLength(10);
    expect([asked[0], asked[9]]).toEqual(['2025-12-22', '2016-12-22']);
  });

  it('has only the leap years on 29 February, and no day of March', () => {
    expect(days(onThisDayConstraint(noon(2028, 2, 29)))).toEqual(['2024-2-29', '2020-2-29']);
  });

  it('shows 29 February on the 28th of a year without one', () => {
    const now = noon(2026, 2, 28);
    expect(days(onThisDayConstraint(now))).toContain('2024-2-29');
    expect(isOnThisDay(item('a', noon(2024, 2, 29).toISOString()), now)).toBe(true);
    // A leap year has its own 29th.
    expect(isOnThisDay(item('a', noon(2024, 2, 29).toISOString()), noon(2028, 2, 28))).toBe(false);
  });

  it('keeps out this year, older years, other days and hidden records', () => {
    const now = noon(2026, 12, 22);
    const on = (date: Date, attrs: Item['attrs'] = {}) => isOnThisDay(item('a', date.toISOString(), attrs), now);
    expect(on(noon(2020, 12, 22))).toBe(true);
    expect(on(noon(2026, 12, 22))).toBe(false);
    expect(on(noon(2015, 12, 22))).toBe(false);
    expect(on(noon(2020, 12, 21))).toBe(false);
    expect(on(noon(2020, 12, 22), { camliDefVis: ['hide'] })).toBe(false);
  });
});

describe('queries', () => {
  it('leaves hidden records out of every list', () => {
    const skip = JSON.stringify({ permanode: { skipHidden: true } });
    for (const constraint of [UNSORTED, IMPORTANT, SETS, membersOf('sha224-x'), onThisDayConstraint(new Date())]) {
      expect(JSON.stringify(constraint)).toContain(skip);
    }
  });

  it('counts a record as unsorted only with no title, no tag and no hiding', () => {
    expect(isUnsorted(item('a'))).toBe(true);
    const sorted: Item['attrs'][] = [{ title: ['t'] }, { tag: ['x'] }, { camliDefVis: ['hide'] }];
    for (const attrs of sorted) {
      expect(isUnsorted(item('a', undefined, attrs))).toBe(false);
    }
  });

  it('groups by local month and keeps the order', () => {
    const items = [
      item('a', new Date(2026, 11, 1, 0, 0).toISOString()),
      item('b', new Date(2026, 10, 30, 23, 59).toISOString()),
      item('c'),
      item('d', noon(2026, 12, 9).toISOString()),
      item('e', noon(2025, 12, 9).toISOString()),
    ];
    const months = groupMonths(items, ({ date }) => date);
    expect(months.map(({ key }) => key)).toEqual(['2026-12', '2026-11', '', '2025-12']);
    expect(months[0]!.items.map(({ ref }) => ref)).toEqual(['a', 'd']);
    expect(months[0]!.label).toBe('December 2026');
  });

  it('asks for each file once and names the records with none', () => {
    const items = [item('a', undefined, {}, 'f'), item('b'), item('c', undefined, {}, 'f')];
    expect(zipFiles(items)).toEqual({ files: ['f'], without: [items[1]] });
  });
});

// Writes records: run only against a throwaway Perkeep.
const origin = process.env.PERKEEP_ORIGIN;
const password = process.env.PERKEEP_PASSWORD;

describe.skipIf(!origin || !password)('lists with a real Perkeep', () => {
  const authorized = ((path: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers);
    headers.set('Authorization', `Basic ${btoa(`owner:${password}`)}`);
    return fetch(new URL(path, origin), { ...init, headers });
  }) as typeof globalThis.fetch;

  it('tags many, fills a set, and finds each list without hidden records', async () => {
    const client = await PerkeepClient.discover(authorized);
    const refs = [await client.createPermanode(), await client.createPermanode()];
    const [one, two] = refs as [string, string];
    // Perkeep does not list a permanode that has no claim.
    for (const ref of refs) await client.claim(ref, 'set-attribute', 'note', 'live');
    const found = async (constraint: object) => (await client.query({ constraint, limit: -1 })).refs;
    expect(await found(UNSORTED)).toEqual(expect.arrayContaining(refs));

    const set = await createSet(client, 'live set');
    const added = await applyEdit(client, set, { addMembers: refs });
    expect((await found(membersOf(set))).sort()).toEqual([...refs].sort());
    expect(await found(SETS)).toContain(set);

    await applyEdit(client, set, { removeMember: one });
    expect(await found(membersOf(set))).toEqual([two]);

    const { saved, failed } = await applyEdits(client, refs, { addTag: 'important' });
    expect(failed).toEqual([]);
    expect(await found(IMPORTANT)).toEqual(expect.arrayContaining(refs));
    expect(await found(UNSORTED)).not.toContain(one);
    for (const { ref, changes } of saved) await undoSet(client, ref, changes);
    expect(await found(UNSORTED)).toEqual(expect.arrayContaining(refs));

    await client.claim(two, 'set-attribute', 'camliDefVis', 'hide');
    for (const constraint of [UNSORTED, membersOf(set)]) expect(await found(constraint)).not.toContain(two);
    // Undo of the first add: the removed member has changed since, so nothing is undone.
    await expect(undoSet(client, set, added)).rejects.toThrow('changed since');

    // A record dated on this day some years ago.
    const past = new Date();
    past.setFullYear(past.getFullYear() - 3);
    if (past.getMonth() === new Date().getMonth()) {
      await client.claim(one, 'set-attribute', 'startDate', past.toISOString().replace(/\.\d+/, ''));
      expect(await found(onThisDayConstraint(new Date()))).toContain(one);
    }
    await client.claim(one, 'set-attribute', 'camliDefVis', 'hide');
    await client.claim(set, 'set-attribute', 'camliDefVis', 'hide');
    expect(await found(SETS)).not.toContain(set);
    expect(await found(onThisDayConstraint(new Date()))).not.toContain(one);
  }, 30_000);
});
