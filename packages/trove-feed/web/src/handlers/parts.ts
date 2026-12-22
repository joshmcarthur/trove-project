/** What the built-in cards share. */
import { css, html, nothing } from 'lit';

import type { HandlerApi, Item } from './contract';

/** Only web links from data become links. */
export function safeHref(value: string): string | undefined {
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : undefined;
  } catch {
    return undefined;
  }
}

export function titleOf(item: Item): string {
  return item.title || item.file?.name || 'Untitled';
}

export function fileSize(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} kB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

/** Attributes not listed as fields: Perkeep's own, ours, and the title. */
export const hidden = (attr: string) => attr === 'title' || attr.startsWith('camli') || attr.startsWith('trove-');

/** A click listener that asks the app to open a record. */
export const opens = (ref: string) => (event: Event) =>
  event.currentTarget!.dispatchEvent(new CustomEvent('pk-open', { detail: { ref }, bubbles: true, composed: true }));

/** A square that opens a record: its thumbnail, or else its title. */
export function tile(api: HandlerApi, item: Item, px: number) {
  const src = api.thumbnailUrl(item, px);
  return html`<button class="tile" type="button" aria-label=${`Open ${titleOf(item)}`} @click=${opens(item.ref)}>
    ${src ? html`<img src=${src} alt="" loading="lazy" />` : titleOf(item)}
  </button>`;
}

/** `open` is the record the card opens. A card without it has no Open button. */
export function card(kind: string, detail: string | undefined, body: unknown, variant = '', open?: Item) {
  return html`<article class=${variant}>
    <div class="top">
      <p class="kind">${kind}${detail ? ` · ${detail}` : ''}</p>
      ${open
        ? html`<button class="open" type="button" aria-label=${`Open ${titleOf(open)}`} @click=${opens(open.ref)}>
            Open
          </button>`
        : nothing}
    </div>
    ${body}
  </article>`;
}

export function download(api: HandlerApi, item: Item) {
  const url = api.fileUrl(item);
  return url ? html`<p><a class="button" href=${url} download>Download</a></p>` : nothing;
}

export const cardStyles = css`
  :host {
    display: block;
  }
  article {
    background: var(--pk-surface);
    border-radius: 8px;
    box-shadow: 0 1px 3px rgb(0 0 0 / 15%);
    padding: 12px 16px;
    overflow-wrap: anywhere;
  }
  article.generic {
    border: 1px dashed #999;
  }
  .top {
    display: flex;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 8px;
  }
  .kind {
    margin: 0;
    color: #666;
    font-size: 12px;
  }
  .open,
  .zoom,
  .tile {
    font: inherit;
    color: var(--pk-text);
    cursor: pointer;
  }
  .open {
    min-width: 56px;
    min-height: 32px;
    border: 1px solid #ccc;
    border-radius: 6px;
    background: var(--pk-surface);
  }
  .zoom {
    display: block;
    width: 100%;
    padding: 0;
    border: 0;
    background: none;
  }
  h3 {
    margin: 0 0 8px;
    font-size: 16px;
  }
  p {
    margin: 8px 0 0;
  }
  .text {
    white-space: pre-wrap;
  }
  a {
    color: #1a5fb4;
  }
  .button {
    display: inline-flex;
    align-items: center;
    min-height: 32px;
    padding: 0 12px;
    border: 1px solid #ccc;
    border-radius: 6px;
    color: var(--pk-text);
    text-decoration: none;
  }
  @media (max-width: 600px) {
    .button,
    .open {
      min-height: 44px;
    }
  }
  img,
  video {
    display: block;
    max-width: 100%;
    max-height: 480px;
    margin: 0 auto;
    border-radius: 4px;
  }
  audio {
    width: 100%;
  }
  dl {
    display: grid;
    grid-template-columns: minmax(0, max-content) minmax(0, 1fr);
    gap: 2px 12px;
    margin: 0;
  }
  dt {
    color: #666;
  }
  dd {
    margin: 0;
  }
  .members {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 4px;
  }
  .tile {
    display: block;
    position: relative;
    aspect-ratio: 1;
    min-width: 0;
    padding: 4px;
    border: 0;
    border-radius: 4px;
    overflow: hidden;
    background: var(--pk-select);
    font-size: 12px;
  }
  .tile img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    max-height: none;
    object-fit: cover;
  }
`;
