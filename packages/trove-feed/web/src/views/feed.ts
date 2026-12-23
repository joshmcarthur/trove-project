import '../handlers/host';

import { LitElement, css, html, nothing } from 'lit';

import type { AppApi, Item } from '../handlers/contract';
import { card, cardStyles, opens, tile, titleOf } from '../handlers/parts';
import type { Registry } from '../handlers/registry';
import { type Entry, groupDays } from '../model/days';
import { isHidden } from '../model/item';
import { printRoute, type Search } from '../model/route';
import { constraintFor } from '../model/search';
import type { RecordStore, Records } from '../model/store';
import type { SearchQuery } from '../perkeep/types';

const QUERY: SearchQuery = {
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
  };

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
  }

  connectedCallback() {
    super.connectedCallback();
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

  private get visible(): Item[] {
    return this.items.filter((item) => this.lists(item));
  }

  /** Whether the photos of one day share a card. */
  protected readonly groups = (item: Item): boolean => {
    const handler = this.registry.pick(item);
    return !!handler?.builtin && handler.manifest.id === 'photo';
  };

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
      this.dispatchEvent(new CustomEvent('pk-photos', { detail: this.visible.filter(this.groups) }));
    }
    // Observing again reports a button that is still in view after a page.
    this.observer?.disconnect();
    const more = this.renderRoot.querySelector('.more');
    if (more && !this.loading) this.observer?.observe(more);
  }

  private async load(): Promise<void> {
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
    if (entry.photos) return this.photos(entry.items);
    return html`<pk-handler
      .api=${this.api}
      .handler=${this.registry.pick(entry.item)}
      .item=${entry.item}
    ></pk-handler>`;
  }

  private status() {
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

  render() {
    const days = groupDays(this.visible, this.groups, new Date(), ({ ref }) => this.dates.get(ref));
    return html`${days.map(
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
      section:first-child h2 {
        margin-top: 0;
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
