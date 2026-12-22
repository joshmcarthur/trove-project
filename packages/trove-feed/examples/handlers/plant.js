// An example handler element: every day a plant was watered. See HANDLERS.md.

// The content security policy blocks <style> and style attributes.
const styles = new CSSStyleSheet();
styles.replaceSync(`
  :host { display: block; font-family: var(--pk-font); color: var(--pk-text); }
  h3 { margin: 0 0 0.5rem; color: var(--pk-accent); font-size: 1rem; }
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

// Undo writes the older date back, or removes the first one. So a date that
// goes back cancels the later days. Newest first.
function waterings(claims) {
  const days = new Set();
  for (const { type, attr, value } of claims) {
    if (attr !== 'lastWatered') continue;
    if (type === 'del-attribute') {
      if (value) days.delete(value);
      else days.clear();
      continue;
    }
    if (type === 'set-attribute') {
      for (const day of days) if (day > value) days.delete(day);
    }
    days.add(value);
  }
  return [...days].sort().reverse();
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
    const days = waterings(claims);
    const list = document.createElement('ul');
    list.append(...days.map((day) => element('li', day)));
    this.shadowRoot.replaceChildren(
      element('h3', 'Waterings'),
      days.length ? list : element('p', 'No watering recorded yet.'),
    );
  }
}

customElements.define('example-plant-detail', PlantDetail);
