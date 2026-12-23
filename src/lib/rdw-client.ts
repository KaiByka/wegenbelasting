/**
 * Live RDW Open Data klijent (preglednik, bez API-sleutel).
 *
 * Bronnen:
 *  - m9d7-ebf2.json : gekentekende voertuigen (massa, datum toelating, inrichting)
 *  - 8ys7-d773.json : brandstof / uitstoot / verbruik
 *
 * Sigurnost: kenteken se normalizira (alleen A-Z0-9), URL-parameters worden
 * geëncodeerd en alle uitvoer gaat via textContent — nooit innerHTML (XSS).
 */

import type { FuelType } from './mrb-calculator';

const RES_VEHICLES = 'https://opendata.rdw.nl/resource/m9d7-ebf2.json';
const RES_FUEL = 'https://opendata.rdw.nl/resource/8ys7-d773.json';

export interface RdwVoertuig {
  kenteken: string;
  merk: string;
  handelsbenaming: string;
  massaRijklaar: number | null;
  massaLedig: number | null;
  datumEersteToelating: string | null;
  inrichting: string | null;
  fuel: FuelType;
  deeltjesMgKm: number | null;
  kwhPer100km: number | null;
  lPer100km: number | null;
  oldtimer: boolean;
  kampeerwagen: boolean;
}

/** "G-123-AB" -> "G123AB"; odbacuje alles außer A-Z0-9. */
export function normalizeKenteken(input: string): string {
  return input.toUpperCase().replace(/[^A-Z0-9]/g, '');
}

/** Weergave in gele NL-plaat: "G123AB" -> "G-123-AB" (standaard 6 tekens). */
export function formatKenteken(k: string): string {
  if (k.length === 6) return `${k.slice(0, 2)}-${k.slice(2, 5)}-${k.slice(5)}`;
  if (k.length === 7) return `${k.slice(0, 3)}-${k.slice(3, 5)}-${k.slice(5)}`;
  if (k.length === 8) return `${k.slice(0, 2)}-${k.slice(2, 6)}-${k.slice(6)}`;
  return k;
}

export function isValidKenteken(k: string): boolean {
  return /^[A-Z0-9]{4,8}$/.test(k);
}

