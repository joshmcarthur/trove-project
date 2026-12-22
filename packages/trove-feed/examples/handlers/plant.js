// An example handler element: every day a plant was watered. See HANDLERS.md.

// The content security policy blocks <style> and style attributes.
const styles = new CSSStyleSheet();
styles.replaceSync(`
  :host { display: block; font-family: var(--pk-font); color: var(--pk-text); }
  h2, h3 { margin: 0 0 0.5rem; }
  h3 { color: var(--pk-accent); font-size: 1rem; }
  ul { margin: 0; padding: 0; list-style: none; }
  li { padding: 0.25rem 0.5rem; background: var(--pk-surface); }
  li + li { margin-top: 2px; }
`);

function element(tag, text) {
  const made = document.createElement(tag);
  // Attributes are untrusted, so they are only ever text.
  made.textContent = text;
  return made;
}

class PlantDetail extends HTMLElement {
  #item;
  // The app keeps its own card when this rejects.
  updateComplete = Promise.resolve();

  constructor() {
    super();
    this.attachShadow({ mode: 'open' }).adoptedStyleSheets = [styles];
  }

  set item(item) {
    this.#item = item;
    if (this.isConnected) this.#refresh();
  }

  get item() {
    return this.#item;
  }

  connectedCallback() {
    this.#refresh();
  }

  #refresh() {
    this.updateComplete = this.#render(this.#item);
  }

  async #render(item) {
    const claims = await this.api.claims(item.ref);
    // A newer item has its own render.
    if (item !== this.#item) return;
    const days = new Set(
      claims.filter((claim) => claim.attr === 'lastWatered' && claim.value).map((claim) => claim.value),
    );
    const list = document.createElement('ul');
    list.append(...[...days].sort().reverse().map((day) => element('li', day)));
    this.shadowRoot.replaceChildren(
      element('h2', item.title ?? 'Plant'),
      element('h3', 'Waterings'),
      days.size ? list : element('p', 'No watering recorded yet.'),
    );
  }
}

customElements.define('example-plant-detail', PlantDetail);
