import { describe, expect, it, vi } from 'vitest';

import { loadRegistry, readIndex } from '../src/handlers/load';

const PAGE = 'https://feed.example/trove/feed/#/';

const entry = (id: string, change: object = {}, source = 'owner') => ({
  source,
  base: `handlers/${source}/`,
  file: `${id}.json`,
  manifest: { api: 1, id, match: { attr: id }, module: `${id}.js` },
  ...change,
});

const ids = (entries: object[]) => readIndex({ handlers: entries }, PAGE).map((handler) => handler.manifest.id);

vi.spyOn(console, 'warn').mockImplementation(() => {});

describe('readIndex', () => {
  it('keeps the good handlers beside a bad one', () => {
    expect(ids([entry('a'), null as never, entry('b', { manifest: { api: 2 } }), entry('c')])).toEqual(['a', 'c']);
  });

  it('refuses a folder or module outside the source', () => {
    const bad = [
      'https://evil.example/handlers/owner/',
      '//evil.example/',
      '/handlers/owner/',
      'handlers/owner/../../',
      'handlers/owner/%2e%2e/',
      'handlers/other/',
      'handlers/owner',
    ].map((base) => entry('a', { base }));
    const module = (path: string) => entry('a', { manifest: { api: 1, id: 'a', match: { attr: 'a' }, module: path } });
    expect(ids([...bad, module('../x.js'), module('//evil.example/x.js'), module('%2e%2e/x.js')])).toEqual([]);
  });

  it('ranks the owner first and packages in the order listed', () => {
    const found = readIndex(
      { handlers: [entry('a', {}, 'alpha'), entry('b', {}, 'beta'), entry('c'), entry('d', {}, 'alpha')] },
      PAGE,
    );
    expect(found.map((handler) => handler.rank)).toEqual([1, 2, 0, 1]);
    expect(found[0]?.base).toBe('https://feed.example/trove/feed/handlers/alpha/');
  });
});

describe('loadRegistry', () => {
  it('has the built-ins when the list cannot be loaded', async () => {
    const note = { ref: 'r', attrs: { url: ['https://example.com/'] } };
    for (const fetch of [async () => new Response('', { status: 500 }), async () => new Response('not json')]) {
      const registry = await loadRegistry(PAGE, fetch as typeof globalThis.fetch);
      expect(registry.pick(note)?.manifest.id).toBe('link');
    }
  });
});
