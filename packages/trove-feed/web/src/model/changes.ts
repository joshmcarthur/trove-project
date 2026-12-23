/** What an action writes, and what Undo writes back. See HANDLERS.md. */
import type { Attrs, ClaimType } from '../perkeep/types';
import { dayKey } from './days';

/** One attribute an action sets. */
export interface Change {
  attr: string;
  /** The value it had. Absent when it had none. */
  before?: string;
  after: string;
}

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

/** `attrs` is the record as it is now. One value cannot stand in for several. */
export function planSet(attrs: Attrs, set: Record<string, string>): Change[] {
  return Object.entries(set).map(([attr, after]) => {
    const values = valuesOf(attrs, attr);
    if (values.length > 1) throw new Refused(`${attr} has several values`);
    return { attr, before: values[0], after };
  });
}

/** Restores every change, or nothing when a value has changed since. */
export function planUndo(attrs: Attrs, changes: readonly Change[]): Write[] {
  return changes.map(({ attr, before, after }) => {
    const values = valuesOf(attrs, attr);
    if (values.length !== 1 || values[0] !== after) {
      throw new Refused(`${attr} has changed since, so nothing was undone`);
    }
    return before === undefined
      ? { type: 'del-attribute', attr }
      : { type: 'set-attribute', attr, value: before };
  });
}

/** Claim dates that follow every claim there is, even when this clock is behind. */
export function claimDates(claims: readonly { date: string }[], now: Date, count: number): Date[] {
  const first = claims.reduce((latest, { date }) => Math.max(latest, Date.parse(date) + 1 || 0), now.getTime());
  return Array.from({ length: count }, (_, index) => new Date(first + index));
}
