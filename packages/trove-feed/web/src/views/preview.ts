/** What a record looks like in full, when its handler has no detail element. */
import { LitElement, css, html, nothing } from 'lit';

import type { Item, ReadApi } from '../handlers/contract';
import { cardStyles, fileSize, opens, safeHref, tile, titleOf } from '../handlers/parts';
import { mimeOf } from '../handlers/registry';
import { isHidden } from '../model/item';

class Preview extends LitElement {
  static properties = {
    api: { attribute: false },
    item: { attribute: false },
    text: { state: true },
  };

  declare api: ReadApi;
  declare item: Item;
  declare private text?: string;

  private read?: string;

  protected willUpdate() {
    const { api, item } = this;
    const mime = mimeOf(item);
    const ref = mime?.startsWith('text/') ? item.file?.ref : undefined;
    if (ref === this.read) return;
    this.read = ref;
    this.text = undefined;
    if (!ref) return;
    api.readText(item).then(
      ({ text, truncated }) => {
        if (ref !== this.read) return;
        const plain = mime === 'text/html' ? api.plainText(text) : text;
        this.text = truncated ? `${plain}…\n\nOnly the start is shown. Download the original.` : plain;
      },
      () => ref === this.read && (this.text = 'Could not read the text.'),
    );
  }

  private file() {
    const { api, item } = this;
    const { file } = item;
    if (!file) return nothing;
    const mime = mimeOf(item) ?? '';
    if (mime.startsWith('image/')) {
      return html`<button
        class="zoom"
        type="button"
        aria-label=${`View ${titleOf(item)} full screen`}
        @click=${() => this.dispatchEvent(new CustomEvent('pk-view'))}
      >
        <img src=${api.thumbnailUrl(item, 1600)} alt=${titleOf(item)} />
      </button>`;
    }
    if (mime.startsWith('video/')) return html`<video controls preload="metadata" src=${api.fileUrl(item)}></video>`;
    if (mime.startsWith('audio/')) return html`<audio controls preload="metadata" src=${api.fileUrl(item)}></audio>`;
    if (mime.startsWith('text/')) return html`<p class="text">${this.text ?? 'Loading…'}</p>`;
    return html`<p>${file.name ?? 'File'} · ${fileSize(file.size)}. Download it to open it.</p>`;
  }

  private members() {
    const members = this.item.attrs.camliMember?.filter((ref) => !isHidden(this.api.lookup(ref)));
    if (!members) return nothing;
    return html`<p>${members.length === 1 ? '1 item' : `${members.length} items`}</p>
      <div class="members">
        ${members.map((ref) => {
          const member = this.api.lookup(ref);
          return member
            ? tile(this.api, member, 300)
            : html`<button class="tile" type="button" @click=${opens(ref)}>Item</button>`;
        })}
      </div>`;
  }

  render() {
    const { content, url } = this.item.attrs;
    const href = safeHref(url?.[0] ?? '');
    return html`${this.file()}
    ${content ? html`<p class="text">${this.api.plainText(content.join('\n'))}</p>` : nothing}
    ${href ? html`<p><a class="button" href=${href} rel="noreferrer">Visit ${new URL(href).host}</a></p>` : nothing}
    ${this.members()}`;
  }

  static styles = [
    cardStyles,
    css`
      img,
      video {
        max-height: 70vh;
      }
    `,
  ];
}

customElements.define('pk-preview', Preview);
