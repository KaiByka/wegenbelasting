/**
 * Schone client-side TS island voor de MRB-calculator — zonder React/Vue runtime.
 * Sav izlaz ide kroz textContent / createElement (XSS-sigurno).
 */

import {
  calcRange,
  getProvince,
  PROVINCES,
  formatEUR,
  getBarHeights,
  barColorClass,
  formatDeltaVs2026,
  isOldtimer,
  isKampeerwagen,
  type FuelType,
  type InflatieMode,
} from '../lib/mrb-calculator';
import { fetchVoertuig, normalizeKenteken, formatKenteken, isValidKenteken } from '../lib/rdw-client';

interface ModelOption {
  slug: string;
  label: string;
  fuel: FuelType;
  massa: number;
}

interface Preset {
  fuel?: FuelType;
  massaRijklaar?: number;
  merk?: string;
  model?: string;
  modelSlug?: string;
  provinceSlug?: string;
  oldtimer?: boolean;
  kampeerwagen?: boolean;
}

function $(id: string): HTMLElement {
  const el = document.getElementById(id);
  if (!el) throw new Error(`Ontbrekend element #${id}`);
  return el;
}

function setText(id: string, text: string): void {
  $(id).textContent = text;
}

export function initCalculator(): void {
  const root = $('mrb-calculator');
  const models: ModelOption[] = JSON.parse(($('calc-models-data') as HTMLScriptElement).textContent || '[]');
  const preset: Preset | null = JSON.parse(($('calc-preset-data') as HTMLScriptElement).textContent || 'null');

  const state = {
    tab: 'model' as 'kenteken' | 'model',
    fuel: (preset?.fuel ?? 'EV') as FuelType,
    massa: preset?.massaRijklaar ?? 1800,
    province:
      preset?.provinceSlug && PROVINCES.some((p) => p.slug === preset.provinceSlug)
        ? preset.provinceSlug
        : 'zuid-holland',
    mode: 'constant2027' as InflatieMode,
    unit: 'jaar' as 'kwartaal' | 'maand' | 'jaar',
    modelSlug: preset?.modelSlug ?? null as string | null,
    oldtimer: preset?.oldtimer ?? false,
    kampeerwagen: preset?.kampeerwagen ?? false,
    datumEersteToelating: null as string | null,
  };

  /** Gemeenschappelijke calc-input (inclusief oldtimer/kampeerwagen-flags). */
  function calcOpts(fuel: FuelType) {
    return {
      massaRijklaar: state.massa,
      fuel,
      provinceSlug: state.province,
      mode: state.mode,
      oldtimer: state.oldtimer,
      kampeerwagen: state.kampeerwagen,
      datumEersteToelating: state.datumEersteToelating,
    };
  }

  // --- tabs ---
  const tabK = $('tab-kenteken');
  const tabM = $('tab-model');
  const panelK = $('panel-kenteken');
  const panelM = $('panel-model');

  function selectTab(tab: 'kenteken' | 'model'): void {
    state.tab = tab;
    const isK = tab === 'kenteken';
    tabK.setAttribute('aria-selected', String(isK));
    tabM.setAttribute('aria-selected', String(!isK));
    tabK.className = isK
      ? 'touch-target flex-1 rounded-full px-4 py-2 text-sm font-bold border-2 border-slate-900 bg-slate-900 text-white'
      : 'touch-target flex-1 rounded-full px-4 py-2 text-sm font-bold border-2 border-slate-300 bg-white text-slate-800';
    tabM.className = !isK
      ? 'touch-target flex-1 rounded-full px-4 py-2 text-sm font-bold border-2 border-slate-900 bg-slate-900 text-white'
      : 'touch-target flex-1 rounded-full px-4 py-2 text-sm font-bold border-2 border-slate-300 bg-white text-slate-800';
    panelK.classList.toggle('hidden', !isK);
    panelM.classList.toggle('hidden', isK);
    render();
  }
  tabK.addEventListener('click', () => selectTab('kenteken'));
  tabM.addEventListener('click', () => selectTab('model'));

  // --- kenteken-lookup ---
  const kInput = $('kenteken-input') as HTMLInputElement;
  const kStatus = $('kenteken-status');
  const kInfo = $('kenteken-info');

  kInput.addEventListener('input', () => {
    const norm = normalizeKenteken(kInput.value);
    kInput.value = formatKenteken(norm) === norm ? norm : norm; // normaliziraj bez crtica za validaciju
  });

  async function doLookup(): Promise<void> {
    const raw = kInput.value;
    const norm = normalizeKenteken(raw);
    if (!isValidKenteken(norm)) {
      kStatus.textContent = 'Voer een geldig Nederlands kenteken in, bijv. G-123-AB.';
      kStatus.className = 'mt-2 text-sm text-red-600 font-semibold';
      return;
    }
    kStatus.textContent = `Zoeken in RDW Open Data voor ${formatKenteken(norm)}…`;
    kStatus.className = 'mt-2 text-sm text-slate-600';
    $('kenteken-lookup').setAttribute('disabled', 'true');
    try {
      const v = await fetchVoertuig(norm);
      state.fuel = v.fuel;
      state.datumEersteToelating = v.datumEersteToelating;
      state.oldtimer = v.oldtimer || isOldtimer(v.datumEersteToelating);
      state.kampeerwagen = v.kampeerwagen || isKampeerwagen(v.inrichting);
      if (v.massaRijklaar !== null) {
        state.massa = v.massaRijklaar;
        ($('mass-slider') as HTMLInputElement).value = String(Math.min(3200, Math.max(800, Math.round(v.massaRijklaar / 10) * 10)));
        setText('mass-value', `${v.massaRijklaar} kg`);
      }
      ( $('fuel-select') as HTMLSelectElement ).value = v.fuel;
      let info = `${v.merk} ${v.handelsbenaming} — massa rijklaar ${v.massaRijklaar ?? (v.massaLedig !== null ? `${v.massaLedig}+100` : '?')} kg, brandstof: ${v.fuel}`;
      if (state.oldtimer) info += ' · Oldtimer (vóór 1988): € 0 MRB (vrijgesteld)';
      if (state.kampeerwagen) info += ' · Kampeerwagen: 50% halftarief';
      kInfo.textContent = info;
      kStatus.textContent = `Gevonden: kenteken ${formatKenteken(v.kenteken)}`;
      kStatus.className = 'mt-2 text-sm text-emerald-700 font-semibold';
      render();
    } catch (e) {
      kStatus.textContent = e instanceof Error ? e.message : 'Lookup mislukt.';
      kStatus.className = 'mt-2 text-sm text-red-600 font-semibold';
    } finally {
      $('kenteken-lookup').removeAttribute('disabled');
    }
  }
  $('kenteken-lookup').addEventListener('click', () => void doLookup());
  kInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') void doLookup();
  });

  // --- model zoeken ---
  const mSearch = $('model-search') as HTMLInputElement;
  const mSelected = $('model-selected');
  mSearch.addEventListener('change', () => {
    const val = mSearch.value.trim().toLowerCase();
    const hit = models.find((m) => m.label.toLowerCase() === val) ??
      models.find((m) => m.label.toLowerCase().includes(val));
    if (hit) {
      state.modelSlug = hit.slug;
      state.fuel = hit.fuel;
      state.massa = hit.massa;
      ($('fuel-select') as HTMLSelectElement).value = hit.fuel;
      ($('mass-slider') as HTMLInputElement).value = String(hit.massa);
      setText('mass-value', `${hit.massa} kg`);
      mSelected.textContent = `Geselecteerd: ${hit.label} (${hit.fuel}, ca. ${hit.massa} kg) — ${hit.slug}`;
      render();
    } else {
      mSelected.textContent = '';
    }
  });

  // --- besturingselementen ---
  ($('fuel-select') as HTMLSelectElement).addEventListener('change', (e) => {
    state.fuel = (e.target as HTMLSelectElement).value as FuelType;
    render();
  });
  ($('province-select-2') as HTMLSelectElement).addEventListener('change', (e) => {
    state.province = (e.target as HTMLSelectElement).value;
    render();
  });
  const slider = $('mass-slider') as HTMLInputElement;
  slider.addEventListener('input', () => {
    state.massa = Number(slider.value);
    setText('mass-value', `${state.massa} kg`);
    render();
  });
  $('mode-constant').addEventListener('click', () => {
    state.mode = 'constant2027';
    $('mode-constant').className = 'touch-target flex-1 rounded-full border-2 border-slate-900 bg-slate-900 text-white px-3 py-2 text-xs font-bold';
    $('mode-inflatie').className = 'touch-target flex-1 rounded-full border-2 border-slate-300 bg-white text-slate-800 px-3 py-2 text-xs font-bold';
    render();
  });
  $('mode-inflatie').addEventListener('click', () => {
    state.mode = 'inflatie2';
    $('mode-inflatie').className = 'touch-target flex-1 rounded-full border-2 border-slate-900 bg-slate-900 text-white px-3 py-2 text-xs font-bold';
    $('mode-constant').className = 'touch-target flex-1 rounded-full border-2 border-slate-300 bg-white text-slate-800 px-3 py-2 text-xs font-bold';
    render();
  });
  document.querySelectorAll('.unit-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.unit = (btn as HTMLElement).dataset.unit as typeof state.unit;
      document.querySelectorAll('.unit-btn').forEach((b) => {
        const active = (b as HTMLElement).dataset.unit === state.unit;
        b.className = active
          ? 'unit-btn touch-target flex-1 rounded-full bg-slate-900 text-white px-3 py-2 text-xs font-bold'
          : 'unit-btn touch-target flex-1 rounded-full border-2 border-slate-300 px-3 py-2 text-xs font-bold';
      });
      render(); // volledige re-render: graf (hoogtes + delta-labels) volgt de actieve eenheid
    });
  });

  // --- preset toepassen ---
  if (preset) {
    if (preset.massaRijklaar) {
      state.massa = preset.massaRijklaar;
      slider.value = String(preset.massaRijklaar);
      setText('mass-value', `${preset.massaRijklaar} kg`);
    }
    if (preset.fuel) {
      state.fuel = preset.fuel;
      ($('fuel-select') as HTMLSelectElement).value = preset.fuel;
    }
    if (preset.provinceSlug && PROVINCES.some((p) => p.slug === preset.provinceSlug)) {
      state.province = preset.provinceSlug;
      ($('province-select-2') as HTMLSelectElement).value = preset.provinceSlug;
    }
    if (preset.oldtimer) state.oldtimer = true;
    if (preset.kampeerwagen) state.kampeerwagen = true;
    if (preset.modelSlug) {
      state.modelSlug = preset.modelSlug;
      const hit = models.find((m) => m.slug === preset.modelSlug);
      if (hit) {
        mSearch.value = hit.label;
        mSelected.textContent = `Geselecteerd: ${hit.label} (${hit.fuel}, ca. ${hit.massa} kg)`;
      }
    }
  }

  // --- render ---
  const FUEL_LABEL: Record<FuelType, string> = {
    EV: 'Elektrisch (EV)',
    PHEV: 'Plug-in hybride (PHEV)',
    HEV: 'Hybride (HEV / mild-hybride)',
    BENZINE: 'Benzine',
    DIESEL: 'Diesel',
  };

  function render(): void {
    const range = calcRange(calcOpts(state.fuel));
    const p = getProvince(state.province);
    const y2027 = range.years.find((y) => y.year === 2027)!;
    const y2026 = range.years.find((y) => y.year === 2026)!;
    const y2030 = range.years.find((y) => y.year === 2030)!;

    setText('hero-province', `${p.naam} ${p.status === 'indicatief' ? '(indicatief tarief)' : ''}`);
    setText('hero-kwartaal', formatEUR(y2027.kwartaal));
    setText('hero-maand', formatEUR(y2027.maand));
    setText('hero-jaar', formatEUR(y2027.jaar));
    setText('badge-fuel', `${FUEL_LABEL[state.fuel]} · ${state.massa} kg`);

    // oldtimer / kampeerwagen badge
    const special = $('badge-special');
    if (state.oldtimer) {
      special.textContent = 'Oldtimer (vóór 1988) — € 0 MRB';
      special.className = 'pill bg-emerald-500 text-white';
    } else if (state.kampeerwagen) {
      special.textContent = 'Kampeerwagen — 50% halftarief';
      special.className = 'pill bg-amber-400 text-amber-950';
    } else {
      special.textContent = '';
      special.className = 'pill hidden';
    }

    const badge = $('badge-saving');
    if (state.oldtimer) {
      badge.textContent = 'Oldtimer: € 0 MRB per jaar (vrijgesteld)';
      badge.className = 'pill bg-emerald-400 text-emerald-950';
      setText('warning-2030', 'Ook in 2030 betaal je € 0 — oldtimers zijn vrijgesteld van MRB.');
    } else if (state.fuel === 'EV') {
      const zonder = calcRange(calcOpts('BENZINE')).years.find((y) => y.year === 2027)!;
      const sparen = zonder.jaar - y2027.jaar;
      badge.textContent = `Je bespaart ${formatEUR(sparen)}/jaar in 2027 dankzij de 30% EV-korting`;
      badge.className = 'pill bg-emerald-400 text-emerald-950';
      setText('warning-2030', `Let op: in 2030 is de korting 0% — dan betaal je ${formatEUR(y2030.jaar)}/jaar (${formatEUR(y2030.jaar - y2027.jaar)} meer dan in 2027).`);
    } else if (state.fuel === 'PHEV') {
      badge.textContent = 'PHEV: korting afgeschaft vanaf 1-1-2026 (factor 1,00)';
      badge.className = 'pill bg-amber-300 text-amber-950';
      setText('warning-2030', `In 2030 betaal je ${formatEUR(y2030.jaar)}/jaar.`);
    } else if (state.fuel === 'HEV') {
      badge.textContent = 'HEV/mild-hybride: geen korting (normaal tarief, factor 1,00)';
      badge.className = 'pill bg-amber-300 text-amber-950';
      setText('warning-2030', `In 2030 betaal je ${formatEUR(y2030.jaar)}/jaar.`);
    } else {
      badge.textContent = 'Geen korting van toepassing';
      badge.className = 'pill bg-slate-300 text-slate-800';
      setText('warning-2030', `In 2030 betaal je ${formatEUR(y2030.jaar)}/jaar (2% inflatie-scenario: ${state.mode === 'inflatie2' ? 'aan' : 'uit'}).`);
    }

    // timeline — prati aktivnu jedinicu (per jaar/kwartaal/maand), fiksna visina kontejnera
    const unitLabel = state.unit === 'kwartaal' ? 'kwartaal' : state.unit === 'maand' ? 'maand' : 'jaar';
    const unitValue = (y: (typeof range.years)[number]) =>
      state.unit === 'kwartaal' ? y.kwartaal : state.unit === 'maand' ? y.maand : y.jaar;
    const values = range.years.map(unitValue);
    const heights = getBarHeights(values);
    const base = unitValue(y2026);
    setText('timeline-title', `Tijdlijn 2026 → 2030 (per ${unitLabel})`);
    const tl = $('timeline');
    tl.textContent = '';
    range.years.forEach((y, i) => {
      const col = document.createElement('div');
      col.className = 'flex-1 flex flex-col items-center justify-end h-full';
      const val = document.createElement('span');
      val.className = 'text-[10px] md:text-xs font-bold';
      val.textContent = formatEUR(values[i]);
      const delta = document.createElement('span');
      const d = values[i] - base;
      delta.className = 'text-[9px] md:text-[10px] font-semibold mb-1 ' + (y.year === 2026 ? 'text-slate-400' : 'text-rose-600');
      delta.textContent = formatDeltaVs2026(d);
      const bar = document.createElement('div');
      bar.className = `chart-bar w-full rounded-t-md ${barColorClass(y.evKortingPct)}`;
      bar.style.height = `${heights[i]}%`;
      const lbl = document.createElement('span');
      lbl.className = 'text-[10px] md:text-xs text-slate-500 mt-1';
      lbl.textContent = String(y.year);
      col.appendChild(val);
      col.appendChild(delta);
      col.appendChild(bar);
      col.appendChild(lbl);
      tl.appendChild(col);
    });
    setText('cumulative', `Totaal 2026–2030: ${formatEUR(range.kumulatief)} (${state.mode === 'inflatie2' ? '+2%/jaar vanaf 2028' : 'constante 2027-euro’s'}). 2026: ${formatEUR(y2026.jaar)}/jaar.`);

    // desktop tablica
    const tbody = $('table-years-body');
    tbody.textContent = '';
    for (const y of range.years) {
      const tr = document.createElement('tr');
      tr.className = 'border-b border-slate-100';
      const cells = [
        String(y.year),
        `${y.bracketKg} kg`,
        formatEUR(Math.round(y.rijksdeel * 100) / 100),
        formatEUR(Math.round(y.provinciaal * 100) / 100),
        `${y.evFactor.toFixed(2)}${y.evKortingPct > 0 ? ` (−${y.evKortingPct}%)` : ''}`,
        formatEUR(y.kwartaal),
        formatEUR(y.maand),
        formatEUR(y.jaar),
      ];
      for (const c of cells) {
        const td = document.createElement('td');
        td.className = 'py-2 pr-3 whitespace-nowrap';
        td.textContent = c;
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }

    renderCards();

    // sticky bar
    setText('sticky-2027', `${formatEUR(y2027.kwartaal)}/kw`);
    setText('sticky-2030', `${formatEUR(y2030.kwartaal)}/kw`);
  }

  function renderCards(): void {
    const range = calcRange(calcOpts(state.fuel));
    const wrap = $('cards-years');
    wrap.textContent = '';
    for (const y of range.years) {
      const card = document.createElement('div');
      card.className = 'rounded-xl border border-slate-200 bg-white p-3 flex items-center justify-between';
      const left = document.createElement('div');
      const yr = document.createElement('p');
      yr.className = 'font-extrabold';
      yr.textContent = String(y.year);
      const sub = document.createElement('p');
      sub.className = 'text-xs text-slate-500';
      sub.textContent = `${y.evKortingPct > 0 ? `EV-korting ${y.evKortingPct}% · ` : ''}klasse ${y.bracketKg} kg`;
      left.appendChild(yr);
      left.appendChild(sub);
      const right = document.createElement('p');
      right.className = 'font-extrabold text-lg';
      const v = state.unit === 'kwartaal' ? y.kwartaal : state.unit === 'maand' ? y.maand : y.jaar;
      right.textContent = `${formatEUR(v)}${state.unit === 'kwartaal' ? '/kw' : state.unit === 'maand' ? '/mnd' : '/jr'}`;
      card.appendChild(left);
      card.appendChild(right);
      wrap.appendChild(card);
    }
  }

  // --- sticky balk: verberg zodra de resultaten zichtbaar zijn ---
  const bar = $('sticky-bar');
  const results = $('results-section');
  document.body.classList.add('has-sticky-bar');
  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver(
      (entries) => {
        for (const e of entries) {
          bar.classList.toggle('is-hidden', e.isIntersecting);
          document.body.classList.toggle('sticky-bar-hidden', e.isIntersecting);
        }
      },
      { threshold: 0.15 }
    );
    io.observe(results);
  }
  $('sticky-cta').addEventListener('click', (ev) => {
    ev.preventDefault();
    results.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });

  // initiële status: modeltab (vooringevuld)
  if (!preset) selectTab('model');
  else selectTab('model');
  render();
}
