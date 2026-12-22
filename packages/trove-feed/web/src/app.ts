import './views/detail';
import './views/feed';

import { LitElement, css, html, nothing } from 'lit';

import type { Item, PkOpenDetail } from './handlers/contract';
import { isBlobRef, parseRoute, printRoute, type Route } from './model/route';
import { PerkeepClient, PerkeepError } from './perkeep/client';

/** The focused element, through shadow roots. */
function focused(): HTMLElement | undefined {
  let element = document.activeElement;
  while (element?.shadowRoot?.activeElement) element = element.shadowRoot.activeElement;
  return element instanceof HTMLElement ? element : undefined;
}

class App extends LitElement {
  static properties = {
    client: { state: true },
    error: { state: true },
    route: { state: true },
    photos: { state: true },
  };

  declare private client?: PerkeepClient;
  declare private error?: unknown;
  declare private route: Route;
  declare private photos: Item[];

  // Where the feed was when a record was opened.
  private feedScroll = 0;
  private opener?: HTMLElement;

  constructor() {
    super();
    this.route = parseRoute(location.hash);
    this.photos = [];
  }

  connectedCallback() {
    super.connectedCallback();
    // The browser cannot restore the scroll of a feed that is still hidden.
    history.scrollRestoration = 'manual';
    window.addEventListener('hashchange', this.navigate);
    void this.discover();
  }

  disconnectedCallback() {
    window.removeEventListener('hashchange', this.navigate);
    super.disconnectedCallback();
  }

  private readonly navigate = async () => {
    const route = parseRoute(location.hash);
    if (this.route.view === 'feed' && route.view !== 'feed') {
      this.feedScroll = window.scrollY;
      this.opener = focused();
    }
    this.route = route;
    await this.updateComplete;
    if (route.view !== 'feed') return window.scrollTo(0, 0);
    window.scrollTo(0, this.feedScroll);
    if (this.opener?.isConnected) this.opener.focus({ preventScroll: true });
  };

  private open({ detail }: CustomEvent<PkOpenDetail>) {
    if (isBlobRef(detail.ref)) location.hash = printRoute({ view: 'item', ref: detail.ref });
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
    header a {
      margin: 0 0 0 auto;
      color: inherit;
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
    main.wide {
      max-width: 1100px;
    }
    [hidden] {
      display: none;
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
    const { client, route } = this;
    if (client) {
      // The feed stays when a record is open, so Back needs no new fetch.
      return html`<div ?hidden=${route.view !== 'feed'}>
          <pk-feed
            .client=${client}
            @pk-photos=${(event: CustomEvent<Item[]>) => (this.photos = event.detail)}
          ></pk-feed>
        </div>
        ${route.view === 'item'
          ? html`<pk-detail .client=${client} .record=${route.ref} .photos=${this.photos}></pk-detail>`
          : nothing}
        ${route.view === 'bad'
          ? html`<p role="alert">This address does not name a record. <a href="#/">Back to feed</a></p>`
          : nothing}`;
    }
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
      <header>
        <span class="keepy"></span>Perkeep
        ${this.route.view === 'feed' ? nothing : html`<a href="#/">Back to feed</a>`}
      </header>
      <main class=${this.route.view === 'item' ? 'wide' : ''} @pk-open=${this.open}>${this.content()}</main>
    `;
  }
}

customElements.define('pk-app', App);
