/** What the Photos, Sets and Unsorted views and the shelves ask for, and keep. */
import type { Item } from '../handlers/contract';
import { dayKey } from './days';
import { isHidden } from './item';
import { and, has, or } from './search';

const SHOWN = { permanode: { skipHidden: true } };
const none = (attr: string) => ({ permanode: { attr, numValue: { zeroMax: true } } });

export const UNSORTED = and(SHOWN, none('title'), none('tag'));
export const IMPORTANT = and(SHOWN, { permanode: { attr: 'tag', value: 'important' } });
/** A set is a record with members. */
export const SETS = and(SHOWN, has('camliMember'));

export function membersOf(set: string): object {
  const relation = { relation: 'parent', edgeType: 'camliMember', any: { blobRefPrefix: set } };
  return and(SHOWN, { permanode: { relation } });
}

export const isUnsorted = (item: Item) => !isHidden(item) && !item.attrs.title && !item.attrs.tag;

const YEARS_BACK = 10;

/**
 * The local days of earlier years that count as today. A year with no
 * 29 February shows its 28th, so in such a year the 28th also has the 29ths.
 */
function daysOf(now: Date): { year: number; month: number; day: number }[] {
  const days = [];
  const month = now.getMonth();
  const leapless = month === 1 && now.getDate() === 28 && new Date(now.getFullYear(), 1, 29).getMonth() !== 1;
  for (let year = now.getFullYear() - 1; year >= now.getFullYear() - YEARS_BACK; year--) {
    for (const day of leapless ? [28, 29] : [now.getDate()]) {
      // A day the year does not have rolls into March.
      if (new Date(year, month, day).getMonth() === month) days.push({ year, month, day });
    }
  }
  return days;
}

export function onThisDayConstraint(now: Date): object {
  const ranges = daysOf(now).map(({ year, month, day }) => ({
    permanode: {
      time: {
        // `after` leaves out the instant it names.
        after: new Date(new Date(year, month, day).getTime() - 1).toISOString(),
        before: new Date(year, month, day + 1).toISOString(),
      },
    },
  }));
  return and(SHOWN, or(...ranges));
}

/** Perkeep matches any date a record has. This keeps the date the app shows. */
export function isOnThisDay(item: Item, now: Date): boolean {
  if (isHidden(item) || !item.date) return false;
  const key = dayKey(new Date(item.date));
  return daysOf(now).some(({ year, month, day }) => key === dayKey(new Date(year, month, day)));
}

export interface Month {
  /** YYYY-MM, or empty for items with no date. */
  key: string;
  label: string;
  items: Item[];
}

/** Items by local month of `dateOf`, keeping the order in which months and items come. */
export function groupMonths(items: readonly Item[], dateOf: (item: Item) => string | undefined): Month[] {
  const months = new Map<string, Month>();
  for (const item of items) {
    const day = dateOf(item);
    const date = day ? new Date(day) : undefined;
    const known = date && !Number.isNaN(date.getTime()) ? date : undefined;
    const key = known ? dayKey(known).slice(0, 7) : '';
    let month = months.get(key);
    if (!month) {
      const label = known ? known.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' }) : 'No date';
      months.set(key, (month = { key, label, items: [] }));
    }
    month.items.push(item);
  }
  return [...months.values()];
}

/** The files to ask for in one zip, each once, and the records that have none. */
export function zipFiles(items: readonly Item[]): { files: string[]; without: Item[] } {
  return {
    files: [...new Set(items.flatMap((item) => item.file?.ref ?? []))],
    without: items.filter((item) => !item.file),
  };
}
