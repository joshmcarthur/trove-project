import { describe, expect, it } from 'vitest';

import { isHidden, toItem } from '../src/model/item';
import type { FileInfo, Meta } from '../src/perkeep/types';

function meta(attr: Record<string, string[]>, file?: Partial<FileInfo>): Meta {
  return {
    p: { blobRef: 'p', permanode: { attr: { ...attr, camliContent: ['f'] }, modtime: '2026-05-05T00:00:00Z' } },
    f: {
      blobRef: 'f',
      file: { fileName: 'a.jpg', size: 3, mimeType: 'image/jpeg', ...file },
      image: { width: 4, height: 5 },
    },
  };
}

describe('toItem', () => {
  it('takes the title from the record and the file from its content', () => {
    const item = toItem('p', meta({ title: ['Beach', 'Other'], camliNodeType: ['t'] }))!;
    expect([item.title, item.type]).toEqual(['Beach', 't']);
    expect(item.file).toEqual({ ref: 'f', name: 'a.jpg', size: 3, mime: 'image/jpeg', width: 4, height: 5 });
    expect(toItem('p', meta({}))?.title).toBeUndefined();
    expect(toItem('missing', meta({}))).toBeUndefined();
  });

  it('dates an item in the order Perkeep sorts by', () => {
    const at = (day: number) => `2020-01-0${day}T00:00:00Z`;
    const attr: Record<string, string[]> = {
      paymentDueDate: [at(1)],
      startDate: [at(2)],
      dateCreated: [at(3)],
      datePublished: [at(5)],
      dateModified: [at(6)],
    };
    const file: Partial<FileInfo> = { time: at(4), modTime: at(7) };
    const date = () => toItem('p', meta(attr, file))?.date;
    const drop = [
      () => delete attr.paymentDueDate,
      () => delete attr.startDate,
      () => delete attr.dateCreated,
      () => delete file.time,
      () => delete attr.datePublished,
      () => delete attr.dateModified,
      () => delete file.modTime,
    ];
    for (const [index, remove] of drop.entries()) {
      expect(date()).toBe(at(index + 1));
      remove();
    }
    // The modtime, and never the date of the camliContent claim.
    expect(date()).toBe('2026-05-05T00:00:00Z');
  });

  it('ignores an attribute date that is not RFC 3339', () => {
    expect(toItem('p', meta({ startDate: ['2020-01-01'] }))?.date).toBe('2026-05-05T00:00:00Z');
  });
});

describe('isHidden', () => {
  it('is true only for a record that is set to hide', () => {
    const item = (attr: Record<string, string[]>) => toItem('p', { p: { blobRef: 'p', permanode: { attr } } });
    expect(isHidden(item({ camliDefVis: ['hide'] }))).toBe(true);
    expect(isHidden(item({}))).toBe(false);
    expect(isHidden(undefined)).toBe(false);
  });
});
