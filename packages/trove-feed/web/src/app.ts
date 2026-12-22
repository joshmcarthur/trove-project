import './views/feed';

import { LitElement, css, html } from 'lit';

import { PerkeepClient, PerkeepError } from './perkeep/client';

class App extends LitElement {
  static properties = { client: { state: true }, error: { state: true } };

  declare private client?: PerkeepClient;
  declare private error?: unknown;

  connectedCallback() {
    super.connectedCallback();
    void this.discover();
  }

  private async discover() {
    this.error = undefined;
    try {
      this.client = await PerkeepClient.discover();
    } catch (error) {
      this.error = error;
    }
  }

  static styles = css`
    header {
      display: flex;
      align-items: center;
      gap: 12px;
      min-height: 52px;
      padding: 0 16px;
      background: var(--pk-header-bg);
      color: var(--pk-header-text);
      font-weight: 700;
    }
    /* Frame 4 of Perkeep's 6 x 2 mascot sprite, the one its header rests on. */
    .keepy {
      width: 35px;
      height: 32px;
      background: url('/ui/keepy/keepy-dancing.png') -105px 0 / 210px 64px;
    }
    main {
      max-width: 640px;
      margin: 0 auto;
      padding: 24px 16px;
    }
    a,
    button {
      display: inline-flex;
      align-items: center;
      min-height: 44px;
      margin-right: 12px;
      font: inherit;
    }
  `;

  private content() {
    if (this.client) return html`<pk-feed .client=${this.client}></pk-feed>`;
    if (!this.error) return html`<p role="status">Loading…</p>`;
    const signIn = this.error instanceof PerkeepError && this.error.status === 401;
    return html`<div role="alert">
      <p>${signIn ? 'Sign in to Perkeep to see your feed.' : 'Could not reach Perkeep.'}</p>
      ${signIn ? html`<a href="/ui/">Sign in</a>` : ''}
      <button @click=${() => this.discover()}>Try again</button>
    </div>`;
  }

  render() {
    return html`
      <header><span class="keepy"></span>Perkeep</header>
      <main>${this.content()}</main>
    `;
  }
}

customElements.define('pk-app', App);
