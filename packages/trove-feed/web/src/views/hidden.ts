/** The hidden records, each with Unhide. It pages and refreshes as the feed does. */
import { css, html } from 'lit';

import type { Entry } from '../model/days';
import { isHidden } from '../model/item';
import { HIDDEN } from '../model/search';
import { changeEvent } from './edit';
import { Feed } from './feed';

class Hidden extends Feed {
  /** Each record needs its own Unhide, so photos get no shared card. */
  protected readonly groups = () => false;

  constructor() {
    super();
    this.search = { q: '', chip: 'all' };
  }

  protected constraint() {
    return HIDDEN;
  }

  protected lists(item: Parameters<typeof isHidden>[0]) {
    return isHidden(item);
  }

  protected entry(entry: Entry) {
    if (entry.photos) return super.entry(entry);
    const { ref } = entry.item;
    return html`<div class="record">
      ${super.entry(entry)}
      <button
        type="button"
        class="unhide"
        @click=${(event: Event) =>
          event.currentTarget!.dispatchEvent(changeEvent({ ref, edit: { set: { camliDefVis: '' } } }))}
      >
        Unhide
      </button>
    </div>`;
  }

  protected empty() {
    return html`<p role="status">Nothing is hidden.</p>`;
  }

  render() {
    return html`<h1>Hidden records</h1>
      ${super.render()}`;
  }

  static styles = [
    ...Feed.styles,
    css`
      h1 {
        margin: 0 0 16px;
        font-size: 20px;
      }
      .unhide {
        min-height: 44px;
        margin-top: 4px;
        padding: 0 16px;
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

customElements.define('pk-hidden', Hidden);
