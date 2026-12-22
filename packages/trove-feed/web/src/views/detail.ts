/** One record: its preview and fields, and beside them its history, claims and blobs. */
import '../handlers/host';
import './actions';
import './preview';
import './record-tabs';
import './viewer';

import { LitElement, css, html, nothing } from 'lit';

import { createApi } from '../handlers/api';
import type { ClaimRecord, HandlerApi, Item } from '../handlers/contract';
import { cardStyles, hidden, safeHref, titleOf } from '../handlers/parts';
import type { Registry } from '../handlers/registry';
import { dateTime, formatDate } from '../model/days';
import { toItem } from '../model/item';
import type { PerkeepClient } from '../perkeep/client';
import type { Meta } from '../perkeep/types';
import type { Viewer } from './viewer';

const RULES = [{ attrs: ['camliContent', 'camliMember'] }];

class Detail extends LitElement {
  static properties = {
    client: { attribute: false },
    registry: { attribute: false },
    record: { attribute: false },
    photos: { attribute: false },
    back: { attribute: false },
    at: { state: true },
    shown: { state: true },
    claims: { state: true },
    error: { state: true },
  };

  declare client: PerkeepClient;
  declare registry: Registry;
  declare record: string;
  declare photos: Item[];
  /** The feed address the record was opened from. */
  declare back: string;
  /** The date of the past step shown. Absent shows the record as it is now. */
  declare private at?: string;
  /** `item` is absent when there is no record to show. */
  declare private shown?: { item?: Item; api: HandlerApi; found: boolean };
  declare private claims: ClaimRecord[];
  declare private error: string;

  /** The file of the record as it is now, for the Blobs tab. */
  private content?: string;
  private loads = 0;
  // One for each view, so a reload updates a handler's element in place.
  private files?: HandlerApi;
  private past?: HandlerApi;
  private meta: Meta = {};

  protected willUpdate(changed: Map<string, unknown>) {
    if (changed.has('client')) {
      this.files = createApi(this.client, (ref) => toItem(ref, this.meta));
      this.past = { ...this.files, readOnly: true };
    }
    if (changed.has('record')) {
      this.at = undefined;
      this.shown = undefined;
      this.content = undefined;
      this.claims = [];
    }
    if (changed.has('record') || changed.has('at')) void this.load();
  }

  protected updated(changed: Map<string, unknown>) {
    // Once for each record, so a keyboard or screen reader starts at its title.
    if (changed.has('shown') && !changed.get('shown')) {
      this.renderRoot.querySelector<HTMLElement>('h2')?.focus({ preventScroll: true });
    }
  }

  /** Reads the record again after a write. */
  refresh(ref: string): void {
    if (ref === this.record) void this.load();
  }

  private async load(): Promise<void> {
    const { client, record, at } = this;
    const load = ++this.loads;
    this.error = '';
    try {
      const [meta, claims] = await Promise.all([
        client.describe(record, { at, rules: RULES }),
        this.files!.claims(record),
      ]);
      if (load !== this.loads) return;
      this.meta = meta;
      const item = toItem(record, meta);
      if (!at) this.content = item?.attrs.camliContent?.[0];
      this.claims = claims;
      this.shown = { item, api: at ? this.past! : this.files!, found: !!meta[record] };
    } catch (error) {
      if (load === this.loads) this.error = error instanceof Error ? error.message : String(error);
    }
  }

  private fields(item: Item) {
    const names = Object.keys(item.attrs).filter(
      (attr) =>
        !hidden(attr) &&
        attr !== 'content' &&
        !(attr === 'fileName' && item.attrs[attr]?.join() === item.file?.name),
    );
    const labels = new Map([['tag', 'Tags'], ['description', 'Caption'], ['url', 'Link']]);
    const label = (attr: string) => labels.get(attr) ?? attr;
    const value = (text: string) => {
      const href = safeHref(text);
      return href ? html`<a href=${href} rel="noreferrer">${text}</a>` : text;
    };
    if (!names.length) return nothing;
    return html`<dl>
      ${names.map((attr) => {
        const values = item.attrs[attr]!;
        return html`<dt>${label(attr)}</dt>
          <dd>${values.length === 1 ? value(values[0]!) : values.join(', ')}</dd>`;
      })}
    </dl>`;
  }

