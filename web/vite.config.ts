import { defineConfig } from 'vite';

// Caddy serves the build at /feed/ on the Perkeep origin.
export default defineConfig({
  base: '/feed/',
});
