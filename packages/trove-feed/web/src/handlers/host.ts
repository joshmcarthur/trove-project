import './declared';
import './elements';
import '../views/actions';

import type { Actions } from '../views/actions';
import type { AppApi, Context, HandlerApi, HandlerElement, Item } from './contract';
import type { Handler } from './registry';

/**
 * `<pk-handler>` shows one item. It shows the declared or generic card at once,
 * and swaps in the handler's element only when that element renders. Under a
 * card it draws the handler's actions.
 */
class Host extends HTMLElement {
  private props: { handler?: Handler; item?: Item; api?: AppApi; context: Context } = { context: 'card' };
  private card?: HandlerElement;
  private element?: HandlerElement;
  private actions?: Actions;
  private queued = false;

  set handler(handler: Handler | undefined) {
    this.change('handler', handler);
  }

  set item(item: Item) {
    this.change('item', item);
  }

  set api(api: AppApi) {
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

  /** The api for this record's elements. They can write to no other record with it. */
  private bind({ write, edit: _, batch: __, ...api }: AppApi, ref: string): HandlerApi {
    return {
      ...api,
      async set(set) {
        if (api.readOnly) throw new Error('A past view cannot be changed.');
        await write(ref, set);
        // Lit passes the new item down in microtasks. This runs after them.
        await new Promise((resolve) => setTimeout(resolve));
      },
    };
  }

  private draw(): void {
    const { item, api, context, handler } = this.props;
    if (!item || !api) return;
    if (this.card) {
      this.card.item = item;
      if (this.actions) this.actions.item = item;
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
    const bound = this.bind(api, item.ref);
    Object.assign(card, { api: bound, context, item, manifest: handler?.manifest });
    this.card = card;
    this.element = undefined;
    this.replaceChildren(card);
    // The detail view draws its own, under the preview.
    this.actions = undefined;
    if (context === 'card' && handler?.manifest.actions) {
      this.actions = document.createElement('pk-actions') as Actions;
      this.actions.className = 'under';
      Object.assign(this.actions, { api, item, manifest: handler.manifest });
      this.append(this.actions);
    }
    if (handler?.manifest.elements?.[context]) {
      this.upgrade(card, handler, bound).catch((error) => this.fail(error));
    }
  }

  private async upgrade(card: HandlerElement, handler: Handler, api: HandlerApi): Promise<void> {
    const { module, elements } = handler.manifest;
    if (module) await import(/* @vite-ignore */ new URL(module, new URL(handler.base!, location.href)).href);
    const { item, context } = this.props;
    const Element = customElements.get(elements![context]!);
    if (this.card !== card || !Element) return;
    const element = new Element() as HandlerElement;
    element.api = api;
    element.context = context;
    element.item = item!;
    element.style.display = 'none';
    // A throw in connectedCallback does not reach append: it is only reported.
    let thrown: unknown;
    const report = (event: ErrorEvent) => (thrown = event.error ?? event.message);
    window.addEventListener('error', report);
    this.element = element;
    card.after(element);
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
    if (this.card && !this.card.isConnected) this.prepend(this.card);
  }
}

customElements.define('pk-handler', Host);
