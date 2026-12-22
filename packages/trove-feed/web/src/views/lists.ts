/**
 * The lists beside the feed: Photos, Unsorted, Sets, one set, and the shelves
 * over the feed. Each is the feed with another query and another layout.
 */
import { css, html, nothing } from 'lit';

import type { Item } from '../handlers/contract';
import { tile, titleOf } from '../handlers/parts';
import type { Entry } from '../model/days';
import { isHidden, toItem } from '../model/item';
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
import { changeEvent } from './edit';
import { Feed, QUERY } from './feed';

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
    const months = groupMonths(this.visible);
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
                ${items.map((item) => (this.selects ? this.pickTile(item) : tile(this.api!, item, 300)))}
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
    set: { state: true },
    count: { state: true },
  };

  /** The set's ref. */
  declare record: string;
  /** Absent until it is read. */
  declare private set?: Item;
  declare private count?: number;

  protected constraint() {
    return membersOf(this.record);
  }

  private get members(): readonly string[] | undefined {
    return this.set && (this.set.attrs.camliMember ?? []);
  }

  protected lists(item: Item) {
    return !isHidden(item) && (this.members?.includes(item.ref) ?? true);
  }

  protected willUpdate(changed: Map<string, unknown>) {
    super.willUpdate(changed);
    if (changed.has('client')) void this.read().catch((error) => console.warn('could not read the set', error));
  }

  /** The set itself, and how many of its members are not hidden. */
  private async read() {
    const meta = await this.client.describe(this.record, { rules: QUERY.describe!.rules });
    this.set = toItem(this.record, meta);
    const found = await this.client.query({ constraint: this.constraint(), limit: -1 });
    this.count = found.refs.length;
  }

  async refresh(ref: string) {
    if (ref !== this.record) {
      await super.refresh(ref);
      // Hiding a member changes the count.
      if (this.members?.includes(ref)) await this.read();
      return;
    }
    const before = this.members ?? [];
    await this.read();
    // A member that Undo put back was dropped, or never loaded.
    for (const member of this.members ?? []) {
      if (!before.includes(member)) await super.refresh(member);
    }
  }

  protected entry(entry: Entry) {
    if (entry.photos || this.selects) return super.entry(entry);
    const { ref } = entry.item;
    const edit = { removeMember: ref };
    return html`<div>
      ${super.entry(entry)}
      <button
        type="button"
        class="action"
        aria-label=${`Remove ${titleOf(entry.item)} from the set`}
        @click=${(event: Event) => event.currentTarget!.dispatchEvent(changeEvent({ ref: this.record, edit }))}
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
    return !isHidden(item) && SHELVES[this.kind].keeps(item);
  }

  render() {
    if (!this.visible.length) return nothing;
    return html`<section aria-label=${SHELVES[this.kind].title}>
      <h2>${SHELVES[this.kind].title}</h2>
      <div class="shelf">${this.visible.map((item) => tile(this.api!, item, 300))}</div>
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
