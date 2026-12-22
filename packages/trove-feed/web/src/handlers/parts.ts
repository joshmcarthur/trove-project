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

export function card(kind: string, detail: string | undefined, body: unknown, variant = '') {
  return html`<article class=${variant}>
    <p class="kind">${kind}${detail ? ` · ${detail}` : ''}</p>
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
  .kind {
    margin: 0 0 8px;
    color: #666;
    font-size: 12px;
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
    .button {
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
  .members > * {
    width: 100%;
    aspect-ratio: 1;
    object-fit: cover;
    overflow: hidden;
    margin: 0;
    font-size: 12px;
  }
`;
