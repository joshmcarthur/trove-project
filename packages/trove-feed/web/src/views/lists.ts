/**
 * The lists beside the feed: Photos, Unsorted, Sets, one set, and the shelves
 * over the feed. Each is the feed with another query and another layout.
 */
import { css, html, nothing } from 'lit';

import type { Item } from '../handlers/contract';
import { tile, titleOf } from '../handlers/parts';
import type { Entry } from '../model/days';
import { isHidden } from '../model/item';
import {
  IMPORTANT,
  SETS,
  UNSORTED,
  groupMonths,
  isOnThisDay,
  isUnsorted,
  membersOf,
  onThisDayConstraint,
} from '../model/queries';
import { printRoute } from '../model/route';
import { constraintFor } from '../model/search';
import { Feed } from './feed';

/** A list that the search field and the chips do not change. */
class List extends Feed {
  constructor() {
    super();
    this.search = { q: '', chip: 'all' };
  }
}

const heading = css`
  h1 {
    margin: 0 0 12px;
    font-size: 20px;
    overflow-wrap: anywhere;
  }
`;

class PhotoGrid extends List {
  protected constraint() {
    return constraintFor({ q: '', chip: 'photos' });
  }

  protected lists(item: Item) {
    return !isHidden(item) && !!item.file?.mime?.startsWith('image/');
  }

  protected photoItems() {
    return this.visible;
  }

  private jump(key: string) {
    this.renderRoot.querySelector(`#m${key}`)?.scrollIntoView();
  }

  render() {
    const months = groupMonths(this.visible, this.dateOf);
    return html`<h1>Photos</h1>
      ${this.tools()}
      <div class="columns">
        ${months.length > 1
          ? html`<nav aria-label="Months">
              ${months.map(
                ({ key, label }) => html`<button type="button" @click=${() => this.jump(key)}>${label}</button>`,
              )}
            </nav>`
          : nothing}
        <div class="months">
          ${months.map(
            ({ key, label, items }) => html`<section id=${`m${key}`}>
              <h2>${label}</h2>
              <div class="picks">
                ${items.map((item) => (this.selects ? this.pickTile(item) : tile(this.api, item, 300)))}
              </div>
            </section>`,
          )}
          <footer>${this.status()}</footer>
        </div>
      </div>`;
  }

  protected empty() {
    return html`<p>No photos yet.</p>`;
  }

  static styles = [
    ...Feed.styles,
    heading,
    css`
      .columns {
        display: flex;
        align-items: flex-start;
        gap: 12px;
      }
      .months {
        flex: 1;
        min-width: 0;
      }
      .months section + section {
        margin-top: 0;
      }
      .months section h2 {
        margin: 16px 0 8px;
      }
      .months section:first-of-type h2 {
        margin-top: 0;
      }
      nav {
        display: flex;
        flex-direction: column;
        order: 1;
        position: sticky;
        top: 8px;
        max-height: 80vh;
        overflow-y: auto;
      }
      nav button {
        flex: none;
        min-height: 44px;
        padding: 0 8px;
        border: 0;
        background: none;
        color: var(--pk-text);
        font: inherit;
        text-align: right;
        cursor: pointer;
      }
      @media (max-width: 599px) {
        .columns {
          display: block;
        }
        nav {
          flex-direction: row;
          position: static;
          overflow-x: auto;
          margin-bottom: 8px;
        }
      }
    `,
  ];
}

class Unsorted extends List {
  static properties = { ...Feed.properties, count: { attribute: false } };

  /** Every unsorted record, loaded or not. */
  declare count?: number;

  protected constraint() {
    return UNSORTED;
  }

  protected lists(item: Item) {
    return isUnsorted(item);
  }

  render() {
    return html`<h1>Unsorted${this.count === undefined ? nothing : ` (${this.count})`}</h1>
      <p>Records with no title and no tag.</p>
      ${super.render()}`;
  }

  protected empty() {
    return html`<p role="status">Nothing to sort.</p>`;
  }

  static styles = [...Feed.styles, heading];
}

class Sets extends List {
  constructor() {
    super();
    // A set opens as its list of members, not as a record.
    this.addEventListener('pk-open', (event) => {
      const { ref } = event.detail;
      if (!this.items.some((item) => item.ref === ref)) return;
      event.stopPropagation();
      location.hash = printRoute({ view: 'set', ref });
    });
  }

  protected constraint() {
    return SETS;
  }

  protected lists(item: Item) {
    return !isHidden(item) && !!item.attrs.camliMember;
  }

  protected readonly groups = () => false;

  private make() {
    this.dispatchEvent(new CustomEvent('pk-new-set', { bubbles: true, composed: true }));
  }

  render() {
    const { api } = this;
    return html`<h1>Sets</h1>
      <div class="tools"><button type="button" @click=${this.make}>New set</button></div>
      ${this.visible.map(
        (item) => html`<pk-handler .api=${api} .handler=${this.registry.pick(item)} .item=${item}></pk-handler>`,
      )}
      <footer>${this.status()}</footer>`;
  }

