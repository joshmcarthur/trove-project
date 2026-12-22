import { describe, expect, it } from 'vitest';

import { PerkeepClient, blobRef } from '../src/perkeep/client';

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
});
