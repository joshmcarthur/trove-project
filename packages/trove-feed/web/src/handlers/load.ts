/** The registry: the built-ins and the external handlers the server lists. */
import { builtins } from './builtin';
import { type Handler, Registry, readManifest } from './registry';

// A source, then any folders inside it. No part starts with a dot.
const BASE = /^handlers\/([A-Za-z0-9_-][A-Za-z0-9._-]*)\/([A-Za-z0-9_-][A-Za-z0-9._-]*\/)*$/;

/**
 * The handlers of `handlers.json`, found at `page`. A bad entry is left out and
 * never takes another with it.
 */
export function readIndex(body: unknown, page: string): Handler[] {
  const entries = (body as { handlers?: unknown } | null)?.handlers;
  if (!Array.isArray(entries)) return [];
  const ranks = new Map([['owner', 0]]);
  const found: Handler[] = [];
  for (const entry of entries) {
    try {
      const { source, base, file, manifest: raw } = entry as Record<string, unknown>;
      if (typeof base !== 'string' || BASE.exec(base)?.[1] !== source || typeof file !== 'string') {
        console.warn(`handler ${String(base)}: not a handler folder`);
        continue;
      }
      const { manifest, warnings } = readManifest(raw);
      for (const warning of warnings) console.warn(`handler ${base}${file}: ${warning}`);
      if (!manifest) continue;
      const folder = new URL(base, page);
      if (manifest.module) {
        const module = new URL(manifest.module, folder);
        if (module.origin !== new URL(page).origin || !module.href.startsWith(folder.href)) {
          console.warn(`handler ${base}${file}: the module is outside its folder`);
          continue;
        }
      }
      const rank = ranks.get(source as string) ?? ranks.size;
      ranks.set(source as string, rank);
      found.push({ manifest, rank, file, base: folder.href });
    } catch (error) {
      console.warn('a handler was left out', error);
    }
  }
  return found;
}

/** Never rejects. Without the list, the feed has its built-ins. */
export async function loadRegistry(
  page: string,
  fetch: typeof globalThis.fetch = globalThis.fetch.bind(globalThis),
): Promise<Registry> {
  let external: Handler[] = [];
  try {
    // The feed waits for this, so a request that hangs must end.
    const response = await fetch(new URL('handlers.json', page), { signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`);
    external = readIndex(await response.json(), page);
  } catch (error) {
    console.warn('could not load the handlers', error);
  }
  return new Registry([...builtins, ...external]);
}
