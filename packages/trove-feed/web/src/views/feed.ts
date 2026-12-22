import '../handlers/host';

import { LitElement, css, html, nothing } from 'lit';

import type { AppApi, Item } from '../handlers/contract';
import { card, cardStyles, opens, tile, titleOf } from '../handlers/parts';
import type { Registry } from '../handlers/registry';
import { type Entry, groupDays } from '../model/days';
import { isHidden } from '../model/item';
import './select';
import { printRoute, type Search } from '../model/route';
import { constraintFor } from '../model/search';
import type { RecordStore, Records } from '../model/store';
import type { SearchQuery } from '../perkeep/types';

import type { PkBarDetail } from './select';

export interface PkBatchDetail {
  /** The selected records, in the order shown. */
  items: Item[];
  action: PkBarDetail;
  /** Called after it, with whether everything was done. */
  done: (saved: boolean) => void;
}

declare global {
  interface HTMLElementEventMap {
    'pk-batch': CustomEvent<PkBatchDetail>;
  }
}

export const QUERY: SearchQuery = {
  sort: '-created',
  limit: 50,
};

export class Feed extends LitElement {
  static properties = {
    store: { attribute: false },
    api: { attribute: false },
    records: { attribute: false },
    written: { attribute: false },
    registry: { attribute: false },
    search: { attribute: false },
    dates: { state: true },
    next: { state: true },
    loading: { state: true },
    error: { state: true },
    selectable: { type: Boolean },
    selecting: { state: true },
    picked: { state: true },
    saving: { state: true },
  };

  declare selectable: boolean;
  declare private selecting: boolean;
  declare private picked: ReadonlySet<string>;
  declare private saving: boolean;
  declare store: RecordStore;
  declare api: AppApi;
  declare records: Records;
  /** The records just written. One that is not shown is added when the search has it. */
  declare written: readonly string[];
  declare registry: Registry;
  declare search: Search;
  /**
   * The records shown, in order, each with the date it was loaded with. A write
   * can change the date Perkeep sorts by, but a card keeps its place and its day
   * until the feed is loaded again.
   */
  declare private dates: ReadonlyMap<string, string | undefined>;
  declare private next?: string;
  declare private loading: boolean;
  declare private error: string;

  private observer?: IntersectionObserver;
  /** The address of the search shown, and a count that outdates its requests. */
  private shown?: string;
  private searches = 0;
  private query: SearchQuery = QUERY;

  constructor() {
    super();
    this.dates = new Map();
    this.loading = false;
    this.error = '';
    this.selecting = false;
    this.saving = false;
    this.picked = new Set();
  }

