/** The header's search field and the type chips above the feed. */
import { LitElement, css, html } from 'lit';

import { printRoute, type Search } from '../model/route';
import { CHIP_LABELS, type Chip } from '../model/search';

const PAUSE = 300;

class SearchField extends LitElement {
  static properties = {
    value: { attribute: false },
    view: { attribute: false },
  };

  /** The words of the search the feed shows. */
  declare value: string;
  declare view: string;

  private timer?: number;
  private sent = '';

  disconnectedCallback() {
    clearTimeout(this.timer);
    super.disconnectedCallback();
  }

  protected updated(changed: Map<string, unknown>) {
    // Opening a record drops words that were not yet searched.
    if (changed.has('view')) clearTimeout(this.timer);
    // Our own words coming back must not undo what was typed since.
    if (changed.has('value') && this.value !== this.sent) {
      clearTimeout(this.timer);
      this.sent = this.value;
      this.renderRoot.querySelector('input')!.value = this.value;
    }
  }

  private send(value: string) {
    clearTimeout(this.timer);
    this.sent = value;
    this.dispatchEvent(new CustomEvent('pk-search', { detail: value }));
  }

  private typed({ target }: Event) {
    clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.send((target as HTMLInputElement).value), PAUSE);
  }

  private submit(event: Event) {
    event.preventDefault();
    this.send(this.renderRoot.querySelector('input')!.value);
  }

  render() {
    return html`<form role="search" @submit=${this.submit}>
      <input
        type="search"
        aria-label="Search"
        placeholder="Search names, tags, dates"
        maxlength="200"
        autocomplete="off"
        @input=${this.typed}
      />
    </form>`;
  }

  static styles = css`
    input {
      box-sizing: border-box;
      width: 100%;
      min-height: 36px;
      padding: 0 12px;
      border: 0;
      border-radius: 18px;
      background: var(--pk-surface);
      color: var(--pk-text);
      font: inherit;
      font-weight: 400;
    }
  `;
}

class Chips extends LitElement {
  static properties = {
    search: { attribute: false },
  };

  declare search: Search;

  /** A phone shows only part of the row, so bring the chosen chip into it. */
  protected updated() {
    const nav = this.renderRoot.querySelector('nav')!;
    const chosen = nav.querySelector('[aria-current="true"]')!;
    const [row, chip] = [nav.getBoundingClientRect(), chosen.getBoundingClientRect()];
    nav.scrollLeft += chip.left + chip.width / 2 - (row.left + row.width / 2);
  }

  render() {
    return html`<nav aria-label="Types">
      ${Object.entries(CHIP_LABELS).map(
        ([chip, label]) => html`<a
          href=${printRoute({ view: 'feed', q: this.search.q, chip: chip as Chip })}
          aria-current=${chip === this.search.chip ? 'true' : 'false'}
          >${label}</a
        >`,
      )}
      <a href=${printRoute({ view: 'hidden' })}>Hidden</a>
    </nav>`;
  }

  static styles = css`
    :host {
      display: block;
      margin-bottom: 16px;
    }
    nav {
      display: flex;
      gap: 8px;
      overflow-x: auto;
      /* Room for the focus ring and tap area, which the scrolling row would clip. */
      padding: 4px 3px;
    }
    @media (min-width: 600px) {
      nav {
        flex-wrap: wrap;
      }
    }
    a {
      box-sizing: border-box;
      position: relative;
      display: inline-flex;
      flex: none;
      align-items: center;
      min-height: 36px;
      padding: 0 12px;
      border: 1px solid #ccc;
      border-radius: 18px;
      background: var(--pk-surface);
      color: var(--pk-text);
      text-decoration: none;
    }
    /* The chip looks 36px high and takes taps over 44px. */
    a::after {
      content: '';
      position: absolute;
      inset: -5px 0;
    }
    a[aria-current='true'] {
      border-color: var(--pk-header-bg);
      background: var(--pk-header-bg);
      color: var(--pk-header-text);
    }
  `;
}

customElements.define('pk-search', SearchField);
customElements.define('pk-chips', Chips);
