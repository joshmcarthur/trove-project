// An example handler element: every day a plant was watered, and a button that
// writes. See HANDLERS.md.

// The content security policy blocks <style> and style attributes.
const styles = new CSSStyleSheet();
styles.replaceSync(`
  :host { display: block; font-family: var(--pk-font); color: var(--pk-text); }
  h3 { margin: 0 0 0.5rem; color: var(--pk-accent); font-size: 1rem; }
  ul { margin: 0; padding: 0; list-style: none; }
  li { padding: 0.25rem 0.5rem; background: var(--pk-surface); }
  li + li { margin-top: 2px; }
  button { min-height: 44px; margin-top: 0.75rem; padding: 0 1rem; font: inherit; }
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
  // These stay in place when the item changes, so the button keeps its focus.
  #waterings = document.createElement('div');
  #repot = element('button', 'Repotted today');
  #status = document.createElement('p');
  // The app keeps its own card when this rejects.
  updateComplete = Promise.resolve();

  constructor() {
    super();
    this.attachShadow({ mode: 'open' }).adoptedStyleSheets = [styles];
    this.#repot.type = 'button';
    this.#repot.addEventListener('click', () => this.#repotted());
    this.#status.setAttribute('role', 'status');
    this.shadowRoot.append(this.#waterings, this.#repot, this.#status);
  }

  set item(item) {
    this.#item = item;
    if (this.isConnected) this.#refresh();
  }

  get item() {
    return this.#item;
  }

  connectedCallback() {
    this.#repot.hidden = this.api.readOnly;
    this.#refresh();
  }

  // The app says what was saved, with Undo. This shows only what it is waiting for.
  async #repotted() {
    this.#status.textContent = 'Saving…';
    try {
      await this.api.set({ repotted: '$today' });
      this.#status.textContent = '';
    } catch (error) {
      this.#status.textContent = `Could not save: ${error.message}`;
    }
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
    this.#waterings.replaceChildren(
      element('h3', 'Waterings'),
      days.length ? list : element('p', 'No watering recorded yet.'),
    );
  }
}

customElements.define('example-plant-detail', PlantDetail);