  protected empty() {
    return html`<p>No sets yet. Press New set, select records, then Add to set.</p>`;
  }

  static styles = [
    ...Feed.styles,
    heading,
    css`
      pk-handler + pk-handler {
        margin-top: 12px;
      }
    `,
  ];
}

class SetView extends List {
  static properties = {
    ...Feed.properties,
    record: { attribute: false },
    count: { state: true },
  };

  /** The set's ref. */
  declare record: string;
  declare private count?: number;
  private recount?: () => Promise<void>;
  /** The members last drawn, to see which ones an Undo puts back. */
  private known?: readonly string[];

  protected constraint() {
    return membersOf(this.record);
  }

  /** Absent until it is read. */
  private get set(): Item | undefined {
    return this.records.get(this.record);
  }

  private get members(): readonly string[] | undefined {
    return this.set && (this.set.attrs.camliMember ?? []);
  }

  protected lists(item: Item) {
    return !isHidden(item) && (this.members?.includes(item.ref) ?? true);
  }

  protected willUpdate(changed: Map<string, unknown>) {
    super.willUpdate(changed);
    if (changed.has('store')) {
      this.recount = this.store.counter(this.constraint(), (count) => (this.count = count));
      void this.recount();
      this.store.read(this.record).catch((error) => console.warn('could not read the set', error));
    }
    // Hiding a member changes the count too.
    const { written } = this;
    if (changed.has('written') && written.some((ref) => ref === this.record || this.members?.includes(ref))) {
      void this.recount?.();
    }
    const { known, members } = this;
    this.known = members;
    for (const ref of (known && members?.filter((member) => !known.includes(member))) ?? []) {
      this.add(ref).catch((error) => console.warn('could not add a record to the set', error));
    }
  }

  private takeOut(ref: string) {
    // The app says why it failed.
    this.api.edit(this.record, { removeMember: ref }).catch(() => {});
  }

  protected entry(entry: Entry) {
    if (entry.photos || this.selects) return super.entry(entry);
    const { ref } = entry.item;
    return html`<div>
      ${super.entry(entry)}
      <button
        type="button"
        class="action"
        aria-label=${`Remove ${titleOf(entry.item)} from the set`}
        @click=${() => this.takeOut(ref)}
      >
        Remove from set
      </button>
    </div>`;
  }

  // A set keeps each photo on its own, so each can be removed.
  protected readonly groups = () => false;

  protected photoItems() {
    return this.visible.filter((item) => item.file?.mime?.startsWith('image/'));
  }

  render() {
    const { set } = this;
    const record = printRoute({ view: 'item', ref: this.record });
    if (set && isHidden(set)) return html`<p role="status">This set is hidden. <a href=${record}>Open it</a></p>`;
    return html`<h1>${set ? titleOf(set) : 'Set'}</h1>
      ${set?.attrs.description ? html`<p class="caption">${set.attrs.description[0]}</p>` : nothing}
      <p>
        ${this.count === undefined ? nothing : `${this.count} in this set. `}
        <a href=${record}>Title, tags and history</a>
      </p>
      ${super.render()}`;
  }

  protected empty() {
    return html`<p role="status">This set is empty.</p>`;
  }

  static styles = [
    ...Feed.styles,
    heading,
    css`
      .action {
        margin-top: 4px;
      }
      .caption {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
    `,
  ];
}

const SHELVES = {
  important: {
    title: 'Important',
    constraint: () => IMPORTANT,
    keeps: (item: Item) => !!item.attrs.tag?.includes('important'),
  },
  today: {
    title: 'On this day',
    constraint: () => onThisDayConstraint(new Date()),
    keeps: (item: Item) => isOnThisDay(item, new Date()),
  },
};

/** A row of tiles over the feed. It is not there when it has no records. */
class Shelf extends List {
  static properties = { ...Feed.properties, kind: {} };

  declare kind: keyof typeof SHELVES;

  protected constraint() {
    return SHELVES[this.kind].constraint();
  }

  protected lists(item: Item) {
    return !isHidden(item) && SHELVES[this.kind].keeps({ ...item, date: this.dateOf(item) });
  }

  render() {
    if (!this.visible.length) return nothing;
    return html`<section aria-label=${SHELVES[this.kind].title}>
      <h2>${SHELVES[this.kind].title}</h2>
      <div class="shelf">${this.visible.map((item) => tile(this.api, item, 300))}</div>
    </section>`;
  }

  static styles = [
    ...Feed.styles,
    css`
      section {
        margin-bottom: 16px;
      }
      h2 {
        margin-top: 0;
      }
      .shelf {
        display: flex;
        gap: 8px;
        overflow-x: auto;
        /* Room for the focus ring, which the scrolling row would clip. */
        padding: 3px;
      }
      .shelf .tile {
        flex: none;
        width: 112px;
      }
    `,
  ];
}

customElements.define('pk-photo-grid', PhotoGrid);
customElements.define('pk-unsorted', Unsorted);
customElements.define('pk-sets', Sets);
customElements.define('pk-set-view', SetView);
customElements.define('pk-shelf', Shelf);
