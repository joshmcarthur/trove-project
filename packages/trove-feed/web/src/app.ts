import './views/compose';
import './views/detail';
import './views/feed';
import './views/hidden';
import './views/lists';
import './views/searchbar';
import './views/toast';

import { LitElement, css, html, nothing } from 'lit';
import { keyed } from 'lit/directives/keyed.js';

import { createApi } from './handlers/api';
import type { AppApi, Item, PkOpenDetail } from './handlers/contract';
import { loadRegistry } from './handlers/load';
import type { Registry } from './handlers/registry';
import { titleOf } from './handlers/parts';
import { type Batch, type Change, countOf, inverse, said } from './model/changes';
import { UNSORTED, zipFiles } from './model/queries';
import { dayKey, formatDate } from './model/days';
import { isBlobRef, parseRoute, printRoute, type FeedRoute, type Route } from './model/route';
import { constraintFor } from './model/search';
import { type Entries, type Records, RecordStore, type Saved } from './model/store';
import { PerkeepClient, PerkeepError } from './perkeep/client';
import { WriteError } from './perkeep/write';
import type { PkSavedDetail } from './views/compose';
import type { Feed } from './views/feed';
import type { Notice } from './views/toast';

/** The focused element, through shadow roots. */
function focused(): HTMLElement | undefined {
  let element = document.activeElement;
  while (element?.shadowRoot?.activeElement) element = element.shadowRoot.activeElement;
  return element instanceof HTMLElement ? element : undefined;
}

const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** What to add when a write was saved, but the page may not show it. */
const late = ({ current }: Pick<Saved, 'current'>) => (current ? '' : '. Reload the page to see it.');

/** A view that a record is opened from. */
type ListRoute = Exclude<Route, { view: 'item' | 'bad' }>;

const NAV = [
  ['feed', 'Feed'],
  ['photos', 'Photos'],
  ['sets', 'Sets'],
  ['unsorted', 'Unsorted'],
] as const;

/** A few names, so that a message stays short. */
const names = (items: readonly Item[]) => {
  const shown = items.slice(0, 3).map(titleOf).join(', ');
  return items.length > 3 ? `${shown} and ${items.length - 3} more` : shown;
};

/** Perkeep sends the files as one zip attachment, so the page stays. */
function postZip(uiRoot: string, files: readonly string[]) {
  const form = document.createElement('form');
  form.method = 'post';
  form.action = `${uiRoot}download/`;
  const input = document.createElement('input');
  input.type = 'hidden';
  input.name = 'files';
  input.value = files.join(',');
  form.append(input);
  document.body.append(form);
  form.submit();
  form.remove();
}

