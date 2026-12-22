/** The elements of the built-in handlers. They use only the public contract. */
import { LitElement, html, nothing } from 'lit';

import type { Context, HandlerApi, Item } from './contract';
import { card, cardStyles, download, fileSize, safeHref, titleOf } from './parts';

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
      html`<img src=${api.thumbnailUrl(item, 1200)} alt=${titleOf(item)} loading="lazy" />${this.caption()}`,
    );
  }
}

class Video extends BuiltIn {
  render() {
    return card(
      'Video',
      this.item.file?.name,
      html`<video controls preload="metadata" src=${this.api.fileUrl(this.item)}></video>${this.caption()}`,
    );
  }
}

class Audio extends BuiltIn {
  render() {
    return card(
      'Audio',
      this.item.file?.name,
      html`<audio controls preload="metadata" src=${this.api.fileUrl(this.item)}></audio>${this.caption()}`,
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
    );
  }
}

class Album extends BuiltIn {
  render() {
    const members = this.item.attrs.camliMember ?? [];
    return card(
      'Album',
      members.length === 1 ? '1 item' : `${members.length} items`,
      html`<h3>${titleOf(this.item)}</h3>
        <div class="members">${members.slice(0, 4).map((ref) => this.member(ref))}</div>`,
    );
  }

  private member(ref: string) {
    const member = this.api.lookup(ref);
    if (!member) return nothing;
    const src = this.api.thumbnailUrl(member, 300);
    return src
      ? html`<img src=${src} alt=${titleOf(member)} loading="lazy" />`
      : html`<p>${titleOf(member)}</p>`;
  }
}

const elements = { photo: Photo, video: Video, audio: Audio, pdf: Pdf, link: Link, note: Note, post: Post, set: Album };
for (const [id, element] of Object.entries(elements)) customElements.define(`pk-${id}`, element);
