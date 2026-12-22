/** Writes an action, or its Undo, as claims. The record is read again first. */
import { type Change, type Write, claimDates, planSet, planUndo, resolveSet } from '../model/changes';
import type { PerkeepClient } from './client';

/** A write that stopped. `written` says which changes were saved before it did. */
export class WriteError extends Error {
  constructor(
    cause: unknown,
    readonly written: readonly Change[],
  ) {
    super(cause instanceof Error ? cause.message : String(cause), { cause });
    this.name = 'WriteError';
  }
}

async function read(client: PerkeepClient, ref: string) {
  const [meta, claims] = await Promise.all([client.describe(ref), client.claims(ref)]);
  const attrs = meta[ref]?.permanode?.attr;
  if (!attrs) throw new Error('This record could not be read.');
  return { attrs, claims };
}

async function send(
  client: PerkeepClient,
  ref: string,
  changes: readonly Change[],
  writes: readonly Write[],
  claims: readonly { date: string }[],
  now: Date,
): Promise<void> {
  const dates = claimDates(claims, now, writes.length);
  for (const [index, { type, attr, value }] of writes.entries()) {
    try {
      await client.claim(ref, type, attr, value, dates[index]);
    } catch (error) {
      throw new WriteError(error, changes.slice(0, index));
    }
  }
}

export async function applySet(client: PerkeepClient, ref: string, set: unknown, now = new Date()): Promise<Change[]> {
  const values = resolveSet(set, now);
  const { attrs, claims } = await read(client, ref);
  const changes = planSet(attrs, values);
  const writes = changes.map(({ attr, after }): Write => ({ type: 'set-attribute', attr, value: after }));
  await send(client, ref, changes, writes, claims, now);
  return changes;
}

export async function undoSet(
  client: PerkeepClient,
  ref: string,
  changes: readonly Change[],
  now = new Date(),
): Promise<void> {
  const { attrs, claims } = await read(client, ref);
  await send(client, ref, changes, planUndo(attrs, changes), claims, now);
}