function num(v: unknown): number | null {
  if (v === null || v === undefined || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function qs(params: Record<string, string>): string {
  return Object.entries(params)
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
    .join('&');
}

async function getJson(url: string): Promise<unknown> {
  const resp = await fetch(url, { headers: { Accept: 'application/json' } });
  if (!resp.ok) throw new Error(`RDW-fout ${resp.status}`);
  return resp.json();
}

interface FuelRow {
  brandstof_omschrijving?: string;
  klasse_hybride_elektrisch_voertuig?: string | null;
  elektriciteitsverbruik_volledig_elektrisch?: unknown;
  elektrisch_verbruik_enkel_elektrisch_wltp?: unknown;
  actieradius_extern_oplaadbaar?: unknown;
}

function isPresent(v: unknown): boolean {
  return v !== null && v !== undefined && v !== '' && Number(v) > 0;
}

/**
 * Classificatie per RDW 8ys7-d773:
 *  1. Alleen Elektriciteit/Waterstof  -> EV
 *  2. Diesel aanwezig (ook diesel + Elektriciteit) -> DIESEL (dieseltoeslag blijft gelden)
 *  3. Benzine + Elektriciteit: OVC-HEV of elektrisch verbruik/actieradius aanwezig -> PHEV, anders HEV
 *  4. Overige (alleen Benzine, evt. met hybride-klasse) -> HEV als klasse hybride, anders BENZINE
 */
function classifyFuel(rows: Array<FuelRow>): FuelType {
  const set = new Set(rows.map((r) => r.brandstof_omschrijving).filter(Boolean) as string[]);
  const hasEl = set.has('Elektriciteit') || set.has('Waterstof');
  if (hasEl && set.size === 1) return 'EV';
  if (set.has('Diesel')) return 'DIESEL';
  if (hasEl && set.has('Benzine')) {
    const plugIn =
      rows.some((r) => (r.klasse_hybride_elektrisch_voertuig ?? '').toUpperCase() === 'OVC-HEV') ||
      rows.some(
        (r) =>
          isPresent(r.elektriciteitsverbruik_volledig_elektrisch) ||
          isPresent(r.elektrisch_verbruik_enkel_elektrisch_wltp) ||
          isPresent(r.actieradius_extern_oplaadbaar)
      );
    return plugIn ? 'PHEV' : 'HEV';
  }
  const hybrideKlasse = rows.some((r) => {
    const k = (r.klasse_hybride_elektrisch_voertuig ?? '').toUpperCase();
    return k === 'OVC-HEV' || k === 'NOVC-HEV' || k === 'HEV' || k === 'MHEV';
  });
  if (set.has('Benzine') && hybrideKlasse) return 'HEV';
  return 'BENZINE';
}

/** Dohvati vozilo + pogon paralelno (Promise.all). */
export async function fetchVoertuig(kentekenRaw: string): Promise<RdwVoertuig> {
  const kenteken = normalizeKenteken(kentekenRaw);
  if (!isValidKenteken(kenteken)) {
    throw new Error('Ongeldig kenteken. Gebruik bv. G-123-AB.');
  }
  const vehPromise = getJson(
    `${RES_VEHICLES}?${qs({
      $select: 'kenteken, merk, handelsbenaming, massa_rijklaar, massa_ledig_voertuig, datum_eerste_toelating, inrichting',
      $where: `kenteken='${kenteken}'`,
      $limit: '1',
    })}`
  );
  const fuelPromise = getJson(
    `${RES_FUEL}?${qs({
      $select:
        'kenteken, brandstof_omschrijving,uitstoot_deeltjes_licht,' +
        'elektriciteitsverbruik_volledig_elektrisch,elektrisch_verbruik_enkel_elektrisch_wltp,' +
        'actieradius,actieradius_extern_oplaadbaar,klasse_hybride_elektrisch_voertuig,' +
        'brandstofverbruik_gecombineerd,brandstof_verbruik_gecombineerd_wltp',
      $where: `kenteken='${kenteken}'`,
      $limit: '10',
    })}`
  );
  const [vehRows, fuelRows] = (await Promise.all([vehPromise, fuelPromise])) as [
    Array<Record<string, unknown>>,
    Array<Record<string, unknown>>,
  ];
  if (!vehRows.length) throw new Error(`Geen voertuig gevonden voor kenteken ${formatKenteken(kenteken)}.`);
  const v = vehRows[0];
  const massaRijklaar = num(v.massa_rijklaar) ?? (num(v.massa_ledig_voertuig) !== null ? (num(v.massa_ledig_voertuig) as number) + 100 : null);
  const datum = typeof v.datum_eerste_toelating === 'string' ? v.datum_eerste_toelating : null;
  const inrichting = typeof v.inrichting === 'string' ? v.inrichting : null;
  const fuel = classifyFuel(fuelRows as Array<FuelRow>);
  const kwhRaw = num(fuelRows[0]?.elektriciteitsverbruik_volledig_elektrisch) ?? num(fuelRows[0]?.elektrisch_verbruik_enkel_elektrisch_wltp);
  const kwhPer100km = kwhRaw !== null ? (kwhRaw > 40 ? kwhRaw / 10 : kwhRaw) : null;
  const lPer100km = num(fuelRows[0]?.brandstofverbruik_gecombineerd) ?? num(fuelRows[0]?.brandstof_verbruik_gecombineerd_wltp);
  return {
    kenteken,
    merk: String(v.merk ?? ''),
    handelsbenaming: String(v.handelsbenaming ?? ''),
    massaRijklaar,
    massaLedig: num(v.massa_ledig_voertuig),
    datumEersteToelating: datum,
    inrichting,
    fuel,
    deeltjesMgKm: num(fuelRows[0]?.uitstoot_deeltjes_licht),
    kwhPer100km,
    lPer100km,
    oldtimer: datum !== null && Number(datum) < 19880101,
    kampeerwagen: !!inrichting && inrichting.toLowerCase().includes('kampeer'),
  };
}
