import type { Item } from '../handlers/contract';
import type { Meta } from '../perkeep/types';

// Go's time.RFC3339, which Perkeep uses to read attribute dates.
const RFC3339 = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)$/;

/**
 * The date Perkeep v0.12 sorts `-created` by. v0.12 means to use the date of
 * the camliContent claim before the modtime, but never does: its
 * `PermanodeTime` overwrites the flag that would let it.
 */
function itemDate(ref: string, meta: Meta): string | undefined {
  const permanode = meta[ref]?.permanode;
  const attr = permanode?.attr;
  const file = meta[attr?.camliContent?.[0] ?? '']?.file;
  const first = (...names: string[]) =>
    names
      .map((name) => attr?.[name]?.[0])
      .find((value) => value && RFC3339.test(value) && !Number.isNaN(Date.parse(value)));
  return (
    first('paymentDueDate', 'startDate', 'dateCreated') ??
    file?.time ??
    first('datePublished', 'dateModified') ??
    file?.modTime ??
    permanode?.modtime
  );
}

/** Hidden records are left out of every list. */
export const isHidden = (item: Item | undefined) => !!item?.attrs.camliDefVis?.includes('hide');

export function toItem(ref: string, meta: Meta): Item | undefined {
  const permanode = meta[ref]?.permanode;
  if (!permanode) return undefined;
  const attrs: Record<string, readonly string[]> = Object.create(null);
  for (const [name, values] of Object.entries(permanode.attr)) {
    if (values?.length) attrs[name] = Object.freeze([...values]);
  }
  const content = meta[attrs.camliContent?.[0] ?? ''];
  return Object.freeze({
    ref,
    type: attrs.camliNodeType?.[0],
    title: attrs.title?.[0],
    date: itemDate(ref, meta),
    attrs: Object.freeze(attrs),
    file: content?.file && {
      ref: content.blobRef,
      name: content.file.fileName,
      size: content.file.size,
      mime: content.file.mimeType,
      width: content.image?.width,
      height: content.image?.height,
    },
  });
}
