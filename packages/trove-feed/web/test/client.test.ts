import { describe, expect, it } from 'vitest';

import { photoCapture, textCapture } from '../src/model/capture';
import { toItem } from '../src/model/item';
import { HIDDEN, constraintFor } from '../src/model/search';
import { PerkeepClient, blobRef } from '../src/perkeep/client';
import { type Progress, applyEdit, applySet, saveCapture, undoSet } from '../src/perkeep/write';

const CONFIG = {
  blobRoot: '/bs/',
  searchRoot: '/search/',
  uiRoot: '/ui/',
  uploadHelper: '/ui/?camli.mode=uploadhelper',
  signing: { publicKeyBlobRef: 'sha224-aa', signHandler: '/sighelper/camli/sig/sign' },
};

/** A fetch that serves discovery, then the given JSON bodies in order. */
function fake(config: object, ...bodies: object[]) {
  const sent: string[] = [];
  const queue = [config, ...bodies];
  const fetch = async (_url: unknown, init?: RequestInit) => {
    sent.push(String(init?.body ?? ''));
    return new Response(JSON.stringify(queue.shift()));
  };
  return { fetch: fetch as typeof globalThis.fetch, sent };
}

describe('PerkeepClient', () => {
  it('makes the refs Perkeep makes', () => {
    expect(blobRef(new TextEncoder().encode('abc'))).toBe(
      'sha224-23097d223405d8228642a477bda255b32aadbce4bda0b3f7e36c9da7',
    );
  });

  it('refuses a discovery path that leaves the origin', async () => {
    for (const blobRoot of ['//evil.example/', '/\\evil.example/', 'https://evil.example/']) {
      const { fetch } = fake({ ...CONFIG, blobRoot });
      await expect(PerkeepClient.discover(fetch)).rejects.toThrow('origin-relative');
    }
  });

  it('never sends the empty value that would delete every value', async () => {
    const { fetch, sent } = fake(CONFIG);
    const client = await PerkeepClient.discover(fetch);
    await expect(client.claim('sha224-p', 'del-attribute', 'tag', '')).rejects.toThrow('no value');
    expect(sent).toHaveLength(1);
  });

  it('follows continue tokens to the last page', async () => {
    const { fetch, sent } = fake(
      CONFIG,
      { blobs: [{ blob: 'a' }], continue: 'token' },
      { blobs: null },
    );
    const client = await PerkeepClient.discover(fetch);
    const refs: string[] = [];
    for await (const page of client.pages({ expression: 'is:image' })) refs.push(...page.refs);
    expect(refs).toEqual(['a']);
    expect(JSON.parse(sent[2] ?? '{}').continue).toBe('token');
  });
});

// Writes records: run only against a throwaway Perkeep.
const origin = process.env.PERKEEP_ORIGIN;
const password = process.env.PERKEEP_PASSWORD;

