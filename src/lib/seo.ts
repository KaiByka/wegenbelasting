/** JSON-LD helpers (schema.org) */
import tariffs from '../data/mrb-tariffs.json';

/**
 * Lengte zoals de string in HTML terechtkomt (Astro escapt &, ", <, >, ' in attributen
 * en tekst). De SEO-audit meet de geërenderde HTML, dus tel escapes mee.
 */
export function escLen(s: string): number {
  return s
    .replace(/&/g, '&#38;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/'/g, '&#39;').length;
}

export function websiteJsonLd() {
  return {
    '@context': 'https://schema.org',
    '@type': 'WebSite',
    name: 'ev-wegenbelasting.nl',
    url: 'https://ev-wegenbelasting.nl/',
    description:
      'Bereken de wegenbelasting (MRB) van je elektrische auto in Nederland voor 2026–2030, per provincie, op kenteken of per model.',
    inLanguage: 'nl-NL',
    dateModified: tariffs.dataStand,
    publisher: {
      '@type': 'Organization',
      name: 'ev-wegenbelasting.nl',
      url: 'https://ev-wegenbelasting.nl/',
    },
  };
}

export function faqJsonLd(items: Array<{ q: string; a: string }>) {
  return {
    '@context': 'https://schema.org',
    '@type': 'FAQPage',
    mainEntity: items.map((i) => ({
      '@type': 'Question',
      name: i.q,
      acceptedAnswer: { '@type': 'Answer', text: i.a },
    })),
  };
}

export function breadcrumbJsonLd(items: Array<{ name: string; url: string }>) {
  return {
    '@context': 'https://schema.org',
    '@type': 'BreadcrumbList',
    itemListElement: items.map((i, idx) => ({
      '@type': 'ListItem',
      position: idx + 1,
      name: i.name,
      item: i.url,
    })),
  };
}

export function howToJsonLd(name: string, description: string, steps: string[]) {
  return {
    '@context': 'https://schema.org',
    '@type': 'HowTo',
    name,
    description,
    step: steps.map((s, i) => ({
      '@type': 'HowToStep',
      position: i + 1,
      text: s,
    })),
  };
}
