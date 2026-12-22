/** A handler's actions as buttons. The app draws them, not the handler. */
import { LitElement, css, html, nothing } from 'lit';

import type { Action, HandlerApi, Item, Manifest, PkSetDetail } from '../handlers/contract';
import { titleOf } from '../handlers/parts';

export interface PkWriteDetail extends PkSetDetail {
  ref: string;
}

declare global {
  interface HTMLElementEventMap {
    /** The app's own event: write `set` to the record `ref`. */
    'pk-write': CustomEvent<PkWriteDetail>;
  }
}

export function writeEvent(detail: PkWriteDetail) {
  return new CustomEvent('pk-write', { detail, bubbles: true, composed: true });
}

export class Actions extends LitElement {
  static properties = {
    api: { attribute: false },
    item: { attribute: false },
    manifest: { attribute: false },
  };

  declare api?: HandlerApi;
  declare item?: Item;
  declare manifest?: Manifest;

  private press({ label, set }: Action) {
    this.dispatchEvent(writeEvent({ ref: this.item!.ref, set, label }));
  }

  render() {
    const { api, item, manifest } = this;
    if (!item || !api || api.readOnly || !manifest?.actions?.length) return nothing;
    return html`<div role="group" aria-label=${`Actions for ${titleOf(item)}`}>
      ${manifest.actions.map(
        (action) => html`<button type="button" @click=${() => this.press(action)}>${action.label}</button>`,
      )}
    </div>`;
  }

  static styles = css`
    :host {
      display: block;
    }
    div {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 4px;
    }
    /* Under a card, the buttons read as the foot of that card. */
    :host(.under) {
      position: relative;
      margin-top: -8px;
      padding: 4px 16px 12px;
      border-radius: 0 0 8px 8px;
      background: var(--pk-surface);
      box-shadow: 0 2px 3px rgb(0 0 0 / 12%);
    }
    button {
      min-height: 44px;
      padding: 0 16px;
      border: 1px solid #ccc;
      border-radius: 6px;
      background: var(--pk-surface);
      color: var(--pk-text);
      font: inherit;
      cursor: pointer;
    }
  `;
}

customElements.define('pk-actions', Actions);
