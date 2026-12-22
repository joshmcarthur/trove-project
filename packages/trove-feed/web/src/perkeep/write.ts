/** Writes: an action, an edit or their Undo, after reading the record again, and new records. */
import { type Capture, captureAttrs } from '../model/capture';
import {
  type Change,
  type Edit,
  type Write,
  claimDates,
  planEdit,
  planSet,
  planUndo,
  resolveSet,
  writeOf,
} from '../model/changes';
import type { PerkeepClient } from './client';

/** A write that stopped: `written` was saved before it did, `unwritten` was not. */
export class WriteError extends Error {
  constructor(
    cause: unknown,
    readonly written: readonly Change[],
    readonly unwritten: readonly Change[] = [],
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
      throw new WriteError(error, changes.slice(0, index), changes.slice(index));
    }
  }
}

export async function applySet(client: PerkeepClient, ref: string, set: unknown, now = new Date()): Promise<Change[]> {
  const values = resolveSet(set, now);
  const { attrs, claims } = await read(client, ref);
  const changes = planSet(attrs, values);
  await send(client, ref, changes, changes.map(writeOf), claims, now);
  return changes;
}

/** An edit from the record view. Gives no changes when the record already reads so. */
export async function applyEdit(client: PerkeepClient, ref: string, edit: Edit, now = new Date()): Promise<Change[]> {
  const { attrs, claims } = await read(client, ref);
  const changes = planEdit(attrs, edit);
  await send(client, ref, changes, changes.map(writeOf), claims, now);
  return changes;
}

/** One edit on many records. A record that fails does not stop the others. */
export async function applyEdits(client: PerkeepClient, refs: readonly string[], edit: Edit) {
  const saved: { ref: string; changes: Change[] }[] = [];
  const failed: { ref: string; error: unknown }[] = [];
  for (const ref of refs) {
    try {
      const changes = await applyEdit(client, ref, edit);
      if (changes.length) saved.push({ ref, changes });
    } catch (error) {
      failed.push({ ref, error });
    }
  }
  return { saved, failed };
}

/** A new set with no members yet. One that gets no name is hidden again. */
export async function createSet(client: PerkeepClient, name: string): Promise<string> {
  const title = name.trim();
  if (!title) throw new Error('A set needs a name.');
  const ref = await client.createPermanode();
  try {
    await client.claim(ref, 'set-attribute', 'title', title);
  } catch (error) {
    await client.claim(ref, 'set-attribute', 'camliDefVis', 'hide').catch(() => {});
    throw error;
  }
  return ref;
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

/** How far one capture got. Give it again to finish it, not to start another. */
export interface Progress {
  permanode?: string;
  /** Attributes that may have been written. */
  attrs: Set<string>;
}

/**
 * Writes one new record. A second try with the same `progress` finishes the
 * same permanode, also when the draft was changed in between.
 */
export async function saveCapture(client: PerkeepClient, capture: Capture, progress: Progress): Promise<string> {
  const fileRef = await client.uploadFile(capture.file, capture.fileName, capture.modtime);
  const permanode = (progress.permanode ??= await client.createPermanode());
  const attrs = captureAttrs(fileRef, capture);
  for (const attr of progress.attrs) {
    if (attrs.some(([name]) => name === attr)) continue;
    await client.claim(permanode, 'del-attribute', attr);
    progress.attrs.delete(attr);
  }
  for (const [attr, value] of attrs) {
    // Noted before the write: a lost answer does not say the claim was not saved.
    progress.attrs.add(attr);
    await client.claim(permanode, 'set-attribute', attr, value);
  }
  return permanode;
}