describe.skipIf(!origin || !password)('PerkeepClient with a real Perkeep', () => {
  const authorized = ((path: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers);
    headers.set('Authorization', `Basic ${btoa(`owner:${password}`)}`);
    return fetch(new URL(path, origin), { ...init, headers });
  }) as typeof globalThis.fetch;

  it('writes claims, then finds, pages and time-travels them', async () => {
    const client = await PerkeepClient.discover(authorized);
    const type = `test:${crypto.randomUUID()}`;
    const refs: string[] = [];
    for (const title of ['one', 'two']) {
      const permanode = await client.createPermanode();
      await client.claim(permanode, 'set-attribute', 'camliNodeType', type);
      await client.claim(permanode, 'set-attribute', 'title', title);
      refs.push(permanode);
    }
    const first = refs[0]!;
    await new Promise((resolve) => setTimeout(resolve, 20));
    const before = new Date().toISOString();
    await new Promise((resolve) => setTimeout(resolve, 20));
    await client.claim(first, 'set-attribute', 'title', 'renamed');

    const found: string[] = [];
    const query = {
      constraint: { permanode: { attr: 'camliNodeType', value: type } },
      sort: '-created' as const,
      limit: 1,
      describe: { depth: 1 },
    };
    for await (const page of client.pages(query)) {
      for (const ref of page.refs) {
        expect(page.meta[ref]?.permanode?.attr.title).toBeDefined();
        found.push(ref);
      }
    }
    expect(found.sort()).toEqual([...refs].sort());

    const then = await client.describe(first, { at: before });
    expect(then[first]?.permanode?.attr.title).toEqual(['one']);
    const titles = (await client.claims(first)).filter((claim) => claim.attr === 'title');
    expect(titles.map((claim) => claim.value).sort()).toEqual(['one', 'renamed']);
  }, 30_000);

  it('writes an action over a claim from a fast clock, then undoes it', async () => {
    const client = await PerkeepClient.discover(authorized);
    const permanode = await client.createPermanode();
    const ahead = new Date(Date.now() + 3_600_000);
    await client.claim(permanode, 'set-attribute', 'lastWatered', '2026-01-01', ahead);
    const attrs = async () => (await client.describe(permanode))[permanode]?.permanode?.attr;

    const changes = await applySet(client, permanode, { lastWatered: '2026-02-02', state: 'wet' });
    expect(await attrs()).toEqual({ lastWatered: ['2026-02-02'], state: ['wet'] });
    await undoSet(client, permanode, changes);
    expect(await attrs()).toEqual({ lastWatered: ['2026-01-01'] });
    await expect(undoSet(client, permanode, changes)).rejects.toThrow('changed since');
    expect((await client.claims(permanode)).map((claim) => claim.type)).toHaveLength(5);
  }, 30_000);

  it('edits one tag, hides and unhides, then undoes', async () => {
    const client = await PerkeepClient.discover(authorized);
    const permanode = await client.createPermanode();
    await client.claim(permanode, 'add-attribute', 'tag', 'one');
    const attrs = async () => (await client.describe(permanode))[permanode]?.permanode?.attr;
    const listed = async (constraint: object) =>
      (await client.query({ constraint: { logical: { op: 'and', a: constraint, b: { blobRefPrefix: permanode } } } }))
        .refs;

    const tagged = await applyEdit(client, permanode, { addTag: 'two' });
    expect((await attrs())?.tag).toEqual(['one', 'two']);
    await undoSet(client, permanode, tagged);
    expect((await attrs())?.tag).toEqual(['one']);

    await applyEdit(client, permanode, { set: { camliDefVis: 'hide' } });
    expect(await listed(HIDDEN)).toEqual([permanode]);
    expect(await listed(constraintFor({ q: '', chip: 'all' }))).toEqual([]);
    await applyEdit(client, permanode, { set: { camliDefVis: '' } });
    expect((await attrs())?.camliDefVis).toBeUndefined();
    expect(await listed(HIDDEN)).toEqual([]);
  }, 30_000);

  it('captures a note and a photo that the feed finds under their dates', async () => {
    const client = await PerkeepClient.discover(authorized);
    const word = `capture-${crypto.randomUUID()}`;
    const png = Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEUlEQVR4nGP4z8DA8B+MgBgAHfAD/dPQfSYAAAAASUVORK5CYII=',
      'base64',
    );
    const written = new Date();
    const note = textCapture(`a note ${word}`, word, written)!;
    const taken = Date.UTC(2019, 4, 4, 12);
    const photo = photoCapture(new File([png], 'dot.png', { lastModified: taken }), word);
    const noteRef = await saveCapture(client, note, { attrs: new Set() });

    // The write stops after camliContent, and the draft gets a new title.
    const progress: Progress = { attrs: new Set() };
    const claim = client.claim.bind(client);
    let calls = 0;
    client.claim = (...args) => (++calls === 2 ? Promise.reject(new Error('offline')) : claim(...args));
    await expect(saveCapture(client, { ...photo, url: 'https://example.com/' }, progress)).rejects.toThrow('offline');
    const half = progress.permanode!;
    client.claim = claim;
    const photoRef = await saveCapture(client, photo, progress);
    expect(photoRef).toBe(half);

    const found = async (q: string, chip: 'notes' | 'photos') => {
      const page = await client.query({
        constraint: constraintFor({ q, chip }),
        sort: '-created',
        describe: { rules: [{ attrs: ['camliContent'] }] },
      });
      return page.refs.map((ref) => toItem(ref, page.meta)!);
    };
    const [foundNote, ...otherNotes] = await found(word, 'notes');
    expect(otherNotes).toEqual([]);
    expect(foundNote?.ref).toBe(noteRef);
    expect(Date.parse(foundNote!.date!)).toBe(written.getTime());
    const photos = await found(word, 'photos');
    expect(photos.map((item) => item.ref)).toEqual([photoRef]);
    expect(Date.parse(photos[0]!.date!)).toBe(taken);
    expect(photos[0]!.attrs.url).toBeUndefined();
    expect(photos[0]!.attrs['trove-consider']).toEqual(['true']);
  }, 30_000);

  it('dates items the way Perkeep orders them', async () => {
    const client = await PerkeepClient.discover(authorized);
    const type = `test:${crypto.randomUUID()}`;
    const names = new Map<string, string>();
    const pause = () => new Promise((resolve) => setTimeout(resolve, 20));

    // An empty modtime is one with no date, which the app never sends.
    const upload = (modtime = '') => client.uploadFile(new Blob([crypto.randomUUID()]), 'note.txt', modtime);
    const record = async (name: string, attrs: Record<string, string>) => {
      const permanode = await client.createPermanode();
      names.set(permanode, name);
      for (const [attr, value] of Object.entries({ camliNodeType: type, ...attrs })) {
        await client.claim(permanode, 'set-attribute', attr, value);
      }
      await pause();
      return permanode;
    };

    const content = await record('content claim', { camliContent: await upload() });
    await record('modtime only', {});
    await record('file modtime', { camliContent: await upload('2019-03-01T00:00:00Z') });
    await record('startDate', { startDate: '2018-03-01T00:00:00Z' });
    await record('date only is ignored', { startDate: '2017-03-01' });
    await record('file time before datePublished', {
      datePublished: '2021-03-01T00:00:00+13:00',
      camliContent: await upload('2016-03-01T00:00:00Z'),
    });
    await record('datePublished', { datePublished: '2020-03-01T00:00:00Z', camliContent: await upload() });
    // Perkeep should date this by its content claim. v0.12 takes the modtime.
    await client.claim(content, 'add-attribute', 'tag', 'later-tag');

    const page = await client.query({
      constraint: { permanode: { attr: 'camliNodeType', value: type } },
      sort: '-created',
      describe: { rules: [{ attrs: ['camliContent'] }] },
    });
    const items = page.refs.map((ref) => toItem(ref, page.meta)!);
    expect(items.map((item) => names.get(item.ref))).toEqual([
      'content claim',
      'date only is ignored',
      'modtime only',
      'datePublished',
      'file modtime',
      'startDate',
      'file time before datePublished',
    ]);
    const dates = items.map((item) => Date.parse(item.date!));
    expect(dates).toEqual([...dates].sort((a, b) => b - a));
  }, 30_000);
});
