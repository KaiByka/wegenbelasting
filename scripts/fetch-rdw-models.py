#!/usr/bin/env python3
"""
RDW Open Data pipeline voor ev-wegenbelasting.nl.

Haalt echte gegevens op uit het gratis RDW Open Data API (zonder API-sleutel):
  1. m9d7-ebf2.json  -> aggregatie personenauto's per merk/handelsbenaming
  2. 8ys7-d773.json  -> aandrijving (brandstof, hybrideklasse) + verbruik na sample kentekens

Uitvoer:
  src/data/ev-models.json      (EV/PHEV/HEV modellen met massa's en echte trim-varianten)
  src/data/comparisons.json    (50 paren EV vs. benzine-equivalent)
  src/data/mrb-tariffs.json    (wettelijke MRB-parameters per provincie)
  src/data/redirects.json       (oude /auto/... slugs -> nieuwe canonieke slug, voor zero-404 consolidatie)

Gebruik:
  python3 scripts/fetch-rdw-models.py --sample     # snelle test (paar modellen)
  python3 scripts/fetch-rdw-models.py              # volledige export
  MAX_MODEL_PAGES=300 python3 scripts/fetch-rdw-models.py

Lokale cache: scripts/.cache/<sha1(url)>.json — bij herhaalde runs worden cached
antwoorden hergebruikt; alleen nieuwe $select-velden triggeren nieuwe requests.
"""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode
from urllib.request import urlopen, Request

BASE = "https://opendata.rdw.nl/resource"
RES_VEHICLES = f"{BASE}/m9d7-ebf2.json"   # gekentekende voertuigen
RES_FUEL = f"{BASE}/8ys7-d773.json"        # brandstof / uitstoot / verbruik / hybrideklasse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(ROOT, "scripts", ".cache")
DATA_DIR = os.path.join(ROOT, "src", "data")
DOCS_DIR = os.path.join(ROOT, "docs")

MAX_MODEL_PAGES = int(os.environ.get("MAX_MODEL_PAGES", "300"))

# ----------------------------------------------------------------------------
# HTTP + cache
# ----------------------------------------------------------------------------

