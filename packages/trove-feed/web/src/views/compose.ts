/**
 * New notes, links and photos: a "New" button and dialog, and on a phone also a
 * bar at the bottom. Both edit one draft, which stays until it is saved.
 */
import { LitElement, css, html, nothing } from 'lit';

import { photoCapture, textCapture } from '../model/capture';
import type { PerkeepClient } from '../perkeep/client';
import { type Progress, saveCapture } from '../perkeep/write';

export interface PkSavedDetail {
  /** The new records. */
  refs: string[];
}

interface Photo {
  file: File;
  preview: string;
  progress: Progress;
}

// The same width as the styles below.
const PHONE = '(max-width: 599px)';

const fresh = (): Progress => ({ attrs: new Set() });

class Compose extends LitElement {
  static properties = {
    client: { attribute: false },
    text: { state: true },
    noteTitle: { state: true },
    photos: { state: true },
    saving: { state: true },
    error: { state: true },
  };

  declare client: PerkeepClient;
  declare private text: string;
  declare private noteTitle: string;
  declare private photos: Photo[];
  declare private saving: boolean;
  declare private error: string;

  /** The note or link, and how far its write got. */
  private note: { progress: Progress; at?: Date } = { progress: fresh() };
  private resize?: ResizeObserver;

  constructor() {
    super();
    this.text = '';
    this.noteTitle = '';
    this.photos = [];
    this.saving = false;
    this.error = '';
  }

  disconnectedCallback() {
    this.resize?.disconnect();
    document.documentElement.style.removeProperty('--compose-bar-height');
    this.photos.forEach(({ preview }) => URL.revokeObjectURL(preview));
    super.disconnectedCallback();
  }

  /** The page and the toast keep clear of the bar, however tall it is. */
  protected firstUpdated() {
    const bar = this.renderRoot.querySelector<HTMLElement>('.bar')!;
    this.resize = new ResizeObserver(() =>
      document.documentElement.style.setProperty('--compose-bar-height', `${bar.offsetHeight}px`),
    );
    this.resize.observe(bar);
  }

  private get dialog() {
    return this.renderRoot.querySelector('dialog')!;
  }

  private typed(event: Event) {
    this.text = (event.target as HTMLInputElement).value;
    // An emptied draft is a new one.
    if (!this.text.trim()) this.note = { progress: fresh() };
  }

  private choose(event: Event) {
    const input = event.target as HTMLInputElement;
    const images = [...(input.files ?? [])].filter((file) => file.type.startsWith('image/'));
    const empty = images.filter((file) => !file.size).map((file) => file.name);
    this.error = empty.length ? `Not added, because the file is empty: ${empty.join(', ')}.` : '';
    const added = images
      .filter((file) => file.size)
      .map((file) => ({ file, preview: URL.createObjectURL(file), progress: fresh() }));
    this.photos = [...this.photos, ...added];
    // The same file can be chosen again after it is removed.
    input.value = '';
  }

  private drop(photo: Photo) {
    URL.revokeObjectURL(photo.preview);
    this.photos = this.photos.filter((other) => other !== photo);
    if (!this.photos.length) this.error = '';
  }

  private async save(event: Event) {
    event.preventDefault();
    // Set before the first await, so a second press does nothing.
    if (this.saving || (!this.text.trim() && !this.photos.length)) return;
    this.saving = true;
    this.error = '';
    const refs: string[] = [];
    const names: string[] = [];
    try {
      // The title is the note's. With no note, each photo takes it.
      const title = this.text.trim() ? '' : this.noteTitle;
      // The time is kept for a second try, so the same words make the same file.
      const note = this.text.trim() ? textCapture(this.text, this.noteTitle, (this.note.at ??= new Date())) : undefined;
      if (note) {
        refs.push(await saveCapture(this.client, note, this.note.progress));
        names.push(note.url ? 'the link' : 'the note');
        this.text = '';
        this.noteTitle = '';
        this.note = { progress: fresh() };
      }
      for (const photo of this.photos) {
        refs.push(await saveCapture(this.client, photoCapture(photo.file, title), photo.progress));
        names.push(photo.file.name);
        this.drop(photo);
      }
      this.noteTitle = '';
      if (this.dialog.open) this.dialog.close();
    } catch (error) {
      console.warn('could not save', error);
      const reason = error instanceof Error ? error.message : String(error);
      const done = names.length ? `Saved ${names.join(', ')}. ` : '';
      this.error = `${done}Saving did not finish: ${reason.replace(/\.$/, '')}. Press Save to try again. It will not make a second copy.`;
      // Escape can close the dialog while it saves.
      if (!this.dialog.open && !matchMedia(PHONE).matches) this.dialog.showModal();
    } finally {
      this.saving = false;
    }
    if (refs.length) this.dispatchEvent(new CustomEvent<PkSavedDetail>('pk-saved', { detail: { refs } }));
  }

  private chooser() {
    return html`<input
      type="file"
      accept="image/*"
      multiple
      hidden
      ?disabled=${this.saving}
      @change=${this.choose}
    />`;
  }

