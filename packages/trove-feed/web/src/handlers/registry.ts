import type { Action, Field, Item, Manifest, Match } from './contract';

/** A manifest and where it came from. */
export interface Handler {
  manifest: Manifest;
  /** Lower ranks win. The owner folder is 0, packages follow. */
  rank: number;
  /** The manifest's file name. It breaks ties inside one source. */
  file: string;
  builtin?: boolean;
  /** The URL of the handler's folder, ending in `/`. */
  base?: string;
}

export interface Read {
  /** Absent when the manifest is refused. */
  manifest?: Manifest;
  warnings: string[];
}

class Refused extends Error {}

type Json = Record<string, unknown>;

function object(value: unknown, what: string): Json {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Refused(`${what} is not an object`);
  }
  return value as Json;
}

function text(value: unknown, what: string): string {
  if (typeof value !== 'string' || !value) throw new Refused(`${what} is not a non-empty string`);
  return value;
}

function list(value: unknown, what: string): unknown[] {
  if (!Array.isArray(value)) throw new Refused(`${what} is not a list`);
  return value;
}

/** The named keys that are present, each a non-empty string. */
function strings<K extends string>(from: Json, keys: readonly K[], what: string) {
  const found: Partial<Record<K, string>> = {};
  for (const key of keys) {
    if (from[key] !== undefined) found[key] = text(from[key], `${what}.${key}`);
  }
  return found;
}

function warnUnknown(from: Json, known: string[], what: string, warnings: string[]): void {
  for (const key of Object.keys(from)) {
    if (!known.includes(key)) warnings.push(`${what}: unknown key ${key}`);
  }
}

function readMatch(value: unknown): Match {
  const match = object(value, 'match');
  const [key, ...more] = Object.keys(match);
  if (more.length || (key !== 'camliNodeType' && key !== 'mime' && key !== 'attr')) {
    throw new Refused('match needs exactly one of camliNodeType, mime, attr');
  }
  const wanted = text(match[key], `match.${key}`);
  if (key === 'mime') return { mime: wanted.toLowerCase() };
  return key === 'attr' ? { attr: wanted } : { camliNodeType: wanted };
}

const VARIABLES = ['$today', '$now'];

function readAction(value: unknown, warnings: string[]): Action {
  const action = object(value, 'action');
  if ('add' in action || 'remove' in action) throw new Refused('add and remove are reserved');
  warnUnknown(action, ['label', 'set'], 'action', warnings);
  const entries = Object.entries(object(action.set, 'action.set'));
  if (!entries.length) throw new Refused('action.set is empty');
  for (const [attr, wanted] of entries) {
    if (attr === 'tag' || attr.startsWith('camli') || attr.startsWith('trove-')) {
      throw new Refused(`an action may not set ${attr}`);
    }
    const string = text(wanted, `action.set.${attr}`);
    if (string.startsWith('$') && !VARIABLES.includes(string)) {
      throw new Refused(`unknown variable ${string}`);
    }
  }
  return { label: text(action.label, 'action.label'), set: Object.fromEntries(entries) as Action['set'] };
}

