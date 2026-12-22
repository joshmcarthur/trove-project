/** The History, Claims and Blobs tabs beside a record. */
import './blobs';

import { LitElement, css, html, nothing } from 'lit';

import type { ClaimRecord } from '../handlers/contract';
import { dateTime } from '../model/days';
import { diary } from '../model/history';
import type { PerkeepClient } from '../perkeep/client';

const TABS = ['History', 'Claims', 'Blobs'] as const;

class RecordTabs extends LitElement {
  static properties = {
    client: { attribute: false },
    record: { attribute: false },
    content: { attribute: false },
    claims: { attribute: false },
    at: { attribute: false },
    tab: { state: true },
  };

  declare client: PerkeepClient;
  declare record: string;
  declare content?: string;
  declare claims: ClaimRecord[];
  declare at?: string;
  declare private tab: (typeof TABS)[number];

  constructor() {
    super();
    this.tab = 'History';
  }

  private async arrows(event: KeyboardEvent) {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step || event.altKey) return;
    event.preventDefault();
    this.tab = TABS[(TABS.indexOf(this.tab) + step + TABS.length) % TABS.length]!;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('[aria-selected="true"]')?.focus();
  }

  private history() {
    const steps = diary(this.claims);
    if (!steps.length) return html`<p>No history yet.</p>`;
    return html`<p class="hint">Choose a step to see the record as it was then.</p>
      <ol>
        ${steps.map(
          ({ date, text }) => html`<li>
            <button
              type="button"
              class="step"
              aria-current=${this.at === date ? 'step' : 'false'}
              @click=${() => this.dispatchEvent(new CustomEvent('pk-step', { detail: date }))}
            >
              <span>${text}</span><small>${dateTime(date)}</small>
            </button>
          </li>`,
        )}
      </ol>`;
  }

  private table() {
    return html`<div class="scroll" tabindex="0" role="region" aria-label="Claims table">
      <table>
        <thead>
          <tr>
            <th>Type</th>
            <th>Attribute</th>
            <th>Value</th>
            <th>Date</th>
          </tr>
        </thead>
        <tbody>
          ${this.claims.map(
            (claim) => html`<tr>
              <td>${claim.type}</td>
              <td>${claim.attr}</td>
              <td class="value">${claim.value}</td>
              <td>${claim.date}</td>
            </tr>`,
          )}
        </tbody>
      </table>
    </div>`;
  }

  private panel() {
    if (this.tab === 'History') return this.history();
    if (this.tab === 'Claims') return this.table();
    return html`<pk-blobs .client=${this.client} .record=${this.record} .content=${this.content}></pk-blobs>`;
  }

  render() {
    return html`<div role="tablist" @keydown=${this.arrows}>
        ${TABS.map(
          (tab) => html`<button
            type="button"
            role="tab"
            id=${tab}
            aria-selected=${tab === this.tab}
            aria-controls=${tab === this.tab ? 'panel' : nothing}
            tabindex=${tab === this.tab ? 0 : -1}
            @click=${() => (this.tab = tab)}
          >
            ${tab}
          </button>`,
        )}
      </div>
      <div id="panel" role="tabpanel" aria-labelledby=${this.tab}>${this.panel()}</div>`;
  }

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      background: var(--pk-surface);
      border-radius: 8px;
      box-shadow: 0 1px 3px rgb(0 0 0 / 15%);
      padding: 0 16px 12px;
    }
    [role='tablist'] {
      display: flex;
      border-bottom: 1px solid #ddd;
    }
    button {
      min-height: 44px;
      border: 0;
      background: none;
      color: var(--pk-text);
      font: inherit;
      cursor: pointer;
    }
    [role='tab'] {
      padding: 0 16px;
      border-bottom: 3px solid transparent;
    }
    [role='tab'][aria-selected='true'] {
      border-bottom-color: var(--pk-accent);
      font-weight: 700;
    }
    ol {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .step {
      display: flex;
      flex-direction: column;
      justify-content: center;
      width: 100%;
      padding: 6px 8px;
      border-radius: 6px;
      text-align: left;
      overflow-wrap: anywhere;
    }
    .step[aria-current='step'] {
      background: var(--pk-select);
    }
    small,
    .hint {
      color: #666;
      font-size: 12px;
    }
    .scroll {
      max-height: 60vh;
      overflow: auto;
      margin-top: 8px;
    }
    table {
      border-collapse: collapse;
      font-size: 12px;
      white-space: nowrap;
    }
    th,
    td {
      padding: 4px 8px;
      border-bottom: 1px solid #eee;
      text-align: left;
      vertical-align: top;
    }
    td.value {
      min-width: 200px;
      max-width: 320px;
      white-space: normal;
      overflow-wrap: anywhere;
    }
  `;
}

customElements.define('pk-record-tabs', RecordTabs);
