import './views/compose';
import './views/detail';
import './views/feed';
import './views/hidden';
import './views/searchbar';
import './views/toast';

import { LitElement, css, html, nothing } from 'lit';

import { createApi } from './handlers/api';
import type { AppApi, Item, PkOpenDetail } from './handlers/contract';
import { loadRegistry } from './handlers/load';
import type { Registry } from './handlers/registry';
import { type Change, inverse, said } from './model/changes';
import { dayKey, formatDate } from './model/days';
import { isBlobRef, parseRoute, printRoute, type FeedRoute, type Route } from './model/route';
import { constraintFor } from './model/search';
import { type Records, RecordStore, type Saved } from './model/store';
import { PerkeepClient, PerkeepError } from './perkeep/client';
import { WriteError } from './perkeep/write';
import type { PkSavedDetail } from './views/compose';
import type { Notice } from './views/toast';

/** The focused element, through shadow roots. */
function focused(): HTMLElement | undefined {
  let element = document.activeElement;
  while (element?.shadowRoot?.activeElement) element = element.shadowRoot.activeElement;
  return element instanceof HTMLElement ? element : undefined;
}

const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** What to add when a write was saved, but the page may not show it. */
const late = ({ current }: Saved) => (current ? '' : '. Reload the page to see it.');

class App extends LitElement {
  static properties = {
    client: { state: true },
    records: { state: true },
    written: { state: true },
    error: { state: true },
    route: { state: true },
    photos: { state: true },
    feed: { state: true },
    notice: { state: true },
  };

  declare private client?: PerkeepClient;
  /** Every loaded record. The store replaces it, and the views draw from it. */
  declare private records: Records;
  /** The records just written, for the lists that may now have them. */
  declare private written: readonly string[];
  declare private notice?: Notice;
  declare private error?: unknown;
  declare private route: Route;
  declare private photos: Item[];
  /** The search the feed shows, also while a record is open. */
  declare private feed: FeedRoute;

  // Where the feed was when a record was opened.
  private feedScroll = 0;
  private opener?: HTMLElement;
  private registry?: Registry;
  private store?: RecordStore;
  private api?: AppApi;

  constructor() {
    super();
    this.route = parseRoute(location.hash);
    this.photos = [];
    this.records = new Map();
    this.written = [];
    this.feed = this.route.view === 'feed' ? this.route : { view: 'feed', q: '', chip: 'all' };
  }

  connectedCallback() {
    super.connectedCallback();
    // The browser cannot restore the scroll of a feed that is still hidden.
    history.scrollRestoration = 'manual';
    window.addEventListener('hashchange', this.navigate);
    void this.discover();
  }

  disconnectedCallback() {
    window.removeEventListener('hashchange', this.navigate);
    super.disconnectedCallback();
  }

  private readonly navigate = async () => {
    const route = parseRoute(location.hash);
    const from = this.route.view;
    if (from === 'feed' && route.view !== 'feed') {
      this.feedScroll = window.scrollY;
      this.opener = focused();
    }
    this.route = route;
    const searched = route.view === 'feed' && printRoute(route) !== printRoute(this.feed);
    if (route.view === 'feed') this.feed = route;
    await this.updateComplete;
    // A new search starts at its top, and leaves the focus where the user is.
    if (route.view !== 'feed' || searched) return window.scrollTo(0, 0);
    if (from === 'feed') return;
    window.scrollTo(0, this.feedScroll);
    if (this.opener?.isConnected) this.opener.focus({ preventScroll: true });
  };

  private search({ detail: q }: CustomEvent<string>) {
    const hash = printRoute({ ...this.feed, q });
    // Typing on in a search is one step of history, so Back leaves the search.
    if (this.route.view === 'feed' && this.route.q) location.replace(hash);
    else location.hash = hash;
  }

  private open({ detail }: CustomEvent<PkOpenDetail>) {
    if (isBlobRef(detail.ref)) location.hash = printRoute({ view: 'item', ref: detail.ref });
  }

  private async discover() {
    this.error = undefined;
    try {
      // The feed is drawn once, with every handler, so nothing is swapped later.
      const [client, registry] = await Promise.all([PerkeepClient.discover(), loadRegistry(location.href)]);
      const store = new RecordStore(
        client,
        (records) => (this.records = records),
        (ref) => (this.written = [ref]),
      );
      this.registry = registry;
      this.store = store;
      this.api = createApi(client, (ref) => store.records.get(ref), {
        write: (ref, set) => this.report(ref, () => store.write(ref, set)),
        edit: (ref, edit) => this.report(ref, () => store.edit(ref, edit)),
      });
      this.client = client;
    } catch (error) {
      this.error = error;
    }
  }

  /** Says that new records were saved, and where the ones not under today went. */
  private async saved({ detail: { refs } }: CustomEvent<PkSavedDetail>) {
    const today = dayKey(new Date());
    const links = new Map<string, string>();
    let hidden = 0;
    let unknown = false;
    for (const ref of refs) {
      const href = printRoute({ view: 'item', ref });
      try {
        const item = this.records.get(ref);
        if (!item) throw new Error(`${ref} was not read again`);
        const out = !(await this.store!.matches(constraintFor(this.feed), ref));
        const { date } = item;
        const day = date && dayKey(new Date(date)) !== today ? formatDate(dayKey(new Date(date))) : '';
        if (out) hidden++;
        // One link for each day, to its first record.
        const label = day || (out ? 'Open' : '');
        if (label && !links.has(label)) links.set(label, href);
      } catch (error) {
        console.warn('could not say where a new record is', error);
        unknown = true;
      }
    }
    const text = [refs.length === 1 ? 'Saved.' : `Saved ${refs.length} records.`];
    if (hidden) text.push(`${hidden === refs.length ? 'This search does' : 'Some of them do'} not match, so it is not shown here.`);
    if (unknown) text.push('Reload the page to see it.');
    if ([...links.keys()].some((label) => label !== 'Open')) text.push('Dated:');
    this.notice = { text: text.join(' '), links: [...links].map(([label, href]) => ({ label, href })) };
  }