/** Code must come from the handler's folder, so never from a blob or another origin. */
function readModule(value: unknown): string {
  const path = text(value, 'module');
  // The URL parser drops some spaces and control characters, so none may pass.
  if (/[\x00-\x20\\%?#:]/.test(path) || path.startsWith('/') || path.includes('..') || !path.endsWith('.js')) {
    throw new Refused(`module ${path} is not a relative .js path inside the handler folder`);
  }
  return path;
}

function readTags(value: unknown, builtin: boolean, warnings: string[]): Manifest['elements'] {
  const elements = object(value, 'elements');
  warnUnknown(elements, ['card', 'detail'], 'elements', warnings);
  const tags = strings(elements, ['card', 'detail'], 'elements');
  for (const tag of Object.values(tags)) {
    if (!/^[a-z][a-z0-9._]*-[a-z0-9._-]*$/.test(tag) || (!builtin && tag.startsWith('pk-'))) {
      throw new Refused(`bad element tag ${tag}`);
    }
  }
  return tags;
}

export function readManifest(raw: unknown, { builtin = false } = {}): Read {
  const warnings: string[] = [];
  try {
    const from = object(raw, 'manifest');
    if (from.api !== 1) throw new Refused(`api ${String(from.api)} is not supported`);
    const known = ['api', 'id', 'match', 'card', 'tile', 'actions', 'module', 'elements'];
    warnUnknown(from, known, 'manifest', warnings);
    const manifest: Manifest = { api: 1, id: text(from.id, 'id'), match: readMatch(from.match) };
    if (from.card !== undefined) {
      const card = object(from.card, 'card');
      warnUnknown(card, ['title', 'fields'], 'card', warnings);
      manifest.card = strings(card, ['title'], 'card');
      if (card.fields !== undefined) {
        manifest.card.fields = list(card.fields, 'card.fields').map((value): Field => {
          const field = object(value, 'field');
          warnUnknown(field, ['attr', 'label', 'as'], 'field', warnings);
          return { attr: text(field.attr, 'field.attr'), ...strings(field, ['label', 'as'], 'field') };
        });
      }
    }
    if (from.tile !== undefined) {
      const tile = object(from.tile, 'tile');
      warnUnknown(tile, ['title', 'badge'], 'tile', warnings);
      manifest.tile = strings(tile, ['title', 'badge'], 'tile');
    }
    if (from.actions !== undefined) {
      manifest.actions = list(from.actions, 'actions').map((action) => readAction(action, warnings));
    }
    if (from.module !== undefined) manifest.module = readModule(from.module);
    if (from.elements !== undefined) manifest.elements = readTags(from.elements, builtin, warnings);
    return { manifest, warnings };
  } catch (error) {
    if (!(error instanceof Refused)) throw error;
    return { warnings: [...warnings, error.message] };
  }
}

/** The mime type a handler matches, lower-case and without parameters. */
export function mimeOf(item: Item): string | undefined {
  const mime = item.file?.mime?.split(';')[0]?.trim().toLowerCase();
  if (mime) return mime;
  return item.file?.name && /\.(txt|md)$/i.test(item.file.name) ? 'text/plain' : undefined;
}

function matches(match: Match, item: Item): boolean {
  if ('camliNodeType' in match) return item.type === match.camliNodeType;
  if ('attr' in match) return (item.attrs[match.attr]?.length ?? 0) > 0;
  const mime = mimeOf(item);
  if (!mime) return false;
  return match.mime.endsWith('/*') ? mime.startsWith(match.mime.slice(0, -1)) : mime === match.mime;
}

function specificity({ match }: Manifest): number {
  if ('camliNodeType' in match) return 0;
  if ('attr' in match) return 2;
  return match.mime.endsWith('/*') ? 3 : 1;
}

/** Built-ins keep their listed order. Sorting is stable. */
function order(a: Handler, b: Handler): number {
  const nodeType = (handler: Handler) => (specificity(handler.manifest) === 0 ? 0 : 1);
  const first = nodeType(a) - nodeType(b) || a.rank - b.rank;
  if (first || (a.builtin && b.builtin)) return first;
  return specificity(a.manifest) - specificity(b.manifest) || a.file.localeCompare(b.file);
}

export class Registry {
  private readonly handlers: Handler[] = [];

  /** Of two handlers with one id, or one element tag, the lower rank wins. */
  constructor(handlers: readonly Handler[]) {
    const ids = new Set<string>();
    const tags = new Set<string>();
    const bySource = [...handlers].sort(
      (a, b) => a.rank - b.rank || (a.builtin ? 0 : a.file.localeCompare(b.file)),
    );
    for (const handler of bySource) {
      const { id, elements } = handler.manifest;
      const own = [...new Set(Object.values(elements ?? {}))];
      if (ids.has(id) || own.some((tag) => tags.has(tag))) continue;
      ids.add(id);
      own.forEach((tag) => tags.add(tag));
      this.handlers.push(handler);
    }
    this.handlers.sort(order);
  }

  /** Nothing means the generic card. */
  pick(item: Item): Handler | undefined {
    return this.handlers.find((handler) => matches(handler.manifest.match, item));
  }
}
