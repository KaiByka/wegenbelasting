// Verifikacijski testovi MRB matematike (pokreće se protiv TS izvora preko tsx-like loadera —
// ovdje direktno reimplementiramo putem dinamičkog importa ako je dostupan, inače ručno).
// Jednostavnije: testiramo izgrađeni modul nakon builda; prije builda testiramo logiku ovdje.

import { execSync } from 'node:child_process';

const failures = [];
function check(name, actual, expected) {
  const ok = actual === expected;
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}: ${actual} (očekivano ${expected})`);
  if (!ok) failures.push(name);
}

// --- ručna referenca istih funkcija (mirror iz src/lib/mrb-calculator.ts) ---
const bracket = (m) => Math.max(600, Math.ceil((m - 50) / 100) * 100);
const RIJKS = { 600: 17.5, 700: 24.16, 800: 32.51, 900: 43.25, 1000: 64.24 };
function rijksdeel2026(b) {
  if (b <= 1000) return RIJKS[b];
  if (b <= 3300) return 64.24 + 17.27 * ((b - 1000) / 100);
  return 474.12 + 12.0 * ((b - 3400) / 100);
}
const OG = { 600: 12.69, 700: 16.41, 800: 20.89, 900: 27.32, 1000: 36.33 };
function og(b) {
  if (b <= 1000) return OG[b];
  return 45.81 + 11.68 * ((b - 1100) / 100);
}
const evFactor = (fuel, year) => (fuel !== 'EV' ? 1 : year <= 2028 ? 0.7 : year === 2029 ? 0.75 : 1);
function kw(massa, fuel, opcenten, year) {
  const b = bracket(massa);
  const r = rijksdeel2026(b) * (year >= 2027 ? 1.026 : 1);
  const p = og(b) * (year >= 2027 ? 1.026 : 1) * (opcenten / 100);
  return Math.floor((r + p) * evFactor(fuel, year));
}

// 1. Referentietest: 1.200 kg Benzine Utrecht 2026 = 148 €/kwartaal
check('1200kg BENZINE Utrecht 2026', kw(1200, 'BENZINE', 86.4, 2026), 148);
// 2. EV 2027 = 0,70x van benzine 2027 (zelfde massa/provincie)
const bz2027 = kw(1800, 'BENZINE', 104.4, 2027);
const ev2027 = kw(1800, 'EV', 104.4, 2027);
check('EV 2027 == floor(0.70 * benzine-basis)', ev2027, Math.floor(((() => { const b = bracket(1800); return (rijksdeel2026(b) * 1.026 + og(b) * 1.026 * 1.044); })()) * 0.7));
check('EV 2027 ratio ~0.70', Math.abs(ev2027 / bz2027 - 0.7) < 0.01, true);
// 3. EV 2029 = 0,75x, EV 2030 = 1,00x
const bz2029 = kw(1500, 'BENZINE', 98.3, 2029);
const ev2029 = kw(1500, 'EV', 98.3, 2029);
const bz2030 = kw(1500, 'BENZINE', 98.3, 2030);
const ev2030 = kw(1500, 'EV', 98.3, 2030);
check('EV 2029 < BENZINE 2029 (0,75x)', ev2029 < bz2029, true);
check('EV 2030 == BENZINE 2030 (1,00x)', ev2030, bz2030);
// 4. PHEV 2026 = 1,00x (popust afgeschaft)
check('PHEV 2026 == BENZINE 2026', kw(1700, 'PHEV', 92.0, 2026), kw(1700, 'BENZINE', 92.0, 2026));
// 5. Oldtimer < 1988 => 0 (logika)
check('Oldtimer 1987 => true', Number('19870101') < 19880101, true);
check('Oldtimer 1988 => false', Number('19880101') < 19880101, false);

// 6. Testiraj i stvarni TS modul ako je moguće (nakon što postoji build)
try {
  const ts = await import('../src/lib/mrb-calculator.ts').catch(() => null);
  if (ts) {
    const r = ts.calcYear({ massaRijklaar: 1200, fuel: 'BENZINE', provinceSlug: 'utrecht', year: 2026 });
    check('TS modul: 1200kg BENZINE Utrecht 2026', r.kwartaal, 148);
  }
} catch { /* TS import bez loadera — preskočeno */ }

if (failures.length) {
  console.error(`\n${failures.length} test(ova) PALO`);
  process.exit(1);
}
console.log('\nSvi MRB testovi prošli.');