  connectedCallback() {
    super.connectedCallback();
    // The app refreshes every list after a write.
    this.setAttribute('data-list', '');
    this.observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting) && this.next && !this.error) void this.load();
      },
      { rootMargin: '600px' },
    );
  }

  disconnectedCallback() {
    this.observer?.disconnect();
    super.disconnectedCallback();
  }

  /** What the list asks Perkeep for. */
  protected constraint(): object {
    return constraintFor(this.search);
  }

  /** Whether a loaded record is still shown. A write can hide it, and Undo show it. */
  protected lists(item: Item): boolean {
    return !isHidden(item);
  }

  protected get visible(): Item[] {
    return this.items.filter((item) => this.lists(item));
  }

  /** Whether the photos of one day share a card. */
  protected readonly groups = (item: Item): boolean => {
    const handler = this.registry.pick(item);
    return !!handler?.builtin && handler.manifest.id === 'photo';
  };

  /** What the photo viewer moves through. */
  protected photoItems(): Item[] {
    return this.visible.filter(this.groups);
  }

  startSelecting(): void {
    this.selecting = true;
    this.picked = new Set();
  }

  private toggle(ref: string): void {
    const picked = new Set(this.picked);
    if (!picked.delete(ref)) picked.add(ref);
    this.picked = picked;
  }

  /** A record that left the list is no longer selected. */
  private get chosen(): Item[] {
    return this.visible.filter(({ ref }) => this.picked.has(ref));
  }

  private bar({ detail: action }: CustomEvent<PkBarDetail>): void {
    if ('cancel' in action) {
      this.selecting = false;
      return;
    }
    const items = this.chosen;
    if (!items.length || this.saving) return;
    const download = 'download' in action;
    // A download writes nothing, and keeps the selection.
    if (!download) this.saving = true;
    const done = (saved: boolean) => {
      if (download) return;
      this.saving = false;
      if (saved) this.selecting = false;
    };
    const detail = { items, action, done };
    this.dispatchEvent(new CustomEvent('pk-batch', { detail, bubbles: true, composed: true }));
  }

  protected tools() {
    if (!this.selectable) return nothing;
    if (this.selecting) {
      return html`<pk-select-bar
        .client=${this.client}
        .count=${this.chosen.length}
        .saving=${this.saving}
        @pk-bar=${this.bar}
      ></pk-select-bar>`;
    }
    return this.visible.length
      ? html`<div class="tools"><button type="button" @click=${this.startSelecting}>Select</button></div>`
      : nothing;
  }

  /** A square that selects a record, where a tile would open it. */
  protected pickTile(item: Item, px = 300) {
    const src = this.api!.thumbnailUrl(item, px);
    const picked = this.picked.has(item.ref);
    return html`<button
      class="tile pick"
      type="button"
      aria-pressed=${picked}
      aria-label=${`Select ${titleOf(item)}`}
      @click=${() => this.toggle(item.ref)}
    >
      ${src ? html`<img src=${src} alt="" loading="lazy" />` : titleOf(item)}
      ${picked ? html`<span class="check" aria-hidden="true">✓</span>` : nothing}
    </button>`;
  }

  protected get selects() {
    return this.selecting;
  }

  private get items(): Item[] {
    return [...this.dates.keys()].map((ref) => this.records.get(ref)).filter((item) => item !== undefined);
  }

  /**
   * Puts a record in its place, when the search shown has it. One older than
   * every loaded record comes with its page.
   */
  private async add(ref: string): Promise<void> {
    const search = this.searches;
    const item = this.store.records.get(ref);
    if (!item || !this.lists(item) || this.dates.has(ref)) return;
    if (!(await this.store.matches(this.query.constraint!, ref))) return;
    // A newer search finds it itself.
    if (search !== this.searches || this.dates.has(ref)) return;
    const time = (date?: string) => (date ? Date.parse(date) : -Infinity);
    const dates = [...this.dates];
    let at = dates.findIndex(([, date]) => time(date) <= time(item.date));
    if (at < 0) {
      if (this.next || this.loading) return;
      at = dates.length;
    }
    this.dates = new Map(dates.toSpliced(at, 0, [ref, item.date]));
  }

  protected willUpdate(changed: Map<string, unknown>) {
    if (changed.has('written')) {
      for (const ref of this.written) {
        this.add(ref).catch((error) => console.warn('could not add a record to the feed', error));
      }
    }
    if (!changed.has('search')) return;
    const address = printRoute({ view: 'feed', ...this.search });
    if (address === this.shown) return;
    this.shown = address;
    this.selecting = false;
    this.query = { ...QUERY, constraint: this.constraint() };
    this.searches++;
    this.dates = new Map();
    this.next = undefined;
    this.loading = false;
    void this.load();
  }

  protected updated(changed: Map<string, unknown>) {
    // The photo viewer moves through these.
    if (changed.has('dates') || changed.has('records')) {
      this.dispatchEvent(new CustomEvent('pk-photos', { detail: this.photoItems() }));
    }
    // Observing again reports a button that is still in view after a page.
    this.observer?.disconnect();
    const more = this.renderRoot.querySelector('.more');
    if (more && !this.loading) this.observer?.observe(more);
  }

  protected async load(): Promise<void> {
    if (this.loading) return;
    this.loading = true;
    this.error = '';
    const search = this.searches;
    try {
      const page = await this.store.page({ ...this.query, continue: this.next });
      // A slow answer to an older search must not replace a newer one.
      if (search !== this.searches) return;
      const dates = new Map(this.dates);
      for (const ref of page.refs) {
        const item = this.store.records.get(ref);
        if (item && !dates.has(ref)) dates.set(ref, item.date);
      }
      this.dates = dates;
      this.next = page.next;
    } catch (error) {
      if (search !== this.searches) return;
      this.error = error instanceof Error ? error.message : String(error);
    } finally {
      if (search === this.searches) this.loading = false;
    }
  }

  private photos(items: Item[]) {
    // One large, then four places. The last says how many more there are.
    const shown = items.slice(0, items.length > 5 ? 4 : 5);
    const rest = items.length - shown.length;
    return card(
      'Photos',
      `${items.length}`,
      html`<div class="group n${shown.length + (rest ? 1 : 0)}">
        ${shown.map((item, index) => tile(this.api, item, index ? 300 : 1200))}
        ${rest
          ? html`<button
              class="tile more-photos"
              type="button"
              aria-label=${`Open ${titleOf(items[shown.length]!)}, and ${rest - 1} more`}
              @click=${opens(items[shown.length]!.ref)}
            >
              +${rest}
            </button>`
          : nothing}
      </div>`,
    );
  }

  protected entry(entry: Entry): unknown {
    if (entry.photos) {
      return this.selecting
        ? html`<div class="picks">${entry.items.map((item) => this.pickTile(item))}</div>`
        : this.photos(entry.items);
    }
    const { item } = entry;
    const handler = html`<pk-handler
      .api=${this.api}
      .handler=${this.registry.pick(item)}
      .item=${item}
      ?inert=${this.selecting}
    ></pk-handler>`;
    if (!this.selecting) return handler;
    return html`<div class="pickable">
      <label>
        <input type="checkbox" .checked=${this.picked.has(item.ref)} @change=${() => this.toggle(item.ref)} />
        Select ${titleOf(item)}
      </label>
      ${handler}
    </div>`;
  }

  protected status() {
    if (this.error) {
      return html`<div role="alert">
        <p>Could not load the feed. ${this.error}</p>
        <button @click=${() => this.load()}>Try again</button>
      </div>`;
    }
    if (this.loading) return html`<p role="status">Loading…</p>`;
    if (this.next) return html`<button class="more" @click=${() => this.load()}>Load more</button>`;
    return this.visible.length ? nothing : this.empty();
  }

  protected empty() {
    if (!this.search.q && this.search.chip === 'all') return html`<p>Nothing here yet.</p>`;
    return html`<p role="status">Nothing matches. The text inside files is not searchable.</p>`;
  }

  render(): unknown {
    const days = groupDays(this.visible, this.groups, new Date(), ({ ref }) => this.dates.get(ref));
    return html`${this.tools()}${days.map(
      (day) => html`<section>
        <h2>${day.label}</h2>
        ${day.entries.map((entry) => this.entry(entry))}
      </section>`,
    )}
    <footer>${this.status()}</footer>`;
  }

  static styles = [
    cardStyles,
    css`
      h2 {
        margin: 24px 0 8px;
        font-size: 14px;
      }
      section:first-of-type h2 {
        margin-top: 0;
      }
      .tools {
        display: flex;
        justify-content: flex-end;
        margin-bottom: 8px;
      }
      .tools button,
      .action {
        min-height: 44px;
        padding: 0 16px;
        border: 1px solid #ccc;
        border-radius: 6px;
        background: var(--pk-surface);
        color: var(--pk-text);
        font: inherit;
        cursor: pointer;
      }
      .picks {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
        gap: 4px;
      }
      .pick[aria-pressed='true'] {
        outline: 3px solid var(--pk-accent);
        outline-offset: -3px;
      }
      .check {
        position: absolute;
        top: 6px;
        right: 6px;
        width: 24px;
        border-radius: 12px;
        background: var(--pk-accent);
        color: #222;
        line-height: 24px;
      }
      .pickable label {
        display: flex;
        align-items: center;
        gap: 8px;
        min-height: 44px;
        overflow-wrap: anywhere;
      }
      .pickable input {
        width: 20px;
        height: 20px;
      }
      pk-handler {
        display: block;
      }
      section > * + * {
        margin-top: 12px;
      }
      .group {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 4px;
      }
      /* The small photos fill the row under the large one. */
      .group.n2 {
        grid-template-columns: minmax(0, 1fr);
      }
      .group.n3 {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
      .group.n4 {
        grid-template-columns: repeat(3, minmax(0, 1fr));
      }
      .group > :first-child {
        grid-column: 1 / -1;
        aspect-ratio: 16 / 9;
      }
      .group .more-photos {
        font-size: 18px;
      }
      footer {
        margin-top: 16px;
        text-align: center;
      }
      footer button {
        min-height: 44px;
        padding: 0 20px;
        border: 1px solid #ccc;
        border-radius: 6px;
        background: var(--pk-surface);
        color: var(--pk-text);
        font: inherit;
        cursor: pointer;
      }
    `,
  ];
}

customElements.define('pk-feed', Feed);
