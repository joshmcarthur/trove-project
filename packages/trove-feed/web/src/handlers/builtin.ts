import type { Manifest, Match } from './contract';
import { type Handler, Registry, readManifest } from './registry';

// The order here is the match order among built-ins.
const BUILTIN: [string, Match][] = [
  ['set', { attr: 'camliMember' }],
  ['post', { attr: 'content' }],
  ['photo', { mime: 'image/*' }],
  ['video', { mime: 'video/*' }],
  ['audio', { mime: 'audio/*' }],
  ['pdf', { mime: 'application/pdf' }],
  ['link', { attr: 'url' }],
  ['note', { mime: 'text/plain' }],
];

export const builtins: Handler[] = BUILTIN.map(([id, match]) => {
  const raw: Manifest = { api: 1, id, match, elements: { card: `pk-${id}` } };
  const { manifest, warnings } = readManifest(raw, { builtin: true });
  if (!manifest) throw new Error(warnings.join('; '));
  return { manifest, rank: Number.MAX_SAFE_INTEGER, file: id, builtin: true };
});

export const registry = new Registry(builtins);
