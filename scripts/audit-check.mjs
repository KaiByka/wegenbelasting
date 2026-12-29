#!/usr/bin/env node
/**
 * Automatski audit nakon `npm run build`.
 * Ispisuje PASS/FAIL po provjeri; exit code 1 ako išta padne.
 */
import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs';
import { join, relative } from 'node:path';
import ts from 'typescript';

const ROOT = new URL('..', import.meta.url).pathname;
const DIST = join(ROOT, 'dist');

let pass = 0;
let fail = 0;
const failures = [];
function check(name, ok, detail = '') {
  if (ok) {
    pass++;
    console.log(`PASS  ${name}${detail ? ' — ' + detail : ''}`);
  } else {
    fail++;
    failures.push(name);
    console.log(`FAIL  ${name}${detail ? ' — ' + detail : ''}`);
  }
}

// ---------------------------------------------------------------------------
// 0. Učitaj stvarni TS kalkulator (transpile + JSON import) da testiramo stvarni kod
// ---------------------------------------------------------------------------
function loadCalculator() {
  const src = readFileSync(join(ROOT, 'src/lib/mrb-calculator.ts'), 'utf8');
  const js = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const tariffs = JSON.parse(readFileSync(join(ROOT, 'src/data/mrb-tariffs.json'), 'utf8'));
  const mod = { exports: {} };
  const fn = new Function('module', 'exports', 'require', js);
  fn(mod, mod.exports, (p) => {
    if (p.endsWith('mrb-tariffs.json')) return { __esModule: true, default: tariffs };
    return require(p);
  });
  return mod.exports;
}

// ---------------------------------------------------------------------------
// 1. Integritet JSON baza
// ---------------------------------------------------------------------------
const models = JSON.parse(readFileSync(join(ROOT, 'src/data/ev-models.json'), 'utf8'));
const comparisons = JSON.parse(readFileSync(join(ROOT, 'src/data/comparisons.json'), 'utf8'));
const tariffs = JSON.parse(readFileSync(join(ROOT, 'src/data/mrb-tariffs.json'), 'utf8'));

// null je dozvoljen samo u neobaveznim poljima potrošnje (PHEV nema kWh, EV nema L)
// + Wave 3: trekgewicht (null = RDW rapporteert niets) en verbruik-velden in comparisons (EV-vs-EV)
const OPTIONAL_NULL = new Set(['kwhPer100km', 'lPer100km', 'deeltjesMgKm', 'geremdKg', 'ongeremdKg', 'verbruikKwhPer100km', 'verbruikLPer100km']);
function noBadNumbers(obj, path = '') {
  if (typeof obj === 'number') return Number.isFinite(obj) && obj >= 0 ? null : path;
  if (Array.isArray(obj)) {
    for (let i = 0; i < obj.length; i++) {
      const r = noBadNumbers(obj[i], `${path}[${i}]`);
      if (r) return r;
    }
    return null;
  }
  if (obj && typeof obj === 'object') {
    for (const [k, v] of Object.entries(obj)) {
      if ((v === null || v === undefined) && !OPTIONAL_NULL.has(k)) return `${path}.${k} (null)`;
      const r = noBadNumbers(v, `${path}.${k}`);
      if (r) return r;
    }
  }
  return null;
}

check('JSON ev-models: broj modela u rasponu 250-350', models.length >= 250 && models.length <= 350, `${models.length} modela`);
const badNum = noBadNumbers(models);
check('JSON ev-models: bez NaN/null/negativnih (osim neobavezne potrošnje)', !badNum, badNum ?? '');
check('JSON ev-models: jedinstveni slugovi', new Set(models.map((m) => m.slug)).size === models.length, `${new Set(models.map((m) => m.slug)).size}/${models.length}`);
check('JSON comparisons: >= 50 parova (Wave 3 toeegt 9)', comparisons.length >= 50, `${comparisons.length}`);
{
  const modelSlugs = new Set(models.map((m) => m.slug));
  const bad = comparisons
    .filter(
      (c) =>
        !c.slug ||
        !c.ev.slug ||
        !modelSlugs.has(c.ev.slug) || // elke ev.slug moet een echte modelpagina hebben
        !(c.ev.massaRijklaar > 0) ||
        !(c.conventioneel.massaRijklaar > 0) ||
        !(c.ev.verbruikKwhPer100km > 0) ||
        // EV-vs-EV: conventionele zijde heeft kWh; anders L/100km
        (c.conventioneel.brandstof === 'EV'
          ? !(c.conventioneel.verbruikKwhPer100km > 0)
          : !(c.conventioneel.verbruikLPer100km > 0))
    )
    .map((c) => c.slug);
  check('JSON comparisons: valide velden + elke ev.slug bestaat in ev-models.json (EV-vs-EV gebruikt kWh)', bad.length === 0, bad.slice(0, 5).join('; ') || 'OK');
}
{
  // Wave 3: trekgewicht (RDW) — null = niet gerapporteerd (toegestaan), anders integer 0..3500
  const bad = [];
  let known = 0;
  for (const m of models) {
    const t = m.trekgewicht;
    if (!t || typeof t !== 'object') { bad.push(m.slug + ' geen trekgewicht-veld'); continue; }
    for (const k of ['geremdKg', 'ongeremdKg']) {
      const v = t[k];
      if (v === null || v === undefined) continue;
      if (!Number.isInteger(v) || v < 0 || v > 3500) bad.push(`${m.slug}.${k}=${v}`);
      else if (k === 'geremdKg') known++;
    }
    if (t.geremdKg != null && t.ongeremdKg != null && t.geremdKg < t.ongeremdKg) bad.push(`${m.slug} geremd<ongeremd`);
  }
  check('JSON ev-models: trekgewicht valide (null of integer 0-3500; geremd >= ongeremd)', bad.length === 0, bad.slice(0, 5).join('; ') || `${known}/${models.length} modellen met geremd trekgewicht`);
}
check('JSON mrb-tariffs: 12 provincija', tariffs.provincies.length === 12);
check('JSON mrb-tariffs: dataStand 2026/2027', tariffs.dataStand === '2026/2027');
check('JSON mrb-tariffs: opcenten u rasponu', tariffs.provincies.every((p) => p.opcenten2026 > 50 && p.opcenten2026 < 200 && p.opcenten2027 > 50 && p.opcenten2027 < 200));

