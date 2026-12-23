import { defineConfig } from 'astro/config';
import sitemap from '@astrojs/sitemap';
import tailwindcss from '@tailwindcss/vite';
import redirects from './src/data/redirects.json' with { type: 'json' };

// redirect-stubs (geconsolideerde /auto/... URL's) mogen niet in de sitemap
const redirectPaths = new Set(Object.keys(redirects).map((k) => k.replace(/\/$/, '')));

export default defineConfig({
  site: 'https://ev-wegenbelasting.nl',
  output: 'static',
  trailingSlash: 'always',
  build: {
    format: 'directory'
  },
  integrations: [
    sitemap({
      filter: (page) =>
        !page.includes('/privacy/') &&
        !page.includes('/404') &&
        !redirectPaths.has(new URL(page).pathname.replace(/\/$/, ''))
    })
  ],
  vite: {
    plugins: [tailwindcss()]
  }
});
