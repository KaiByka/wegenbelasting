"""
Wave 3 enrichment voor ev-wegenbelasting.nl (werkt bovenop de Wave 1/2 data):

  A. trekgewicht (max. trekgewicht geremd/ongeremd) uit RDW Open Data m9d7-ebf2
     -> voegt per model "trekgewicht": {"geremdKg": int|null, "ongeremdKg": int|null} toe
        aan src/data/ev-models.json. null = RDW rapporteert geen trekrating (nooit fabriceren);
        0 = expliciet "geen trekgewicht". Waarde = meest voorkomende (mode) geldige waarde.
  B. nieuwe /vergelijk/ paren voor high-traction 2026-2027 modellen -> src/data/comparisons.json
     (incl. EV-vs-EV en PHEV-vs-EV, met echte RDW massa/verbruik cijfers)

Gebruik:  python3 scripts/enrich-wave3.py            # trekgewicht + nieuwe vergelijkingen
          python3 scripts/enrich-wave3.py --trek-only
          python3 scripts/enrich-wave3.py --comps-only

Hergebruikt de cache + helpers van fetch-rdw-models.py; overschrijft NOOIT de
handmatige Wave 2 merges/redirects (alleen het trekgewicht-veld en comparisons worden aangevuld).
"""

import argparse
import importlib.util
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "src", "data")

spec = importlib.util.spec_from_file_location(
    "fetch_rdw_models", os.path.join(ROOT, "scripts", "fetch-rdw-models.py")
)
F = importlib.util.module_from_spec(spec)
sys.modules["fetch_rdw_models"] = F
spec.loader.exec_module(F)


def load(name):
    with open(os.path.join(DATA_DIR, name), "r", encoding="utf-8") as f:
        return json.load(f)


def save(name, data, ends_nl=True):
    with open(os.path.join(DATA_DIR, name), "w", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=1, ensure_ascii=False) + ("\n" if ends_nl else ""))


def raw_ends_nl(name):
    with open(os.path.join(DATA_DIR, name), "r", encoding="utf-8") as f:
        return f.read().endswith("\n")


# ----------------------------------------------------------------------------
# A. trekgewicht uit RDW (gegroepeerd per merk/handelsbenaming/trekrating)
# ----------------------------------------------------------------------------

def _num(v):
    if v in (None, ""):
        return None
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def group_key(merk_raw, hb):
    brand = F.normalize_brand(merk_raw)
    hb_u = (hb or "").strip().upper()
    if not brand or not hb_u:
        return None
    disp = F.canonical_base(brand, F.slugify(F.clean_model_name(brand, hb_u)))
    if (brand, disp) in F.CROSS_GROUP_MERGE:
        brand, disp = F.CROSS_GROUP_MERGE[(brand, disp)]
    return (brand, disp)


def enrich_trekgewicht():
    models = load("ev-models.json")
    rows = F.soql(
        F.RES_VEHICLES,
        select=("merk, handelsbenaming, maximum_trekken_massa_geremd as geremd, "
                "maximum_massa_trekken_ongeremd as ongeremd, count(kenteken) as cnt"),
        where="voertuigsoort='Personenauto' AND datum_eerste_toelating >= '20180101' AND massa_rijklaar IS NOT NULL",
        group="merk, handelsbenaming, maximum_trekken_massa_geremd, maximum_massa_trekken_ongeremd",
        order="cnt DESC",
        limit=80000,
    )
    print(f"[trek] RDW-rijen (gegroepeerd): {len(rows)} (HTTP-requests: {F.REQUEST_COUNT})")

    # per (brand, base): Counter van trekwaarden (alleen numerieke waarden; None = niet gerapporteerd)
    geremd_map = {}
    ongeremd_map = {}
    for r in rows:
        key = group_key(r.get("merk"), r.get("handelsbenaming"))
        if not key:
            continue
        try:
            cnt = int(r["cnt"])
        except (KeyError, TypeError, ValueError):
            continue
        g = _num(r.get("geremd"))
        o = _num(r.get("ongeremd"))
        if g is not None:
            geremd_map.setdefault(key, Counter())[g] += cnt
        if o is not None:
            ongeremd_map.setdefault(key, Counter())[o] += cnt

    def mode(counter):
        if not counter:
            return None
        return counter.most_common(1)[0][0]

    n_geremd = 0
    n_null = 0
    for m in models:
        brand = F.normalize_brand(m["merk"])
        base = F.canonical_base(brand, m["modelSlug"])
        key = (brand, base)
        geremd = mode(geremd_map.get(key, Counter()))
        ongeremd = mode(ongeremd_map.get(key, Counter()))
        m["trekgewicht"] = {"geremdKg": geremd, "ongeremdKg": ongeremd}
        if geremd is not None:
            n_geremd += 1
        else:
            n_null += 1

    save("ev-models.json", models, raw_ends_nl("ev-models.json"))
    print(f"[trek] modellen met trekgewicht: {n_geremd}/{len(models)} (null = niet gerapporteerd: {n_null})")
    for s in ("byd/dolphin", "byd/atto-3", "dacia/bigster", "geely/starray-em-i", "tesla/model-y", "volvo/xc60"):
        m = next((x for x in models if x["slug"] == s), None)
        if m:
            print(f"  {s}: trekgewicht={m['trekgewicht']}")
    return models


