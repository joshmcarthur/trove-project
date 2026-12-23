/** What an action or an edit writes, and what Undo writes back. See HANDLERS.md. */
import type { Attrs, ClaimType } from '../perkeep/types';
import { dayKey } from './days';

/** One attribute, or one value of it, that a write changes. */
export interface Change {
  attr: string;
  /** The value it had. Absent when it had none. */
  before?: string;
  /** Absent when the value is removed. */
  after?: string;
  /** Only this value is added or removed. Other values are left alone. */
  one?: boolean;
}

/** What the record view writes. An empty string in `set` removes the attribute. */
export type Edit =
  | { set: Record<string, string> }
  | { addTag: string }
  | { removeTag: string }
  /** The record is a set: these records join it. */
  | { addMembers: readonly string[] }
  | { removeMember: string };

/** What is done to the selected records. */
export type Batch =
  | { tag: string }
  /** An existing set, with its name for the message. */
  | { set: string; name: string }
  | { newSet: string }
  | { download: true };

export interface Write {
  type: ClaimType;
  attr: string;
  /** Absent only on a del-attribute that removes the whole attribute. */
  value?: string;
}

export class Refused extends Error {}

const VARIABLES = ['$today', '$now'];

/** Why `set` may not be written, or nothing. It takes anything: a handler's `api.set` is not checked. */
export function setError(set: unknown): string | undefined {
  if (typeof set !== 'object' || set === null || Array.isArray(set)) return 'set is not an object';
  const entries = Object.entries(set);
  if (!entries.length) return 'set is empty';
  for (const [attr, value] of entries) {
    if (!attr || attr === 'tag' || attr.startsWith('camli') || attr.startsWith('trove-')) {
      return `an action may not set ${attr || 'an attribute with no name'}`;
    }
    if (typeof value !== 'string' || !value) return `${attr} is not set to a non-empty string`;
    if (value.startsWith('$') && !VARIABLES.includes(value)) return `unknown variable ${value}`;
  }
  return undefined;
}

/** The values to write: `$today` is the local date, `$now` is UTC. */
export function resolveSet(set: unknown, now: Date): Record<string, string> {
  const error = setError(set);
  if (error) throw new Refused(error);
  return Object.fromEntries(
    Object.entries(set as Record<string, string>).map(([attr, value]) => [
      attr,
      value === '$today' ? dayKey(now) : value === '$now' ? now.toISOString() : value,
    ]),
  );
}

const valuesOf = (attrs: Attrs, attr: string) => (Object.hasOwn(attrs, attr) ? (attrs[attr] ?? []) : []);

/** One value cannot stand in for several. */
function single(attrs: Attrs, attr: string): string | undefined {
  const values = valuesOf(attrs, attr);
  if (values.length > 1) throw new Refused(`${attr} has several values`);
  return values[0];
}

/** `attrs` is the record as it is now. */
export function planSet(attrs: Attrs, set: Record<string, string>): Change[] {
  return Object.entries(set).map(([attr, after]) => ({ attr, before: single(attrs, attr), after }));
}

/** Only what differs from the record as it is now. */
export function planEdit(attrs: Attrs, edit: Edit): Change[] {
  if ('set' in edit) {
    return Object.entries(edit.set)
      .map(([attr, value]) => ({ attr, before: single(attrs, attr), after: value || undefined }))
      .filter(({ before, after }) => before !== after);
  }
  if ('addMembers' in edit) {
    const held = valuesOf(attrs, 'camliMember');
    return [...new Set(edit.addMembers)]
      .filter((ref) => !held.includes(ref))
      .map((ref) => ({ attr: 'camliMember', after: ref, one: true }));
  }
  if ('removeMember' in edit) {
    const held = valuesOf(attrs, 'camliMember').includes(edit.removeMember);
    return held ? [{ attr: 'camliMember', before: edit.removeMember, one: true }] : [];
  }
  const adding = 'addTag' in edit;
  // A tag to remove is matched as it is stored.
  const tag = adding ? edit.addTag.trim() : edit.removeTag;
  if (!tag) throw new Refused('a tag needs a name');
  if (valuesOf(attrs, 'tag').includes(tag) === adding) return [];
  return [{ attr: 'tag', [adding ? 'after' : 'before']: tag, one: true }];
}

/** The claim that makes a change. */
export function writeOf({ attr, before, after, one }: Change): Write {
  if (after === undefined) return { type: 'del-attribute', attr, ...(one ? { value: before } : {}) };
  return { type: one ? 'add-attribute' : 'set-attribute', attr, value: after };
}

/** The change that puts a change back. */
export const inverse = ({ before, after, ...change }: Change): Change => ({ ...change, before: after, after: before });

/** Whether the record still has what the change left. */
function holds(attrs: Attrs, { attr, before, after, one }: Change): boolean {
  const values = valuesOf(attrs, attr);
  if (one) return after === undefined ? !values.includes(before!) : values.includes(after);
  return after === undefined ? !values.length : values.length === 1 && values[0] === after;
}

/** Restores every change, or nothing when a value has changed since. */
export function planUndo(attrs: Attrs, changes: readonly Change[]): Write[] {
  return changes.map((change) => {
    if (!holds(attrs, change)) throw new Refused(`${change.attr} has changed since, so nothing was undone`);
    return writeOf(inverse(change));
  });
}

const short = (value: string) => (value.length > 80 ? `${value.slice(0, 80)}…` : value);

function saidOne({ attr, before, after, one }: Change): string {
  if (one) return `${attr} “${short(after ?? before!)}” ${after === undefined ? 'removed' : 'added'}`;
  if (attr === 'camliDefVis' && after === 'hide') return 'hidden';
  if (attr === 'camliDefVis' && after === undefined) return 'visible again';
  const name = attr === 'description' ? 'caption' : attr;
  return after === undefined ? `${name} removed` : `${name} = ${short(after)}`;
}

export const countOf = (count: number, word = 'record') => `${count} ${word}${count === 1 ? '' : 's'}`;

/** What was written, in words. Set members are counted, since a ref says nothing. */
export function said(changes: readonly Change[]): string {
  const members = changes.filter(({ attr }) => attr === 'camliMember');
  const added = members.filter(({ after }) => after !== undefined).length;
  const removed = members.length - added;
  return [
    ...(added ? [`${countOf(added)} added to the set`] : []),
    ...(removed ? [`${countOf(removed)} removed from the set`] : []),
    ...changes.filter(({ attr }) => attr !== 'camliMember').map(saidOne),
  ].join(', ');
}

/** Claim dates that follow every claim there is, even when this clock is behind. */
export function claimDates(claims: readonly { date: string }[], now: Date, count: number): Date[] {
  const first = claims.reduce((latest, { date }) => Math.max(latest, Date.parse(date) + 1 || 0), now.getTime());
  return Array.from({ length: count }, (_, index) => new Date(first + index));
}