// ---------------------------------------------------------------------------
// 2. Matematički testovi (stvarni TS modul)
// ---------------------------------------------------------------------------
const M = loadCalculator();
const kw = (massa, fuel, prov, year, mode) => M.calcYear({ massaRijklaar: massa, fuel, provinceSlug: prov, year, mode }).kwartaal;

check('MAT 1200 kg BENZINE Utrecht 2026 === 148 €/kwartaal', kw(1200, 'BENZINE', 'utrecht', 2026) === 148, String(kw(1200, 'BENZINE', 'utrecht', 2026)));
{
  const bz = kw(1800, 'BENZINE', 'zuid-holland', 2027);
  const ev = kw(1800, 'EV', 'zuid-holland', 2027);
  const r2027 = M.calcYear({ massaRijklaar: 1800, fuel: 'EV', provinceSlug: 'zuid-holland', year: 2027 });
  const bzFull = M.calcYear({ massaRijklaar: 1800, fuel: 'BENZINE', provinceSlug: 'zuid-holland', year: 2027 });
  check('MAT EV 2027 === 0,70x (EV factor 0.70)', r2027.evFactor === 0.7 && Math.abs(ev / bz - 0.7) < 0.01, `ev=${ev} bz=${bz} factor=${r2027.evFactor}`);
  check('MAT EV 2029 factor === 0,75', M.calcYear({ massaRijklaar: 1500, fuel: 'EV', provinceSlug: 'gelderland', year: 2029 }).evFactor === 0.75);
  check('MAT EV 2030 === 1,00x (gelijk aan benzine)', kw(1500, 'EV', 'gelderland', 2030) === kw(1500, 'BENZINE', 'gelderland', 2030));
  check('MAT PHEV 2026 === 1,00x (popust ukinut)', kw(1700, 'PHEV', 'drenthe', 2026) === kw(1700, 'BENZINE', 'drenthe', 2026));
  check('MAT HEV 2026 === 1,00x (mild-hybride = benzinetarief)', kw(1700, 'HEV', 'drenthe', 2026) === kw(1700, 'BENZINE', 'drenthe', 2026));
  check('MAT Oldtimer < 1988 === 0 (isOldtimer)', M.isOldtimer('19870101') === true && M.isOldtimer('19880101') === false);
  check('MAT bracket 51-50: 1200kg -> 1200, 1251kg -> 1300', M.bracketKg(1200) === 1200 && M.bracketKg(1251) === 1300 && M.bracketKg(400) === 600);
  check('MAT jaar = 4×kwartaal, maand = floor(kwartaal/3)', (() => { const r = M.calcYear({ massaRijklaar: 1200, fuel: 'BENZINE', provinceSlug: 'utrecht', year: 2026 }); return r.jaar === r.kwartaal * 4 && r.maand === Math.floor(r.kwartaal / 3); })());
  check('MAT diesel toeslag > 0, EV toeslag = 0', M.brandstoftoeslag({ fuel: 'DIESEL', massaRijklaar: 1800, year: 2026, deeltjesMgKm: 10 }) > 0 && M.brandstoftoeslag({ fuel: 'EV', massaRijklaar: 1800, year: 2026 }) === 0);
  check('MAT diesel fijnstof +19% bij >5 mg/km', (() => { const a = M.brandstoftoeslag({ fuel: 'DIESEL', massaRijklaar: 1800, year: 2026, deeltjesMgKm: 2 }); const b = M.brandstoftoeslag({ fuel: 'DIESEL', massaRijklaar: 1800, year: 2026, deeltjesMgKm: 10 }); return Math.abs(b / a - 1.19) < 0.001; })());
  // getBarHeights
  check('MAT getBarHeights: sve nule -> sve 0', JSON.stringify(M.getBarHeights([0, 0, 0, 0, 0])) === '[0,0,0,0,0]');
  check('MAT getBarHeights: ravna tarifa (bez skoka) -> klasično od nule (max=100)', (() => { const h = M.getBarHeights([100, 105, 108, 110, 112]); return h[4] === 100 && h[0] >= 89 && h[0] < 100; })());
  check('MAT getBarHeights: EV skok >15% -> floor 0.88*min, min visina >=18, max 100', (() => { const h = M.getBarHeights([300, 300, 300, 320, 430]); return h[4] === 100 && h[0] >= 18 && h[0] < 100 && h[3] > h[0] && h[3] < 100 && h.every((x) => x >= 18); })());
  check('MAT barColorClass: 30% emerald, 25% amber, 0% rose', M.barColorClass(30) === 'bg-emerald-500' && M.barColorClass(25) === 'bg-amber-500' && M.barColorClass(0) === 'bg-rose-600');
  check('MAT formatDeltaVs2026: 0 -> Basis, +32 -> "+€ 32"', M.formatDeltaVs2026(0) === 'Basis' && M.formatDeltaVs2026(32).includes('+') && M.formatDeltaVs2026(32).includes('32'));
}

// ---------------------------------------------------------------------------
// 3. dist/ HTML provjere
// ---------------------------------------------------------------------------
function walk(dir) {
  const out = [];
  for (const e of readdirSync(dir)) {
    const p = join(dir, e);
    if (statSync(p).isDirectory()) out.push(...walk(p));
    else out.push(p);
  }
  return out;
}

const htmlFiles = walk(DIST).filter((f) => f.endsWith('.html'));
check('DIST: postoji index.html', existsSync(join(DIST, 'index.html')));
check('DIST: broj HTML stranica > 350', htmlFiles.length > 350, `${htmlFiles.length} stranica`);

