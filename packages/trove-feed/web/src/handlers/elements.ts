/** The elements of the built-in handlers. They use only the public contract. */
import { LitElement, html, nothing } from 'lit';

import { isHidden } from '../model/item';
import type { Context, HandlerApi, Item } from './contract';
import { card, cardStyles, download, fileSize, opens, safeHref, tile, titleOf } from './parts';

class BuiltIn extends LitElement {
  static properties = {
    api: { attribute: false },
    context: {},
    item: { attribute: false },
  };
  static styles = cardStyles;

  declare api: HandlerApi;
  declare context: Context;
  declare item: Item;

  protected caption() {
    const { title, attrs } = this.item;
    const description = attrs.description?.[0];
    return html`${title ? html`<p><strong>${title}</strong></p>` : nothing}
    ${description ? html`<p class="text">${description}</p>` : nothing}`;
  }
}

class Photo extends BuiltIn {
  render() {
    const { api, item } = this;
    return card(
      'Photo',
      item.file?.name,
      html`<button class="zoom" type="button" aria-label=${`Open ${titleOf(item)}`} @click=${opens(item.ref)}>
          <img src=${api.thumbnailUrl(item, 1200)} alt=${titleOf(item)} loading="lazy" />
        </button>
        ${this.caption()}`,
      '',
      item,
    );
  }
}

class Video extends BuiltIn {
  render() {
    return card(
      'Video',
      this.item.file?.name,
      html`<video controls preload="metadata" src=${this.api.fileUrl(this.item)}></video>${this.caption()}`,
      '',
      this.item,
    );
  }
}

class Audio extends BuiltIn {
  render() {
    return card(
      'Audio',
      this.item.file?.name,
      html`<audio controls preload="metadata" src=${this.api.fileUrl(this.item)}></audio>${this.caption()}`,
      '',
      this.item,
    );
  }
}

class Pdf extends BuiltIn {
  render() {
    const { item } = this;
    return card(
      'Document',
      item.file ? `PDF · ${fileSize(item.file.size)}` : 'PDF',
      html`<h3>${titleOf(item)}</h3>${download(this.api, item)}`,
      '',
      item,
    );
  }
}

class Link extends BuiltIn {
  render() {
    const url = this.item.attrs.url?.[0] ?? '';
    const href = safeHref(url);
    const title = this.item.title || url;
    return card(
      'Link',
      href ? new URL(href).host : undefined,
      href
        ? html`<h3><a href=${href} rel="noreferrer">${title}</a></h3><p>${url}</p>`
        : html`<h3>${title}</h3><p>${url}</p>`,
      '',
      this.item,
    );
  }
}

class Note extends BuiltIn {
  static properties = { ...BuiltIn.properties, body: { state: true } };
  declare body?: string;
  private read?: string;

  willUpdate() {
    const ref = this.item.file?.ref;
    if (ref === this.read) return;
    this.read = ref;
    this.body = undefined;
    this.api.readText(this.item, { maxBytes: 4096 }).then(
      ({ text, truncated }) => (this.body = truncated ? `${text}…` : text),
      () => (this.body = 'Could not read the text.'),
    );
  }

  render() {
    return card(
      'Note',
      undefined,
      html`${this.item.title ? html`<h3>${this.item.title}</h3>` : nothing}
        <p class="text">${this.body ?? 'Loading…'}</p>`,
      '',
      this.item,
    );
  }
}

class Post extends BuiltIn {
  render() {
    const { item } = this;
    const href = safeHref(item.attrs.url?.[0] ?? '');
    return card(
      'Post',
      item.type,
      html`${item.title ? html`<h3>${item.title}</h3>` : nothing}
        <p class="text">${this.api.plainText(item.attrs.content?.join('\n') ?? '')}</p>
        ${href ? html`<p><a href=${href} rel="noreferrer">Original</a></p>` : nothing}`,
      '',
      item,
    );
  }
}

class Album extends BuiltIn {
  render() {
    const members = (this.item.attrs.camliMember ?? []).filter((ref) => !isHidden(this.api.lookup(ref)));
    return card(
      'Album',
      members.length === 1 ? '1 item' : `${members.length} items`,
      html`<h3>${titleOf(this.item)}</h3>
        <div class="members">${members.slice(0, 4).map((ref) => this.member(ref))}</div>`,
      '',
      this.item,
    );
  }

  private member(ref: string) {
    const member = this.api.lookup(ref);
    return member ? tile(this.api, member, 300) : nothing;
  }
}

const elements = { photo: Photo, video: Video, audio: Audio, pdf: Pdf, link: Link, note: Note, post: Post, set: Album };
for (const [id, element] of Object.entries(elements)) customElements.define(`pk-${id}`, element);