class App extends LitElement {
  static properties = {
    client: { state: true },
    records: { state: true },
    written: { state: true },
    error: { state: true },
    route: { state: true },
    photos: { state: true },
    feed: { state: true },
    list: { state: true },
    unsorted: { state: true },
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
  declare private photos: Partial<Record<ListRoute['view'], Item[]>>;
  /** The search the feed shows, also while a record is open. */
  declare private feed: FeedRoute;
  /** The list shown, or the one an open record came from. */
  declare private list: ListRoute;
  /** How many records have no title and no tag. */
  declare private unsorted?: number;

  // Where each list was when it was left.
  private readonly scrolls = new Map<string, number>();
  private opener?: HTMLElement;
  private registry?: Registry;
  private store?: RecordStore;
  private api?: AppApi;
  /** Counts the unsorted records again. */
  private recount?: () => Promise<void>;

  constructor() {
    super();
    this.route = parseRoute(location.hash);
    this.photos = {};
    this.records = new Map();
    this.written = [];
    this.feed = this.route.view === 'feed' ? this.route : { view: 'feed', q: '', chip: 'all' };
    this.list = this.route.view === 'item' || this.route.view === 'bad' ? this.feed : this.route;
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
    const was = this.route;
    const left = printRoute(this.list);
    if (was.view !== 'item' && was.view !== 'bad') {
      this.scrolls.set(left, window.scrollY);
      if (route.view === 'item') this.opener = focused();
    }
    this.route = route;
    const searched = route.view === 'feed' && printRoute(route) !== printRoute(this.feed);
    if (route.view === 'feed') this.feed = route;
    if (route.view !== 'item' && route.view !== 'bad') this.list = route;
    if (route.view !== 'item') void this.recount?.();
    await this.updateComplete;
    // A new search starts at its top, and leaves the focus where the user is.
    if (route.view === 'item' || route.view === 'bad' || searched) return window.scrollTo(0, 0);
    if (route.view === was.view && route.view === 'feed') return;
    const back = was.view === 'item' && printRoute(route) === left;
    // The feed stays in the page, so it keeps its place from any view.
    window.scrollTo(0, back || route.view === 'feed' ? (this.scrolls.get(printRoute(route)) ?? 0) : 0);
    if (back && this.opener?.isConnected) this.opener.focus({ preventScroll: true });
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
        (ref) => {
          this.written = [ref];
          void this.recount?.();
        },
      );
      this.recount = store.counter(UNSORTED, (count) => (this.unsorted = count));
      this.registry = registry;
      this.store = store;
      this.api = createApi(client, (ref) => store.records.get(ref), {
        write: (ref, set) => this.report(ref, () => store.write(ref, set)),
        edit: (ref, edit) => this.report(ref, () => store.edit(ref, edit)),
        batch: this.batch,
      });
      this.client = client;
      void this.recount();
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

  /** New set starts in the feed, since a set is made of records. */
  private async newSet() {
    location.hash = '#/';
    // The feed has its new search, and has ended any old selection, once this settles.
    await new Promise((resolve) => window.addEventListener('hashchange', resolve, { once: true }));
    await this.updateComplete;
    const feed = this.renderRoot.querySelector<Feed>('pk-feed')!;
    await feed.updateComplete;
    feed.startSelecting();
  }

  private readonly batch = async (items: readonly Item[], batch: Batch): Promise<void> => {
    const refs = items.map((item) => item.ref);
    if ('download' in batch) return this.download(items);
    if ('tag' in batch) return this.tagAll(items, batch.tag);
    if ('newSet' in batch) return this.makeSet(refs, batch.newSet);
    // A set cannot hold itself.
    const addMembers = refs.filter((ref) => ref !== batch.set);
    return this.report(batch.set, () => this.store!.edit(batch.set, { addMembers }));
  };

  private download(items: readonly Item[]) {
    const { files, without } = zipFiles(items);
    const skipped = without.length ? ` Skipped, with no file: ${names(without)}.` : '';
    if (files.length) postZip(this.client!.config.uiRoot, files);
    this.notice = {
      text: files.length ? `Downloading ${countOf(files.length, 'file')}.${skipped}` : `Nothing to download.${skipped}`,
    };
  }

  private async tagAll(items: readonly Item[], tag: string) {
    this.notice = { text: 'Saving…' };
    const result = await this.store!.editAll(items.map((item) => item.ref), { addTag: tag });
    const { saved, failed } = result;
    const text = saved.length ? [`Saved: tag “${tag.trim()}” added to ${countOf(saved.length)}`] : [];
    if (failed.length) {
      const not = items.filter((item) => failed.some(({ ref }) => ref === item.ref));
      text.push(`Not saved for ${names(not)}. ${message(failed[0]!.error)}`);
    }
    this.notice = {
      text: text.length ? `${text.join('. ')}${late(result)}` : 'Nothing to change.',
      error: failed.length > 0,
      undo: saved.length ? () => this.undoAll(saved) : undefined,
    };
    if (failed.length) throw failed[0]!.error;
  }

  private async undoAll(entries: Entries) {
    this.notice = { text: 'Undoing…' };
    const result = await this.store!.undoAll(entries);
    const { failed } = result;
    const done = entries.length - failed.length;
    // A refused Undo stays refused. One that did not get through can run again.
    const again = failed.filter(({ error }) => error instanceof WriteError).map(({ entry }) => entry);
    this.notice = failed.length
      ? {
          text: `Undone for ${done} of ${countOf(entries.length)}. ${message(failed[0]!.error)}`,
          error: true,
          undo: again.length ? () => this.undoAll(again) : undefined,
        }
      : { text: `Undone for ${countOf(entries.length)}${late(result)}` };
  }

  /** Undo hides the new set, since no claim removes a record. */
  private async makeSet(refs: readonly string[], newName: string) {
    this.notice = { text: 'Saving…' };
    const name = newName.trim();
    let set: string;
    try {
      set = await this.store!.createSet(name);
    } catch (error) {
      this.notice = { text: `Not saved. ${message(error)}`, error: true };
      throw error;
    }
    // From here a second try would make a second set, so this does not reject.
    const made = {
      links: [{ label: 'Open set', href: printRoute({ view: 'set', ref: set }) }],
      undo: () => this.hideSet(set, name),
    };
    try {
      const saved = await this.store!.edit(set, { addMembers: refs });
      this.notice = { ...made, text: `Saved: set “${name}” with ${countOf(refs.length)}${late(saved)}` };
    } catch (error) {
      const added = error instanceof WriteError ? error.written.length : 0;
      const text = `Only part was saved: set “${name}” with ${added} of ${countOf(refs.length)}. ${message(error)}`;
      this.notice = { ...made, text, error: true };
    }
  }

  private async hideSet(ref: string, name: string) {
    this.notice = { text: 'Undoing…' };
    try {
      const saved = await this.store!.edit(ref, { set: { camliDefVis: 'hide' } });
      this.notice = { text: `Undone: the set “${name}” is hidden${late(saved)}` };
    } catch (error) {
      this.notice = { text: `Not undone. ${message(error)}`, error: true, undo: () => this.hideSet(ref, name) };
    }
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
      const { written, unwritten } = error instanceof WriteError ? error : { written: [], unwritten: [] };
      this.notice = written.length
        ? {
            text: `Only part was saved: ${said(written)}. Not saved: ${said(unwritten)}. ${message(error)}`,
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
    .views {
      display: flex;
      justify-content: center;
      gap: 8px;
      margin: 12px 16px 0;
    }
    .views a {
      justify-content: center;
      gap: 6px;
      margin: 0;
      padding: 0 16px;
      border-radius: 22px;
      color: var(--pk-text);
      text-decoration: none;
    }
    .views a[aria-current='page'] {
      background: var(--pk-select);
      font-weight: 700;
    }
    .count {
      min-width: 20px;
      padding: 0 4px;
      border-radius: 10px;
      background: var(--pk-surface);
      font-size: 12px;
      text-align: center;
    }
    /* On a phone, the bottom bar. The note bar sits on it. */
    @media (max-width: 599px) {
      .views {
        position: fixed;
        z-index: 1;
        right: 0;
        bottom: 0;
        left: 0;
        box-sizing: border-box;
        height: var(--app-nav-height);
        gap: 0;
        margin: 0;
        padding: 4px 4px calc(4px + env(safe-area-inset-bottom));
        border-top: 1px solid #ccc;
        background: var(--pk-surface);
      }
      .views a {
        flex: 1;
        padding: 0 4px;
      }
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

  /** Keeps the photos of each list, for the viewer. */
  private seen(view: ListRoute['view']) {
    return (event: CustomEvent<Item[]>) => (this.photos = { ...this.photos, [view]: event.detail });
  }

  private other(list: ListRoute) {
    switch (list.view) {
      case 'hidden':
        return html`<pk-hidden
          .store=${this.store}
          .api=${this.api}
          .records=${this.records}
          .written=${this.written}
          .registry=${this.registry}
        ></pk-hidden>`;
      case 'photos':
        return html`<pk-photo-grid
          selectable
          .store=${this.store}
          .api=${this.api}
          .records=${this.records}
          .written=${this.written}
          .registry=${this.registry}
          @pk-photos=${this.seen('photos')}
        ></pk-photo-grid>`;
      case 'unsorted':
        return html`<pk-unsorted
          selectable
          .store=${this.store}
          .api=${this.api}
          .records=${this.records}
          .written=${this.written}
          .registry=${this.registry}
          .count=${this.unsorted}
          @pk-photos=${this.seen('unsorted')}
        ></pk-unsorted>`;
      case 'sets':
        return html`<pk-sets
          .store=${this.store}
          .api=${this.api}
          .records=${this.records}
          .written=${this.written}
          .registry=${this.registry}
        ></pk-sets>`;
      case 'set':
        // Another set is another list.
        return keyed(
          list.ref,
          html`<pk-set-view
            selectable
            .store=${this.store}
            .api=${this.api}
            .records=${this.records}
            .written=${this.written}
            .registry=${this.registry}
            .record=${list.ref}
            @pk-photos=${this.seen('set')}
          ></pk-set-view>`,
        );
      default:
        return nothing;
    }
  }

  private nav() {
    const { list } = this;
    return html`<nav class="views" aria-label="Views">
      ${NAV.map(([view, label]) => {
        const href = printRoute(view === 'feed' ? this.feed : { view });
        const current = list.view === view || (view === 'sets' && list.view === 'set');
        return html`<a href=${href} aria-current=${current ? 'page' : 'false'}
          >${label}${view === 'unsorted' && this.unsorted ? html`<span class="count">${this.unsorted}</span>` : nothing}</a
        >`;
      })}
    </nav>`;
  }

  private content() {
    const { client, route } = this;
    if (client) {
      // The list stays when a record is open, so Back needs no new fetch. The
      // feed also stays under the other lists.
      const { list, feed } = this;
      const item = route.view === 'item' || route.view === 'bad';
      const plain = !feed.q && feed.chip === 'all';
      return html`<div ?hidden=${item || list.view !== 'feed'}>
          <pk-chips .search=${feed}></pk-chips>
          ${['important', 'today'].map(
            (kind) => html`<pk-shelf
              ?hidden=${!plain}
              .kind=${kind}
              .store=${this.store}
              .api=${this.api}
              .records=${this.records}
              .written=${this.written}
              .registry=${this.registry}
            ></pk-shelf>`,
          )}
          <pk-feed
            selectable
            .store=${this.store}
            .api=${this.api}
            .records=${this.records}
            .written=${this.written}
            .registry=${this.registry}
            .search=${feed}
            @pk-photos=${this.seen('feed')}
          ></pk-feed>
        </div>
        <div ?hidden=${item}>${this.other(list)}</div>
        ${route.view === 'item'
          ? html`<pk-detail
              .client=${client}
              .store=${this.store}
              .api=${this.api}
              .records=${this.records}
              .registry=${this.registry}
              .record=${route.ref}
              .photos=${this.photos[list.view] ?? []}
              .back=${printRoute(list)}
            ></pk-detail>`
          : nothing}
        ${route.view === 'bad'
          ? html`<p role="alert">This address does not name a record. <a href=${printRoute(list)}>Go back</a></p>`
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
        ${this.route.view === 'item' || this.route.view === 'bad'
          ? html`<a href=${printRoute(this.list)}>${this.list.view === 'feed' ? 'Back to feed' : 'Back'}</a>`
          : nothing}
      </header>
      ${this.client ? this.nav() : nothing}
      <main
        class=${this.route.view === 'item' || this.route.view === 'photos' ? 'wide' : ''}
        @pk-open=${this.open}
        @pk-new-set=${this.newSet}
      >
        ${this.content()}
      </main>
      <pk-toast .notice=${this.notice}></pk-toast>
    `;
  }
}

customElements.define('pk-app', App);
