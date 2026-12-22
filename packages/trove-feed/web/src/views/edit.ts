/**
 * Changes to the record that is open: title, caption and tags, Hide, and Mark
 * read for a link. It asks the app to write, so each change has the same Undo.
 */
import { LitElement, css, html, nothing } from 'lit';

import type { Item } from '../handlers/contract';
import type { Edit } from '../model/changes';
import { dayKey } from '../model/days';
import { isHidden } from '../model/item';
import { writeEvent } from './actions';

export interface PkChangeDetail {
  ref: string;
  edit: Edit;
  /** Called after the write, with whether it was saved. */
  done?: (saved: boolean) => void;
}

declare global {
  interface HTMLElementEventMap {
    /** The app's own event. A handler's element cannot send it. */
    'pk-change': CustomEvent<PkChangeDetail>;
  }
}

export function changeEvent(detail: PkChangeDetail) {
  return new CustomEvent('pk-change', { detail, bubbles: true, composed: true });
}

const FIELDS = ['title', 'description'] as const;
type Draft = Partial<Record<(typeof FIELDS)[number], string>>;

const typed = (event: Event) => (event.target as HTMLInputElement).value;

class Editor extends LitElement {
  static properties = {
    item: { attribute: false },
    link: { attribute: false },
    editing: { state: true },
    saving: { state: true },
    draft: { state: true },
    tag: { state: true },
  };

  declare item: Item;
  declare link: boolean;
  declare private editing: boolean;
  declare private saving: boolean;
  /** Holds only the fields that were typed in, so no other field is written. */
  declare private draft: Draft;
  declare private tag: string;

  constructor() {
    super();
    this.editing = false;
    this.saving = false;
    this.draft = {};
    this.tag = '';
  }

  protected willUpdate(changed: Map<string, unknown>) {
    const before = changed.get('item') as Item | undefined;
    if (before && before.ref !== this.item.ref) {
      this.editing = false;
      this.draft = {};
      this.tag = '';
    }
  }

  private value(attr: keyof Draft): string {
    return this.item.attrs[attr]?.[0] ?? '';
  }

  /** `then` runs when the write was saved. A failed one keeps what was typed. */
  private send(edit: Edit, then?: () => void) {
    // Set before the write, so a second press does nothing.
    if (this.saving) return;
    this.saving = true;
    const { ref } = this.item;
    const done = (saved: boolean) => {
      this.saving = false;
      if (saved && ref === this.item.ref) then?.();
    };
    this.dispatchEvent(changeEvent({ ref, edit, done }));
  }

  private toggle() {
    this.editing = !this.editing;
    this.draft = {};
    this.tag = '';
  }

  private save(event: Event) {
    event.preventDefault();
    const set = Object.fromEntries(
      FIELDS.flatMap((attr) => {
        const draft = this.draft[attr];
        return draft === undefined || draft === this.value(attr) ? [] : [[attr, draft.trim()]];
      }),
    );
    if (!Object.keys(set).length) return this.toggle();
    this.send({ set }, () => this.toggle());
  }

  private addTag(event: Event) {
    event.preventDefault();
    if (this.tag.trim()) this.send({ addTag: this.tag }, () => (this.tag = ''));
  }

  private markRead() {
    this.dispatchEvent(writeEvent({ ref: this.item.ref, set: { read: '$today' }, label: 'Mark read' }));
  }

  private form() {
    const tags = (this.item.attrs.tag ?? []).filter(Boolean);
    return html`<form aria-label="Title and caption" @submit=${this.save}>
        <label>
          Title
          <input
            type="text"
            ?readonly=${this.saving}
            .value=${this.draft.title ?? this.value('title')}
            @input=${(event: Event) => (this.draft = { ...this.draft, title: typed(event) })}
          />
        </label>
        <label>
          Caption
          <textarea
            rows="3"
            ?readonly=${this.saving}
            .value=${this.draft.description ?? this.value('description')}
            @input=${(event: Event) => (this.draft = { ...this.draft, description: typed(event) })}
          ></textarea>
        </label>
        <button type="submit" ?disabled=${this.saving}>Save</button>
      </form>
      ${tags.length
        ? html`<ul aria-label="Tags">
            ${tags.map(
              (tag) => html`<li>
                <span>${tag}</span>
                <button
                  type="button"
                  aria-label=${`Remove tag ${tag}`}
                  ?disabled=${this.saving}
                  @click=${() => this.send({ removeTag: tag })}
                >
                  ×
                </button>
              </li>`,
            )}
          </ul>`
        : nothing}
      <form class="row" aria-label="New tag" @submit=${this.addTag}>
        <input
          type="text"
          aria-label="Tag"
          placeholder="Add a tag"
          autocomplete="off"
          autocapitalize="off"
          ?readonly=${this.saving}
          .value=${this.tag}
          @input=${(event: Event) => (this.tag = typed(event))}
        />
        <button type="submit" ?disabled=${this.saving || !this.tag.trim()}>Add tag</button>
      </form>`;
  }

  render() {
    const hidden = isHidden(this.item);
    const unread = this.link && this.item.attrs.read?.[0] !== dayKey(new Date());
    return html`${hidden ? html`<p class="hint">Hidden from the feed and search.</p>` : nothing}
      <div class="row">
        <button type="button" aria-expanded=${this.editing} @click=${this.toggle}>
          ${this.editing ? 'Close' : 'Edit'}
        </button>
        <button
          type="button"
          ?disabled=${this.saving}
          @click=${() => this.send({ set: { camliDefVis: hidden ? '' : 'hide' } })}
        >
          ${hidden ? 'Unhide' : 'Hide'}
        </button>
        ${unread ? html`<button type="button" @click=${this.markRead}>Mark read</button>` : nothing}
      </div>
      ${this.editing ? this.form() : nothing}`;
  }

  static styles = css`
    :host {
      display: block;
      margin: 8px 0 12px;
      overflow-wrap: anywhere;
    }
    .row {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    form,
    ul {
      margin: 12px 0 0;
    }
    label {
      display: block;
      margin-bottom: 8px;
    }
    input,
    textarea {
      box-sizing: border-box;
      width: 100%;
      min-height: 44px;
      padding: 10px 12px;
      border: 1px solid #bbb;
      border-radius: 6px;
      background: var(--pk-surface);
      color: var(--pk-text);
      font: inherit;
    }
    textarea {
      display: block;
      resize: vertical;
    }
    .row input {
      flex: 1;
      width: auto;
      min-width: 0;
    }
    ul {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      padding: 0;
      list-style: none;
    }
    li {
      display: flex;
      align-items: center;
      gap: 4px;
      padding-left: 12px;
      border-radius: 6px;
      background: var(--pk-select);
    }
    button {
      min-width: 44px;
      min-height: 44px;
      padding: 0 16px;
      border: 1px solid #ccc;
      border-radius: 6px;
      background: var(--pk-surface);
      color: var(--pk-text);
      font: inherit;
      cursor: pointer;
    }
    button:disabled {
      opacity: 0.55;
      cursor: default;
    }
    .hint {
      margin: 0 0 8px;
      color: #666;
    }
  `;
}

customElements.define('pk-edit', Editor);