os.makedirs(CACHE_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

REQUEST_COUNT = 0


def fetch_json(url, retries=4):
    """Haal JSON op met diskcache. Geeft python object terug."""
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
    """Escape enkele aanhalingstekens voor SoQL string-literalen."""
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
# Merk-normalisatie (VOOR het groeperen) en model-consolidatie
# ----------------------------------------------------------------------------

def slugify(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")


# Merknamen uit het RDW-register genormaliseerd naar één canonieke merknaam.
BRAND_NORMALIZE = {
    "BMW I": "BMW",           # split bmw-i/i3 vs bmw/i3 -> bmw/i3
    "BMW": "BMW",
    "FORD-CNG-TECHNIK": "FORD",
    "FORD CNG TECHNIK": "FORD",
    "LYNK&CO": "LYNK & CO",
    "LYNK & CO": "LYNK & CO",
    "LYNK &CO": "LYNK & CO",
    "VW": "VOLKSWAGEN",       # aparte 'VW' merk-rij -> volkswagen (geen eigen /auto/vw/ hub)
    "VOLKSWAGEN AG": "VOLKSWAGEN",
    "MERCEDES-BENZ AG": "MERCEDES-BENZ",
    "AUDI AG": "AUDI",
}


# RDW-merkvarianten per genormaliseerde merknaam (voor SoQL-where clauses)
BRAND_QUERY_VARIANTS = {
    "LYNK & CO": ["LYNK&CO", "LYNK & CO", "LYNK &CO"],
    "FORD": ["FORD", "FORD-CNG-TECHNIK", "FORD CNG TECHNIK"],
    "BMW": ["BMW", "BMW I"],
    "VOLKSWAGEN": ["VOLKSWAGEN", "VW", "VOLKSWAGEN AG"],
}


def brand_where(brand):
    variants = BRAND_QUERY_VARIANTS.get(brand, [brand])
    return "(" + " OR ".join(f"merk='{q(v)}'" for v in variants) + ")"


def normalize_brand(merk):
    m = re.sub(r"\s+", " ", (merk or "").strip().upper())
    if m in BRAND_NORMALIZE:
        return BRAND_NORMALIZE[m]
    # lange varianten met suffix (BV/AG/NV) -> basis merk
    base = re.sub(r"\s+(AG|BV|NV|GMBH|PLC|LTD|CO\.|S\.A\.)$", "", m)
    if base in BRAND_NORMALIZE:
        return BRAND_NORMALIZE[base]
    return m


BRAND_DISPLAY = {
    "BMW": "BMW", "MG": "MG", "BYD": "BYD", "KIA": "Kia", "VW": "Volkswagen", "DS": "DS",
    "MINI": "MINI", "AUDI": "Audi", "OPEL": "Opel", "FIAT": "Fiat", "LYNK & CO": "Lynk & Co",
    "MERCEDES-BENZ": "Mercedes-Benz", "PEUGEOT": "Peugeot", "RENAULT": "Renault",
    "VOLVO": "Volvo", "TESLA": "Tesla", "HYUNDAI": "Hyundai", "SKODA": "Škoda",
    "VOLKSWAGEN": "Volkswagen", "TOYOTA": "Toyota", "MAZDA": "Mazda", "NISSAN": "Nissan",
    "FORD": "Ford", "CUPRA": "Cupra", "POLESTAR": "Polestar", "SEAT": "Seat", "CITROEN": "Citroën",
    "DACIA": "Dacia", "LEXUS": "Lexus", "JEEP": "Jeep", "SMART": "Smart", "PORSCHE": "Porsche",
    "ALFA ROMEO": "Alfa Romeo", "JAGUAR": "Jaguar", "LAND ROVER": "Land Rover", "XPENG": "XPeng",
    "ZEEKR": "Zeekr", "LEAPMOTOR": "Leapmotor", "GEELY": "Geely", "ORA": "Ora", "MAXUS": "Maxus",
    "SUZUKI": "Suzuki", "SUBARU": "Subaru", "HONDA": "Honda",
}


def brand_display(merk):
    m = normalize_brand(merk)
    if m in BRAND_DISPLAY:
        return BRAND_DISPLAY[m]
    return m.title()


# Expliciete merge-kaart: "merk|stam" -> canonieke stam (trim-varianten -> één modelpagina)
MERGE_MAP = {
    "cupra|born-58-62": "born", "cupra|born-60-63": "born",
    "cupra|born-77-82": "born", "cupra|born-79-84": "born",
    "volkswagen|id-3-pure": "id-3", "volkswagen|id-3-neo": "id-3",
    "volkswagen|id-4-pure": "id-4", "volkswagen|id-7-tourer": "id-7",
    "volkswagen|id-buzz-lr": "id-buzz",
    "mini|countryman-c": "countryman", "mini|countryman-cooper-se-all4": "countryman",
    "mini|countryman-se-all4": "countryman",
    "porsche|taycan-4": "taycan", "porsche|taycan-4s": "taycan",
    "porsche|taycan-turbo": "taycan", "porsche|taycan-gts": "taycan",
    "porsche|panamera-4": "panamera", "porsche|panamera-4s": "panamera",
    "porsche|panamera-turbo": "panamera",
    "audi|a5-220kw": "a5", "audi|a5-lim-220kw": "a5", "audi|a5-270kw": "a5",
    "audi|a6-av": "a6", "audi|a6-220kw": "a6", "audi|a6-270kw": "a6",
    "audi|q5-220kw": "q5", "audi|q5-270kw": "q5", "audi|q4-35": "q4",
    "audi|e-tron-s": "e-tron",
    "bmw|i4-m50": "i4", "bmw|i5-m60": "i5",
    "bmw|x3-30e": "x3", "bmw|x3-xdrive30e": "x3",
    "bmw|x1-xdrive25e": "x1", "bmw|x1-xdrive30e": "x1",
    "bmw|x5-xdrive45e": "x5", "bmw|x5-xdrive50e": "x5",
    "volvo|ex30-cross-country": "ex30",
    "volvo|v60-t6-twin-engine": "v60", "volvo|v60-t8-twin-engine": "v60",
    "volvo|xc60-t8-twin-engine": "xc60", "volvo|xc90-t8-twin-engine": "xc90",
    "volvo|xc40-t5-twin-engine": "xc40",
    "mercedes-benz|eqa-250": "eqa", "mercedes-benz|eqb-250": "eqb",
    "mercedes-benz|eqe-350": "eqe", "mercedes-benz|eqs-450": "eqs",
    "mercedes-benz|glc-400-with-eq-te": "glc",
    "toyota|prius-phv": "prius", "toyota|prius-phev": "prius",
    "bmw|i3s": "i3", "bmw|i3-rex": "i3",
    "hyundai|kona-kauai": "kona", "hyundai|tucson-ix35": "tucson", "hyundai|tuscon": "tucson",
    "mini|countryman-all4": "countryman",
    "suzuki|sx4-s-cross": "s-cross", "suzuki|sx4-suzuki-sx4-s-c": "s-cross", "suzuki|sx4": "s-cross",
    "audi|a3-phev": "a3", "audi|q3-200kw": "q3",
    "audi|a5-lim": "a5", "audi|a6-lim": "a6", "audi|a6-limousine": "a6", "audi|a5-limousine": "a5",
    "volvo|s60-t8-twin-engine": "s60", "volvo|s90-t8-twin-engine": "s90", "volvo|v90-t8-twin-engine": "v90",
    "porsche|macan-4": "macan", "porsche|macan-4s": "macan",
    "renault|arkana-megane-conquest": "arkana",
    # Wave 2-consolidatie: duplicate/trim-varianten -> ene canonieke modelpagina
    "hyundai|ioniq5": "ioniq-5",                       # Ioniq5 vs Ioniq 5 (spatie) -> ioniq-5
    "cupra|leon-sp": "leon",
    "seat|leon-sp": "leon-sportstourer",
    "mini|aceman-se": "aceman",
    "mercedes-benz|amg-gle": "gle", "mercedes-benz|amg-gle-53-4matic": "gle",
    "skoda|enyaq-rs": "enyaq",
    "porsche|macan-gts": "macan", "porsche|macan-turbo": "macan",
    "ds|3-crossback": "3", "ds|7-crossback": "7",
}

# Cross-brand merges: (merk, stam) -> (canoniek merk, canonieke stam)
CROSS_GROUP_MERGE = {
    ("SEAT", "cupra-leon-sportstourer"): ("CUPRA", "leon"),
}

# Generieke trim-suffix regels bovenop MERGE_MAP
MERGE_RES = [
    re.compile(r"-\d{2,3}kw$", re.I),          # a5-220kw
    re.compile(r"-\d{2}-\d{2}$"),              # born-58-62 (kWh-raster)
    re.compile(r"-\d{2,3}$"),                 # q4-35, eqa-250 (aliased, opassen: 208/2008 sig. modelnummers)
]

# Basissen die gebroken/generieke RDW-rijen zijn -> uitsluiten
EXCLUDE_BASES = {"rs", "amg", "eq", "gt"}  # bv. "Audi RS", "Mercedes 300"
EXCLUDE_EXACT = {("audi", "rs"), ("mercedes-benz", "300"), ("mercedes-benz", "200"),
                 ("mercedes-benz", "190"), ("bmw", "m"), ("audi", "a")}


def canonical_base(brand, base):
    """Canonieke stam van een model binnen een merk (merge van trim-varianten)."""
    key = f"{brand}|{base}".lower()
    if key in MERGE_MAP:
        return MERGE_MAP[key]
    # vermogenssuffix is altijd een trim: a5-220kw -> a5, q3-200kw -> q3
    cand = re.sub(r"-\d{2,3}kw$", "", base, flags=re.I)
    if cand != base and f"{brand}|{cand}".lower() not in MERGE_MAP:
        return cand
    return base


# Trim-frazes die van het einde van een modelnaam af gaan (bv. "Q4 45 E-TRON" -> "Q4").
TRIM_SUFFIX_RE = re.compile(
    r"\s*[- ]?(?:E-?)?(?:TRON\d*|HYBRID\s?\d*|TECH(?:\s?(?:ELECTRIC|PLUG-?IN))?|TFSI-?E|TSIE|TDI|TSI|TFSI|"
    r"XDRIVE\d*I?|EDRIVE\d*|4DRIVE|QUATTRO|SPORTBACK|AVANT|SB|PERFORMANCE|IPERFORMANCE|VZ|COUPE|SUV|SURF|DM-?I|"
    r"PLUG-?IN|RECHARGE|ELECTRIC|SPORT|SPORTLINE|S-LINE|LINE|STYLE|ADVANCE|BUSINESS|EXECUTIVE|PREMIUM|COMFORT|ACTIVE|"
    r"DYNAMIC|LIVE|PLUS|MAX|EDITION|LAUNCH|SIGNATURE|GT|GTX|PRO|4MOTION|4MATIC|AWD|4X4|BENZINE|DIESEL|AUTOMAAT|"
    r"DSG|KW|PK|PS|KWH)\s*$",
    flags=re.IGNORECASE,
)
TRIM_TRAILING_NUM_RE = re.compile(r"[- ](\d{2,3}\+?)$")


def clean_model_name(merk, handelsbenaming):
    """Basis modelnaam zonder merk en trim: 'Q4 45 E-TRON' -> 'Q4', 'ID.3 PRO' -> 'ID.3'."""
    name = handelsbenaming.strip().upper()
    # garbled RDW-rijen opschonen
    if "SUZUKI SX4" in name:
        name = "SX4 S-CROSS"
    name = re.sub(r"[, ]+KAUAII$", "", name, flags=re.I)
    name = re.sub(r"\s*\([^)]*\)\s*", " ", name)  # (E-TECH HYBRID) e.d. verwijderen
    name = re.sub(r"\s+", " ", name).strip()
    if name in ("MODEL S", "MODEL X", "MODEL 3", "MODEL Y"):
        return name
    merk_norm = re.sub(r"[^A-Z0-9]", "", normalize_brand(merk))
    name_norm = re.sub(r"[^A-Z0-9]", "", name)
    if name_norm.startswith(merk_norm) and len(name_norm) > len(merk_norm) and merk_norm:
        norm_i = 0
        end = 0
        for idx, ch in enumerate(name):
            c = re.sub(r"[^A-Z0-9]", "", ch.upper())
            if c and norm_i < len(merk_norm) and c == merk_norm[norm_i]:
                norm_i += 1
                end = idx + 1
        if norm_i == len(merk_norm):
            name = name[end:].strip()
    prev = None
    while prev != name and len(name.strip()) > 2:
        prev = name
        cand = TRIM_SUFFIX_RE.sub("", name)
        m = TRIM_TRAILING_NUM_RE.search(cand)
        if m and int(m.group(1).rstrip("+")) >= 40:
            head = cand[: m.start()].strip(" -")
            if len(head) >= 2 and re.search(r"[A-Z]", head):
                cand = head
        cand = cand.strip(" -")
        if not re.search(r"[A-Z0-9]", cand):
            break
        name = cand
    tokens = name.split()
    if len(tokens) > 1:
        out = []
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if TRIM_SUFFIX_RE.fullmatch(t + " ") or t.upper() in ("S", "E", "KW", "PK", "PS", "KWH", "PHEV", "HEV", "EV"):
                i += 1
                continue
            if re.match(r"^\d{2,4}\+?$", t) and i + 1 < len(tokens) and tokens[i + 1].upper() in ("KW", "PK", "PS", "KWH"):
                i += 2
                continue
            out.append(t)
            i += 1
        if out:
            while len(out) > 1 and re.match(r"^\d{2,3}\+?$", out[-1]) and int(out[-1].rstrip("+")) >= 40:
                out.pop()
            name = " ".join(out)
    name = name.strip() or handelsbenaming.strip().upper()
    # BMW i-modellen: I4 -> i4 (gebeurt in display), hier blijft de stam uppercase
    return name


KNOWN_ACRONYMS = {"E-TRON", "GTI", "GTD", "AMG", "RS", "EV", "PHEV", "HEV", "SUV", "GT", "S", "X", "Q",
                    "GLC", "GLA", "GLE", "GLB", "GLS", "EQA", "EQB", "EQC", "EQE", "EQS", "GTE", "XCEED",
                    "CR-V", "HR-V", "ID"}

# Vaste display-casing (voorkomt regressies als C-hr / Mach-e / QASHQAI)
DISPLAY_FIXES = {"C-HR": "C-HR", "MACH-E": "Mach-E", "QASHQAI": "Qashqai"}


def display_token(tok):
    t = tok.upper()
    if t in DISPLAY_FIXES:
        return DISPLAY_FIXES[t]
    if t in KNOWN_ACRONYMS:
        return t
    if re.fullmatch(r"I[X]?\d?[A-Z]?", t) and len(t) <= 4 and t != "ID":  # I3->i3, I4->i4, IX->iX, I3S->i3s
        return "i" + t[1:]
    if t.startswith("I-"):  # I-PACE -> I-Pace
        return "I-" + t[2:].capitalize()
    if len(t) <= 2 and t.isalpha():
        return t
    if t.endswith(".") and len(t) <= 4:
        return t  # ID.
    if any(c.isdigit() for c in t):
        m3 = re.match(r"^(\d+)([A-Z]{1,2})$", t)
        if m3:  # 50E -> 50e, 330E -> 330e
            return m3.group(1) + m3.group(2).lower()
        m = re.match(r"^([A-Z]*\d+[A-Z0-9.\-]*?)([A-Z]{1,2}\+?)$", t)
        if m and len(t) >= 5 and not re.search(r"\d", m.group(2)):
            return m.group(1) + m.group(2).lower()
        m2 = re.match(r"^([A-Z]{3,})(\d+)$", t)
        if m2:
            return m2.group(1).capitalize() + " " + m2.group(2)
        return t
    return tok.capitalize()


def display_model(name):
    return " ".join(display_token(t) for t in name.split())


# ----------------------------------------------------------------------------
# Brandstofclassificatie (EV / PHEV / HEV / BENZINE / DIESEL) via 8ys7-d773
# ----------------------------------------------------------------------------

HYBRID_CLASSES = {"OVC-HEV", "NOVC-HEV", "HEV", "MHEV"}


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def classify_fuel(rows):
    """rows: 8ys7-d773 records voor sample-kentekens van één modelgroep.

    Geeft (fuel, kwh_per_100km, l_per_100km, deeltjes_mg_km, powertrains) terug.
    """
    if not rows:
        return None, None, None, None, {}
    per_car = {}
    for r in rows:
        k = r.get("kenteken")
        if not k:
            continue
        c = per_car.setdefault(k, {"fuels": set(), "klasse": "", "el_verbruik": False, "el_range": False})
        f = r.get("brandstof_omschrijving")
        if f:
            c["fuels"].add(f)
        kl = (r.get("klasse_hybride_elektrisch_voertuig") or "").upper()
        if kl:
            c["klasse"] = kl
        if (_num(r.get("elektriciteitsverbruik_volledig_elektrisch")) or 0) > 0 or \
           (_num(r.get("elektrisch_verbruik_enkel_elektrisch_wltp")) or 0) > 0:
            c["el_verbruik"] = True
        # actieradius_extern_oplaadbaar > 0 => extern oplaadbaar (plug-in)
        if (_num(r.get("actieradius_extern_oplaadbaar")) or 0) > 0:
            c["el_range"] = True

    votes = {"EV": 0, "PHEV": 0, "HEV": 0, "BENZINE": 0, "DIESEL": 0}
    for c in per_car.values():
        fset = c["fuels"]
        if not fset:
            continue
        has_el = bool(fset & {"Elektriciteit", "Waterstof"})
        if has_el and len(fset) == 1:
            votes["EV"] += 1
        elif "Diesel" in fset:
            votes["DIESEL"] += 1  # ook diesel+elektrisch: dieseltoeslag blijft gelden
        elif has_el and "Benzine" in fset:
            plug_in = c["klasse"] == "OVC-HEV" or c["el_verbruik"] or c["el_range"]
            votes["PHEV" if plug_in else "HEV"] += 1
        elif fset == {"Benzine"}:
            votes["HEV" if c["klasse"] in HYBRID_CLASSES else "BENZINE"] += 1
        elif fset == {"LPG"} or "LPG" in fset:
            votes["BENZINE"] += 1  # LPG praktisch als benzine; geen aparte toeslag in MRB
        else:
            votes["BENZINE"] += 1

    fuel = max(votes, key=lambda k: votes[k])
    if votes[fuel] == 0:
        return None, None, None, None, votes
    total = sum(votes.values())
    electric = votes["EV"] + votes["PHEV"] + votes["HEV"]
    if fuel in ("BENZINE", "DIESEL") and electric >= 2 and electric >= 0.10 * total:
        # dual-powertrain model (bv. Volvo V60/XC90, Audi A5, Renault Captur):
        # de electrische variant is voor deze site leidend, met powertrains als transparency
        fuel = max(("EV", "PHEV", "HEV"), key=lambda k: votes[k])

    def avg_of(field):
        vals = [v for v in (_num(r.get(field)) for r in rows) if v is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    kwh = avg_of("elektriciteitsverbruik_volledig_elektrisch") or avg_of("elektrisch_verbruik_enkel_elektrisch_wltp") or avg_of("elektriciteitsverbruik_gewogen_gecombineerd")
    if kwh and kwh > 40:  # RDW WLTP-veld is Wh/km -> kWh/100km
        kwh = round(kwh / 10, 1)
    liters = avg_of("brandstofverbruik_gecombineerd") or avg_of("brandstof_verbruik_gecombineerd_wltp") or avg_of("brandstofverbruik_gewogen_gecombineerd")
    deeltjes = avg_of("uitstoot_deeltjes_licht")
    return fuel, kwh, liters, deeltjes, votes


# ----------------------------------------------------------------------------
# Stap 1: modelgroepen (merk + handelsbenaming -> samengevoegd per canonieke stam)
# ----------------------------------------------------------------------------

def fetch_model_groups(limit_groups):
    rows = soql(
        RES_VEHICLES,
        select="merk, handelsbenaming, count(kenteken) as cnt, min(massa_rijklaar) as minm, "
               "avg(massa_rijklaar) as avgm, max(massa_rijklaar) as maxm, "
               "maximum_trekken_massa_geremd as geremd, maximum_massa_trekken_ongeremd as ongeremd",
        where="voertuigsoort='Personenauto' AND datum_eerste_toelating >= '20180101' AND massa_rijklaar IS NOT NULL",
        group="merk, handelsbenaming, maximum_trekken_massa_geremd, maximum_massa_trekken_ongeremd",
        order="cnt DESC",
        limit=limit_groups,
    )
    merged = {}
    for r in rows:
        try:
            merk = normalize_brand(r.get("merk") or "")
            hb = (r.get("handelsbenaming") or "").strip().upper()
            cnt = int(r["cnt"])
            minm, avgm, maxm = float(r["minm"]), float(r["avgm"]), float(r["maxm"])
            geremd, ongeremd = _num(r.get("geremd")), _num(r.get("ongeremd"))
        except (KeyError, TypeError, ValueError):
            continue
        if not merk or not hb:
            continue
        base = canonical_base(merk, slugify(clean_model_name(merk, hb)))
        # bewaar de leesbare basis (zonder slug-streepjes) voor display
        base_disp = clean_model_name(merk, hb)
        base = canonical_base(merk, slugify(base_disp))
        disp = canonical_base(merk, slugify(base_disp))
        # cross-brand merge (bv. Seat "Cupra Leon Sportstourer" -> Cupra Leon)
        if (merk, disp) in CROSS_GROUP_MERGE:
            merk, disp = CROSS_GROUP_MERGE[(merk, disp)]
            base = disp
        key = (merk, disp)
        canon_slug = disp.lower()
        if (merk.lower(), canon_slug) in EXCLUDE_EXACT or canon_slug in EXCLUDE_BASES:
            continue
        if merk == "MERCEDES-BENZ" and canon_slug.isdigit():
            continue  # garbled numerieke restcodes zoals 300/400/580
        if key in merged:
            g = merged[key]
            tot = g["count"] + cnt
            g["avgMassa"] = (g["avgMassa"] * g["count"] + avgm * cnt) / tot
            g["count"] = tot
            g["minMassa"] = min(g["minMassa"], minm)
            g["maxMassa"] = max(g["maxMassa"], maxm)
            g["handelsbenamingen"].append({"hb": hb, "cnt": cnt, "avgm": avgm})
            # trekgewicht: max van de gerapporteerde (numerieke) waarden; None = niet gerapporteerd
            if geremd is not None:
                g["maxGeremd"] = geremd if g.get("maxGeremd") is None else max(g["maxGeremd"], geremd)
            if ongeremd is not None:
                g["maxOngeremd"] = ongeremd if g.get("maxOngeremd") is None else max(g["maxOngeremd"], ongeremd)
        else:
            merged[key] = {
                "merk": merk,
                "base": base_disp,
                "baseSlug": disp,
                "handelsbenamingen": [{"hb": hb, "cnt": cnt, "avgm": avgm}],
                "count": cnt,
                "minMassa": minm,
                "avgMassa": avgm,
                "maxMassa": maxm,
                "maxGeremd": geremd,
                "maxOngeremd": ongeremd,
            }
    out = sorted(merged.values(), key=lambda g: -g["count"])
    for g in out:
        # toon de "kale" modelnaam (bv. Born, Countryman, ID.3) als die bestaat in de groep
        cands = [h for h in g["handelsbenamingen"]
                 if slugify(clean_model_name(g["merk"], h["hb"])) == g["baseSlug"]]
        pool = cands or g["handelsbenamingen"]
        biggest = max(pool, key=lambda h: h["cnt"])
        g["base"] = clean_model_name(g["merk"], biggest["hb"])
    return out


def fetch_sample_kentekens(group, n=6):
    hbs = ",".join(f"'{q(h['hb'])}'" for h in group["handelsbenamingen"][:30])
    rows = soql(
        RES_VEHICLES,
        select="kenteken, massa_rijklaar, datum_eerste_toelating",
        where=f"{brand_where(group['merk'])} AND handelsbenaming IN ({hbs}) AND massa_rijklaar IS NOT NULL",
        limit=n,
    )
    return [r["kenteken"] for r in rows if r.get("kenteken")]


def fetch_fuel_rows(kentekens):
    if not kentekens:
        return []
    ks = ",".join(f"'{q(k)}'" for k in kentekens)
    return soql(
        RES_FUEL,
        select=("kenteken, brandstof_omschrijving, klasse_hybride_elektrisch_voertuig, "
                "elektriciteitsverbruik_volledig_elektrisch, elektrisch_verbruik_enkel_elektrisch_wltp, "
                "actieradius, actieradius_extern_oplaadbaar, elektriciteitsverbruik_gewogen_gecombineerd, "
                "brandstofverbruik_gecombineerd, brandstof_verbruik_gecombineerd_wltp, "
                "brandstofverbruik_gewogen_gecombineerd, uitstoot_deeltjes_licht"),
        where=f"kenteken IN ({ks})",
        limit=len(kentekens) * 4,
    )


def fuel_check_group(group, extra_kentekens=0):
    # grotere groepen -> grotere sample, zodat hybride varianten (klein aandeel) toch worden gezien
    n = min(80, 20 + group["count"] // 300) + extra_kentekens
    ks = fetch_sample_kentekens(group, n=n)
    if not ks:
        return None
    rows = fetch_fuel_rows(ks)
    if not rows and extra_kentekens < 20:
        return fuel_check_group(group, extra_kentekens=extra_kentekens + 20)
    return classify_fuel(rows)


# ----------------------------------------------------------------------------
# Stap 2: EV/PHEV/HEV modellen
# ----------------------------------------------------------------------------

def trim_label(merk, hb):
    """Leesbaar label voor een echte trim-rij (bv. 'ID.3 PRO' -> 'ID.3 Pro')."""
    name = hb.strip().upper()
    merk_norm = re.sub(r"[^A-Z0-9]", "", normalize_brand(merk))
    name_norm = re.sub(r"[^A-Z0-9]", "", name)
    if merk_norm and name_norm.startswith(merk_norm) and len(name_norm) > len(merk_norm):
        norm_i, end = 0, 0
        for idx, ch in enumerate(name):
            c = re.sub(r"[^A-Z0-9]", "", ch.upper())
            if c and norm_i < len(merk_norm) and c == merk_norm[norm_i]:
                norm_i += 1
                end = idx + 1
        if norm_i == len(merk_norm):
            name = name[end:].strip()
    return display_model(name) or hb


def build_variants(merk, g):
    """Tot 6 echte RDW-trimvarianten ( handelsbenaming + gemiddelde massa ), op count DESC."""
    rows = sorted(g["handelsbenamingen"], key=lambda h: -h["cnt"])
    seen = set()
    variants = []
    for h in rows:
        lbl = trim_label(merk, h["hb"])
        if lbl.lower() in seen:
            continue
        seen.add(lbl.lower())
        variants.append({"label": lbl, "massaRijklaar": int(round(h["avgm"]))})
        if len(variants) >= 6:
            break
    # altijd de gemiddelde massa als variant guarantees
    avg = int(round(g["avgMassa"]))
    if not any(v["massaRijklaar"] == avg for v in variants):
        variants.append({"label": "Gemiddeld", "massaRijklaar": avg})
    return variants[:6]


def model_dict_from_group(g, fuel, kwh, liters, deeltjes, powertrains):
    merk_slug = slugify(g["merk"])
    model_slug = g.get("baseSlug") or slugify(g["base"])
    primary = fuel
    also = [
        {"fuel": f, "count": n}
        for f, n in sorted(powertrains.items(), key=lambda kv: -kv[1])
        if f != primary and n >= 3
    ]
    return {
        "slug": f"{merk_slug}/{model_slug}",
        "merk": brand_display(g["merk"]),
        "merkSlug": merk_slug,
        "model": display_model(g["base"]),
        "modelSlug": model_slug,
        "fuel": primary,
        "count": g["count"],
        "massaRijklaar": {
            "min": int(round(g["minMassa"])),
            "avg": int(round(g["avgMassa"])),
            "max": int(round(g["maxMassa"])),
        },
        "variants": build_variants(g["merk"], g),
        "verbruik": {"kwhPer100km": kwh, "lPer100km": liters, "deeltjesMgKm": deeltjes},
        # RDW trekgewicht (null = niet gerapporteerd; 0 = expliciet geen trekgewicht)
        "trekgewicht": {"geremdKg": g.get("maxGeremd"), "ongeremdKg": g.get("maxOngeremd")},
        **({"alsoAvailableAs": also} if also else {}),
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
    print(f"[1/3] Modelgroepen (samengevoegd per canonieke stam): {len(groups)} (sample={sample})")

    models = []
    seen = set()

    def add(g, res):
        fuel, kwh, liters, deeltjes, pt = res
        if fuel not in ("EV", "PHEV", "HEV"):
            return False
        m = model_dict_from_group(g, fuel, kwh, liters, deeltjes, pt)
        if m["slug"] in seen:
            return False
        seen.add(m["slug"])
        models.append(m)
        return True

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
        print(f"  gecheckt {min(i + CHUNK, len(groups))}/{len(groups)}, EV/PHEV/HEV: {len(models)}")

    if not sample:
        ensured = set()
        for merk, hb in ENSURE_MODELS:
            if len(models) >= 350:
                break
            brand = normalize_brand(merk)
            base = canonical_base(brand, slugify(clean_model_name(brand, hb)))
            if f"{slugify(brand)}/{base}" in seen:
                continue
            g = find_group_fuzzy(brand, base)
            if not g:
                print(f"  ENSURE ontbreekt: {brand} {hb}")
                continue
            res = fuel_check_cached(g)
            if res is not None and add(g, res):
                ensured.add(f"{slugify(brand)}/{base}")

    models.sort(key=lambda m: -m["count"])
    final = models[:target]
    final += [m for m in models[target:] if m["slug"] in ensured]
    models = final
    fuels = {}
    for m in models:
        fuels[m["fuel"]] = fuels.get(m["fuel"], 0) + 1
    print(f"[2/3] Modellen: {len(models)} {fuels} (HTTP-requests naar RDW: {REQUEST_COUNT})")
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

EXTRA_COMPARISON_PAIRS = [
    ("SKODA", "ENYAQ", "SKODA", "OCTAVIA"),
    ("VOLVO", "EX90", "VOLVO", "XC90"),
    ("VOLVO", "EC40", "VOLVO", "XC40"),
    ("FORD", "MUSTANG MACH-E", "FORD", "KUGA"),
    ("TESLA", "MODEL Y", "VOLKSWAGEN", "TIGUAN"),
    ("HYUNDAI", "KONA", "HYUNDAI", "KONA"),
    ("KIA", "SPORTAGE", "KIA", "SPORTAGE"),
    ("BYD", "ATTO 3", "BYD", "ATTO 3"),
    ("RENAULT", "MEGANE", "RENAULT", "MEGANE"),
    ("PEUGEOT", "E-208", "PEUGEOT", "208"),
    # Wave 3: high-traction 2026-2027 modellen + EV-vs-EV / PHEV-vs-EV
    ("SKODA", "EPIQ", "SKODA", "KAMIQ"),
    ("CUPRA", "RAVAL", "SEAT", "IBIZA"),
    ("HYUNDAI", "INSTER", "HYUNDAI", "I10"),
    ("OPEL", "FRONTERA", "OPEL", "CROSSLAND"),
    ("ZEEKR", "7X", "VOLVO", "XC60"),
    ("LEAPMOTOR", "B10", "KIA", "SPORTAGE"),
    ("VOLVO", "EX30", "VOLVO", "EX40"),   # EV vs EV
    ("BYD", "ATTO 2", "BYD", "ATTO 3"),   # PHEV (OVC-HEV) vs EV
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
# Stap 3: vergelijkingen EV vs. conventioneel equivalent
# ----------------------------------------------------------------------------

def find_group_fuzzy(merk, base_slug):
    brand = normalize_brand(merk)
    rows = soql(
        RES_VEHICLES,
        select="merk, handelsbenaming, count(kenteken) as cnt, min(massa_rijklaar) as minm, "
               "avg(massa_rijklaar) as avgm, max(massa_rijklaar) as maxm",
        where=f"voertuigsoort='Personenauto' AND {brand_where(brand)} AND massa_rijklaar IS NOT NULL",
        group="merk, handelsbenaming",
        order="cnt DESC",
        limit=400,
    )
    merged = {}
    for r in rows:
        try:
            hb = (r.get("handelsbenaming") or "").strip().upper()
            base = canonical_base(brand, slugify(clean_model_name(brand, hb)))
            if base != base_slug:
                continue
            cnt = int(r["cnt"])
            g = merged.setdefault(base, {
                "merk": brand, "base": clean_model_name(brand, hb), "baseSlug": base,
                "handelsbenamingen": [], "count": 0,
                "minMassa": 1e9, "avgMassa": 0.0, "maxMassa": 0.0, "_w": 0,
            })
            g["handelsbenamingen"].append({"hb": hb, "cnt": cnt, "avgm": float(r["avgm"])})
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
    cands = [h for h in best["handelsbenamingen"]
             if slugify(clean_model_name(best["merk"], h["hb"])) == best["baseSlug"]]
    pool = cands or best["handelsbenamingen"]
    biggest = max(pool, key=lambda h: h["cnt"])
    best["base"] = clean_model_name(best["merk"], biggest["hb"])
    return best


def build_comparisons(ev_models):
    by_base = {(m["merkSlug"], m["modelSlug"]): m for m in ev_models}
    comparisons = []
    seen_slugs = set()

    def resolve_ev(merk, hb):
        brand = normalize_brand(merk)
        base = canonical_base(brand, slugify(clean_model_name(brand, hb)))
        m = by_base.get((slugify(brand), base))
        if m and m["fuel"] in ("EV", "PHEV"):   # PHEV-zijde (bv. BYD ATTO 2) mag ook als linkerzijde
            return m
        g = find_group_fuzzy(brand, base)
        if not g:
            return None
        res = fuel_check_cached(g)
        if not res or res[0] not in ("EV", "PHEV"):
            return None
        built = model_dict_from_group(g, *res)
        # altijd de canonieke slug uit de einlijst gebruiken (anders 404)
        canon = by_base.get((built["merkSlug"], built["modelSlug"]))
        return canon if canon else built

    final_slugs = {m["slug"] for m in ev_models}

    def try_pair(ev_merk, ev_hb, bz_merk, bz_hb):
        ev = resolve_ev(ev_merk, ev_hb)
        if ev is None or ev["slug"] not in final_slugs:
            return None  # EV-pagina bestaat niet (meer) -> geen broken link
        bz_brand = normalize_brand(bz_merk)
        bz = find_group_fuzzy(bz_brand, canonical_base(bz_brand, slugify(clean_model_name(bz_brand, bz_hb))))
        if bz is None:
            return None
        res = fuel_check_cached(bz)
        if res is None:
            return None
        bz_fuel, bz_kwh, bz_l, _d, _pt = res
        # EV-vs-EV (bv. Volvo EX30 vs EX40): alleen als het echt een ander model is
        ev_is_ev = ev.get("fuel", "EV") == "EV"
        if bz_fuel == "EV" and bz["baseSlug"] != ev["modelSlug"] and ev_is_ev:
            slug = f"{ev['merkSlug']}-{ev['modelSlug']}-vs-{slugify(bz_brand)}-{bz['baseSlug']}"
            if slug in seen_slugs:
                return None
            seen_slugs.add(slug)
            return {
                "slug": slug,
                "ev": {
                    "slug": ev["slug"],
                    "merk": ev["merk"],
                    "model": ev["model"],
                    "massaRijklaar": ev["massaRijklaar"]["avg"],
                    "verbruikKwhPer100km": ev["verbruik"]["kwhPer100km"] or 18.0,
                },
                "conventioneel": {
                    "merk": brand_display(bz_brand),
                    "model": display_model(bz["base"]),
                    "massaRijklaar": int(round(bz["avgMassa"])),
                    "brandstof": "EV",                      # beide EV: 30% korting t/m 2028
                    "verbruikKwhPer100km": round(bz_kwh, 1) if bz_kwh else 18.0,
                    "verbruikLPer100km": None,
                },
            }
        if bz_fuel not in ("BENZINE", "DIESEL", "HEV", "PHEV"):
            return None
        slug = f"{ev['merkSlug']}-{ev['modelSlug']}-vs-{slugify(bz_brand)}-{bz['baseSlug']}"
        if slug in seen_slugs:
            return None
        seen_slugs.add(slug)
        ev_entry = {
            "slug": ev["slug"],
            "merk": ev["merk"],
            "model": ev["model"],
            "massaRijklaar": ev["massaRijklaar"]["avg"],
            "verbruikKwhPer100km": ev["verbruik"]["kwhPer100km"] or 18.0,
        }
        if ev.get("fuel", "EV") != "EV":
            ev_entry["fuel"] = ev["fuel"]   # PHEV-zijde: 100% tarief (geen EV-korting)
        return {
            "slug": slug,
            "ev": ev_entry,
            "conventioneel": {
                "merk": brand_display(bz_brand),
                "model": display_model(bz["base"]),
                "massaRijklaar": int(round(bz["avgMassa"])),
                "verbruikLPer100km": bz_l or 6.5,
                "brandstof": bz_fuel if bz_fuel in ("BENZINE", "DIESEL") else "BENZINE",
            },
        }

    for ev_merk, ev_hb, bz_merk, bz_hb in COMPARISON_PAIRS + EXTRA_COMPARISON_PAIRS:
        if len(comparisons) >= 60:
            break
        comp = try_pair(ev_merk, ev_hb, bz_merk, bz_hb)
        if comp is not None:
            comparisons.append(comp)
    print(f"[3/3] Vergelijkingen: {len(comparisons)} (HTTP-requests naar RDW: {REQUEST_COUNT})")
    return comparisons


# ----------------------------------------------------------------------------
# Stap 4: tarieven (wettelijke parameters, 12 provincies)
# ----------------------------------------------------------------------------

def build_tariffs():
    return {
        "dataStand": "2026/2027",
        "bron": "Wet MRB 1994 + Art. 222 Provinciewet; opcenten per 1-1-2026 / 1-1-2027 (provinciale besluiten & CBS dec. 2026)",
        "provincies": [
            {"slug": "noord-holland", "naam": "Noord-Holland", "opcenten2026": 82.1, "opcenten2027": 82.1, "status": "confirmed"},
            {"slug": "overijssel", "naam": "Overijssel", "opcenten2026": 82.2, "opcenten2027": 84.4, "status": "confirmed"},
            {"slug": "zeeland", "naam": "Zeeland", "opcenten2026": 84.4, "opcenten2027": 84.4, "status": "confirmed"},
            {"slug": "flevoland", "naam": "Flevoland", "opcenten2026": 84.7, "opcenten2027": 85.5, "status": "confirmed"},
            {"slug": "utrecht", "naam": "Utrecht", "opcenten2026": 86.4, "opcenten2027": 88.2, "status": "confirmed"},
            {"slug": "noord-brabant", "naam": "Noord-Brabant", "opcenten2026": 87.0, "opcenten2027": 89.2, "status": "confirmed"},
            {"slug": "limburg", "naam": "Limburg", "opcenten2026": 88.5, "opcenten2027": 92.0, "status": "confirmed"},
            {"slug": "drenthe", "naam": "Drenthe", "opcenten2026": 92.0, "opcenten2027": 92.0, "status": "confirmed"},
            {"slug": "friesland", "naam": "Friesland", "opcenten2026": 92.1, "opcenten2027": 94.4, "status": "confirmed"},
            {"slug": "groningen", "naam": "Groningen", "opcenten2026": 95.7, "opcenten2027": 95.7, "status": "confirmed"},
            {"slug": "gelderland", "naam": "Gelderland", "opcenten2026": 98.3, "opcenten2027": 101.5, "status": "confirmed"},
            {"slug": "zuid-holland", "naam": "Zuid-Holland", "opcenten2026": 104.4, "opcenten2027": 106.3, "status": "confirmed"},
        ],
    }


# ----------------------------------------------------------------------------
# Stap 5: redirects.json (oude slugs -> canoniek, incl. alle GSC-URL's uit docs/*.zip)
# ----------------------------------------------------------------------------

def _load_old_json(name):
    path = os.path.join(DATA_DIR, name)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def gsc_urls():
    """Alle pagina-URL's uit de GSC-rapporten in docs/*.zip."""
    urls = set()
    if not os.path.isdir(DOCS_DIR):
        return urls
    for fn in os.listdir(DOCS_DIR):
        if not fn.endswith(".zip"):
            continue
        try:
            with zipfile.ZipFile(os.path.join(DOCS_DIR, fn)) as zf:
                if "Pages.csv" not in zf.namelist():
                    continue
                text = zf.read("Pages.csv").decode("utf-8-sig")
            for row in csv.reader(io.StringIO(text)):
                if row and row[0].startswith("https://"):
                    urls.add(row[0].strip())
        except Exception as e:  # noqa: BLE001
            print(f"  LET OP: kon {fn} niet lezen: {e}")
    return urls


def build_redirects(old_models, old_comparisons, new_models, new_comparisons):
    new_slugs = {m["slug"] for m in new_models}
    new_comp_slugs = {c["slug"] for c in new_comparisons}
    # index nieuwe modellen per merk op canonieke stam
    by_brand_base = {}
    for m in new_models:
        by_brand_base.setdefault((m["merkSlug"], m["modelSlug"]), m)

    redirects = {}

    def target_for_old_model(old):
        old_merk_slug = old.get("merkSlug") or ""
        old_model_slug = old.get("modelSlug") or ""
        # 1) exacte match op merk+model slug
        cand = f"{old_merk_slug}/{old_model_slug}"
        if cand in new_slugs:
            return None
        # 2) genormaliseerde merknaam (bmw-i -> bmw, lynk-co ost lynk-co)
        brand_map = {"bmw-i": "bmw"}
        brand = brand_map.get(old_merk_slug, old_merk_slug)
        # 3) merge-kaart toepassen op de oude stam
        base = old_model_slug
        for src, dst in MERGE_MAP.items():
            b, s = src.split("|", 1)
            if b == brand and s == base:
                base = dst
                break
        cand2 = f"{brand}/{base}"
        if cand2 in new_slugs:
            return f"/auto/{cand2}/"
        # 4) fuzzy: zelfde merk, zelfde canonieke stam
        for (ms, bs), m in by_brand_base.items():
            if ms == brand and bs == base:
                return f"/auto/{m['slug']}/"
        # 5) fallback: merk-hub (Wave 3) of modellen-index
        return f"/auto/{brand}/" if any(m["merkSlug"] == brand for m in new_models) else "/modellen/"

    if old_models:
        for old in old_models:
            t = target_for_old_model(old)
            if t and f"/auto/{old['slug']}/" != t:
                redirects[f"/auto/{old['slug']}/"] = t

    if old_comparisons:
        for old in old_comparisons:
            old_slug = old.get("slug", "")
            if not old_slug or old_slug in new_comp_slugs:
                continue
            redirects[f"/vergelijk/{old_slug}/"] = "/vergelijkingen/"

    # GSC-URL's uit docs/*.zip: elke /auto/ URL moet óf canoniek bestaan óf een redirect hebben
    added = 0
    for url in gsc_urls():
        m = re.match(r"https://ev-wegenbelasting\.nl(/auto/[^?#]+?)/?$", url)
        if not m:
            continue
        path = m.group(1) + "/"
        slug = path[len("/auto/"):-1]
        if slug in new_slugs:
            continue
        if path in redirects:
            continue
        t = target_for_old_model({"merkSlug": slug.split("/")[0], "modelSlug": slug.split("/")[1] if "/" in slug else "", "slug": slug})
        redirects[path] = t or "/modellen/"
        added += 1
    if added:
        print(f"  redirects aangevuld vanuit GSC-rapporten: +{added}")

    # redirect-doelen moeten zelf bestaan (anders naar modellen-index)
    for k in list(redirects):
        t = redirects[k]
        if t.startswith("/auto/"):
            ts = t[len("/auto/"):-1]
            if ts not in new_slugs:
                brand = ts.split("/")[0]
                redirects[k] = f"/auto/{brand}/" if any(m["merkSlug"] == brand for m in new_models) else "/modellen/"
    return redirects


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sample", action="store_true", help="snelle sample (paar modellen)")
    args = ap.parse_args()

    t0 = time.time()
    old_models = _load_old_json("ev-models.json")
    old_comparisons = _load_old_json("comparisons.json")
    if args.sample:
        old_models = None  # bij sample geen redirects slopen
        old_comparisons = None

    ev_models = build_ev_models(sample=args.sample)
    comparisons = build_comparisons(ev_models)
    tariffs = build_tariffs()
    redirects = build_redirects(old_models, old_comparisons, ev_models, comparisons) if not args.sample else {}

    with open(os.path.join(DATA_DIR, "ev-models.json"), "w", encoding="utf-8") as f:
        json.dump(ev_models, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA_DIR, "comparisons.json"), "w", encoding="utf-8") as f:
        json.dump(comparisons, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA_DIR, "mrb-tariffs.json"), "w", encoding="utf-8") as f:
        json.dump(tariffs, f, ensure_ascii=False, indent=1)
    with open(os.path.join(DATA_DIR, "redirects.json"), "w", encoding="utf-8") as f:
        json.dump(redirects, f, ensure_ascii=False, indent=1, sort_keys=True)

    print(f"Klaar in {time.time() - t0:.0f}s, {REQUEST_COUNT} HTTP-requests")
    print(f"  ev-models.json: {len(ev_models)} modellen")
    print(f"  comparisons.json: {len(comparisons)} paren")
    print(f"  redirects.json: {len(redirects)} redirects")
    print(f"  mrb-tariffs.json: {len(tariffs['provincies'])} provincies")


if __name__ == "__main__":
    main()
