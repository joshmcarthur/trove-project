/** One record: its preview and fields, and beside them its history, claims and blobs. */
import '../handlers/host';
import './actions';
import './edit';
import './preview';
import './record-tabs';
import './viewer';

import { LitElement, css, html, nothing } from 'lit';

import type { AppApi, ClaimRecord, Item } from '../handlers/contract';
import { cardStyles, hidden, safeHref, titleOf } from '../handlers/parts';
import type { Registry } from '../handlers/registry';
import { dateTime, formatDate } from '../model/days';
import { toItem } from '../model/item';
import { RULES, type RecordStore, type Records } from '../model/store';
import type { PerkeepClient } from '../perkeep/client';
import type { Meta } from '../perkeep/types';
import type { Viewer } from './viewer';

const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

class Detail extends LitElement {
  static properties = {
    client: { attribute: false },
    store: { attribute: false },
    api: { attribute: false },
    records: { attribute: false },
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
  declare store: RecordStore;
  declare api: AppApi;
  declare records: Records;
  declare registry: Registry;
  declare record: string;
  declare photos: Item[];
  /** The feed address the record was opened from. */
  declare back: string;
  /** The date of the past step shown. Absent shows the record as it is now. */
  declare private at?: string;
  /**
   * The view that has loaded. `past` is the record at the date `at`. The record
   * as it is now is not kept here: it comes from `records`.
   */
  declare private shown?: { at?: string; past?: Item; found: boolean };
  declare private claims: ClaimRecord[];
  declare private error: string;

  private loads = 0;
  private reads = 0;
  // One for every past view, so a handler's element is updated in place.
  private past?: AppApi;
  private pastMeta: Meta = {};

  private get item(): Item | undefined {
    return this.shown?.at ? this.shown.past : this.records.get(this.record);
  }

  protected willUpdate(changed: Map<string, unknown>) {
    if (changed.has('api')) {
      this.past = { ...this.api, readOnly: true, lookup: (ref) => toItem(ref, this.pastMeta) };
    }
    if (changed.has('record')) {
      this.at = undefined;
      this.shown = undefined;
      this.claims = [];
    }
    if (changed.has('record') || changed.has('at')) {
      void this.load();
      return;
    }
    // A record that changed has new claims.
    const before = (changed.get('records') as Records | undefined)?.get(this.record);
    if (before && before !== this.records.get(this.record)) {
      this.readClaims().catch((error) => (this.error = message(error)));
    }
  }

  protected updated(changed: Map<string, unknown>) {
    // Once for each record, so a keyboard or screen reader starts at its title.
    if (changed.has('shown') && !changed.get('shown')) {
      this.renderRoot.querySelector<HTMLElement>('h2')?.focus({ preventScroll: true });
    }
  }

  private async load(): Promise<void> {
    const { client, record, at } = this;
    const load = ++this.loads;
    this.error = '';
    const read = async () => {
      if (!at) return { found: await this.store.read(record) };
      const meta = await client.describe(record, { at, rules: RULES });
      if (load === this.loads) this.pastMeta = meta;
      return { at, past: toItem(record, meta), found: !!meta[record] };
    };
    try {
      const [shown] = await Promise.all([read(), this.readClaims()]);
      if (load === this.loads) this.shown = shown;
    } catch (error) {
      if (load === this.loads) this.error = message(error);
    }
  }

  private async readClaims(): Promise<void> {
    const read = ++this.reads;
    const claims = await this.api.claims(this.record);
    if (read === this.reads) this.claims = claims;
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
  private preview(item: Item, api: AppApi) {
    const handler = this.registry.pick(item);
    return handler?.manifest.elements?.detail
      ? html`<pk-handler .api=${api} .handler=${handler} .context=${'detail'} .item=${item}></pk-handler>`
      : html`<pk-preview .api=${api} .item=${item} @pk-view=${this.view}></pk-preview>`;
  }

  private original(item: Item, api: AppApi) {
    const url = api.fileUrl(item);
    return url ? html`<p><a class="button" href=${url} download>Download original</a></p>` : nothing;
  }

  private view() {
    void this.renderRoot.querySelector<Viewer>('pk-viewer')?.show();
  }

  private body() {
    const { item } = this;
    const { at, found } = this.shown!;
    const api = at ? this.past! : this.api;
    if (!found || (!item && !at)) {
      return html`<p role="alert">
        ${found ? 'This blob is not a record.' : 'There is no record with this reference.'}
        <a href=${this.back}>${this.back.startsWith('#/?') || this.back === '#/' ? 'Back to feed' : 'Back'}</a>
      </p>`;
    }
    return html`<div class="columns">
      <article>
        ${at
          ? html`<p class="past" role="status">
              As it was on ${dateTime(at)}.
              <button type="button" @click=${() => (this.at = undefined)}>Show it now</button>
            </p>`
          : nothing}
        ${item
          ? html`<h2 tabindex="-1">${titleOf(item)}</h2>
              ${item.date && !at ? html`<p class="kind">${formatDate(item.date)}</p>` : nothing}
              ${this.preview(item, api)}
              <pk-actions .api=${api} .item=${item} .manifest=${this.registry.pick(item)?.manifest}></pk-actions>
              ${api.readOnly
                ? nothing
                : html`<pk-edit
                    .api=${api}
                    .item=${item}
                    .link=${this.registry.pick(item)?.manifest.id === 'link'}
                  ></pk-edit>`}
              ${this.fields(item)} ${this.original(item, api)}`
          : nothing}
      </article>
      <pk-record-tabs
        .client=${this.client}
        .record=${this.record}
        .content=${this.records.get(this.record)?.attrs.camliContent?.[0]}
        .claims=${this.claims}
        .at=${this.at}
        @pk-step=${(event: CustomEvent<string>) => (this.at = event.detail)}
      ></pk-record-tabs>
    </div>`;
  }

  render() {
    const { shown } = this;
    // A failed reload leaves the record that is already here.
    const ready = shown?.at === this.at;
    return html`${this.error
      ? html`<div role="alert">
          <p>Could not load the record. ${this.error}</p>
          <button type="button" @click=${() => this.load()}>Try again</button>
        </div>`
      : nothing}
    ${shown && (ready || !this.error) ? this.body() : this.error ? nothing : html`<p role="status">Loading…</p>`}
    <pk-viewer .api=${this.api} .record=${this.record} .item=${this.item} .photos=${this.photos}></pk-viewer>`;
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
