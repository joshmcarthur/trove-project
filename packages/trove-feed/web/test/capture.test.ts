import { describe, expect, it } from 'vitest';

import { captureAttrs, linkIn, photoCapture, textCapture } from '../src/model/capture';

const AT = new Date('2026-12-22T01:02:03.000Z');

describe('capture', () => {
  it('takes only one http or https URL as a link', () => {
    expect(linkIn('  https://example.com/a?b=1#c \n')).toBe('https://example.com/a?b=1#c');
    expect(linkIn('HTTP://example.com')).toBe('HTTP://example.com');
    for (const text of [
      'javascript:alert(1)',
      'data:text/html,x',
      'see https://example.com',
      'https://example.com today',
      'https://a.example\nhttps://b.example',
      'http:example.com',
      'https:///path',
      'https://',
      'example.com',
    ]) {
      expect(linkIn(text), text).toBeUndefined();
    }
  });

  it('writes the record shape of trove capture, with no dateCreated', async () => {
    const link = textCapture(' https://example.com ', ' Example ', AT)!;
    expect(captureAttrs('sha224-f', link)).toEqual([
      ['camliContent', 'sha224-f'],
      ['trove-consider', 'true'],
      ['fileName', 'shared-text.txt'],
      ['title', 'Example'],
      ['url', 'https://example.com'],
    ]);
    expect(await link.file.text()).toBe('https://example.com');
    expect(link.modtime).toBe('2026-12-22T01:02:03.000Z');

    const note = textCapture('javascript:alert(1)\n', '  ', AT)!;
    expect(captureAttrs('sha224-f', note).map(([attr]) => attr)).toEqual(['camliContent', 'trove-consider', 'fileName']);
    expect(await note.file.text()).toBe('javascript:alert(1)\n');
    expect(textCapture(' \n ', 'title only', AT)).toBeUndefined();

    const photo = photoCapture(new File(['x'], 'a.jpg', { lastModified: Date.UTC(2020, 2, 3) }), '');
    expect(photo.modtime).toBe('2020-03-03T00:00:00.000Z');
    expect(captureAttrs('sha224-f', photo).map(([attr]) => attr)).toEqual(['camliContent', 'trove-consider', 'fileName']);
  });
});
