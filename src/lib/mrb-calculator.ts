/**
 * Točna MRB (motorrijtuigenbelasting) matematika za Nizozemsku.
 *
 * Pravna osnova:
 *  - Wet MRB 1994 (rijksdeel tarball, massa rijklaar)
 *  - Art. 222 Provinciewet (opcenten op aparte grassroots, NIET op het rijksdeel)
 *  - Vanaf 1 juli 2026: tarief gebaseerd op `massa rijklaar` (Wet fiscale verzamelwet 2025)
 *  - EV-korting: 2026–2028 30% (factor 0,70), 2029 25% (0,75), 2030 0% (1,00)
 *  - PHEV-korting is per 1-1-2026 afgeschaft (factor 1,00 in alle jaren)
 *
 * Verifikatie: 1.200 kg Benzine in Utrecht (86,4) 2026 = €148/kwartaal.
 */

import tariffs from '../data/mrb-tariffs.json';

export type FuelType = 'EV' | 'PHEV' | 'BENZINE' | 'DIESEL';
export type InflatieMode = 'constant2027' | 'inflatie2';

export interface Province {
  slug: string;
  naam: string;
  opcenten2026: number;
  opcenten2027: number;
  status: 'confirmed' | 'indicatief';
}

export const PROVINCES = tariffs.provincies as Province[];
export const DATA_STAND = tariffs.dataStand;

export function getProvince(slug: string): Province {
  const p = PROVINCES.find((x) => x.slug === slug);
  if (!p) throw new Error(`Onbekende provincie: ${slug}`);
  return p;
}

export function opcentenForYear(p: Province, year: number): number {
  return year <= 2026 ? p.opcenten2026 : p.opcenten2027;
}

/** Težinski razred po 100 kg na granicama 51–50 kg (massa rijklaar). */
export function bracketKg(massaRijklaar: number): number {
  if (!Number.isFinite(massaRijklaar) || massaRijklaar <= 0) {
    throw new Error('Ongeldige massa rijklaar');
  }
  return Math.max(600, Math.ceil((massaRijklaar - 50) / 100) * 100);
}

const RIJKSdeel_TABLE_2026: Record<number, number> = {
  600: 17.5,
  700: 24.16,
  800: 32.51,
  900: 43.25,
  1000: 64.24,
};

/** Rijksdeel (tarief Wet MRB 1994) u 2026-euro's, per kwartaal. */
export function rijksdeel2026(b: number): number {
  if (b <= 1000) {
    const v = RIJKSdeel_TABLE_2026[b];
    if (v !== undefined) return v;
    // interpolatie onder 600 is onmogelijk (min. 600), defensief:
    return RIJKSdeel_TABLE_2026[600];
  }
  if (b <= 3300) return 64.24 + 17.27 * ((b - 1000) / 100);
  return 474.12 + 12.0 * ((b - 3400) / 100);
}

const OPCENTEN_GRONDSLAG_TABLE: Record<number, number> = {
  600: 12.69,
  700: 16.41,
  800: 20.89,
  900: 27.32,
  1000: 36.33,
};

/** Aparte opcenten-grondslag (Art. 222 Provinciewet), per kwartaal, 2026-niveau. */
export function opcentenGrondslag(b: number): number {
  if (b <= 1000) {
    const v = OPCENTEN_GRONDSLAG_TABLE[b];
    if (v !== undefined) return v;
    return OPCENTEN_GRONDSLAG_TABLE[600];
  }
  return 45.81 + 11.68 * ((b - 1100) / 100);
}

/** Indexatie rijksdeel: 2027+ = 2026 * 1,026 (2,6%). */
export function rijksdeelForYear(b: number, year: number, mode: InflatieMode): number {
  const base = rijksdeel2026(b);
  if (year <= 2026) return base;
  let v = base * 1.026;
  if (mode === 'inflatie2' && year > 2027) v *= Math.pow(1.02, year - 2027);
  return v;
}

/** Indexatie opcenten-grondslag: 2027 = 2026 * 1,026; daarna optionally 2%/jaar. */
export function opcentenGrondslagForYear(b: number, year: number, mode: InflatieMode): number {
  const base = opcentenGrondslag(b);
  if (year <= 2026) return base;
  let v = base * 1.026;
  if (mode === 'inflatie2' && year > 2027) v *= Math.pow(1.02, year - 2027);
  return v;
}

/** EV-factor op (rijksdeel + provinciaal): 2026–2028 0,70; 2029 0,75; 2030 1,00. */
export function evFactor(fuel: FuelType, year: number): number {
  if (fuel !== 'EV') return 1.0; // PHEV-korting afgeschaft per 1-1-2026
  if (year <= 2028) return 0.7;
  if (year === 2029) return 0.75;
  return 1.0;
}

export interface DieselToeslagInput {
  fuel: FuelType;
  massaRijklaar: number;
  year: number;
  /** mg/km; undefined als onbekend */
  deeltjesMgKm?: number | null;
  /** yyyymmdd; undefined als onbekend */
  datumEersteToelating?: string | null;
}

