/** Every loaded record, held once, and every write to one. The app owns it. */
import type { Item } from '../handlers/contract';
import type { PerkeepClient } from '../perkeep/client';
import type { Meta, SearchQuery } from '../perkeep/types';
import {
  type Progress,
  applyEdit,
  applyEdits,
  applySet,
  createSet,
  saveCapture,
  undoSet,
} from '../perkeep/write';
import type { Capture } from './capture';
import type { Change, Edit } from './changes';
import { toItem } from './item';
import { SETS } from './queries';

/** An item keeps its identity until its record, its file or a member changes. */
export type Records = ReadonlyMap<string, Item>;

export interface Saved {
  changes: readonly Change[];
  /** False when the write was saved but the record could not be read again. */
  current: boolean;
}

/** What was written to each of several records. */
export type Entries = readonly { ref: string; changes: readonly Change[] }[];

export const RULES = [{ attrs: ['camliContent', 'camliMember'] }];

export class RecordStore {
  records: Records = new Map();

  private readonly meta: Meta = {};
  private clock = 0;
  /** When each blob was last asked for or written. An answer older than that is dropped. */
  private readonly newest = new Map<string, number>();
  /** Writes run one at a time, so each reads what the one before it wrote. */
  private writes: Promise<unknown> = Promise.resolve();
  private readonly pending = new Map<string, Promise<unknown>>();

  constructor(
    private readonly client: PerkeepClient,
    private readonly changed: (records: Records) => void,
    /** Says that a record was written, once it was read again. A page is not a write. */
    private readonly wrote: (ref: string) => void,
  ) {}

  /** One page of a search. Its records are in `records` when this resolves. */
  async page(query: SearchQuery): Promise<{ refs: string[]; next?: string }> {
    const asked = ++this.clock;
    const { refs, meta, next } = await this.client.query({ ...query, describe: { rules: RULES } });
    this.merge(meta, asked);
    return { refs, next };
  }

  /** Reads one record again. False when Perkeep has no such blob. */
  async read(ref: string): Promise<boolean> {
    const asked = ++this.clock;
    const meta = await this.client.describe(ref, { rules: RULES });
    this.merge(meta, asked);
    return !!meta[ref];
  }

  /** Whether a record is in a search. Perkeep does the matching. */
  async matches(constraint: object, ref: string): Promise<boolean> {
    const both = { logical: { op: 'and', a: constraint, b: { blobRefPrefix: ref } } };
    return (await this.client.query({ constraint: both })).refs.includes(ref);
  }

  /** The newest sets by name. Their members are not read, since there can be many. */
  async sets(): Promise<{ ref: string; name: string }[]> {
    const page = await this.client.query({ constraint: SETS, sort: '-created', limit: 200, describe: {} });
    return page.refs.map((ref) => ({ ref, name: toItem(ref, page.meta)?.title ?? 'Untitled' }));
  }

  /** Makes a function that counts a search. Calls made while it counts share one more count. */
  counter(constraint: object, counted: (count: number) => void): () => Promise<void> {
    let asked = false;
    let counting = false;
    return async () => {
      asked = true;
      if (counting) return;
      counting = true;
      while (asked) {
        asked = false;
        try {
          counted((await this.client.query({ constraint, limit: -1 })).refs.length);
        } catch (error) {
          console.warn('could not count records', error);
        }
      }
      counting = false;
    };
  }

  /** Saves a new record. It does not wait for other writes, since a photo can take long. */
  async capture(capture: Capture, progress: Progress): Promise<string> {
    const ref = await saveCapture(this.client, capture, progress);
    await this.confirm(ref);
    return ref;
  }

  write(ref: string, set: unknown): Promise<Saved> {
    return this.queue(`${ref} ${JSON.stringify(set)}`, () => this.save(ref, () => applySet(this.client, ref, set)));
  }