# ----------------------------------------------------------------------------
# B. nieuwe vergelijkingen (high-traction 2026-2027 modellen)
# ----------------------------------------------------------------------------

def cv_from_existing(comparisons, slug_part):
    """Hergebruik de conventionele kant van een bestaande vergelijking (zelfde model)."""
    for c in comparisons:
        if slug_part in c["slug"]:
            cv = dict(c["conventioneel"])
            return cv
    return None


def cv_from_rdw(merk, hb):
    """Conventionele (benzine) tegenhanger opzoeken in RDW: massa + verbruik."""
    brand = F.normalize_brand(merk)
    base = F.canonical_base(brand, F.slugify(F.clean_model_name(brand, hb)))
    g = F.find_group_fuzzy(brand, base)
    if not g:
        return None
    res = F.fuel_check_cached(g)
    if not res:
        return None
    fuel, _kwh, liters, _d, _pt = res
    return {
        "merk": F.brand_display(brand),
        "model": F.display_model(g["base"]),
        "massaRijklaar": int(round(g["avgMassa"])),
        "verbruikLPer100km": round(liters, 1) if liters else 6.5,
        "brandstof": fuel if fuel in ("BENZINE", "DIESEL") else "BENZINE",
        "_brandSlug": F.slugify(brand),
        "_modelSlug": g.get("baseSlug") or F.slugify(g["base"]),
    }