/** Brandstoftoeslag (uitsluitend diesel), BEZ opcenten, per kwartaal. */
export function brandstoftoeslag(input: DieselToeslagInput): number {
  if (input.fuel !== 'DIESEL') return 0;
  const b = bracketKg(input.massaRijklaar);
  let toeslag = 153.0 + 16.57 * Math.max(0, (b - 1000) / 100);
  if (input.year >= 2027) toeslag *= 1.026;
  const deeltjes = input.deeltjesMgKm;
  const oud = input.datumEersteToelating
    ? Number(input.datumEersteToelating) < 20090901 && (deeltjes === null || deeltjes === undefined)
    : false;
  if ((deeltjes !== null && deeltjes !== undefined && deeltjes > 5) || oud) {
    toeslag *= 1.19; // +19% fijnstoftoeslag
  }
  return toeslag;
}

export interface YearResult {
  year: number;
  bracketKg: number;
  massaRijklaar: number;
  rijksdeel: number;
  opcentenGrondslag: number;
  provinciaal: number;
  evFactor: number;
  evKortingPct: number;
  brandstoftoeslag: number;
  brutoKwartaal: number;
  /** Belastingdienst-afgerond per kwartaal */
  kwartaal: number;
  maand: number;
  jaar: number;
}

export interface CalcInput {
  massaRijklaar: number;
  fuel: FuelType;
  provinceSlug: string;
  year: number;
  mode?: InflatieMode;
  deeltjesMgKm?: number | null;
  datumEersteToelating?: string | null;
}

/** Izračun za jedno tromjesečje (kwartaal) u zadanoj godini. */
export function calcYear(input: CalcInput): YearResult {
  const mode: InflatieMode = input.mode ?? 'constant2027';
  const p = getProvince(input.provinceSlug);
  const b = bracketKg(input.massaRijklaar);
  const rijksdeel = rijksdeelForYear(b, input.year, mode);
  const oG = opcentenGrondslagForYear(b, input.year, mode);
  const opcenten = opcentenForYear(p, input.year);
  // Bij het 2%/jaar-scenario indexeren we de opcenten-grondslag boven 2027 mee (2027-waarde is de laatste gepubliceerde).
  const provinciaal = oG * (opcenten / 100);
  const factor = evFactor(input.fuel, input.year);
  const toeslag = brandstoftoeslag({
    fuel: input.fuel,
    massaRijklaar: input.massaRijklaar,
    year: input.year,
    deeltjesMgKm: input.deeltjesMgKm,
    datumEersteToelating: input.datumEersteToelating,
  });
  const bruto = (rijksdeel + provinciaal) * factor + toeslag;
  const kwartaal = Math.floor(bruto);
  return {
    year: input.year,
    bracketKg: b,
    massaRijklaar: input.massaRijklaar,
    rijksdeel,
    opcentenGrondslag: oG,
    provinciaal,
    evFactor: factor,
    evKortingPct: Math.round((1 - factor) * 100),
    brandstoftoeslag: toeslag,
    brutoKwartaal: bruto,
    kwartaal,
    maand: Math.floor(kwartaal / 3),
    jaar: kwartaal * 4,
  };
}

export const YEARS = [2026, 2027, 2028, 2029, 2030] as const;

export interface RangeResult {
  years: YearResult[];
  kumulatief: number; // 2026–2030 som van jaarbedragen
}

export function calcRange(input: Omit<CalcInput, 'year'>): RangeResult {
  const years = YEARS.map((y) => calcYear({ ...input, year: y }));
  return { years, kumulatief: years.reduce((s, y) => s + y.jaar, 0) };
}

/** Oldtimer-regeling: datum_eerste_toelating vóór 1-1-1988 => €0. */
export function isOldtimer(datumEersteToelating?: string | null): boolean {
  if (!datumEersteToelating) return false;
  return Number(datumEersteToelating) < 19880101;
}

/** Kampeerwagen: 50% tarief (kwartaalregeling). */
export function isKampeerwagen(inrichting?: string | null): boolean {
  return !!inrichting && inrichting.toLowerCase().includes('kampeer');
}

export function formatEUR(n: number): string {
  return new Intl.NumberFormat('nl-NL', {
    style: 'currency',
    currency: 'EUR',
    maximumFractionDigits: 0,
  }).format(n);
}

/**
 * Visine stupaca (u %) za vremensku crtu 2026–2030.
 * Ako je raspon veći od 15% (stvarni EV skok zbog ukidanja popusta), skaliraj od
 * donje granice floor = min*0.88 kako bi razlike bile vidljive; inače klasično od nule.
 * Najniži stupac nikad nije niži od 18%.
 */
export function getBarHeights(values: number[]): number[] {
  if (!values.length) return [];
  const minVal = Math.min(...values);
  const maxVal = Math.max(...values);
  if (maxVal <= 0) return values.map(() => 0);
  if (minVal > 0 && (maxVal - minVal) / minVal > 0.15) {
    const floor = minVal * 0.88;
    return values.map((v) => Math.max(18, Math.round(((v - floor) / (maxVal - floor)) * 100)));
  }
  return values.map((v) => Math.round((v / maxVal) * 100));
}

/** Semantička boja stupca prema EV-kortingu: 30% -> zeleno, 25% -> jantar, 0% -> crveno. */
export function barColorClass(evKortingPct: number): string {
  if (evKortingPct >= 30) return 'bg-emerald-500';
  if (evKortingPct >= 25) return 'bg-amber-500';
  return 'bg-rose-600';
}

/** Razlika u odnosu na 2026: "Basis" za 2026, inače "+€ 32" / "−€ 12". */
export function formatDeltaVs2026(diff: number): string {
  if (diff === 0) return 'Basis';
  const sign = diff > 0 ? '+' : '−';
  return `${sign}${formatEUR(Math.abs(diff))}`;
}