  /** Says what a write saved, with Undo. Rejects when any of it was not. */
  private async report(ref: string, write: () => Promise<Saved>): Promise<void> {
    this.notice = { text: 'Saving…' };
    try {
      const saved = await write();
      this.notice = saved.changes.length
        ? { text: `Saved: ${said(saved.changes)}${late(saved)}`, undo: () => this.undo(ref, saved.changes) }
        : { text: 'Nothing to change.' };
    } catch (error) {
      const written = error instanceof WriteError ? error.written : [];
      this.notice = written.length
        ? {
            text: `Only part was saved: ${said(written)}. ${message(error)}`,
            error: true,
            undo: () => this.undo(ref, written),
          }
        : { text: `Not saved. ${message(error)}`, error: true };
      throw error;
    }
  }

  private async undo(ref: string, changes: readonly Change[]) {
    this.notice = { text: 'Undoing…' };
    try {
      const saved = await this.store!.undo(ref, changes);
      this.notice = { text: `Undone: ${said(changes.map(inverse))}${late(saved)}` };
    } catch (error) {
      // After a part is restored, or a later change, Undo cannot run again.
      const again = error instanceof WriteError && !error.written.length;
      this.notice = {
        text: `Not undone. ${message(error)}`,
        error: true,
        undo: again ? () => this.undo(ref, changes) : undefined,
      };
    }
  }

  static styles = css`
    header {
      display: flex;
      align-items: center;
      gap: 12px;
      min-height: 52px;
      padding: 0 16px;
      background: var(--pk-header-bg);
      color: var(--pk-header-text);
      font-weight: 700;
    }
    pk-compose {
      margin-left: auto;
    }
    header a {
      margin: 0;
      color: inherit;
      white-space: nowrap;
    }
    pk-search {
      flex: 1;
      min-width: 0;
      max-width: 420px;
    }
    @media (max-width: 500px) {
      .name {
        display: none;
      }
    }
    /* Frame 4 of Perkeep's 6 x 2 mascot sprite, the one its header rests on. */
    .keepy {
      width: 35px;
      height: 32px;
      background: url('/ui/keepy/keepy-dancing.png') -105px 0 / 210px 64px;
    }
    main {
      max-width: 640px;
      margin: 0 auto;
      padding: 24px 16px;
    }
    main.wide {
      max-width: 1100px;
    }
    [hidden] {
      display: none;
    }
    a,
    button {
      display: inline-flex;
      align-items: center;
      min-height: 44px;
      margin-right: 12px;
      font: inherit;
    }
  `;

  private content() {
    const { client, route } = this;
    if (client) {
      // The feed stays when a record is open, so Back needs no new fetch.
      return html`<div ?hidden=${route.view !== 'feed'}>
          <pk-chips .search=${this.feed}></pk-chips>
          <pk-feed
            .store=${this.store}
            .api=${this.api}
            .records=${this.records}
            .written=${this.written}
            .registry=${this.registry}
            .search=${this.feed}
            @pk-photos=${(event: CustomEvent<Item[]>) => (this.photos = event.detail)}
          ></pk-feed>
        </div>
        ${route.view === 'hidden'
          ? html`<pk-hidden
              .store=${this.store}
              .api=${this.api}
              .records=${this.records}
              .written=${this.written}
              .registry=${this.registry}
            ></pk-hidden>`
          : nothing}
        ${route.view === 'item'
          ? html`<pk-detail
              .client=${client}
              .store=${this.store}
              .api=${this.api}
              .records=${this.records}
              .registry=${this.registry}
              .record=${route.ref}
              .photos=${this.photos}
              .back=${printRoute(this.feed)}
            ></pk-detail>`
          : nothing}
        ${route.view === 'bad'
          ? html`<p role="alert">This address does not name a record. <a href=${printRoute(this.feed)}>Back to feed</a></p>`
          : nothing}`;
    }
    if (!this.error) return html`<p role="status">Loading…</p>`;
    const signIn = this.error instanceof PerkeepError && this.error.status === 401;
    return html`<div role="alert">
      <p>${signIn ? 'Sign in to Perkeep to see your feed.' : 'Could not reach Perkeep.'}</p>
      ${signIn ? html`<a href="/ui/">Sign in</a>` : ''}
      <button @click=${() => this.discover()}>Try again</button>
    </div>`;
  }

  render() {
    return html`
      <header>
        <span class="keepy"></span><span class="name">Perkeep</span>
        <pk-search
          .value=${this.feed.q}
          .view=${this.route.view}
          @pk-search=${this.search}
        ></pk-search>
        ${this.client ? html`<pk-compose .store=${this.store} @pk-saved=${this.saved}></pk-compose>` : nothing}
        ${this.route.view === 'feed'
          ? nothing
          : html`<a href=${printRoute(this.feed)}>Back to feed</a>`}
      </header>
      <main class=${this.route.view === 'item' ? 'wide' : ''} @pk-open=${this.open}>${this.content()}</main>
      <pk-toast .notice=${this.notice}></pk-toast>
    `;
  }
}

customElements.define('pk-app', App);