const titles = new Set();
let dupTitles = 0;
let canonicalOk = 0;
let canonicalBad = [];
let jsonLdBad = 0;
let brokenLinks = [];
let geoMissing = 0;
const sitemapFiles = readdirSync(DIST).filter((f) => /^sitemap.*\.xml$/.test(f));
const sitemapUrls = new Set();
for (const sf of sitemapFiles) {
  const xml = readFileSync(join(DIST, sf), 'utf8');
  for (const m of xml.matchAll(/<loc>([^<]+)<\/loc>/g)) sitemapUrls.add(m[1]);
}

const allInternalHrefs = new Set();
for (const f of htmlFiles) {
  const html = readFileSync(f, 'utf8');
  const rel = '/' + relative(DIST, f).replace(/\\/g, '/').replace('index.html', '');

  const t = html.match(/<title>([^<]*)<\/title>/);
  if (t) {
    if (titles.has(t[1])) dupTitles++;
    titles.add(t[1]);
  }

  const c = html.match(/<link rel="canonical" href="([^"]+)"/);
  const isNoindex = /noindex/.test(html);
  const isRedirectStub = html.includes('http-equiv="refresh"');
  if (c && !isNoindex && !isRedirectStub) {
    // noindex stranice (privacy, 404) i redirect-stubs namjerno nisu u sitemapu — preskoči
    const inSitemap = sitemapUrls.has(c[1]);
    if (c[1].endsWith('/') && c[1].startsWith('https://ev-wegenbelasting.nl/') && inSitemap) canonicalOk++;
    else canonicalBad.push(`${rel} -> ${c[1]}`);
  }

  // JSON-LD
  for (const m of html.matchAll(/<script type="application\/ld\+json"[^>]*>([\s\S]*?)<\/script>/g)) {
    try {
      const j = JSON.parse(m[1]);
      const types = (Array.isArray(j) ? j : [j]).map((x) => x['@type']);
      if (!types.length) jsonLdBad++;
    } catch {
      jsonLdBad++;
    }
  }

  // interni linkovi
  for (const m of html.matchAll(/href="(\/[^"#?]*)"/g)) {
    const href = m[1];
    allInternalHrefs.add(href);
    const target = join(DIST, href.replace(/\/$/, ''), 'index.html');
    const targetFile = join(DIST, href, 'index.html');
    if (!existsSync(target) && !existsSync(targetFile) && !existsSync(join(DIST, href))) {
      brokenLinks.push(`${rel} -> ${href}`);
    }
  }

  // GEO sažetak na /auto/ stranicama (redirect-stubs uitgezonderd)
  if (rel.startsWith('/auto/') && !html.includes('http-equiv="refresh"') && !html.includes('data-geo-summary')) geoMissing++;
}

check('DIST: jedinstven <title> na svim stranicama', dupTitles === 0, dupTitles ? `${dupTitles} duplikata` : `${titles.size} jedinstvenih`);
check('DIST: canonical s trailing slash prisutan u sitemap-index', canonicalBad.length === 0, canonicalBad.length ? canonicalBad.slice(0, 3).join('; ') : `${canonicalOk} OK`);
check('DIST: valjan JSON-LD na svim stranicama', jsonLdBad === 0, `${jsonLdBad} nevaljano`);
check('DIST: 0 slomljenih internih linkova', brokenLinks.length === 0, brokenLinks.length ? brokenLinks.slice(0, 5).join('; ') : `${allInternalHrefs.size} linkova provjereno`);
check('DIST: GEO sažetak na svim /auto/ stranicama', geoMissing === 0, `${geoMissing} nedostaje`);

// FAQPage + BreadcrumbList prisutni
{
  const idx = readFileSync(join(DIST, 'index.html'), 'utf8');
  check('DIST: index ima FAQPage JSON-LD', idx.includes('"FAQPage"'));
  const autoSample = htmlFiles.find((f) => f.includes('/auto/tesla/model-y/'));
  const autoHtml = autoSample ? readFileSync(autoSample, 'utf8') : '';
  check('DIST: /auto/ ima BreadcrumbList + FAQPage', autoHtml.includes('"BreadcrumbList"') && autoHtml.includes('"FAQPage"'));
}

check('DIST: llms.txt postoji', existsSync(join(DIST, 'llms.txt')));
{
  const robots = readFileSync(join(DIST, 'robots.txt'), 'utf8');
  check('DIST: robots.txt pokazuje na sitemap + dopušta AI botove', robots.includes('https://ev-wegenbelasting.nl/sitemap-index.xml') && robots.includes('OAI-SearchBot') && robots.includes('ChatGPT-User') && robots.includes('PerplexityBot'));
}
check('DIST: privacy je noindex', readFileSync(join(DIST, 'privacy/index.html'), 'utf8').includes('noindex, nofollow'));
check('DIST: privacy NIJE u sitemapu', ![...sitemapUrls].some((u) => u.includes('/privacy/')));

