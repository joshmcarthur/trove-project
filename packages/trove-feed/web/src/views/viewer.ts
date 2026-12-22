/** One photo on the whole screen, with the photo before and after it. */
import { LitElement, css, html, nothing } from 'lit';

import type { HandlerApi, Item } from '../handlers/contract';
import { titleOf } from '../handlers/parts';
import { printRoute } from '../model/route';

export class Viewer extends LitElement {
  static properties = {
    api: { attribute: false },
    record: { attribute: false },
    item: { attribute: false },
    photos: { attribute: false },
  };

  declare api?: HandlerApi;
  declare record: string;
  /** The open record. It is shown when the feed's photos do not have it. */
  declare item?: Item;
  declare photos: Item[];

  async show(): Promise<void> {
    await this.updateComplete;
    this.renderRoot.querySelector('dialog')?.showModal();
  }

  private get index(): number {
    return this.photos.findIndex((photo) => photo.ref === this.record);
  }

  /** The route follows the photo, so Close leaves that record open. */
  private move(step: number) {
    const next = this.index < 0 ? undefined : this.photos[this.index + step];
    if (next) location.replace(printRoute({ view: 'item', ref: next.ref }));
  }

  private key(event: KeyboardEvent) {
    // Alt and an arrow is the browser's Back and Forward.
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    this.move(step);
  }

  private tap(event: MouseEvent) {
    const { left, width } = (event.currentTarget as HTMLElement).getBoundingClientRect();
    this.move(event.clientX < left + width / 2 ? -1 : 1);
  }

  render() {
    const { index, photos } = this;
    const item = photos[index] ?? this.item;
    const src = item && this.api ? this.api.thumbnailUrl(item, 2000) : '';
    return html`<dialog aria-label="Photo viewer" @keydown=${this.key}>
      <div class="bar">
        <span role="status">${index < 0 ? '' : `${index + 1} of ${photos.length}`}</span>
        <button type="button" autofocus @click=${() => this.renderRoot.querySelector('dialog')?.close()}>Close</button>
      </div>
      <div class="stage" @click=${this.tap}>
        ${src ? html`<img src=${src} alt=${titleOf(item!)} />` : nothing}
      </div>
      <div class="bar">
        <button type="button" ?disabled=${index <= 0} @click=${() => this.move(-1)}>Previous</button>
        <button type="button" ?disabled=${index < 0 || index >= photos.length - 1} @click=${() => this.move(1)}>
          Next
        </button>
      </div>
    </dialog>`;
  }

  static styles = css`
    dialog[open] {
      display: flex;
      flex-direction: column;
    }
    dialog {
      box-sizing: border-box;
      width: 100vw;
      height: 100dvh;
      max-width: none;
      max-height: none;
      margin: 0;
      padding: 8px;
      border: 0;
      background: #111;
      color: #eee;
    }
    .bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .stage {
      position: relative;
      flex: 1;
      min-height: 0;
      margin: 8px 0;
      cursor: pointer;
    }
    img {
      position: absolute;
      width: 100%;
      height: 100%;
      object-fit: contain;
    }
    button {
      min-width: 88px;
      min-height: 44px;
      border: 1px solid #666;
      border-radius: 6px;
      background: #222;
      color: inherit;
      font: inherit;
      cursor: pointer;
    }
    button:disabled {
      opacity: 0.4;
      cursor: default;
    }
  `;
}

customElements.define('pk-viewer', Viewer);
