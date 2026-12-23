import type { PerkeepClient } from '../perkeep/client';
import type { AppApi, Item } from './contract';

// Blocks that end a line when HTML is shown as text.
const BLOCKS = 'address,article,aside,blockquote,br,div,figure,h1,h2,h3,h4,h5,h6,hr,li,ol,p,pre,section,table,tr,ul';

/** DOMParser documents run no script and load nothing. */
function plainText(html: string): string {
  const { body } = new DOMParser().parseFromString(html, 'text/html');
  body.querySelectorAll('script,style,template,noscript').forEach((node) => node.remove());
  body.querySelectorAll(BLOCKS).forEach((node) => node.after('\n'));
  return (body.textContent ?? '').replace(/\n\s*\n\s*/g, '\n\n').trim();
}

export function createApi(
  client: PerkeepClient,
  lookup: (ref: string) => Item | undefined,
  writes: Pick<AppApi, 'write' | 'edit' | 'batch'>,
): AppApi {
  const { uiRoot } = client.config;
  const url = (kind: string, ref: string, name = 'file') =>
    `${uiRoot}${kind}/${encodeURIComponent(ref)}/${encodeURIComponent(name)}`;
  const fileUrl = (item: Item) => (item.file ? url('download', item.file.ref, item.file.name) : '');

  return {
    readOnly: false,
    fileUrl,
    thumbnailUrl(item, px) {
      const { file } = item;
      if (!file?.mime?.startsWith('image/')) return '';
      const size = Math.round(px);
      return `${url('thumbnail', file.ref, file.name)}?mw=${size}&mh=${size}`;
    },
    async readText(item, { maxBytes = 65536 } = {}) {
      if (!item.file) return { text: '', truncated: false };
      const truncated = item.file.size > maxBytes;
      const bytes = await client.bytes(fileUrl(item), truncated ? maxBytes : undefined);
      return { text: new TextDecoder().decode(bytes), truncated };
    },
    plainText,
    lookup,
    ...writes,
    async claims(ref) {
      const claims = await client.claims(ref);
      return claims
        .map(({ date, type, attr, value }) => ({ date, type, attr, value }))
        .sort((a, b) => Date.parse(a.date) - Date.parse(b.date));
    },
  };
}