def add_comparisons(models):
    comparisons = load("comparisons.json")
    by = {m["slug"]: m for m in models}
    existing_slugs = {c["slug"] for c in comparisons}

    def ev_entry(slug, fuel=None):
        m = by[slug]
        e = {
            "slug": m["slug"],
            "merk": m["merk"],
            "model": m["model"],
            "massaRijklaar": m["massaRijklaar"]["avg"],
            "verbruikKwhPer100km": m["verbruik"]["kwhPer100km"] or 18.0,
        }
        if fuel:
            e["fuel"] = fuel
        return e

    def cv_ev_entry(slug):
        """EV-vs-EV: de 'conventionele' kant is zélf een EV (30% korting, kWh-verbruik)."""
        m = by[slug]
        return {
            "merk": m["merk"],
            "model": m["model"],
            "massaRijklaar": m["massaRijklaar"]["avg"],
            "brandstof": "EV",
            "verbruikKwhPer100km": m["verbruik"]["kwhPer100km"] or 18.0,
            "verbruikLPer100km": None,
        }

    def cv_ice_entry(cv):
        cv = dict(cv)
        brand_slug = cv.pop("_brandSlug")
        model_slug = cv.pop("_modelSlug")
        return cv, brand_slug, model_slug

    new_specs = [
        # (slug, ev_entry, conventioneel)
        ("skoda-epiq-vs-skoda-kamiq", ev_entry("skoda/epiq"), "rdw:SKODA|KAMIQ"),
        ("cupra-raval-vs-seat-ibiza", ev_entry("cupra/raval"), "rdw:SEAT|IBIZA"),
        ("hyundai-inster-vs-hyundai-i10", ev_entry("hyundai/inster"), "rdw:HYUNDAI|I10"),
        ("opel-frontera-vs-opel-crossland", ev_entry("opel/frontera"), "rdw:OPEL|CROSSLAND"),
        ("dacia-spring-vs-dacia-sandero", ev_entry("dacia/spring"), "rdw:DACIA|SANDERO"),
        ("zeekr-7x-vs-volvo-xc60", ev_entry("zeekr/7x"), "existing:polestar-3-vs-volvo-xc60"),
        ("leapmotor-b10-vs-kia-sportage", ev_entry("leapmotor/b10"), "existing:kia-ev6-vs-kia-sportage"),
        # EV-vs-EV: beide kanten elektrisch (30% korting t/m 2028), kWh vs kWh
        ("volvo-ex30-vs-volvo-ex40", ev_entry("volvo/ex30"), "ev:volvo/ex40"),
        # PHEV (ATTO 2 = OVC-HEV volgens RDW) vs EV (ATTO 3): geen verkeerde benzine-math
        ("byd-atto-2-vs-byd-atto-3", ev_entry("byd/atto-2", fuel="PHEV"), "ev:byd/atto-3"),
    ]

    added = []
    for slug, ev, cv_spec in new_specs:
        if slug in existing_slugs:
            print(f"  skip (bestaat al): {slug}")
            continue
        if cv_spec.startswith("rdw:"):
            merk, hb = cv_spec[4:].split("|")
            cv = cv_from_rdw(merk, hb)
            if not cv:
                print(f"  SKIP (geen RDW-groep): {slug}")
                continue
            cv, brand_slug, model_slug = cv_ice_entry(cv)
            # slug moet consistent zijn met merk/model van de cv-kant
            want_slug = f"{ev['slug'].split('/')[0]}-{ev['slug'].split('/')[1]}-vs-{brand_slug}-{model_slug}"
            if want_slug != slug:
                slug = want_slug
                if slug in existing_slugs:
                    print(f"  skip (bestaat al na normalisatie): {slug}")
                    continue
        elif cv_spec.startswith("existing:"):
            cv = cv_from_existing(comparisons, cv_spec[9:])
            if not cv:
                print(f"  SKIP (geen existing cv): {slug}")
                continue
            brand_slug = F.slugify(F.normalize_brand(cv["merk"]))
            model_slug = F.slugify(cv["model"])
            want_slug = f"{ev['slug'].split('/')[0]}-{ev['slug'].split('/')[1]}-vs-{brand_slug}-{model_slug}"
            if want_slug != slug:
                slug = want_slug
                if slug in existing_slugs:
                    continue
        elif cv_spec.startswith("ev:"):
            cv = cv_ev_entry(cv_spec[3:])
            brand_slug = ev["slug"].split("/")[0]
            model_slug = cv_spec[3:].split("/")[1]
        else:
            continue
        entry = {"slug": slug, "ev": ev, "conventioneel": cv}
        comparisons.append(entry)
        existing_slugs.add(slug)
        added.append(entry)
        print(f"  + {slug}: ev={ev['merk']} {ev['model']} {ev['massaRijklaar']}kg {ev['verbruikKwhPer100km']}kWh"
              f" | cv={cv['merk']} {cv['model']} {cv['massaRijklaar']}kg {cv.get('brandstof')} "
              f"L={cv.get('verbruikLPer100km')} kWh={cv.get('verbruikKwhPer100km')}")

    save("comparisons.json", comparisons, raw_ends_nl("comparisons.json"))
    print(f"[comps] vergelijkingen: {len(comparisons)} (nieuw: {len(added)})")
    return comparisons


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trek-only", action="store_true")
    ap.add_argument("--comps-only", action="store_true")
    args = ap.parse_args()

    models = None
    if not args.comps_only:
        models = enrich_trekgewicht()
    if not args.trek_only:
        if models is None:
            models = load("ev-models.json")
        add_comparisons(models)


if __name__ == "__main__":
    main()
