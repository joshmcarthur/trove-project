import { describe, expect, it } from 'vitest';

import { builtins } from '../src/handlers/builtin';
import type { Item } from '../src/handlers/contract';
import { type Handler, Registry, readManifest } from '../src/handlers/registry';

const registry = new Registry(builtins);

function item(attrs: Item['attrs'], name?: string, mime?: string): Item {
  const file = name ? { ref: 'sha224-f', name, size: 1, mime } : undefined;
  return { ref: 'sha224-p', type: attrs.camliNodeType?.[0], attrs, file };
}

const external = (rank: number, id: string, match: object, file = id): Handler => ({
  manifest: readManifest({ api: 1, id, match }).manifest!,
  rank,
  file,
});

describe('pick', () => {
  const id = (found: Item, from = registry) => from.pick(found)?.manifest.id;

  it('orders the built-ins', () => {
    const url = { url: ['https://example.com/'] };
    expect(id(item(url, 'a.jpg', 'image/jpeg'))).toBe('photo');
    expect(id(item(url, 'shared-text.txt', 'text/plain'))).toBe('link');
    expect(id(item({}, 'a.MD'))).toBe('note');
    expect(id(item({}, 'a.txt', 'Text/Plain; charset=utf-8'))).toBe('note');
    expect(id(item({ content: ['<p>x</p>'], ...url }))).toBe('post');
    expect(id(item({ camliMember: ['sha224-m'], content: ['x'] }))).toBe('set');
    // Perkeep reads a note that starts with a tag as HTML.
    expect(id(item({}, 'shared-text.txt', 'text/html; charset=utf-8'))).toBe('note');
    expect(id(item({}, 'page.html', 'text/html'))).toBeUndefined();
    expect(id(item({}, 'a.json', 'application/json'))).toBeUndefined();
  });

  it('puts a type match first, then the source, then how exact the match is', () => {
    const custom = new Registry([
      ...builtins,
      external(1, 'recipe', { camliNodeType: 'example.com:recipe' }),
      external(0, 'owner-images', { mime: 'image/*' }),
      external(1, 'package-jpeg', { mime: 'image/jpeg' }),
    ]);
    const recipe = item({ camliNodeType: ['example.com:recipe'] }, 'a.jpg', 'image/jpeg');
    expect(id(recipe, custom)).toBe('recipe');
    expect(id(item({}, 'a.jpg', 'image/jpeg'), custom)).toBe('owner-images');

    const oneSource = new Registry([
      external(0, 'any', { mime: 'image/*' }, 'a.json'),
      external(0, 'titled', { attr: 'title' }, 'b.json'),
      external(0, 'jpeg', { mime: 'image/jpeg' }, 'c.json'),
    ]);
    expect(id(item({ title: ['t'] }, 'a.jpg', 'image/jpeg'), oneSource)).toBe('jpeg');
    expect(id(item({ title: ['t'] }, 'a.png', 'image/png'), oneSource)).toBe('titled');
  });

  it('lets the owner replace a built-in by id', () => {
    const replaced = new Registry([...builtins, external(0, 'photo', { attr: 'never' })]);
    expect(id(item({}, 'a.jpg', 'image/jpeg'), replaced)).toBeUndefined();
  });
});

describe('readManifest', () => {
  const good = { api: 1, id: 'x', match: { attr: 'a' } };

  it('refuses what the contract does not allow', () => {
    const bad = [
      { api: 2 },
      { id: '' },
      { match: {} },
      { match: { attr: 'a', mime: 'b/c' } },
      { match: { other: 'a' } },
      ...['tag', 'camliContent', 'trove-consider'].map((attr) => ({ actions: [{ label: 'l', set: { [attr]: 'v' } }] })),
      { actions: [{ label: 'l', set: { a: '' } }] },
      { actions: [{ label: 'l', set: { a: 1 } }] },
      { actions: [{ label: 'l', set: { a: '$user' } }] },
      { actions: [{ label: 'l', set: { a: 'v' }, add: { a: 'v' } }] },
      ...['/a.js', '//e.example/a.js', 'https://e.example/a.js', '../a.js', 'a\\b.js', '%2e%2e/a.js',
        '.\t./a.js', 'a.js?x', 'a.js#x', 'a.mjs'].map((module) => ({ module })),
      { elements: { card: 'plain' } },
      { elements: { card: 'pk-photo' } },
    ];
    for (const change of bad) {
      expect(readManifest({ ...good, ...change }).manifest, JSON.stringify(change)).toBeUndefined();
    }
  });

  it('keeps a good manifest and warns of unknown keys', () => {
    const read = readManifest({
      ...good,
      actions: [{ label: 'Watered', set: { lastWatered: '$today' } }],
      module: './card.js',
      elements: { card: 'my-card' },
      extra: true,
    });
    expect(read.manifest?.module).toBe('./card.js');
    expect(read.warnings).toEqual(['manifest: unknown key extra']);
  });
});
