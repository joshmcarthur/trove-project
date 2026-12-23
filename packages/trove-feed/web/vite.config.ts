import { readFile, readdir, realpath, stat } from 'node:fs/promises';
import { extname, join, relative, sep } from 'node:path';

import { type Plugin, defineConfig } from 'vite';

// The rules of trove_feed/handlers.py, for the owner folder only.
const TYPES: Record<string, string> = {
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.woff2': 'font/woff2',
};
const NAME = /^[A-Za-z0-9_-][A-Za-z0-9._-]*$/;
const MAX_BYTES = 2 * 1024 * 1024;

const allowed = (path: string) => Object.hasOwn(TYPES, extname(path)) && path.split('/').every((part) => NAME.test(part));

/** A file of the folder that may be served, or nothing. A link may not leave it. */
async function served(folder: string, path: string): Promise<Buffer | undefined> {
  if (!allowed(path)) return undefined;
  try {
    const target = await realpath(join(folder, path));
    const inside = relative(await realpath(folder), target).split(sep).join('/');
    const info = await stat(target);
    return allowed(inside) && info.isFile() && info.size <= MAX_BYTES ? await readFile(target) : undefined;
  } catch {
    return undefined;
  }
}

async function index(folder: string): Promise<string> {
  const handlers: object[] = [];
  const paths = await readdir(folder, { recursive: true }).catch(() => []);
  for (const path of paths.map((found) => found.split(sep).join('/')).sort()) {
    const body = path.endsWith('.json') ? await served(folder, path) : undefined;
    if (!body) continue;
    try {
      const manifest = JSON.parse(body.toString()) as unknown;
      if (typeof manifest !== 'object' || !manifest || !('api' in manifest)) continue;
      const at = path.lastIndexOf('/') + 1;
      handlers.push({ source: 'owner', base: `handlers/owner/${path.slice(0, at)}`, file: path.slice(at), manifest });
    } catch {
      console.warn(`handlers: ${path} is not JSON`);
    }
  }
  return JSON.stringify({ handlers });
}

/** Serves TROVE_FEED_HANDLERS as trove-feed does. Files are read on each request. */
function ownerHandlers(folder = process.env.TROVE_FEED_HANDLERS): Plugin {
  return {
    name: 'trove-feed-handlers',
    configureServer(server) {
      server.middlewares.use(async (request, response, next) => {
        const path = (request.url ?? '').split('?')[0]!;
        const match = /^\/trove\/feed\/(handlers\.json|handlers\/.*)$/.exec(path);
        if (!match) return next();
        const wanted = match[1]!;
        let body: Buffer | string | undefined;
        if (wanted === 'handlers.json') body = folder ? await index(folder) : '{"handlers":[]}';
        else if (folder && wanted.startsWith('handlers/owner/')) {
          body = await served(folder, wanted.slice('handlers/owner/'.length));
        }
        response.statusCode = body === undefined ? 404 : 200;
        response.setHeader('X-Content-Type-Options', 'nosniff');
        response.setHeader('Cache-Control', 'no-cache');
        if (body !== undefined) response.setHeader('Content-Type', TYPES[extname(wanted)]!);
        response.end(body);
      });
    },
  };
}

// trove-http serves the build at /trove/feed/ on the Perkeep origin. The dev
// server sends every other path to a throwaway Perkeep, to keep one origin.
export default defineConfig({
  base: '/trove/feed/',
  plugins: [ownerHandlers()],
  build: { outDir: '../src/trove_feed/static', emptyOutDir: true },
  server: {
    proxy: {
      '^(?!/trove/feed/)': {
        target: process.env.PERKEEP_ORIGIN ?? 'http://127.0.0.1:3199',
        ws: true,
      },
    },
  },
});
