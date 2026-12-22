import './declared';
import './elements';

import type { Context, HandlerApi, HandlerElement, Item } from './contract';
import type { Handler } from './registry';

/**
 * `<pk-handler>` shows one item. It shows the declared or generic card at once,
 * and swaps in the handler's element only when that element renders.
 */
class Host extends HTMLElement {
  private props: { handler?: Handler; item?: Item; api?: HandlerApi; context: Context } = { context: 'card' };
  private card?: HandlerElement;
  private element?: HandlerElement;
  private queued = false;

  set handler(handler: Handler | undefined) {
    this.change('handler', handler);
  }

  set item(item: Item) {
    this.change('item', item);
  }

  set api(api: HandlerApi) {
    this.change('api', api);
  }

  set context(context: Context) {
    this.change('context', context);
  }

  private change<K extends keyof Host['props']>(key: K, value: Host['props'][K]): void {
    if (this.props[key] === value) return;
    // A new item of the same record updates the elements in place.
    const rebuild = key !== 'item' || this.props.item?.ref !== (value as Item).ref;
    this.props[key] = value;
    if (rebuild) this.card = undefined;
    if (this.queued) return;
    this.queued = true;
    queueMicrotask(() => {
      this.queued = false;
      this.draw();
    });
  }

  private draw(): void {
    const { item, api, context, handler } = this.props;
    if (!item || !api) return;
    if (this.card) {
      this.card.item = item;
      if (!this.element) return;
      try {
        this.element.item = item;
        this.element.updateComplete?.catch((error) => this.fail(error));
      } catch (error) {
        this.fail(error);
      }
      return;
    }
    const card = document.createElement('pk-declared') as HandlerElement;
    Object.assign(card, { api, context, item, manifest: handler?.manifest });
    this.card = card;
    this.element = undefined;
    this.replaceChildren(card);
    if (handler?.manifest.elements?.[context]) {
      this.upgrade(card, handler).catch((error) => this.fail(error));
    }
  }

  private async upgrade(card: HandlerElement, handler: Handler): Promise<void> {
    const { module, elements } = handler.manifest;
    if (module) await import(/* @vite-ignore */ new URL(module, new URL(handler.base!, location.href)).href);
    const { item, api, context } = this.props;
    const Element = customElements.get(elements![context]!);
    if (this.card !== card || !Element) return;
    const element = new Element() as HandlerElement;
    element.api = api!;
    element.context = context;
    element.item = item!;
    element.style.display = 'none';
    // A throw in connectedCallback does not reach append: it is only reported.
    let thrown: unknown;
    const report = (event: ErrorEvent) => (thrown = event.error ?? event.message);
    window.addEventListener('error', report);
    this.element = element;
    this.append(element);
    window.removeEventListener('error', report);
    if (thrown !== undefined) throw thrown;
    await element.updateComplete;
    if (this.element !== element) return;
    element.style.display = '';
    card.remove();
  }

  private fail(error: unknown): void {
    console.warn(`handler ${this.props.handler?.manifest.id} failed`, error);
    this.element?.remove();
    this.element = undefined;
    if (this.card && !this.card.isConnected) this.append(this.card);
  }
}

customElements.define('pk-handler', Host);
