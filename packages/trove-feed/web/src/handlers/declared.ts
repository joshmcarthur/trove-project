import { LitElement, html, nothing } from 'lit';

import { ago, formatDate } from '../model/days';
import type { Context, Field, HandlerApi, Item, Manifest } from './contract';
import { card, cardStyles, download, safeHref, titleOf } from './parts';

/** Attributes the generic card leaves out: Perkeep's own, ours, and the title. */
const hidden = (attr: string) => attr === 'title' || attr.startsWith('camli') || attr.startsWith('trove-');

/** The card and tile that a manifest declares. With no manifest, the generic card. */
class Declared extends LitElement {
  static properties = {
    api: { attribute: false },
    context: {},
    item: { attribute: false },
    manifest: { attribute: false },
    tile: { type: Boolean },
  };
  static styles = cardStyles;

  declare api: HandlerApi;
  declare context: Context;
  declare item: Item;
  declare manifest?: Manifest;
  declare tile: boolean;

  private value(attr: string | undefined): string | undefined {
    return attr ? this.item.attrs[attr]?.join(', ') : undefined;
  }

  private field({ attr, label, as }: Field) {
    const raw = this.value(attr);
    if (!raw) return nothing;
    const shown = as === 'date' ? formatDate(raw) : as === 'ago' ? ago(raw, new Date()) : raw;
    const href = safeHref(raw);
    return html`<dt>${label ?? attr}</dt>
      <dd>${href ? html`<a href=${href} rel="noreferrer">${shown}</a>` : shown}</dd>`;
  }

  render() {
    const { item, manifest } = this;
    if (this.tile) {
      const badge = this.value(manifest?.tile?.badge);
      return html`<span>${this.value(manifest?.tile?.title) ?? titleOf(item)}</span>
        ${badge ? html`<small>${badge}</small>` : nothing}`;
    }
    const spec = manifest?.card;
    const fields: Field[] =
      spec?.fields ??
      Object.keys(item.attrs)
        // The header line already names the file.
        .filter((attr) => !hidden(attr) && !(attr === 'fileName' && this.value(attr) === item.file?.name))
        .map((attr) => ({ attr }));
    return card(
      item.type ?? (item.file ? 'File' : 'Record'),
      item.file?.name,
      html`<h3>${this.value(spec?.title) ?? titleOf(item)}</h3>
        <dl>${fields.map((field) => this.field(field))}</dl>
        ${download(this.api, item)}`,
      manifest?.card ? '' : 'generic',
    );
  }
}

customElements.define('pk-declared', Declared);