  edit(ref: string, edit: Edit): Promise<Saved> {
    return this.queue(`${ref} ${JSON.stringify(edit)}`, () => this.save(ref, () => applyEdit(this.client, ref, edit)));
  }

  /** One edit on many records. A record that fails does not stop the others. */
  editAll(refs: readonly string[], edit: Edit) {
    return this.queue(`${refs} ${JSON.stringify(edit)}`, async () => {
      const result = await applyEdits(this.client, refs, edit);
      return { ...result, current: await this.confirmAll(refs) };
    });
  }

  /** Makes a set with no members yet. */
  createSet(name: string): Promise<string> {
    return this.queue(`new set ${name}`, async () => {
      const ref = await createSet(this.client, name);
      await this.confirm(ref);
      return ref;
    });
  }

  undo(ref: string, changes: readonly Change[]): Promise<Saved> {
    return this.queue(`undo ${ref} ${JSON.stringify(changes)}`, () =>
      this.save(ref, async () => {
        await undoSet(this.client, ref, changes);
        return changes;
      }),
    );
  }

  /** A record that cannot be undone does not stop the others. */
  undoAll(entries: Entries) {
    return this.queue(`undo ${JSON.stringify(entries)}`, async () => {
      const failed: { entry: Entries[number]; error: unknown }[] = [];
      for (const entry of entries) {
        try {
          await undoSet(this.client, entry.ref, entry.changes);
        } catch (error) {
          failed.push({ entry, error });
        }
      }
      return { failed, current: await this.confirmAll(entries.map(({ ref }) => ref)) };
    });
  }

  /** Runs a write after the others. The same write, asked for while it waits, runs once. */
  private queue<T>(key: string, write: () => Promise<T>): Promise<T> {
    const waiting = this.pending.get(key);
    // A key names one kind of write, so its answer has one type.
    if (waiting) return waiting as Promise<T>;
    const run = this.writes.then(write).finally(() => this.pending.delete(key));
    this.pending.set(key, run);
    this.writes = run.catch(() => {});
    return run;
  }

  private async save(ref: string, write: () => Promise<readonly Change[]>): Promise<Saved> {
    try {
      const changes = await write();
      return { changes, current: await this.confirm(ref) };
    } catch (error) {
      // A part may be saved, or another client may have changed the record.
      await this.confirm(ref);
      throw error;
    }
  }

  private async confirmAll(refs: readonly string[]): Promise<boolean> {
    let current = true;
    for (const ref of refs) current = (await this.confirm(ref)) && current;
    return current;
  }

  /** Shows what Perkeep now has, and outdates every read that began before. */
  private async confirm(ref: string): Promise<boolean> {
    this.newest.set(ref, ++this.clock);
    try {
      const found = await this.read(ref);
      this.wrote(ref);
      return found;
    } catch (error) {
      console.warn('could not read a record again', error);
      return false;
    }
  }

  private merge(meta: Meta, asked: number): void {
    const blobs = new Set<string>();
    for (const [ref, blob] of Object.entries(meta)) {
      if (asked < (this.newest.get(ref) ?? 0)) continue;
      this.newest.set(ref, asked);
      if (JSON.stringify(blob) === JSON.stringify(this.meta[ref])) continue;
      this.meta[ref] = blob;
      blobs.add(ref);
    }
    if (!blobs.size) return;
    const records = new Map(this.records);
    const renewed = new Set<string>();
    const renew = (ref: string) => {
      const item = toItem(ref, this.meta);
      if (!item) return;
      records.set(ref, item);
      renewed.add(ref);
    };
    for (const ref of blobs) renew(ref);
    const uses = (attr: string, refs: ReadonlySet<string>) => {
      for (const [ref, item] of this.records) {
        if (!renewed.has(ref) && item.attrs[attr]?.some((used) => refs.has(used))) renew(ref);
      }
    };
    uses('camliContent', blobs);
    // A set draws its members, so it is drawn again with them.
    uses('camliMember', new Set(renewed));
    this.records = records;
    this.changed(records);
  }
}