// ---------------------------------------------------------------------------
// 4. Consent Mode v2, XSS, CNAME, veličina
// ---------------------------------------------------------------------------
{
  const idx = readFileSync(join(DIST, 'index.html'), 'utf8');
  check('CONSENT: zadani denied za sve 4 stanja prije bannera', ["ad_storage: 'denied'", "ad_user_data: 'denied'", "ad_personalization: 'denied'", "analytics_storage: 'denied'"].every((s) => idx.includes(s)));
  check('GTM: GTM-KGSBK8CG učitan i consent default JE prije gtm.js u <head>', (() => {
    const iConsent = idx.indexOf("gtag('consent', 'default'");
    const iGtm = idx.indexOf('googletagmanager.com/gtm.js?id=GTM-KGSBK8CG');
    const iHead = idx.indexOf('</head>');
    return iConsent > -1 && iGtm > iConsent && iGtm < iHead;
  })());
  check('GTM: noscript iframe u <body>', idx.includes('googletagmanager.com/ns.html?id=GTM-KGSBK8CG'));
  check('CONSENT: banner šalje gtag consent update', idx.includes("gtag('consent', 'update'"));
}
{
  const rdwClient = readFileSync(join(ROOT, 'src/lib/rdw-client.ts'), 'utf8');
  const calcClient = readFileSync(join(ROOT, 'src/components/calculator-client.ts'), 'utf8');
  check('XSS: rdw-client/calculator-client ne koriste innerHTML (samo spominjanje u komentaru)', !/\.innerHTML\s*=/.test(rdwClient) && !/\.innerHTML\s*=/.test(calcClient));
  check('XSS: kenteken se normalizira (A-Z0-9) prije fetcha', rdwClient.includes("replace(/[^A-Z0-9]/g, '')"));
}
check('CNAME: dist/CNAME === ev-wegenbelasting.nl', readFileSync(join(DIST, 'CNAME'), 'utf8').trim() === 'ev-wegenbelasting.nl');
{
  const size = walk(DIST).reduce((s, f) => s + statSync(f).size, 0);
  check('DIST: ukupna veličina prijavljena', true, `${(size / 1024 / 1024).toFixed(2)} MB, ${walk(DIST).length} datoteka`);
}

// ---------------------------------------------------------------------------
// 5. Dubinski SEO/GEO audit (v2)
// ---------------------------------------------------------------------------
const evModels = JSON.parse(readFileSync(join(ROOT, 'src/data/ev-models.json'), 'utf8'));
const fuelBySlug = Object.fromEntries(evModels.map((m) => [m.slug, m.fuel]));
const comps = JSON.parse(readFileSync(join(ROOT, 'src/data/comparisons.json'), 'utf8'));

// 5.1 title/description duljine + ALL-CAPS + lang/og na svim stranicama
{
  let badTitle = [], badDesc = [], capsBad = [], langBad = [], ogBad = [];
  const CAPS_WHITELIST = new Set(['EV', 'PHEV', 'MRB', 'RDW', 'BMW', 'MG', 'BYD', 'VW', 'SUV', 'GTI', 'GTD', 'AMG', 'E-TRON', 'TRON', 'HEV', 'LR', 'ZS', 'VF', 'DS', 'NL', 'APK', 'CNG', 'CO', 'MINI', 'XCEED', 'QASHQAI', 'GTE', 'TIGUAN']);
  for (const f of htmlFiles) {
    const html = readFileSync(f, 'utf8');
    const rel = '/' + relative(DIST, f).replace(/\\/g, '/').replace('index.html', '');
    // 404/privacy én redirect-stubs (meta refresh) zijn uitgezonderd van de SEO-controles
    if (/noindex/.test(html) || html.includes('http-equiv="refresh"')) continue;
    const t = html.match(/<title>([^<]*)<\/title>/)?.[1] ?? '';
    const d = html.match(/name="description" content="([^"]*)"/)?.[1] ?? '';
    if (t.length < 40 || t.length > 65) badTitle.push(`${rel} (${t.length})`);
    if (d.length < 135 || d.length > 160) badDesc.push(`${rel} (${d.length})`);
    const h1 = html.match(/<h1[^>]*>([\s\S]*?)<\/h1>/)?.[1] ?? '';
    const text = (t + ' ' + h1.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ');
    const caps = [...text.matchAll(/\b[A-Z]{4,}\b/g)].map((m) => m[0]).filter((w) => !CAPS_WHITELIST.has(w) && !/\d/.test(w));
    if (caps.length) capsBad.push(`${rel}: ${caps.slice(0, 3).join(',')}`);
    if (!html.includes('<html lang="nl">')) langBad.push(rel);
    for (const og of ['og:title', 'og:description', 'og:url', 'og:type', 'og:locale', 'og:image']) {
      if (!html.includes(`property="${og}"`)) ogBad.push(`${rel} manjka ${og}`);
    }
    if (!html.includes('content="nl_NL"')) ogBad.push(`${rel} manjka og:locale nl_NL`);
  }
  check('SEO: <title> 40–65 znakova na svim stranicama', badTitle.length === 0, badTitle.slice(0, 5).join('; ') || `${htmlFiles.length} OK`);
  check('SEO: meta description 130–160 znakova', badDesc.length === 0, badDesc.slice(0, 5).join('; ') || 'OK');
  check('SEO: bez ALL-CAPS naziva u title/h1', capsBad.length === 0, capsBad.slice(0, 5).join('; ') || 'OK');
  check('SEO: <html lang="nl"> na svim stranicama', langBad.length === 0, langBad.slice(0, 3).join(';') || 'OK');
  check('SEO: svi og: meta tagovi + nl_NL', ogBad.length === 0, ogBad.slice(0, 5).join('; ') || 'OK');
}

// 5.2 PHEV stranice ne smiju sadržavati "30%" u title/h1/GEO (statički HTML)
{
  const bad = [];
  for (const f of htmlFiles) {
    const rel = relative(DIST, f).replace(/\\/g, '/').replace('index.html', '').replace(/\/$/, '');
    if (!rel.startsWith('auto/')) continue;
    const slug = rel.slice(5);
    if (fuelBySlug[slug] !== 'PHEV' && fuelBySlug[slug] !== 'HEV') continue;
    const html = readFileSync(f, 'utf8');
    const t = html.match(/<title>([^<]*)<\/title>/)?.[1] ?? '';
    const h1 = (html.match(/<h1[^>]*>([\s\S]*?)<\/h1>/)?.[1] ?? '').replace(/<[^>]+>/g, ' ');
    const geo = html.match(/data-geo-summary[\s\S]*?<\/div>/)?.[0] ?? '';
    const scope = t + ' ' + h1 + ' ' + geo;
    if (/30\s*%/.test(scope)) bad.push(rel);
    if (!/geen korting|100%|factor 1,00/i.test(geo)) bad.push(rel + ' (GEO nema 0%-napomenu)');
  }
  check('GEO/PHEV+HEV: PHEV/HEV stranice bez "30%" u title/h1/GEO + s 0%-napomenom', bad.length === 0, bad.slice(0, 5).join('; ') || 'OK');
}

