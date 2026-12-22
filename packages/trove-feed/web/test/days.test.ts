import { describe, expect, it } from 'vitest';

import type { Item } from '../src/handlers/contract';
import { ago, dayLabel, groupDays } from '../src/model/days';

/** A local time, so the tests hold in every time zone. */
const local = (day: number, hour: number, minute = 0) => new Date(2026, 11, day, hour, minute);
const item = (ref: string, date: Date): Item => ({ ref, date: date.toISOString(), attrs: {} });

describe('days', () => {
  it('never groups photos across local midnight', () => {
    const items = [
      item('a', local(22, 0, 1)),
      item('b', local(21, 23, 59)),
      item('note', local(21, 12)),
      item('c', local(21, 0, 1)),
    ];
    const days = groupDays(items, (found) => found.ref !== 'note', local(22, 9), ({ date }) => date);
    expect(
      days.map((day) => day.entries.map((entry) => (entry.photos ? entry.items.map((i) => i.ref) : entry.item.ref))),
    ).toEqual([['a'], [['b', 'c'], 'note']]);
  });

  it('puts an item in the day the feed gives, not the day of its own date', () => {
    const days = groupDays([item('a', local(22, 8))], () => false, local(22, 9), () => local(20, 8).toISOString());
    expect(days.map((day) => day.key)).toEqual(['2026-12-20']);
  });

  it('names today and yesterday by the local calendar', () => {
    const now = local(22, 0, 1);
    expect(dayLabel(local(22, 23, 59), now)).toBe('Today, Tuesday 22 December');
    expect(dayLabel(local(21, 23, 59), now)).toBe('Yesterday, Monday 21 December');
    expect(dayLabel(local(20, 12), now)).toBe('Sunday 20 December');
    expect(dayLabel(new Date(2025, 11, 20), now)).toBe('Saturday 20 December 2025');
    expect(ago('2026-12-18', now)).toBe('4 days ago');
  });
});
