import { LitElement, css, html } from 'lit';

class App extends LitElement {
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
  `;

  render() {
    return html`
      <header><span class="keepy"></span>Perkeep</header>
      <main><p>The feed is not built yet.</p></main>
    `;
  }
}

customElements.define('pk-app', App);
