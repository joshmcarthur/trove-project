/** A record's claims as a diary in plain words. */
import type { ClaimRecord } from '../handlers/contract';

export interface Step {
  /** The claim's date. The record at this date includes the claim. */
  date: string;
  text: string;
}

const quote = (value: string) => `“${value.length > 80 ? `${value.slice(0, 80)}…` : value}”`;

/** `had` says whether the attribute had a value before this claim. */
function words({ type, attr = '', value = '' }: ClaimRecord, had: boolean): string {
  const removed = type === 'del-attribute';
  switch (attr) {
    case 'tag':
      if (removed) return value ? `Removed tag ${quote(value)}` : 'Removed all tags';
      return type === 'add-attribute' ? `Tagged ${quote(value)}` : `Set the only tag to ${quote(value)}`;
    case 'title':
      if (removed) return 'Removed the title';
      return `${had ? 'Renamed to' : 'Named'} ${quote(value)}`;
    case 'description':
      if (removed) return 'Removed the caption';
      return `${had ? 'Changed' : 'Added'} the caption: ${quote(value)}`;
    case 'content':
      if (removed) return 'Removed the text';
      return had ? 'Changed the text' : 'Wrote the text';
    case 'camliContent':
      if (removed) return 'Removed the file';
      return had ? 'Replaced the file' : 'Added the file';
    case 'camliMember':
      return removed ? 'Removed an item' : 'Added an item';
    case 'camliNodeType':
      return removed ? 'Removed the type' : `Set the type to ${quote(value)}`;
    case 'camliDefVis':
      if (removed) return 'Made it visible again';
      return value === 'hide' ? 'Hid it' : `Set visibility to ${quote(value)}`;
    default:
      if (removed) return value ? `Removed ${quote(value)} from ${attr}` : `Removed ${attr}`;
      if (type === 'add-attribute') return `Added ${quote(value)} to ${attr}`;
      return `Set ${attr} to ${quote(value)}`;
  }
}

/** Oldest first. Trove's own bookkeeping is left out. The Claims tab has it. */
export function diary(claims: readonly ClaimRecord[]): Step[] {
  const values = new Map<string, string[]>();
  const steps: Step[] = [];
  for (const claim of [...claims].sort((a, b) => Date.parse(a.date) - Date.parse(b.date))) {
    const { type, attr = '', value = '', date } = claim;
    const before = values.get(attr) ?? [];
    if (!attr.startsWith('trove-')) steps.push({ date, text: words(claim, before.length > 0) });
    if (type === 'set-attribute') values.set(attr, [value]);
    else if (type === 'add-attribute') values.set(attr, [...before, value]);
    else values.set(attr, value ? before.filter((kept) => kept !== value) : []);
  }
  return steps;
}