  /** A handler's own detail element takes the place of the preview. */
  private preview(item: Item, api: HandlerApi) {
    const handler = this.registry.pick(item);
    return handler?.manifest.elements?.detail
      ? html`<pk-handler .api=${api} .handler=${handler} .context=${'detail'} .item=${item}></pk-handler>`
      : html`<pk-preview .api=${api} .item=${item} @pk-view=${this.view}></pk-preview>`;
  }

  private original(item: Item, api: HandlerApi) {
    const url = api.fileUrl(item);
    return url ? html`<p><a class="button" href=${url} download>Download original</a></p>` : nothing;
  }

  private view() {
    void this.renderRoot.querySelector<Viewer>('pk-viewer')?.show();
  }

  private body() {
    const { item, api, found } = this.shown!;
    if (!found || (!item && !this.at)) {
      return html`<p role="alert">
        ${found ? 'This blob is not a record.' : 'There is no record with this reference.'}
        <a href=${this.back}>Back to feed</a>
      </p>`;
    }
    return html`<div class="columns">
      <article>
        ${this.at
          ? html`<p class="past" role="status">
              As it was on ${dateTime(this.at)}.
              <button type="button" @click=${() => (this.at = undefined)}>Show it now</button>
            </p>`
          : nothing}
        ${item
          ? html`<h2 tabindex="-1">${titleOf(item)}</h2>
              ${item.date && !this.at ? html`<p class="kind">${formatDate(item.date)}</p>` : nothing}
              ${this.preview(item, api)}
              <pk-actions .api=${api} .item=${item} .manifest=${this.registry.pick(item)?.manifest}></pk-actions>
              ${this.fields(item)} ${this.original(item, api)}`
          : nothing}
      </article>
      <pk-record-tabs
        .client=${this.client}
        .record=${this.record}
        .content=${this.content}
        .claims=${this.claims}
        .at=${this.at}
        @pk-step=${(event: CustomEvent<string>) => (this.at = event.detail)}
      ></pk-record-tabs>
    </div>`;
  }

  render() {
    return html`${this.error
      ? html`<div role="alert">
          <p>Could not load the record. ${this.error}</p>
          <button type="button" @click=${() => this.load()}>Try again</button>
        </div>`
      : this.shown
        ? this.body()
        : html`<p role="status">Loading…</p>`}
    <pk-viewer .api=${this.files} .record=${this.record} .item=${this.shown?.item} .photos=${this.photos}></pk-viewer>`;
  }

  static styles = [
    cardStyles,
    css`
      .columns {
        display: grid;
        grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
        align-items: start;
        gap: 16px;
      }
      @media (max-width: 800px) {
        .columns {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      h2 {
        margin: 0;
        font-size: 20px;
      }
      /* The heading takes focus for readers, not to be acted on. */
      h2:focus {
        outline: none;
      }
      h2 + .kind {
        margin-bottom: 8px;
      }
      pk-preview,
      pk-handler {
        display: block;
        margin: 12px 0;
      }
      .past {
        margin: 0 0 12px;
        padding: 8px 12px;
        border-radius: 6px;
        background: var(--pk-select);
      }
      button {
        min-height: 44px;
        padding: 0 16px;
        border: 1px solid #ccc;
        border-radius: 6px;
        background: var(--pk-surface);
        color: var(--pk-text);
        font: inherit;
        cursor: pointer;
      }
      .past button {
        margin-left: 8px;
      }
    `,
  ];
}

customElements.define('pk-detail', Detail);

export type { Detail };
