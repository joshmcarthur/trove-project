/**
 * The bar over a list while records are selected: tag them, add them to a set,
 * or download their files. It asks the app, which writes and offers Undo.
 */
import { LitElement, css, html, nothing } from 'lit';

import { countOf } from '../model/changes';
import { toItem } from '../model/item';
import { SETS } from '../model/queries';
import type { PerkeepClient } from '../perkeep/client';

export type PkBarDetail =
  | { tag: string }
  /** An existing set, with its name for the message. */
  | { set: string; name: string }
  | { newSet: string }
  | { download: true }
  | { cancel: true };

const typed = (event: Event) => (event.target as HTMLInputElement).value;

class SelectBar extends LitElement {
  static properties = {
    client: { attribute: false },
    count: { attribute: false },
    saving: { attribute: false },
    open: { state: true },
    sets: { state: true },
    error: { state: true },
    set: { state: true },
    text: { state: true },
  };

  declare client: PerkeepClient;
  declare count: number;
  declare saving: boolean;
  declare private open: '' | 'tag' | 'set';
  declare private sets?: { ref: string; name: string }[];
  declare private error: string;
  /** The set chosen. Empty means a new one. */
  declare private set: string;
  /** The tag, or the new set's name. */
  declare private text: string;

  constructor() {
    super();
    this.open = '';
    this.error = '';
    this.set = '';
    this.text = '';
  }

  private send(detail: PkBarDetail) {
    this.dispatchEvent(new CustomEvent('pk-bar', { detail }));
  }

  private show(open: 'tag' | 'set') {
    this.open = this.open === open ? '' : open;
    this.text = '';
    this.set = '';
    if (this.open === 'set') void this.loadSets();
  }

  private async loadSets() {
    this.error = '';
    try {
      const page = await this.client.query({ constraint: SETS, sort: '-created', limit: 200, describe: {} });
      this.sets = page.refs.map((ref) => ({ ref, name: toItem(ref, page.meta)?.title ?? 'Untitled' }));
    } catch (error) {
      console.warn('could not list the sets', error);
      this.error = 'Could not list your sets.';
    }
  }

  private submit(event: Event) {
    event.preventDefault();
    const text = this.text.trim();
    if (this.open === 'tag') {
      if (text) this.send({ tag: text });
    } else if (this.set) {
      this.send({ set: this.set, name: this.sets!.find((set) => set.ref === this.set)!.name });
    } else if (text) {
      this.send({ newSet: text });
    }
  }

  private form() {
    const idle = this.saving || !this.count;
    const name = (label: string) => html`<input
      type="text"
      aria-label=${label}
      placeholder=${label}
      autocomplete="off"
      ?readonly=${this.saving}
      .value=${this.text}
      @input=${(event: Event) => (this.text = typed(event))}
    />`;
    if (this.open === 'tag') {
      return html`<form aria-label="Tag the selected records" @submit=${this.submit}>
        ${name('Tag')}
        <button type="submit" ?disabled=${idle || !this.text.trim()}>Add tag</button>
      </form>`;
    }
    return html`<form aria-label="Add the selected records to a set" @submit=${this.submit}>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <select aria-label="Set" ?disabled=${this.saving} @change=${(event: Event) => (this.set = typed(event))}>
        <option value="">New set</option>
        ${this.sets?.map((set) => html`<option value=${set.ref}>${set.name}</option>`)}
      </select>
      ${this.set ? nothing : name('Name of the new set')}
      <button type="submit" ?disabled=${idle || (!this.set && !this.text.trim())}>Add</button>
    </form>`;
  }

  render() {
    const idle = this.saving || !this.count;
    return html`<div class="bar" role="group" aria-label="Selected records">
      <div class="row">
        <span role="status">${this.saving ? 'Saving…' : `${countOf(this.count)} selected`}</span>
        <button type="button" aria-expanded=${this.open === 'tag'} @click=${() => this.show('tag')}>Tag</button>
        <button type="button" aria-expanded=${this.open === 'set'} @click=${() => this.show('set')}>Add to set</button>
        <button type="button" ?disabled=${idle} @click=${() => this.send({ download: true })}>Download</button>
        <button type="button" ?disabled=${this.saving} @click=${() => this.send({ cancel: true })}>Cancel</button>
      </div>
      ${this.open ? this.form() : nothing}
    </div>`;
  }

  static styles = css`
    /* It stays in view at the top, clear of the bars at the bottom. */
    :host {
      display: block;
      position: sticky;
      z-index: 1;
      top: 0;
      margin-bottom: 12px;
    }
    .bar {
      padding: 8px;
      border: 1px solid #ccc;
      border-radius: 8px;
      background: var(--pk-select);
    }
    .row,
    form {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }
    form {
      margin-top: 8px;
    }
    .row span {
      flex: 1 0 100%;
    }
    p {
      flex: 1 0 100%;
      margin: 0;
    }
    input,
    select,
    button {
      box-sizing: border-box;
      min-height: 44px;
      border: 1px solid #ccc;
      border-radius: 6px;
      background: var(--pk-surface);
      color: var(--pk-text);
      font: inherit;
    }
    input,
    select {
      flex: 1;
      min-width: 0;
      max-width: 100%;
      padding: 0 12px;
    }
    button {
      padding: 0 12px;
      cursor: pointer;
    }
    button:disabled {
      opacity: 0.55;
      cursor: default;
    }
  `;
}

customElements.define('pk-select-bar', SelectBar);