  private pick(event: Event) {
    (event.currentTarget as HTMLElement).parentElement!.querySelector<HTMLInputElement>('input[type=file]')!.click();
  }

  private chosen() {
    if (!this.photos.length) return nothing;
    return html`<ul aria-label="Photos to save">
      ${this.photos.map(
        (photo) => html`<li>
          <img src=${photo.preview} alt=${photo.file.name} />
          <button
            type="button"
            class="remove"
            aria-label=${`Remove ${photo.file.name}`}
            ?disabled=${this.saving}
            @click=${() => this.drop(photo)}
          >
            ×
          </button>
        </li>`,
      )}
    </ul>`;
  }

  private problem() {
    return this.error ? html`<p role="alert">${this.error}</p>` : nothing;
  }

  render() {
    const empty = !this.text.trim() && !this.photos.length;
    const save = html`<button class="primary" type="submit" ?disabled=${this.saving || empty}>
      ${this.saving ? 'Saving…' : 'Save'}
    </button>`;
    return html`
      <button class="new" type="button" @click=${() => this.dialog.showModal()}>New</button>
      <dialog
        aria-labelledby="heading"
        @cancel=${(event: Event) => this.saving && event.preventDefault()}
      >
        <form @submit=${this.save}>
          <h2 id="heading">New</h2>
          <label>
            Note or link
            <textarea
              rows="5"
              placeholder="Write a note or paste a link"
              autofocus
              ?readonly=${this.saving}
              .value=${this.text}
              @input=${this.typed}
            ></textarea>
          </label>
          <label>
            Title (optional)
            <input
              type="text"
              ?readonly=${this.saving}
              .value=${this.noteTitle}
              @input=${(event: Event) => (this.noteTitle = (event.target as HTMLInputElement).value)}
            />
          </label>
          ${this.chosen()} ${this.problem()}
          <div class="actions">
            ${this.chooser()}
            <button type="button" ?disabled=${this.saving} @click=${this.pick}>Add photos</button>
            <span></span>
            <button type="button" ?disabled=${this.saving} @click=${() => this.dialog.close()}>Close</button>
            ${save}
          </div>
        </form>
      </dialog>
      <form class="bar" aria-label="Quick note" @submit=${this.save}>
        ${this.chosen()} ${this.problem()}
        <div class="row">
          ${this.chooser()}
          <button type="button" aria-label="Add photos" ?disabled=${this.saving} @click=${this.pick}>Photo</button>
          <input
            type="text"
            aria-label="Write a note or paste a link"
            placeholder="Write a note or paste a link"
            autocomplete="off"
            ?readonly=${this.saving}
            .value=${this.text}
            @input=${this.typed}
          />
          ${save}
        </div>
      </form>
    `;
  }

  static styles = css`
    :host {
      color: var(--pk-text);
      font-weight: 400;
    }
    button {
      flex: none;
      min-height: 44px;
      min-width: 44px;
      padding: 0 14px;
      border: 1px solid #ccc;
      border-radius: 6px;
      background: var(--pk-surface);
      color: var(--pk-text);
      font: inherit;
      cursor: pointer;
    }
    button.primary {
      border-color: var(--pk-header-bg);
      background: var(--pk-header-bg);
      color: var(--pk-header-text);
    }
    button:disabled {
      opacity: 0.55;
      cursor: default;
    }
    .new {
      min-height: 36px;
    }
    dialog {
      box-sizing: border-box;
      width: min(520px, calc(100vw - 32px));
      padding: 20px;
      border: 0;
      border-radius: 10px;
      background: var(--pk-surface);
      color: var(--pk-text);
    }
    dialog::backdrop {
      background: rgb(0 0 0 / 0.4);
    }
    h2 {
      margin: 0 0 12px;
      font-size: 16px;
    }
    label {
      display: block;
      margin-bottom: 12px;
    }
    textarea,
    input[type='text'] {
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
    .actions,
    .row {
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .actions span {
      flex: 1;
    }
    ul {
      display: flex;
      gap: 8px;
      margin: 0 0 8px;
      padding: 0;
      overflow-x: auto;
      list-style: none;
    }
    li {
      position: relative;
      flex: none;
    }
    img {
      display: block;
      width: 72px;
      height: 72px;
      border-radius: 6px;
      object-fit: cover;
    }
    .remove {
      position: absolute;
      top: 0;
      right: 0;
      padding: 0;
      opacity: 0.9;
    }
    [role='alert'] {
      margin: 0 0 8px;
      overflow-wrap: anywhere;
    }
    .bar {
      display: none;
    }
    @media (max-width: 599px) {
      .bar {
        display: block;
        position: fixed;
        z-index: 1;
        right: 0;
        bottom: 0;
        left: 0;
        max-height: 60vh;
        overflow-y: auto;
        padding: 8px 8px calc(8px + env(safe-area-inset-bottom));
        border-top: 1px solid #ccc;
        background: var(--pk-surface);
      }
      .row input {
        flex: 1;
        min-width: 0;
      }
    }
  `;
}

customElements.define('pk-compose', Compose);
