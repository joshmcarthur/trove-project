/** What the last write did, with Undo. It stays until the next one, or Dismiss. */
import { LitElement, css, html, nothing } from 'lit';

export interface Notice {
  text: string;
  error?: boolean;
  links?: { href: string; label: string }[];
  undo?: () => void;
}

class Toast extends LitElement {
  static properties = {
    notice: { attribute: false },
  };

  declare notice?: Notice;

  render() {
    const { notice } = this;
    // Both live regions stay in the page, so a screen reader hears them change.
    return html`<div class=${notice ? (notice.error ? 'box error' : 'box') : ''}>
      <span role="status">${notice && !notice.error ? notice.text : ''}</span>
      <span role="alert">${notice?.error ? notice.text : ''}</span>
      ${notice?.links?.map(({ href, label }) => html`<a href=${href}>${label}</a>`)}
      ${notice?.undo ? html`<button type="button" @click=${notice.undo}>Undo</button>` : nothing}
      ${notice ? html`<button type="button" @click=${() => (this.notice = undefined)}>Dismiss</button>` : nothing}
    </div>`;
  }

  static styles = css`
    :host {
      position: fixed;
      right: 16px;
      /* Above the phone's note and navigation bars, when there are any. */
      bottom: calc(16px + var(--compose-bar-height, 0px) + var(--app-nav-height, 0px));
      left: 16px;
      display: flex;
      justify-content: center;
      pointer-events: none;
    }
    .box {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: flex-end;
      gap: 8px;
      max-width: 640px;
      padding: 8px 8px 8px 16px;
      border-radius: 8px;
      background: var(--pk-header-bg);
      color: var(--pk-header-text);
      overflow-wrap: anywhere;
      pointer-events: auto;
    }
    .error {
      border: 2px solid var(--pk-accent);
    }
    span:empty {
      position: absolute;
    }
    a {
      display: inline-flex;
      align-items: center;
      min-height: 44px;
      color: inherit;
    }
    button {
      min-height: 44px;
      padding: 0 16px;
      border: 1px solid #888;
      border-radius: 6px;
      background: none;
      color: inherit;
      font: inherit;
      cursor: pointer;
    }
  `;
}

customElements.define('pk-toast', Toast);