// 5.3 SSR rezultati: hero/timeline/tablica imaju prave brojeve (ne €0 placeholder)
{
  const bad = [];
  const checkPages = [join(DIST, 'index.html'), ...htmlFiles.filter((f) => f.includes('/auto/') && readFileSync(f, 'utf8').includes('id="hero-kwartaal"')).slice(0, 30)];
  for (const f of checkPages) {
    const html = readFileSync(f, 'utf8');
    const hero = html.match(/id="hero-kwartaal"[^<]*<\/span>|id="hero-kwartaal">([^<]*)</)?.[0] ?? '';
    const m = html.match(/id="hero-kwartaal">([^<]*)</);
    if (!m || !/€\s*[1-9]/.test(m[1])) bad.push(relative(DIST, f) + ' hero=' + (m?.[1] ?? 'NEMA'));
    const bars = (html.match(/id="timeline"[\s\S]*?<\/div>\s*<p id="cumulative"/)?.[0] ?? '').match(/€\s*\d/g) ?? [];
    if (bars.length < 5) bad.push(relative(DIST, f) + ' timeline-barova=' + bars.length);
    const rows = (html.match(/id="table-years-body"[\s\S]*?<\/tbody>/)?.[0] ?? '').match(/<tr/g) ?? [];
    if (rows.length !== 5) bad.push(relative(DIST, f) + ' redova=' + rows.length);
  }
  check('GEO: SSR rezultati (hero €>0, 5 stupaca, 5 redova) na index + 30 auto stranica', bad.length === 0, bad.slice(0, 5).join('; ') || 'OK');
}

// 5.4 Orphan pages: svaki /auto/ i /vergelijk/ ima barem 1 interni link s neke stranice
// (redirect-stubs uitgezonderd — die worden bewust niet gelinkt)
{
  const allHrefs = new Set();
  for (const f of htmlFiles) {
    const html = readFileSync(f, 'utf8');
    for (const m of html.matchAll(/href="(\/(?:auto|vergelijk)\/[^"]+)"/g)) allHrefs.add(m[1].replace(/\/$/, ''));
  }
  const orphans = [];
  for (const f of htmlFiles) {
    const html = readFileSync(f, 'utf8');
    if (html.includes('http-equiv="refresh"')) continue; // redirect-stub
    const rel = '/' + relative(DIST, f).replace(/\\/g, '/').replace(/\/index\.html$/, '');
    if ((rel.startsWith('/auto/') || rel.startsWith('/vergelijk/')) && !allHrefs.has(rel)) orphans.push(rel);
  }
  check('Crawl: 0 orphan /auto/ i /vergelijk/ stranica (sve hebben interni link; redirect-stubs uitgezonderd)', orphans.length === 0, orphans.slice(0, 5).join('; ') || `${allHrefs.size} linkova`);
}

// 5.5 GEO sažetak na svim tipovima stranica
{
  const groups = { index: [join(DIST, 'index.html')], modellen: [], vergelijkingen: [], auto: [], vergelijk: [], provincie: [], tarieven: [] };
  for (const f of htmlFiles) {
    const rel = relative(DIST, f).replace(/\\/g, '/');
    if (rel.startsWith('auto/')) groups.auto.push(f);
    else if (rel.startsWith('vergelijk/')) groups.vergelijk.push(f);
    else if (rel.startsWith('provincie/')) groups.provincie.push(f);
    else if (rel === 'modellen/index.html') groups.modellen.push(f);
    else if (rel === 'vergelijkingen/index.html') groups.vergelijkingen.push(f);
    else if (rel === 'tarieven-2027/index.html') groups.tarieven.push(f);
  }
  const missing = [];
  for (const [name, files] of Object.entries(groups)) {
    for (const f of files) {
      const html = readFileSync(f, 'utf8');
      if (html.includes('http-equiv="refresh"')) continue; // redirect-stub heeft geen GEO nodig
      if (!html.includes('data-geo-summary')) missing.push(name + ':' + relative(DIST, f));
    }
  }
  check('GEO: data-geo-summary na index/modellen/vergelijkingen/auto/vergelijk/provincie/tarieven', missing.length === 0, missing.slice(0, 5).join('; ') || 'OK');
}

// 5.6 404, og:image, robots AI botovi, llms.txt pravila, WebApplication, FAQ match, privacy placeholder
check('DIST: 404.html postoji i noindex', existsSync(join(DIST, '404.html')) && readFileSync(join(DIST, '404.html'), 'utf8').includes('noindex'));
check('DIST: og:image fajl postoji', existsSync(join(DIST, 'og-default.png')));
{
  const robots = readFileSync(join(DIST, 'robots.txt'), 'utf8');
  const bots = ['OAI-SearchBot', 'ChatGPT-User', 'PerplexityBot', 'ClaudeBot', 'Google-Extended', 'Applebot-Extended'];
  check('GEO: robots.txt dopušta sve AI botove', bots.every((b) => robots.includes(b)), bots.join(', '));
  const llms = readFileSync(join(DIST, 'llms.txt'), 'utf8');
  check('GEO: llms.txt ima pravila (0,70/0,75/1,00, massa rijklaar, PHEV, 1-1-2026)', ['0,70', '0,75', '1,00', 'massa rijklaar', 'PHEV', '1-1-2026'].every((s) => llms.includes(s)));
  const idx = readFileSync(join(DIST, 'index.html'), 'utf8');
  check('SEO: index ima WebApplication shemu s offers price 0 EUR', idx.includes('"WebApplication"') && /"price":\s*"0"/.test(idx) && /"priceCurrency":\s*"EUR"/.test(idx) && /"inLanguage":\s*"nl-NL"/.test(idx));
  // FAQ JSON-LD 1:1 s vidljivim <summary>
  const faqJson = [...idx.matchAll(/<script type="application\/ld\+json"[^>]*>([\s\S]*?)<\/script>/g)]
    .map((m) => { try { return JSON.parse(m[1]); } catch { return null; } })
    .find((j) => j && j['@type'] === 'FAQPage');
  const summaries = [...idx.matchAll(/<summary[^>]*>([\s\S]*?)<\/summary>/g)].map((m) => m[1].replace(/<[^>]+>/g, '').trim());
  const qMatch = faqJson && faqJson.mainEntity.every((q) => summaries.some((s) => s === q.name.trim()));
  check('SEO: FAQPage JSON-LD 1:1 s vidljivim <summary> tekstom (index)', !!qMatch, qMatch ? '' : 'nepoklapanje');
  const priv = readFileSync(join(DIST, 'privacy/index.html'), 'utf8');
  check('Privacy: nema [KONTAKT_EMAIL] placeholdera', !priv.includes('[KONTAKT_EMAIL]') && priv.includes('Base64'));
  const cssFile = join(DIST, '_astro', readdirSync(join(DIST, '_astro')).find((f) => f.endsWith('.css')));
  check('Fonts: preconnect u HTML + display=swap u CSS', idx.includes('fonts.googleapis.com') && idx.includes('fonts.gstatic.com') && readFileSync(cssFile, 'utf8').includes('display=swap'));
}

