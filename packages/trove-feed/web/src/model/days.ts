/** Feed entries under day headings, and the date words. Days are local days. */
import type { Item } from '../handlers/contract';

export type Entry = { photos: false; item: Item } | { photos: true; items: Item[] };

export interface Day {
  /** YYYY-MM-DD, or empty for items with no date. */
  key: string;
  label: string;
  entries: Entry[];
}

const DATE_ONLY = /^(\d{4})-(\d\d)-(\d\d)$/;

/** A date with no time is that local day, not midnight UTC. */
function parse(value: string): Date | undefined {
  const day = DATE_ONLY.exec(value);
  const date = day ? new Date(+day[1]!, +day[2]! - 1, +day[3]!) : new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date;
}

export function dayKey(date: Date): string {
  const two = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())}`;
}

function words(date: Date, now: Date): string {
  const parts = new Intl.DateTimeFormat('en-GB', {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  }).formatToParts(date);
  const part = (type: string) => parts.find((found) => found.type === type)?.value;
  const year = date.getFullYear() === now.getFullYear() ? '' : ` ${part('year')}`;
  return `${part('weekday')} ${part('day')} ${part('month')}${year}`;
}

export function dayLabel(date: Date, now: Date): string {
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (dayKey(date) === dayKey(now)) return `Today, ${words(date, now)}`;
  if (dayKey(date) === dayKey(yesterday)) return `Yesterday, ${words(date, now)}`;
  return words(date, now);
}

export function formatDate(value: string): string {
  const date = parse(value);
  return date ? date.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' }) : value;
}

export function dateTime(value: string): string {
  return new Date(value).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'medium' });
}

/** Whole local days before `now`, in words. */
export function ago(value: string, now: Date): string {
  const date = parse(value);
  if (!date) return value;
  const start = (at: Date) => Date.UTC(at.getFullYear(), at.getMonth(), at.getDate());
  const days = Math.round((start(now) - start(date)) / 86_400_000);
  if (days === 0) return 'today';
  const count = Math.abs(days) === 1 ? '1 day' : `${Math.abs(days)} days`;
  return days > 0 ? `${count} ago` : `in ${count}`;
}

/**
 * Keeps the feed's order. Two or more photos of one day become one entry, at
 * the place of the first. `dateOf` gives the date that puts an item in its day.
 */
export function groupDays(
  items: readonly Item[],
  isPhoto: (item: Item) => boolean,
  now: Date,
  dateOf: (item: Item) => string | undefined,
): Day[] {
  const days = new Map<string, Day>();
  const photos = new Map<string, Item[]>();
  for (const item of items) {
    const at = dateOf(item);
    const date = at ? parse(at) : undefined;
    const key = date ? dayKey(date) : '';
    let day = days.get(key);
    if (!day) {
      day = { key, label: date ? dayLabel(date, now) : 'No date', entries: [] };
      days.set(key, day);
    }
    if (!isPhoto(item)) {
      day.entries.push({ photos: false, item });
      continue;
    }
    const group = photos.get(key);
    if (group) {
      group.push(item);
    } else {
      photos.set(key, [item]);
      day.entries.push({ photos: true, items: photos.get(key)! });
    }
  }
  for (const day of days.values()) {
    day.entries = day.entries.map((entry) =>
      entry.photos && entry.items.length === 1 ? { photos: false, item: entry.items[0]! } : entry,
    );
  }
  return [...days.values()];
}
