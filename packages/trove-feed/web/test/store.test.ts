import { describe, expect, it, vi } from 'vitest';

import { textCapture } from '../src/model/capture';
import { type Records, RecordStore } from '../src/model/store';
import type { PerkeepClient } from '../src/perkeep/client';
import type { Meta } from '../src/perkeep/types';

/** Perkeep in memory. `hold` keeps back the next answer, read before it is let go. */
function setup(records: Record<string, Record<string, string[]>>) {
  let gate: Promise<void> | undefined;
  let broken = false;
  const written: string[] = [];
  const answer = async (refs: string[]) => {
    if (broken) throw new Error('offline');
    const meta: Meta = {};
    for (const ref of refs) {
      if (records[ref]) meta[ref] = { blobRef: ref, camliType: 'permanode', permanode: { attr: structuredClone(records[ref]) } };
    }
    const held = gate;
    gate = undefined;
    await held;
    return meta;
  };
  const client = {
    describe: (ref: string) => answer([ref]),
    query: async () => ({ refs: Object.keys(records), meta: await answer(Object.keys(records)) }),
    claims: async () => [],
    uploadFile: async () => 'file',
    createPermanode: async () => {
      records.made = {};
      return 'made';
    },
    claim: async (ref: string, type: string, attr: string, value?: string) => {
      if (attr === 'refused') throw new Error('refused');
      written.push(`${attr}=${value}`);
      if (type === 'del-attribute') delete records[ref]![attr];
      else records[ref]![attr] = [value!];
    },
  };
  const pushed: Records[] = [];
  const wrote: string[] = [];
  const store = new RecordStore(
    client as unknown as PerkeepClient,
    (next) => pushed.push(next),
    (ref) => wrote.push(ref),
  );
  return {
    store,
    pushed,
    wrote,
    written,
    client,
    breakReads: () => (broken = true),
    hold() {
      let release!: () => void;
      gate = new Promise((resolve) => (release = resolve));
      return release;
    },
  };
}

const title = (store: RecordStore, ref: string) => store.records.get(ref)?.title;

describe('RecordStore', () => {
  it('drops an answer that was asked for before a write', async () => {
    const { store, hold } = setup({ a: { title: ['old'] }, b: { title: ['b'] } });
    const release = hold();
    const page = store.page({});
    await store.write('a', { title: 'new' });
    release();
    await page;
    expect(title(store, 'a')).toBe('new');
    // The rest of that answer still counts.
    expect(title(store, 'b')).toBe('b');
  });

  it('gives a new item only to the record that changed and the sets it is in', async () => {
    const { store, pushed } = setup({ a: { title: ['a'] }, b: { title: ['b'] }, set: { camliMember: ['a'] } });
    await store.page({});
    const before = store.records;
    await store.page({});
    expect(pushed).toHaveLength(1);
    await store.write('a', { title: 'new' });
    expect(pushed.at(-1)).toBe(store.records);
    expect(store.records.get('b')).toBe(before.get('b'));
    expect(store.records.get('a')).not.toBe(before.get('a'));
    expect(store.records.get('set')).not.toBe(before.get('set'));
    expect(before.get('a')?.title).toBe('a');
  });

  it('says which records were written, and not which a page loaded', async () => {
    const { store, wrote } = setup({ a: {} });
    await store.page({});
    expect(wrote).toEqual([]);
    await store.write('a', { title: 'new' });
    const capture = textCapture('Bread', '', new Date())!;
    expect(await store.capture(capture, { attrs: new Set() })).toBe('made');
    expect(wrote).toEqual(['a', 'made']);
    expect(store.records.get('made')?.attrs.camliContent).toEqual(['file']);
  });

  it('edits and undoes many records, past one that fails', async () => {
    const { store, wrote, client } = setup({ a: {}, bad: {}, b: {} });
    await store.page({});
    const { claim } = client;
    client.claim = async (ref, ...rest) => {
      if (ref === 'bad') throw new Error('refused');
      return claim(ref, ...rest);
    };
    const { saved, failed, current } = await store.editAll(['a', 'bad', 'b'], { addTag: 'x' });
    expect([saved.map(({ ref }) => ref), failed.map(({ ref }) => ref), current]).toEqual([['a', 'b'], ['bad'], true]);
    expect(store.records.get('b')?.attrs.tag).toEqual(['x']);
    // `a` changes before the Undo, so only `b` is restored.
    await store.edit('a', { removeTag: 'x' });
    const undone = await store.undoAll(saved);
    expect(undone.failed.map(({ entry }) => entry.ref)).toEqual(['a']);
    expect(store.records.get('b')?.attrs.tag).toBeUndefined();
    expect(wrote).toEqual(['a', 'bad', 'b', 'a', 'a', 'b']);
  });

  it('counts once more for all the calls made during a count', async () => {
    const { store, client } = setup({ a: {}, b: {} });
    const query = vi.spyOn(client, 'query');
    const counts: number[] = [];
    const count = store.counter({}, (found) => counts.push(found));
    await Promise.all([count(), count(), count()]);
    await vi.waitFor(() => expect(counts).toEqual([2, 2]));
    expect(query).toHaveBeenCalledTimes(2);
  });

  it('says a write was saved when only the read after it failed', async () => {
    const { store, client, breakReads } = setup({ a: { title: ['old'] } });
    await store.page({});
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const { claim } = client;
    client.claim = async (...args) => {
      await claim(...args);
      breakReads();
    };
    expect(await store.write('a', { title: 'new' })).toEqual({
      changes: [{ attr: 'title', before: 'old', after: 'new' }],
      current: false,
    });
    warn.mockRestore();
  });

  it('writes a double press once, and goes on after a write that failed', async () => {
    const { store, written } = setup({ a: {} });
    const failed = store.write('a', { refused: 'x' });
    const presses = [store.write('a', { title: 'new' }), store.write('a', { title: 'new' })];
    await expect(failed).rejects.toThrow('refused');
    const [saved] = await Promise.all(presses);
    expect(written).toEqual(['title=new']);
    await store.undo('a', saved!.changes);
    expect(store.records.get('a')?.attrs.title).toBeUndefined();
  });
});
