#!/usr/bin/env python3
"""
RDW Open Data pipeline za ev-wegenbelasting.nl.

Povlači stvarne podatke s besplatnog RDW Open Data API-ja (bez API ključa):
  1. m9d7-ebf2.json  -> agregacija osobnih automobila po merk/handelsbenaming
  2. 8ys7-d773.json  -> pogon (brandstof) + potrošnja na uzorku kentekena

Izlaz:
  src/data/ev-models.json      (EV/PHEV modeli s masama i izvedbama)
  src/data/comparisons.json    (50 parova EV vs. benzinski ekvivalent)
  src/data/mrb-tariffs.json    (zakonski parametri MRB po provinciji)

Upotreba:
  python3 scripts/fetch-rdw-models.py --sample     # brzi test (malo modela)
  python3 scripts/fetch-rdw-models.py              # puni izvoz
  MAX_MODEL_PAGES=300 python3 scripts/fetch-rdw-models.py

Lokalni keš: scripts/.cache/<sha1(url)>.json
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlencode
from urllib.request import urlopen, Request

BASE = "https://opendata.rdw.nl/resource"
RES_VEHICLES = f"{BASE}/m9d7-ebf2.json"   # gekentekende voertuigen
RES_FUEL = f"{BASE}/8ys7-d773.json"        # brandstof / uitstoot / verbruik

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(ROOT, "scripts", ".cache")
DATA_DIR = os.path.join(ROOT, "src", "data")

MAX_MODEL_PAGES = int(os.environ.get("MAX_MODEL_PAGES", "300"))

# ----------------------------------------------------------------------------
# HTTP + keš
# ----------------------------------------------------------------------------

os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

REQUEST_COUNT = 0


def fetch_json(url, retries=4):
    """Dohvati JSON s kešom na disku. Vraća python objekt."""
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()
    path = os.path.join(CACHE_DIR, key + ".json")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    global REQUEST_COUNT
    REQUEST_COUNT += 1
    last_err = None
    for attempt in range(retries):
        try:
            req = Request(url, headers={"User-Agent": "ev-wegenbelasting.nl data pipeline (educational)"})
            with urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            time.sleep(0.05)
            return data
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries} retries: {url}\n{last_err}")


def q(s):
    """Escape jednostrukih navodnika za SoQL string literale."""
    return str(s).replace("'", "''")


def soql(resource, select, where=None, group=None, order=None, limit=1000, offset=None):
    params = {"$select": select, "$limit": str(limit)}
    if where:
        params["$where"] = where
    if group:
        params["$group"] = group
    if order:
        params["$order"] = order
    if offset:
        params["$offset"] = str(offset)
    return fetch_json(f"{resource}?{urlencode(params)}")


# ----------------------------------------------------------------------------
# Pomoćne funkcije
# ----------------------------------------------------------------------------

def slugify(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


# Trim-fraze koje se uklanjaju s kraja naziva modela (npr. "Q4 45 E-TRON" -> "Q4").
TRIM_SUFFIX_RE = re.compile(
    r"\s*[- ]?(?:E-?)?(?:TRON\d*|HYBRID\s?\d*|TECH(?:\s?(?:ELECTRIC|PLUG-?IN))?|TFSI-?E|TSIE|TDI|TSI|TFSI|"
    r"XDRIVE\d*I?|EDRIVE\d*|4DRIVE|QUATTRO|SPORTBACK|AVANT|SB|PERFORMANCE|IPERFORMANCE|VZ|COUPE|SUV|SURF|DM-?I|"
    r"PLUG-?IN|RECHARGE|ELECTRIC|SPORT|SPORTLINE|S-LINE|LINE|STYLE|ADVANCE|BUSINESS|EXECUTIVE|PREMIUM|COMFORT|ACTIVE|"
    r"DYNAMIC|LIVE|PLUS|MAX|EDITION|LAUNCH|SIGNATURE|GT|GTX|PRO|4MOTION|4MATIC|AWD|4X4|BENZINE|DIESEL|AUTOMAAT|"
    r"DSG|KW|PK|PS|KWH)\s*$",
    flags=re.IGNORECASE,
)
TRIM_TRAILING_NUM_RE = re.compile(r"[- ](\d{2,3})$")


def clean_model_name(merk, handelsbenaming):
    """Bazni naziv modela bez marke i trima: 'Q4 45 E-TRON' -> 'Q4', 'ENYAQ 85' -> 'ENYAQ',
    'ATTO 3' -> 'ATTO 3' (3 < 40 = modelnummer), 'E-208' ostaje 'E-208'."""
    name = handelsbenaming.strip().upper()
    if name in ("MODEL S", "MODEL X", "MODEL 3", "MODEL Y"):
        return name
    merk_norm = re.sub(r"[^A-Z0-9]", "", merk.strip().upper())
    name_norm = re.sub(r"[^A-Z0-9]", "", name)
    if name_norm.startswith(merk_norm) and len(name_norm) > len(merk_norm):
        norm_i = 0
        end = 0
        for idx, ch in enumerate(name):
            c = re.sub(r"[^A-Z0-9]", "", ch.upper())
            if c and norm_i < len(merk_norm) and c == merk_norm[norm_i]:
                norm_i += 1
                end = idx + 1
        if norm_i == len(merk_norm):
            name = name[end:].strip()
    # uklanjaj trim sufikse dok god naziv postaje kraći (ne ispod 2 znaka, uvijek ostaje alfanumerik)
    prev = None
    while prev != name and len(name.strip()) > 2:
        prev = name
        cand = TRIM_SUFFIX_RE.sub("", name)
        m = TRIM_TRAILING_NUM_RE.search(cand)
        if m and int(m.group(1)) >= 40:
            head = cand[: m.start()].strip(" -")
            if len(head) >= 2 and re.search(r"[A-Z]", head):
                cand = head
        cand = cand.strip(" -")
        if not re.search(r"[A-Z0-9]", cand):
            break
        name = cand
    # pojedinačni trim tokeni unutar naziva (npr. "ID.3 PRO 150 KW"), ne ako je to cijeli naziv
    tokens = name.split()
    if len(tokens) > 1:
        out = []
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if TRIM_SUFFIX_RE.fullmatch(t + " ") or t.upper() in ("S", "E", "KW", "PK", "PS", "KWH"):
                i += 1
                continue
            if re.match(r"^\d{2,4}$", t) and i + 1 < len(tokens) and tokens[i + 1].upper() in ("KW", "PK", "PS", "KWH"):
                i += 2
                continue
            out.append(t)
            i += 1
        if out:
            while len(out) > 1 and re.match(r"^\d{2,3}$", out[-1]) and int(out[-1]) >= 40:
                out.pop()
            name = " ".join(out)
    return name.strip() or handelsbenaming.strip().upper()

BRAND_DISPLAY = {
    "BMW": "BMW", "MG": "MG", "BYD": "BYD", "KIA": "Kia", "VW": "VW", "DS": "DS",
    "MINI": "MINI", "AUDI": "Audi", "OPEL": "Opel", "FIAT": "Fiat", "LYNK & CO": "Lynk & Co",
    "MERCEDES-BENZ": "Mercedes-Benz", "PEUGEOT": "Peugeot", "RENAULT": "Renault",
    "VOLVO": "Volvo", "TESLA": "Tesla", "HYUNDAI": "Hyundai", "SKODA": "Škoda",
    "VOLKSWAGEN": "Volkswagen", "TOYOTA": "Toyota", "MAZDA": "Mazda", "NISSAN": "Nissan",
    "FORD": "Ford", "CUPRA": "Cupra", "POLESTAR": "Polestar", "SEAT": "Seat", "CITROEN": "Citroën",
}


def brand_display(merk):
    m = merk.strip().upper()
    if m in BRAND_DISPLAY:
        return BRAND_DISPLAY[m]
    if "-" in m and m.split("-")[0] in BRAND_DISPLAY:
        return BRAND_DISPLAY[m.split("-")[0]]  # FORD-CNG-TECHNIK -> Ford
    # prefiks: "BMW I" -> "BMW i"
    for key in sorted(BRAND_DISPLAY, key=len, reverse=True):
        if m.startswith(key + " "):
            rest = m[len(key):].strip()
            if len(rest) == 1:
                rest = rest.lower()
            elif rest:
                rest = rest.title()
            return BRAND_DISPLAY[key] + (" " + rest if rest else "")
    return m.title()


KNOWN_ACRONYMS = {"E-TRON", "GTI", "GTD", "AMG", "RS", "EV", "PHEV", "HEV", "SUV", "GT", "S", "X"}


def display_token(tok):
    t = tok.upper()
    if t in KNOWN_ACRONYMS:
        return t
    if len(t) <= 2 and t.isalpha():
        return t  # VF, LR, ZS, 4x4...
    if t.endswith(".") and len(t) <= 4:
        return t  # ID.
    if any(c.isdigit() for c in t):
        # M440I -> M440i, NX450H+ -> NX450h+, 745E ostaje, I3 ostaje, ID.3 ostaje, XC40 ostaje
        m = re.match(r"^([A-Z]*\d+[A-Z0-9.\-]*?)([A-Z]{1,2}\+?)$", t)
        if m and len(t) >= 5 and not re.search(r"\d", m.group(2)):
            return m.group(1) + m.group(2).lower()
        # IONIQ5 -> Ioniq 5 (3+ slova + broj), EV6/BZ4X ostaju
        m2 = re.match(r"^([A-Z]{3,})(\d+)$", t)
        if m2:
            return m2.group(1).capitalize() + " " + m2.group(2)
        return t
    return tok.capitalize()


def display_model(name):
    """'MODEL Y' -> 'Model Y', 'XC40' -> 'XC40', 'ID.3' -> 'ID.3', 'M440I' -> 'M440i'."""
    return " ".join(display_token(t) for t in name.split())





EV_LABELS = ["RWD", "Long Range", "Performance"]
PHEV_LABELS = ["Basis", "Comfort", "Top"]


def build_variants(fuel, min_m, avg_m, max_m):
    """2-3 stvarne izvedbe kad je raspon mase > 80 kg."""
    variants = [{"label": "Standaard", "massaRijklaar": int(round(avg_m))}]
    if max_m - min_m > 80:
        labels = EV_LABELS if fuel == "EV" else PHEV_LABELS
        variants = [
            {"label": labels[0], "massaRijklaar": int(min_m)},
            {"label": labels[1], "massaRijklaar": int(round(avg_m))},
            {"label": labels[2], "massaRijklaar": int(max_m)},
        ]
    return variants


def classify_fuel(rows):
    """rows: lista dictova iz 8ys7-d773 za uzorak kentekena jednog modela.

    Vraća (fuel, kwh_per_100km, l_per_100km, deeltjes_mg_km).
    """
    fuels = [r.get("brandstof_omschrijving", "") for r in rows]
    fuels = [f for f in fuels if f]
    if not fuels:
        return None, None, None, None

    # agregiraj po kentekenu: svaki kenteken može imati više redaka (hibrid)
    per_car = {}
    for r in rows:
        k = r.get("kenteken")
        if k:
            per_car.setdefault(k, set()).add(r.get("brandstof_omschrijving", ""))

    votes = {"EV": 0, "PHEV": 0, "BENZINE": 0, "DIESEL": 0, "OVERIG": 0}
    for k, fset in per_car.items():
        has_el = bool(fset & {"Elektriciteit", "Waterstof"})
        if has_el and len(fset) == 1:
            votes["EV"] += 1
        elif has_el and "Benzine" in fset:
            votes["PHEV"] += 1
        elif fset == {"Benzine"}:
            votes["BENZINE"] += 1
        elif "Diesel" in fset:
            votes["DIESEL"] += 1
        else:
            votes["OVERIG"] += 1

    fuel = max(votes, key=lambda k: votes[k])
    if votes[fuel] == 0:
        return None, None, None, None
    if fuel == "OVERIG":
        return None, None, None, None

    def avg_of(field):
        vals = []
        for r in rows:
            v = r.get(field)
            if v not in (None, ""):
                try:
                    vals.append(float(v))
                except (TypeError, ValueError):
                    pass
        return round(sum(vals) / len(vals), 1) if vals else None

    kwh = avg_of("elektriciteitsverbruik_volledig_elektrisch") or avg_of("elektrisch_verbruik_enkel_elektrisch_wltp") or avg_of("elektriciteitsverbruik_gewogen_gecombineerd")
    if kwh and kwh > 40:  # RDW WLTP polje je u Wh/km -> kWh/100km
        kwh = round(kwh / 10, 1)
    liters = avg_of("brandstofverbruik_gecombineerd") or avg_of("brandstof_verbruik_gecombineerd_wltp") or avg_of("brandstofverbruik_gewogen_gecombineerd")
    deeltjes = avg_of("uitstoot_deeltjes_licht")
    return fuel, kwh, liters, deeltjes


# ----------------------------------------------------------------------------
# Korak 1: agregacija modela
# ----------------------------------------------------------------------------

def fetch_model_groups(limit_groups):
    """Top N grupa merk+handelsbenaming po broju vozila (>= 2018, s masom),
    zatim spojene po baznom nazivu modela (ID.3 + ID.3 PRO + ID.3 GTX -> ID.3)."""
    rows = soql(
        RES_VEHICLES,
        select="merk, handelsbenaming, count(kenteken) as cnt, min(massa_rijklaar) as minm, "
               "avg(massa_rijklaar) as avgm, max(massa_rijklaar) as maxm",
        where="voertuigsoort='Personenauto' AND datum_eerste_toelating >= '20180101' AND massa_rijklaar IS NOT NULL",
        group="merk, handelsbenaming",
        order="cnt DESC",
        limit=limit_groups,
    )
    merged = {}
    for r in rows:
        try:
            merk = (r.get("merk") or "").strip().upper()
            hb = (r.get("handelsbenaming") or "").strip().upper()
            cnt = int(r["cnt"])
            minm, avgm, maxm = float(r["minm"]), float(r["avgm"]), float(r["maxm"])
        except (KeyError, TypeError, ValueError):
            continue
        base = clean_model_name(merk, hb)
        key = (merk, base)
        if key in merged:
            g = merged[key]
            tot = g["count"] + cnt
            g["avgMassa"] = (g["avgMassa"] * g["count"] + avgm * cnt) / tot
            g["count"] = tot
            g["minMassa"] = min(g["minMassa"], minm)
            g["maxMassa"] = max(g["maxMassa"], maxm)
            g["handelsbenamingen"].append(hb)
        else:
            merged[key] = {
                "merk": merk,
                "base": base,
                "handelsbenamingen": [hb],
                "count": cnt,
                "minMassa": minm,
                "avgMassa": avgm,
                "maxMassa": maxm,
            }
    out = sorted(merged.values(), key=lambda g: -g["count"])
    return out


def fetch_sample_kentekens(group, n=6):
    hbs = ",".join(f"'{q(h)}'" for h in group["handelsbenamingen"][:20])
    rows = soql(
        RES_VEHICLES,
        select="kenteken, massa_rijklaar, datum_eerste_toelating",
        where=f"merk='{q(group['merk'])}' AND handelsbenaming IN ({hbs}) AND massa_rijklaar IS NOT NULL",
        limit=n,
    )
    return [r["kenteken"] for r in rows if r.get("kenteken")]


def fetch_fuel_rows(kentekens):
    if not kentekens:
        return []
    ks = ",".join(f"'{q(k)}'" for k in kentekens)
    return soql(
        RES_FUEL,
        select=("kenteken, brandstof_omschrijving, "
                "brandstofverbruik_gecombineerd, brandstof_verbruik_gecombineerd_wltp, "
                "brandstofverbruik_gewogen_gecombineerd, elektriciteitsverbruik_volledig_elektrisch, "
                "elektrisch_verbruik_enkel_elektrisch_wltp, elektriciteitsverbruik_gewogen_gecombineerd, "
                "uitstoot_deeltjes_licht"),
        where=f"kenteken IN ({ks})",
        limit=len(kentekens) * 4,
    )


def fuel_check_group(group, extra_kentekens=0):
    """Za jednu grupu utvrdi pogon i potrošnju. Vraća dict ili None."""
    ks = fetch_sample_kentekens(group, n=12 + extra_kentekens)
    if not ks:
        return None
    rows = fetch_fuel_rows(ks)
    if not rows and extra_kentekens < 20:
        return fuel_check_group(group, extra_kentekens=extra_kentekens + 20)
    return classify_fuel(rows)


# ----------------------------------------------------------------------------
# Korak 2: EV/PHEV modeli
# ----------------------------------------------------------------------------

def model_dict_from_group(g, fuel, kwh, liters, deeltjes):
    merk_slug = slugify(g["merk"])
    model_name = g["base"]
    model_slug = slugify(model_name)
    return {
        "slug": f"{merk_slug}/{model_slug}",
        "merk": brand_display(g["merk"]),
        "merkSlug": merk_slug,
        "model": display_model(model_name),
        "modelSlug": model_slug,
        "fuel": fuel,
        "count": g["count"],
        "massaRijklaar": {
            "min": int(round(g["minMassa"])),
            "avg": int(round(g["avgMassa"])),
            "max": int(round(g["maxMassa"])),
        },
        "variants": build_variants(fuel, g["minMassa"], g["avgMassa"], g["maxMassa"]),
        "verbruik": {"kwhPer100km": kwh, "lPer100km": liters, "deeltjesMgKm": deeltjes},
    }


_FUEL_CACHE = {}


def fuel_check_cached(group):
    key = (group["merk"], group["base"])
    if key not in _FUEL_CACHE:
        _FUEL_CACHE[key] = fuel_check_group(group)
    return _FUEL_CACHE[key]


def build_ev_models(sample):
    n_groups = 80 if sample else 4000
    target = 30 if sample else MAX_MODEL_PAGES
    groups = fetch_model_groups(n_groups)
    print(f"[1/3] Grupe modela (spojeno po baznom nazivu): {len(groups)} (sample={sample})")

    models = []
    seen = set()

    def add(g, res):
        fuel, kwh, liters, deeltjes = res
        if fuel not in ("EV", "PHEV"):
            return False
        m = model_dict_from_group(g, fuel, kwh, liters, deeltjes)
        if m["slug"] in seen:
            return False
        seen.add(m["slug"])
        models.append(m)
        return True

    # obradi u serijama po popularnosti (tako najpopularniji sigurno uđu)
    CHUNK = 48
    for i in range(0, len(groups), CHUNK):
        if len(models) >= target:
            break
        chunk = groups[i : i + CHUNK]
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(lambda g: (g, fuel_check_cached(g)), chunk))
        for g, res in results:
            if res is not None:
                add(g, res)
        print(f"  provjereno {min(i + CHUNK, len(groups))}/{len(groups)}, EV/PHEV: {len(models)}")

    # ensure lista: zadani primjeri moraju postojati
    if not sample:
        ensured_slugs = set()
        for merk, hb in ENSURE_MODELS:
            if len(models) >= 350:
                break
            base = clean_model_name(merk, hb)
            if slugify(merk) + "/" + slugify(base) in seen:
                continue
            g = find_group_fuzzy(merk, base)
            if not g:
                print(f"  ENSURE missing: {merk} {hb}")
                continue
            res = fuel_check_cached(g)
            if res is not None and add(g, res):
                ensured_slugs.add(slugify(merk) + "/" + slugify(base))

    models.sort(key=lambda m: -m["count"])
    final = models[:target]
    final += [m for m in models[target:] if m["slug"] in ensured_slugs]
    models = final
    print(f"[2/3] EV/PHEV modela: {len(models)} (zahtjeva prema RDW: {REQUEST_COUNT})")
    return models


COMPARISON_PAIRS = [
    ("TESLA", "MODEL Y", "VOLKSWAGEN", "TIGUAN"),
    ("TESLA", "MODEL 3", "BMW", "3 SERIE"),
    ("VOLKSWAGEN", "ID.3", "VOLKSWAGEN", "GOLF"),
    ("VOLKSWAGEN", "ID.4", "VOLKSWAGEN", "TIGUAN"),
    ("VOLKSWAGEN", "ID.5", "VOLKSWAGEN", "PASSAT"),
    ("VOLKSWAGEN", "ID.7", "VOLKSWAGEN", "PASSAT"),
    ("VOLKSWAGEN", "ID.BUZZ", "VOLKSWAGEN", "TOURAN"),
    ("KIA", "EV6", "KIA", "SPORTAGE"),
    ("KIA", "EV9", "KIA", "SORENTO"),
    ("KIA", "NIRO", "KIA", "NIRO"),
    ("HYUNDAI", "IONIQ 5", "HYUNDAI", "TUCSON"),
    ("HYUNDAI", "IONIQ 6", "HYUNDAI", "SONATA"),
    ("HYUNDAI", "KONA", "HYUNDAI", "KONA"),
    ("VOLVO", "EX30", "VOLVO", "XC40"),
    ("VOLVO", "EX90", "VOLVO", "XC90"),
    ("VOLVO", "XC40", "VOLVO", "XC40"),
    ("VOLVO", "XC60", "VOLVO", "XC60"),
    ("SKODA", "ENYAQ", "SKODA", "OCTAVIA"),
    ("SKODA", "ELROQ", "SKODA", "KAROQ"),
    ("BMW", "I4", "BMW", "3 SERIE"),
    ("BMW", "IX1", "BMW", "X1"),
    ("BMW", "IX3", "BMW", "X3"),
    ("BMW", "I5", "BMW", "5 SERIE"),
    ("BMW", "IX", "BMW", "X5"),
    ("POLESTAR", "2", "VOLVO", "S60"),
    ("POLESTAR", "3", "VOLVO", "XC60"),
    ("POLESTAR", "4", "VOLVO", "S60"),
    ("MG", "4", "MG", "ZS"),
    ("MG", "5", "MG", "3"),
    ("BYD", "ATTO 3", "BYD", "ATTO 3"),
    ("BYD", "DOLPHIN", "BYD", "DOLPHIN"),
    ("BYD", "SEAL", "BMW", "3 SERIE"),
    ("LYNK & CO", "01", "VOLVO", "XC40"),
    ("PEUGEOT", "E-208", "PEUGEOT", "208"),
    ("PEUGEOT", "E-2008", "PEUGEOT", "2008"),
    ("PEUGEOT", "E-308", "PEUGEOT", "308"),
    ("RENAULT", "5", "RENAULT", "CLIO"),
    ("RENAULT", "MEGANE", "RENAULT", "MEGANE"),
    ("RENAULT", "SCENIC", "RENAULT", "SCENIC"),
    ("OPEL", "CORSA", "OPEL", "CORSA"),
    ("OPEL", "ASTRA", "OPEL", "ASTRA"),
    ("OPEL", "MOKKA", "OPEL", "MOKKA"),
    ("CUPRA", "BORN", "VOLKSWAGEN", "GOLF"),
    ("AUDI", "Q4 E-TRON", "AUDI", "Q3"),
    ("AUDI", "A6 E-TRON", "AUDI", "A6"),
    ("MERCEDES-BENZ", "EQA", "MERCEDES-BENZ", "GLA"),
    ("MERCEDES-BENZ", "EQB", "MERCEDES-BENZ", "GLB"),
    ("MERCEDES-BENZ", "EQC", "MERCEDES-BENZ", "GLC"),
    ("FORD", "EXPLORER", "FORD", "KUGA"),
    ("FORD", "MUSTANG MACH-E", "FORD", "KUGA"),
    ("NISSAN", "LEAF", "NISSAN", "QASHQAI"),
    ("NISSAN", "ARIYA", "NISSAN", "QASHQAI"),
    ("TOYOTA", "BZ4X", "TOYOTA", "RAV4"),
    ("MAZDA", "MX-30", "MAZDA", "CX-30"),
    ("FIAT", "500", "FIAT", "500"),
    ("MINI", "COOPER", "MINI", "COOPER"),
    ("VOLVO", "C40", "VOLVO", "XC40"),
    ("VOLVO", "EX40", "VOLVO", "XC40"),
    ("KIA", "EV3", "KIA", "SPORTAGE"),
    ("HYUNDAI", "TUCSON", "HYUNDAI", "TUCSON"),
    ("KIA", "SPORTAGE", "KIA", "SPORTAGE"),
    ("BMW", "IX2", "BMW", "X2"),
    ("AUDI", "Q8 E-TRON", "AUDI", "Q8"),
    ("PORSCHE", "TAYCAN", "PORSCHE", "PANAMERA"),
    ("MERCEDES-BENZ", "EQE", "MERCEDES-BENZ", "C-KLASSE"),
    ("RENAULT", "ZOE", "RENAULT", "CLIO"),
    ("CITROEN", "E-C4", "CITROEN", "C4"),
    ("SEAT", "MII ELECTRIC", "SEAT", "MII"),
    ("SKODA", "CITIGO E IV", "SKODA", "CITIGO"),
    ("VOLKSWAGEN", "E-UP", "VOLKSWAGEN", "UP"),
    ("BMW", "I7", "BMW", "7 SERIE"),
    ("PORSCHE", "MACAN", "PORSCHE", "MACAN"),
    ("VOLVO", "EC40", "VOLVO", "XC40"),
    ("MERCEDES-BENZ", "EQS", "MERCEDES-BENZ", "S-KLASSE"),
    ("MERCEDES-BENZ", "GLB", "MERCEDES-BENZ", "GLB"),
    ("AUDI", "Q6 E-TRON", "AUDI", "Q5"),
    ("KIA", "EV2", "KIA", "STONIC"),
    ("KIA", "EV5", "KIA", "SPORTAGE"),
    ("KIA", "EV4", "KIA", "NIRO"),
    ("MINI", "COOPER SE", "MINI", "COOPER"),
    ("MINI", "COUNTRYMAN", "MINI", "COUNTRYMAN"),
    ("RENAULT", "4", "RENAULT", "4"),
    ("JEEP", "AVENGER", "JEEP", "COMPASS"),
    ("DACIA", "SPRING", "DACIA", "SANDERO"),
    ("ALFA ROMEO", "JUNIOR", "ALFA ROMEO", "JUNIOR"),
    ("FIAT", "600", "FIAT", "600"),
    ("OPEL", "FRONTERA", "OPEL", "FRONTERA"),
    ("CITROEN", "E-C3", "CITROEN", "C3"),
    ("CITROEN", "E-C4 X", "CITROEN", "C4 X"),
    ("SMART", "1", "SMART", "1"),
    ("HYUNDAI", "INSTER", "HYUNDAI", "INSTER"),
    ("FORD", "CAPRI", "FORD", "CAPRI"),
    ("JAGUAR", "I-PACE", "JAGUAR", "F-PACE"),
    ("VOLVO", "C40", "VOLVO", "XC40"),
    ("MERCEDES-BENZ", "CLA", "MERCEDES-BENZ", "CLA"),
    ("XPENG", "G6", "VOLVO", "S60"),
    ("BYD", "SEALION 7", "BMW", "X5"),
    ("MG", "ZS EV", "MG", "ZS"),
    ("MG", "5 ELECTRIC", "MG", "5"),
    ("PEUGEOT", "E-3008", "PEUGEOT", "3008"),
    ("OPEL", "GRANDLAND", "OPEL", "GRANDLAND"),
    ("RENAULT", "CAPTUR", "RENAULT", "CAPTUR"),
    ("VOLKSWAGEN", "ID. POLO", "VOLKSWAGEN", "POLO"),
    ("SKODA", "EPIQ", "SKODA", "KAMIQ"),
    ("AUDI", "A6 E-TRON AVANT", "AUDI", "A6"),
    ("BMW", "I5 TOURING", "BMW", "5 SERIE"),
    ("MERCEDES-BENZ", "EQE SUV", "MERCEDES-BENZ", "GLE"),
]

ENSURE_MODELS = [
    ("TESLA", "MODEL Y"), ("TESLA", "MODEL 3"), ("VOLKSWAGEN", "ID.3"), ("VOLKSWAGEN", "ID.4"),
    ("VOLKSWAGEN", "ID.5"), ("VOLKSWAGEN", "ID.7"), ("VOLKSWAGEN", "ID.BUZZ"),
    ("KIA", "EV6"), ("KIA", "EV9"), ("KIA", "NIRO"), ("HYUNDAI", "IONIQ 5"), ("HYUNDAI", "IONIQ 6"),
    ("HYUNDAI", "KONA"), ("VOLVO", "EX30"), ("VOLVO", "EX90"), ("VOLVO", "XC40"), ("VOLVO", "XC60"),
    ("SKODA", "ENYAQ"), ("SKODA", "ELROQ"), ("BMW", "I4"), ("BMW", "IX1"), ("BMW", "IX3"), ("BMW", "I5"),
    ("POLESTAR", "2"), ("POLESTAR", "3"), ("POLESTAR", "4"), ("MG", "4"), ("MG", "5"),
    ("BYD", "ATTO 3"), ("BYD", "DOLPHIN"), ("BYD", "SEAL"), ("LYNK & CO", "01"),
    ("PEUGEOT", "E-208"), ("PEUGEOT", "E-2008"), ("PEUGEOT", "E-308"),
    ("RENAULT", "5"), ("RENAULT", "MEGANE"), ("RENAULT", "SCENIC"), ("OPEL", "CORSA"), ("OPEL", "ASTRA"),
    ("OPEL", "MOKKA"), ("CUPRA", "BORN"), ("AUDI", "Q4 E-TRON"), ("AUDI", "A6 E-TRON"),
    ("MERCEDES-BENZ", "EQA"), ("MERCEDES-BENZ", "EQB"), ("FORD", "EXPLORER"), ("FORD", "MUSTANG MACH-E"),
    ("NISSAN", "LEAF"), ("NISSAN", "ARIYA"), ("TOYOTA", "BZ4X"), ("MAZDA", "MX-30"), ("FIAT", "500"),
]


# ----------------------------------------------------------------------------
# Korak 3: usporedbe EV vs. konvencionalni ekvivalent
# ----------------------------------------------------------------------------

def find_group_fuzzy(merk, base_name):
    """Pronađi i spoji grupu po baznom nazivu modela (sve trim inačice)."""
    base_norm = re.sub(r"[^A-Z0-9]", "", base_name.upper())
    rows = soql(
        RES_VEHICLES,
        select="merk, handelsbenaming, count(kenteken) as cnt, min(massa_rijklaar) as minm, "
               "avg(massa_rijklaar) as avgm, max(massa_rijklaar) as maxm",
        where=f"voertuigsoort='Personenauto' AND merk='{q(merk)}' AND massa_rijklaar IS NOT NULL",
        group="merk, handelsbenaming",
        order="cnt DESC",
        limit=80,
    )
    merged = {}
    for r in rows:
        try:
            hb = (r.get("handelsbenaming") or "").strip().upper()
            base = clean_model_name(merk, hb)
            if re.sub(r"[^A-Z0-9]", "", base.upper()) != base_norm:
                continue
            cnt = int(r["cnt"])
            g = merged.setdefault(base, {
                "merk": merk, "base": base, "handelsbenamingen": [], "count": 0,
                "minMassa": 1e9, "avgMassa": 0.0, "maxMassa": 0.0, "_w": 0,
            })
            g["handelsbenamingen"].append(hb)
            g["count"] += cnt
            g["_w"] += cnt
            g["avgMassa"] += float(r["avgm"]) * cnt
            g["minMassa"] = min(g["minMassa"], float(r["minm"]))
            g["maxMassa"] = max(g["maxMassa"], float(r["maxm"]))
        except (KeyError, TypeError, ValueError):
            continue
    if not merged:
        return None
    best = max(merged.values(), key=lambda g: g["count"])
    best["avgMassa"] = best["avgMassa"] / best["_w"] if best["_w"] else best["avgMassa"]
    best.pop("_w")
    return best


def build_comparisons(ev_models):
    by_base = {(m["merk"].upper(), m["modelSlug"]): m for m in ev_models}
    comparisons = []
    seen_slugs = set()

    def resolve_ev(merk, hb):
        base = clean_model_name(merk, hb)
        m = by_base.get((merk, slugify(base)))
        if m and m["fuel"] == "EV":
            return m
        g = find_group_fuzzy(merk, base)
        if not g:
            return None
        res = fuel_check_cached(g)
        if not res or res[0] != "EV":
            return None
        return model_dict_from_group(g, *res)

    for ev_merk, ev_hb, bz_merk, bz_hb in COMPARISON_PAIRS:
        if len(comparisons) >= 50:
            break
        ev = resolve_ev(ev_merk, ev_hb)
        if ev is None:
            continue
        bz = find_group_fuzzy(bz_merk, clean_model_name(bz_merk, bz_hb))
        if bz is None:
            continue
        res = fuel_check_cached(bz)
        if res is None:
            continue
        bz_fuel, _kwh, bz_l, _d = res
        if bz_fuel not in ("BENZINE", "DIESEL", "PHEV"):
            continue
        bz_base = bz["base"]
        slug = f"{ev['merkSlug']}-{ev['modelSlug']}-vs-{slugify(bz_merk)}-{slugify(bz_base)}"
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        comp = {
            "slug": slug,
            "ev": {
                "slug": ev["slug"],
                "merk": ev["merk"],
                "model": ev["model"],
                "massaRijklaar": ev["massaRijklaar"]["avg"],
                "verbruikKwhPer100km": ev["verbruik"]["kwhPer100km"] or 18.0,
            },
            "conventioneel": {
                "merk": brand_display(bz_merk),
                "model": display_model(bz_base),
                "massaRijklaar": int(round(bz["avgMassa"])),
                "verbruikLPer100km": bz_l or 6.5,
                "brandstof": bz_fuel,
            },
        }
        comparisons.append(comp)

    print(f"[3/3] Usporedbi: {len(comparisons)} (zahtjeva prema RDW: {REQUEST_COUNT})")
    return comparisons


# ----------------------------------------------------------------------------
# Korak 4: tarife (zakonski parametri, 12 provincija)
# ----------------------------------------------------------------------------

def build_tariffs():
    tariffs = {
        "dataStand": "2026/2027",
        "bron": "Wet MRB 1994 + Art. 222 Provinciewet; opcenten per 1-1-2026 / 1-1-2027 (provinciale besluiten)",
        "provincies": [
            {"slug": "noord-holland", "naam": "Noord-Holland", "opcenten2026": 82.1, "opcenten2027": 82.1, "status": "confirmed"},
            {"slug": "overijssel", "naam": "Overijssel", "opcenten2026": 82.2, "opcenten2027": 84.3, "status": "indicatief"},
            {"slug": "zeeland", "naam": "Zeeland", "opcenten2026": 84.4, "opcenten2027": 84.4, "status": "confirmed"},
            {"slug": "flevoland", "naam": "Flevoland", "opcenten2026": 84.7, "opcenten2027": 86.9, "status": "indicatief"},
            {"slug": "utrecht", "naam": "Utrecht", "opcenten2026": 86.4, "opcenten2027": 88.6, "status": "indicatief"},
            {"slug": "noord-brabant", "naam": "Noord-Brabant", "opcenten2026": 87.0, "opcenten2027": 89.3, "status": "indicatief"},
            {"slug": "limburg", "naam": "Limburg", "opcenten2026": 88.5, "opcenten2027": 90.8, "status": "indicatief"},
            {"slug": "drenthe", "naam": "Drenthe", "opcenten2026": 92.0, "opcenten2027": 92.0, "status": "confirmed"},
            {"slug": "friesland", "naam": "Friesland", "opcenten2026": 92.1, "opcenten2027": 94.5, "status": "indicatief"},
            {"slug": "groningen", "naam": "Groningen", "opcenten2026": 95.7, "opcenten2027": 95.7, "status": "confirmed"},
            {"slug": "gelderland", "naam": "Gelderland", "opcenten2026": 98.3, "opcenten2027": 101.5, "status": "confirmed"},
            {"slug": "zuid-holland", "naam": "Zuid-Holland", "opcenten2026": 104.4, "opcenten2027": 106.3, "status": "confirmed"},
        ],
    }
    return tariffs


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true", help="brzi uzorak (mali broj modela)")
    args = ap.parse_args()

    t0 = time.time()
    ev_models = build_ev_models(sample=args.sample)
    comparisons = build_comparisons(ev_models)
    tariffs = build_tariffs()

    with open(os.path.join(DATA_DIR, "ev-models.json"), "w", encoding="utf-8") as f:
        json.dump(ev_models, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA_DIR, "comparisons.json"), "w", encoding="utf-8") as f:
        json.dump(comparisons, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA_DIR, "mrb-tariffs.json"), "w", encoding="utf-8") as f:
        json.dump(tariffs, f, ensure_ascii=False, indent=1)

    print(f"Spremno za {time.time() - t0:.0f}s, ukupno HTTP zahtjeva: {REQUEST_COUNT}")
    print(f"  ev-models.json: {len(ev_models)} modela")
    print(f"  comparisons.json: {len(comparisons)} parova")
    print(f"  mrb-tariffs.json: {len(tariffs['provincies'])} provincija")


if __name__ == "__main__":
    main()
