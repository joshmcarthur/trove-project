/** The handler contract, api 1. HANDLERS.md is its public description. */
import type { Batch, Edit } from '../model/changes';

export type Match = { camliNodeType: string } | { mime: string } | { attr: string };

export interface Field {
  attr: string;
  label?: string;
  /** Any other value shows as text. */
  as?: string;
}

export interface Action {
  label: string;
  set: Record<string, string>;
}

export interface Manifest {
  api: 1;
  id: string;
  match: Match;
  card?: { title?: string; fields?: Field[] };
  tile?: { title?: string; badge?: string };
  actions?: Action[];
  module?: string;
  elements?: { card?: string; detail?: string };
}

export interface ItemFile {
  readonly ref: string;
  readonly name?: string;
  readonly size: number;
  readonly mime?: string;
  readonly width?: number;
  readonly height?: number;
}

export interface Item {
  readonly ref: string;
  readonly type?: string;
  readonly title?: string;
  readonly date?: string;
  readonly attrs: Readonly<Record<string, readonly string[]>>;
  readonly file?: ItemFile;
}

export interface ClaimRecord {
  date: string;
  type: string;
  attr?: string;
  value?: string;
}

/** What any part of the app can read. */
export interface ReadApi {
  readonly readOnly: boolean;
  /** Empty when the item has no image file. */
  thumbnailUrl(item: Item, px: number): string;
  /** Empty when the item has no file. */
  fileUrl(item: Item): string;
  readText(item: Item, options?: { maxBytes?: number }): Promise<{ text: string; truncated: boolean }>;
  plainText(html: string): string;
  lookup(ref: string): Item | undefined;
  /** Oldest first. */
  claims(ref: string): Promise<ClaimRecord[]>;
}

/** What the host gives an element. */
export interface HandlerApi extends ReadApi {
  /**
   * Writes to the element's own item. Resolves once it is saved and `item` is
   * set again. Rejects in a past view, and when any of it was not saved.
   */
  set(set: Record<string, string>): Promise<void>;
}

/** What the app gives its own views. The host does not pass it to a handler. */
export interface AppApi extends ReadApi {
  /** Writes `set`, and says what was saved. Rejects when any of it was not. */
  write(ref: string, set: Record<string, string>): Promise<void>;
  /** The same for an edit, which can change what a handler may not. */
  edit(ref: string, edit: Edit): Promise<void>;
  /** Does one thing with several records. Rejects when it can be tried again. */
  batch(items: readonly Item[], batch: Batch): Promise<void>;
}

export type Context = 'card' | 'detail';

export interface HandlerElement extends HTMLElement {
  api: HandlerApi;
  context: Context;
  item: Item;
  readonly updateComplete?: Promise<unknown>;
}

export interface PkOpenDetail {
  ref: string;
}

declare global {
  interface HTMLElementEventMap {
    'pk-open': CustomEvent<PkOpenDetail>;
  }
}
