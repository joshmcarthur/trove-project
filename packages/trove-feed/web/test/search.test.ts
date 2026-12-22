import { describe, expect, it } from 'vitest';

import { CHIP_LABELS, type Chip, constraintFor } from '../src/model/search';
import { PerkeepClient } from '../src/perkeep/client';

const CHIPS = Object.keys(CHIP_LABELS) as Chip[];

/** Every object inside a constraint. */
function* parts(value: unknown): Generator<Record<string, unknown>> {
  if (typeof value !== 'object' || value === null) return;
  yield value as Record<string, unknown>;
  for (const each of Object.values(value)) yield* parts(each);
}

/** What the whole constraint requires: the leaves of its top `and` tree. */
function required(constraint: any): object[] {
  const { logical } = constraint;
  return logical?.op === 'and' ? [...required(logical.a), ...required(logical.b)] : [constraint];
}

describe('constraintFor', () => {
  it('puts user text in values only', () => {
    const q = 'tag:x "or" (-is:image)';
    const constraint = constraintFor({ q, chip: 'all' });
    const strings = [...parts(constraint)].flatMap((part) =>
      Object.entries(part).filter(([, value]) => q.split(' ').includes(value as string)),
    );
    expect(new Set(strings.map(([key]) => key))).toEqual(new Set(['contains']));
    expect(JSON.stringify(constraint)).not.toContain('expression');
  });

  it('leaves out hidden records whatever the chip and words', () => {
    for (const chip of CHIPS) {
      for (const q of ['', 'may 2026 tea']) {
        expect(required(constraintFor({ q, chip }))).toContainEqual({ permanode: { skipHidden: true } });
      }
    }
  });
});

// Writes records: run only against a throwaway Perkeep.
const origin = process.env.PERKEEP_ORIGIN;
const password = process.env.PERKEEP_PASSWORD;

describe.skipIf(!origin || !password)('search on a real Perkeep', () => {
  const authorized = ((path: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers);
    headers.set('Authorization', `Basic ${btoa(`owner:${password}`)}`);
    return fetch(new URL(path, origin), { ...init, headers });
  }) as typeof globalThis.fetch;

  it('finds the right records by chip, word and date', async () => {
    const client = await PerkeepClient.discover(authorized);
    // In a title or file name of every record made here, and of no other.
    const token = `t${crypto.randomUUID().slice(0, 8)}`;
    const names = new Map<string, string>();

    const upload = async (name: string, content: string) => {
      const form = new FormData();
      // One byte for each character, so that the magic numbers survive.
      form.append('ui-upload-file-helper-form', new Blob([Buffer.from(content, 'latin1')]), `${token}-${name}`);
      const response = await authorized(client.config.uploadHelper, { method: 'POST', body: form });
      return ((await response.json()) as { got: { fileref: string }[] }).got[0]!.fileref;
    };
    const record = async (name: string, attrs: Record<string, string>, file?: [string, string]) => {
      const permanode = await client.createPermanode();
      names.set(permanode, name);
      if (file) attrs = { ...attrs, camliContent: await upload(...file) };
      else attrs = { title: `${token} ${name}`, ...attrs };
      for (const [attr, value] of Object.entries(attrs)) {
        await client.claim(permanode, 'set-attribute', attr, value);
      }
      return permanode;
    };
    // Perkeep reads the type of a file from its first bytes.
    const unique = () => crypto.randomUUID();
    await record('photo', {}, ['a.png', `\x89PNG\r\n\x1a\n${unique()}`]);
    await record('pdf', {}, ['b.pdf', `%PDF-1.4\n${unique()}`]);
    // A whole MPEG frame: Perkeep v0.12 can hang on audio that it cannot read.
    const frame = `\xff\xfb\x90\x00${unique()}`.padEnd(417, '\0');
    await record('audio', {}, ['c.mp3', `ID3\x03\x00\x00\x00\x00\x00\x00${frame}${frame}`]);
    await record('video', {}, ['d.webm', `\x1a\x45\xdf\xa3${unique()}`]);
    await record('note', {}, ['e.txt', `plain words ${unique()}`]);
    await record('link', { url: 'https://example.com/a', title: `${token} link` }, ['f.txt', unique()]);
    await record('post', { content: '<p>Kumara</p>', startDate: '2011-03-01T00:00:00Z' });
    await record('typed', { camliNodeType: `test:${token}`, description: 'a "quoted: thing"' });
    // Local midnight on 1 January is the first instant of the year.
    await record('new year', { startDate: new Date(2013, 0, 1).toISOString() });
    const tagged = await record('tagged', {});
    await client.claim(tagged, 'add-attribute', 'tag', 'other');
    await client.claim(tagged, 'add-attribute', 'tag', 'Feijoa');
    await record('hidden', { camliDefVis: 'hide', camliNodeType: `test:${token}`, url: 'https://example.com/' });

    const search = async (q: string, chip: Chip = 'all') => {
      const found: string[] = [];
      const constraint = constraintFor({ q: `${token} ${q}`, chip });
      for await (const page of client.pages({ constraint, sort: '-created', limit: 3 })) {
        found.push(...page.refs.map((ref) => names.get(ref) ?? ref));
      }
      return found.sort();
    };

    expect(await search('', 'photos')).toEqual(['photo']);
    expect(await search('', 'documents')).toEqual(['pdf']);
    expect(await search('', 'media')).toEqual(['audio', 'video']);
    expect(await search('', 'notes')).toEqual(['note', 'post']);
    expect(await search('', 'links')).toEqual(['link']);
    expect(await search('', 'mine')).toEqual(['typed']);
    expect((await search('')).length).toBe(10);
    expect(await search('FEIJOA')).toEqual(['tagged']);
    expect(await search('kumara')).toEqual(['post']);
    expect(await search('example.com/a')).toEqual(['link']);
    expect(await search('"quoted: thing"')).toEqual(['typed']);
    expect(await search('b.PDF')).toEqual(['pdf']);
    expect(await search('feijoa kumara')).toEqual([]);
    expect(await search('( \\ tag:other')).toEqual([]);
    expect(await search('2011')).toEqual(['post']);
    expect(await search('March 2011')).toEqual(['post']);
    expect(await search('2011 march')).toEqual(['post']);
    expect(await search('april 2011')).toEqual([]);
    expect(await search('march')).toContain('post');
    expect(await search('2013')).toEqual(['new year']);
    expect(await search('january 2013')).toEqual(['new year']);
    expect(await search('2012')).toEqual([]);
  }, 60_000);
});
