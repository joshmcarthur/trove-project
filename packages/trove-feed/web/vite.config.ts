import { defineConfig } from 'vite';

// trove-http serves the build at /trove/feed/ on the Perkeep origin. The dev
// server sends every other path to a throwaway Perkeep, to keep one origin.
export default defineConfig({
  base: '/trove/feed/',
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