// 5.7 Veličina asseta (CWV/AdSense)
{
  const astro = readdirSync(join(DIST, '_astro'));
  const jsSize = astro.filter((f) => f.endsWith('.js')).reduce((s, f) => s + statSync(join(DIST, '_astro', f)).size, 0);
  const cssSize = astro.filter((f) => f.endsWith('.css')).reduce((s, f) => s + statSync(join(DIST, '_astro', f)).size, 0);
  check('CWV: JS bundle ukupno < 300 kB', jsSize < 300 * 1024, `${(jsSize / 1024).toFixed(1)} kB`);
  check('CWV: CSS bundle ukupno < 150 kB', cssSize < 150 * 1024, `${(cssSize / 1024).toFixed(1)} kB`);
  const idx = readFileSync(join(DIST, 'index.html'), 'utf8');
  check('CWV: ad-slot ima min-height (CLS zaštita)', /\.ad-slot\s*{[^}]*min-height:\s*250px/.test(readFileSync(join(DIST, '_astro', astro.find((f) => f.endsWith('.css'))), 'utf8')));
}

// ---------------------------------------------------------------------------
// 6. Wave 2/3 hardening: copy-regressies, redirects, hubs, GSC-dekking
// ---------------------------------------------------------------------------
{
  const forbidden = ['grassroots', 'versch possam', 'Goldt', '€$', 'in total ', 'Kalkulator', 'kalkulator'];
  const bad = [];
  for (const f of htmlFiles) {
    const html = readFileSync(f, 'utf8');
    for (const w of forbidden) if (html.includes(w)) bad.push(relative(DIST, f) + ' -> ' + w);
  }
  check('COPY: geen verboden resten (grassroots/Goldt/€$/in total/Kalkulator) in dist HTML', bad.length === 0, bad.slice(0, 5).join('; ') || 'OK');

  const descBad = [];
  for (const f of htmlFiles) {
    const html = readFileSync(f, 'utf8');
    if (/noindex/.test(html) || html.includes('http-equiv="refresh"')) continue;
    const d = html.match(/name="description" content="([^"]*)"/)?.[1] ?? '';
    const count = (d.match(/Gratis en onafhankelijk\./g) || []).length;
    if (count > 1) descBad.push(relative(DIST, f) + ' (dubbele filler x' + count + ')');
    if (!/[.!?]$/.test(d)) descBad.push(relative(DIST, f) + ' (eindigt niet op .!?)');
  }
  check('SEO: meta description heeft ≤1 filler en eindigt op .!? (niet-noindex)', descBad.length === 0, descBad.slice(0, 5).join('; ') || 'OK');

  const negBe = [];
  for (const f of htmlFiles) {
    const rel = '/' + relative(DIST, f).replace(/\\/g, '/').replace(/\/index\.html$/, '');
    if (!rel.startsWith('/vergelijk/')) continue;
    const html = readFileSync(f, 'utf8');
    if (/€\s*-\s*\d|-\s*€\s*\d/.test(html)) negBe.push(rel + ' (negatief bedrag)');
    const km = html.match(/id="km-value"[^>]*>([^<]*)</)?.[1] ?? '';
    if (km.includes('-')) negBe.push(rel + ' (negatieve km ' + km + ')');
  }
  check('Vergelijk: 0 negatieve break-even/bedragen op /vergelijk/*', negBe.length === 0, negBe.slice(0, 5).join('; ') || 'OK');

  // Wave 3: EV-vs-EV vergelijkingen — beide zijden EV-factor 0,70 in 2027, pagina bestaat in dist
  {
    const evEv = comps.filter((c) => c.conventioneel.brandstof === 'EV');
    const bad = [];
    for (const c of evEv) {
      const a = M.calcYear({ massaRijklaar: c.ev.massaRijklaar, fuel: 'EV', provinceSlug: 'zuid-holland', year: 2027 });
      const b = M.calcYear({ massaRijklaar: c.conventioneel.massaRijklaar, fuel: 'EV', provinceSlug: 'zuid-holland', year: 2027 });
      if (!(a.jaar > 0) || !(b.jaar > 0) || a.evFactor !== 0.7 || b.evFactor !== 0.7) bad.push(c.slug + ' (factor/bedrag)');
      if (!existsSync(join(DIST, 'vergelijk', c.slug, 'index.html'))) bad.push(c.slug + ' (geen pagina in dist)');
    }
    check(`Vergelijk EV-vs-EV: ${evEv.length} paren met factor 0,70 aan beide zijden + pagina in dist`, bad.length === 0, bad.slice(0, 5).join('; ') || evEv.map((c) => c.slug).join(', '));
  }
  // Wave 3: PHEV als linkerzijde (bv. byd-atto-2-vs-byd-atto-3) — 100% tarief (factor 1,00), geen EV-korting
  {
    const phevSide = comps.filter((c) => c.ev.fuel === 'PHEV');
    const bad = [];
    for (const c of phevSide) {
      const a = M.calcYear({ massaRijklaar: c.ev.massaRijklaar, fuel: 'PHEV', provinceSlug: 'zuid-holland', year: 2027 });
      if (a.evFactor !== 1) bad.push(c.slug + ' (PHEV factor != 1,00)');
      const f = join(DIST, 'vergelijk', c.slug, 'index.html');
      if (!existsSync(f)) bad.push(c.slug + ' (geen pagina)');
      else if (readFileSync(f, 'utf8').includes('id="hero')) bad.push(c.slug + ' (hero?)');
    }
    check(`Vergelijk PHEV-zijde: ${phevSide.length} paren met factor 1,00 (100% tarief) + pagina in dist`, bad.length === 0, bad.slice(0, 5).join('; ') || phevSide.map((c) => c.slug).join(', '));
  }
  // Wave 3: trekgewicht zichtbaar op modelpagina's met bekende trekrating (GEO + FAQ 1:1)
  {
    const withTow = evModels.filter((m) => m.trekgewicht && m.trekgewicht.geremdKg != null);
    const missingGeo = [];
    const missingFaq = [];
    for (const m of withTow) {
      const f = join(DIST, 'auto', ...m.slug.split('/'), 'index.html');
      if (!existsSync(f)) { missingGeo.push(m.slug + ' (geen pagina)'); continue; }
      const html = readFileSync(f, 'utf8');
      if (!html.includes('trekgewicht')) missingGeo.push(m.slug + ' (geen trekgewicht in GEO)');
      if (!html.includes(`Wat is het trekgewicht van de ${m.merk} ${m.model}?`)) missingFaq.push(m.slug);
    }
    check(`Trekgewicht: ${withTow.length} modelpagina's tonen trekgewicht in GEO-box`, missingGeo.length === 0, missingGeo.slice(0, 5).join('; ') || 'OK');
    check(`Trekgewicht: FAQ-item aanwezig (JSON-LD 1:1) op pagina's met trekgewicht`, missingFaq.length === 0, missingFaq.slice(0, 5).join('; ') || 'OK');
  }

  // geen "€ -" / "€ -" (negatieve bedragen) op homepage en vergelijkingen-index
  const negHome = [];
  for (const f of [join(DIST, 'index.html'), join(DIST, 'vergelijkingen', 'index.html')]) {
    const html = readFileSync(f, 'utf8');
    if (/€\s*-\s*\d|€\xa0-|€\s*-/.test(html)) negHome.push(relative(DIST, f));
  }
  check('COPY: geen "€ -"/"€ -" (negatieve bedragen) op index.html en vergelijkingen/index.html', negHome.length === 0, negHome.join('; ') || 'OK');

  // homepage: fuel-badge moet het werkelijke fuel tonen (HEV nooit als PHEV)
  {
    const idxHtml = readFileSync(join(DIST, 'index.html'), 'utf8');
    const shown = [
      ...evModels.filter((m) => m.fuel === 'EV').slice(0, 16),
      ...evModels.filter((m) => m.fuel !== 'EV').slice(0, 8),
    ];
    const badBadges = [];
    for (const m of shown) {
      const esc = m.slug.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&');
      const card = idxHtml.match(new RegExp(`<a href="/auto/${esc}/"[\\s\\S]*?</a>`))?.[0] ?? '';
      const badge = card.match(/pill[^>]*>([^<]*)</)?.[1]?.trim();
      if (badge && badge !== m.fuel) badBadges.push(`${m.slug}: badge=${badge} maar fuel=${m.fuel}`);
    }
    check('COPY: index.html badge = werkelijk fuel (geen HEV als PHEV) voor top 16 EV + top 8 PHEV/HEV', badBadges.length === 0, badBadges.slice(0, 5).join('; ') || 'OK');
  }
}
{
  // merk-hubs /auto/{merk}/ + /plug-in-hybride/: title/desc/canonical/sitemap/GEO/JSON-LD
  const redirects = JSON.parse(readFileSync(join(ROOT, 'src/data/redirects.json'), 'utf8'));
  const redirectPaths = new Set(Object.keys(redirects));
  const models2 = JSON.parse(readFileSync(join(ROOT, 'src/data/ev-models.json'), 'utf8'));
  const brandSlugs = [...new Set(models2.map((m) => m.merkSlug))];
  const problems = [];
  for (const bs of brandSlugs) {
    const f = join(DIST, 'auto', bs, 'index.html');
    if (!existsSync(f)) { problems.push('hub ontbreekt: /auto/' + bs + '/'); continue; }
    const html = readFileSync(f, 'utf8');
    const t = html.match(/<title>([^<]*)<\/title>/)?.[1] ?? '';
    const d = html.match(/name="description" content="([^"]*)"/)?.[1] ?? '';
    if (t.length < 40 || t.length > 65) problems.push('/auto/' + bs + '/ title ' + t.length);
    if (d.length < 135 || d.length > 160) problems.push('/auto/' + bs + '/ desc ' + d.length);
    if (!html.includes('data-geo-summary')) problems.push('/auto/' + bs + '/ geen GEO');
    if (!html.includes('"BreadcrumbList"') || !html.includes('"FAQPage"')) problems.push('/auto/' + bs + '/ geen JSON-LD');
    const c = html.match(/<link rel="canonical" href="([^"]+)"/)?.[1];
    if (!c || !sitemapUrls.has(c)) problems.push('/auto/' + bs + '/ canonical niet in sitemap: ' + c);
  }
  check('Hubs: alle ' + brandSlugs.length + ' merk-hubs /auto/{merk}/ valide (title 40-65, desc 135-160, GEO, JSON-LD, canonical in sitemap)', problems.length === 0, problems.slice(0, 5).join('; ') || 'OK');

  const phev = join(DIST, 'plug-in-hybride', 'index.html');
  {
    const ok = existsSync(phev);
    const html = ok ? readFileSync(phev, 'utf8') : '';
    const t = html.match(/<title>([^<]*)<\/title>/)?.[1] ?? '';
    const d = html.match(/name="description" content="([^"]*)"/)?.[1] ?? '';
    const c = html.match(/<link rel="canonical" href="([^"]+)"/)?.[1];
    check('PHEV: /plug-in-hybride/ bestaat en is valide (title 40-65, desc 135-160, GEO, canonical in sitemap)',
      ok && t.length >= 40 && t.length <= 65 && d.length >= 135 && d.length <= 160 && html.includes('data-geo-summary') && !!c && sitemapUrls.has(c) && html.includes('"FAQPage"') && html.includes('"BreadcrumbList"'),
      ok ? (t.length + '/' + d.length) : 'bestand ontbreekt');
  }

  // redirect-stubs: GEEN noindex (conflicting signals), WEL canonical + meta refresh;
  // NIET in sitemap; target bestaat; GEEN redirect-chains; 100% van redirects.json-paden bestaat in dist/
  const stubProblems = [];
  let stubCount = 0;
  for (const f of htmlFiles) {
    const html = readFileSync(f, 'utf8');
    if (!html.includes('http-equiv="refresh"')) continue;
    stubCount++;
    const rel = '/' + relative(DIST, f).replace(/\\/g, '/').replace(/\/index\.html$/, '/');
    if (/noindex/.test(html)) stubProblems.push(rel + ' bevat noindex (conflicting redirect signal)');
    const canon = html.match(/<link rel="canonical" href="([^"]+)"/)?.[1] ?? '';
    const target = html.match(/http-equiv="refresh" content="0;url=([^"]+)"/)?.[1] ?? '';
    if (!canon || canon !== 'https://ev-wegenbelasting.nl' + target) stubProblems.push(rel + ' canonical/refresh mismatch');
    if (sitemapUrls.has('https://ev-wegenbelasting.nl' + rel)) stubProblems.push(rel + ' stub zelf in sitemap!');
    const targetFile = join(DIST, target.replace(/\/$/, ''), 'index.html');
    if (!existsSync(targetFile) && !existsSync(join(DIST, target))) stubProblems.push(rel + ' -> target bestaat niet: ' + target);
    // zero redirect-chains: de target is zélf GEEN redirect-stub
    if (redirectPaths.has(target)) stubProblems.push(rel + ' -> target is zelf redirect-key (chain): ' + target);
    if (existsSync(targetFile) && readFileSync(targetFile, 'utf8').includes('http-equiv="refresh"')) {
      stubProblems.push(rel + ' -> target is zelf een stub (chain): ' + target);
    }
    if (!redirectPaths.has(rel)) stubProblems.push(rel + ' niet in redirects.json');
  }
  check('Redirects: ' + stubCount + ' stubs ZONDER noindex, met canonical=refresh-target, niet in sitemap, geen chains, target bestaat', stubProblems.length === 0, stubProblems.slice(0, 5).join('; ') || 'OK');
  check('Redirects: redirects.json dekt ' + redirectPaths.size + ' oude paden', redirectPaths.size > 0, String(redirectPaths.size));
  {
    const missingPaths = [];
    for (const rp of redirectPaths) {
      const f = join(DIST, rp.replace(/^\//, ''), 'index.html');
      if (!existsSync(f)) missingPaths.push(rp);
    }
    check('Redirects: 100% van de ' + redirectPaths.size + ' paden uit redirects.json bestaat in dist/ (incl. /vergelijk/... en /auto/vw/)', missingPaths.length === 0, missingPaths.slice(0, 8).join('; ') || 'OK');
  }

  // GSC-rapporten: elke URL is óf canonieke pagina óf redirect-stub (zero 404)
  const docsDir = join(ROOT, 'docs');
  const gscUrls = new Set();
  if (existsSync(docsDir)) {
    const { readFileSync: rf } = await import('node:fs');
    const { default: AdmZip } = await import('node:adm-zip').catch(() => ({ default: null }));
    // geen externe libs: lees zip met python? nee — gebruik node zlib niet voor zip.
    // Simpel: gebruik child_process python3 om Pages.csv te extracten.
    const { execSync } = await import('node:child_process');
    for (const fn of readdirSync(docsDir).filter((f) => f.endsWith('.zip'))) {
      try {
        const out = execSync(`python3 -c "import zipfile,sys,csv,io; z=zipfile.ZipFile(sys.argv[1]); t=z.read('Pages.csv').decode('utf-8-sig'); [print(r[0]) for r in csv.reader(io.StringIO(t)) if r and r[0].startswith('https://')]" "${join(docsDir, fn)}"`, { encoding: 'utf8' });
        for (const line of out.split('\n')) if (line.startsWith('https://')) gscUrls.add(line.trim());
      } catch { /* zip leesbaar */ }
    }
  }
  const gscMissing = [];
  for (const url of gscUrls) {
    const path = new URL(url).pathname;
    const file = join(DIST, path.replace(/\/$/, ''), 'index.html');
    if (existsSync(file) || existsSync(join(DIST, path))) continue;
    gscMissing.push(url);
  }
  check('GSC: alle ' + gscUrls.size + ' URL\'s uit docs/*.zip bestaan in dist (pagina of redirect-stub) — zero 404', gscMissing.length === 0, gscMissing.slice(0, 5).join('; ') || 'OK');
}

// ---------------------------------------------------------------------------
console.log(`\n========== REZULTAT: ${pass} PASS, ${fail} FAIL ==========`);
if (failures.length) {
  console.log('Neuspješne provjere:');
  for (const f of failures) console.log(' - ' + f);
  process.exit(1);
}
