#!/usr/bin/env python3
"""Demokratisk forberedelse — dine svar på Folketingets forslag mod partiernes stemmer.

User-spec 2026-11-04: "forberede mig til næste folketingsvalg så jeg stemmer på
dem jeg har været mest enig med i valgperioden". Valg (samme dag): 1a spørg FØR
Folketinget stemmer, 2a Neutral tæller ikke med, 3b lovforslag OG
beslutningsforslag, 4a AI via HA's ai_task — skåret ned samme dag ("hold øje
med costs!"): AI skriver KUN one-lineren til den sag der pushes (scripts/
ai_forbrug.py fører regnskab og loft); siden viser Folketingets eget resumé.

Datakilde: Folketingets Åbne Data, https://oda.ft.dk/api (OData v3, ingen nøgle,
100 rækker pr. side — `$skip` pager; der kommer INTET nextLink). Kæden er
Sag (forslaget, med Folketingets eget `resume` i almindeligt sprog) → Sagstrin
(fremsættelse, behandlinger) → Afstemning (typeid 1 = endelig vedtagelse; dens
`konklusion` lister partierne pr. side) → Stemme (hvert medlem: 1 For, 2 Imod,
3 Fravær, 4 Hverken for eller imod) → Aktør (navn; partiet står i `biografi`).

Kommandoer (packages/folketing.yaml):
  status            command_line-sensoren sensor.folketing — skriver JSON fra
                    cachen på et øjeblik og starter en detached `scan`, hvis den
                    sidste er ældre end SCAN_HVER_MIN.
  scan              henter nye sager + afstemninger, sender højst
                    ÉN push pr. kørsel (kvote: input_number.folketing_pr_dag) og
                    beder HA genlæse sensoren.
  svar <sag> <FOR|IMOD|NEUTRAL> [kilde]
                    skriver ét svar (push-knap eller Folketing-siden).
  vaegt <sag> <VIGTIG|NORMAL|UVIGTIG> [kilde]
                    vægter et svar i enigheden (Vægtning-fanen på siden).
  scan --dry-run    henter og viser, skriver/sender intet.
  scan --uden-push  henter og gemmer, sender ingen push.
  opdater           starter `scan --uden-push` detached (Opdater-knappen på siden).
  ude               synker med personerne udenfor huset (addons/folketing): henter
                    deres svar, sender deres side. Webhooken efter et svar; scan
                    kører den også og pusher dér (se UDE_* nedenfor).
  opdel <nr|id>     Haiku (web) deler en stor lov i delsager (L 73.1 …) med
                    partierne bag/imod hvert element; igen = besvarede beholdes.
                    Scan gør det selv for finanslove og sager ai_kort kalder PAKKE.
  ude-link          pusher del-siden med hans link til din telefon.

Filer:
  /config/.folketing_cache.json      sager, afstemninger, medlemmer (gitignored;
                                     kan genopbygges)
  /config/ai_feedback/folketing_feedback.jsonl
                                     DINE svar — git, privat data (ai_feedback/).
  /config/.folketing.log             scan-loggen (detached barn, ellers tavst).
  /config/.folketing_ude.json        hvad der er pushet til personerne udenfor huset
  /config/ai_feedback/folketing_<person>_feedback.jsonl
                                     deres svar, hver for sig (aldrig i din fil).

Push går gennem script.push_notify (notif_id folketing): hjemkomst-køen
(`notif_folketing_hjemme`) holder pushen til du er hjemme, fordi et KNAPSVAR er
et HTTP-kald tilbage til HA og tabes stille på mobildata (mad-spørgsmålene,
2026-08-06). deliverable() SPEJLER push_notify's gate — ret BEGGE (fejlklasse #2).
Der er bevidst ingen `_parent_b`- og `_airbnb`-toggle: svarene er Parent A's egne,
og i AirBnB venter køen bare.

Ny valgperiode: ret PERIODE_FRA til den første samling efter valget. De gamle
svar bliver i filen, men tæller kun med for sager i de valgte samlinger.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import ai_forbrug
import ha_secrets
import notif_queue

TZ = ZoneInfo("Europe/Copenhagen")
ODA = "https://oda.ft.dk/api"
HA_URL = "http://127.0.0.1:8123"
NOTIF_ID = "folketing"
SENSOR = "sensor.folketing"
E_PR_DAG = "input_number.folketing_pr_dag"

CACHE = "/config/.folketing_cache.json"
LOCK = "/config/.folketing.lock"
LOGFILE = "/config/.folketing.log"
SVAR_FIL = "/config/ai_feedback/folketing_feedback.jsonl"
TEKST_FIL = "/config/www/folketing_tekster.json"  # /local/…, til listekortet

# Periode 167 = 2025-26 (2. samling), den første efter valget i marts 2026.
PERIODE_FRA = 167
SAGSTYPER = {3: "Lovforslag", 5: "Beslutningsforslag"}
# Tilbagetaget, Udgået, Bortfaldet: der kommer ingen afstemning → ingen push.
DOEDE_STATUS = {4, 9, 13}
SVAR = ("FOR", "IMOD", "NEUTRAL")
# Dit svars vægt i enighed-procenten (user-spec 2026-11-05: "markere mine svar
# som vigtige eller uvigtige ... vægte udfaldet af stemmeanbefalingen").
# Sager-tallet på siden er stadig ét pr. svar; kun procenten vægtes.
VAEGTE = {"VIGTIG": 3.0, "NORMAL": 1.0, "UVIGTIG": 0.25}
SCAN_HVER_MIN = 55
PR_DAG_DEFAULT = 3
# Et forslag vises/pushes først når Folketingets resumé er så langt (tegn):
# nyfremsatte har 0-3 sætninger, og ft.dk udbygger resuméet løbende (user-spec
# 2026-11-05: "skal kun komme ind hvis der er nok info"). Målt 5/11 på 184 sager:
# p20 178, p30 279, p50 551 tegn; alle 20 under 400 var uafgjorte. Besvarede
# vises altid. Slider input_number.folketing_min_resume_tegn (læses ved scan).
E_MIN_RESUME = "input_number.folketing_min_resume_tegn"
MIN_RESUME_DEFAULT = 400
MIN_FAELLES = 5  # et medlem skal have stemt om mindst så mange af dine sager
PARTI_NAVNE = {
    "S": "Socialdemokratiet",
    "V": "Venstre",
    "DD": "Danmarksdemokraterne",
    "SF": "SF",
    "LA": "Liberal Alliance",
    "M": "Moderaterne",
    "KF": "Konservative",
    "EL": "Enhedslisten",
    "DF": "Dansk Folkeparti",
    "RV": "Radikale Venstre",
    "ALT": "Alternativet",
    "BP": "Borgernes Parti",
    "N": "Naleraq",
    "IA": "Inuit Ataqatigiit",
    "SIU": "Siumut",
    "JF": "Javnaðarflokkurin",
    "SP": "Sambandsflokkurin",
    "T": "Tjóðveldi",
}


def log(msg):
    print(f"{datetime.now(TZ):%Y-%m-%d %H:%M:%S} {msg}", file=sys.stderr, flush=True)


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


# --- Folketingets API ---------------------------------------------------------


def oda_get(path, params):
    q = "&".join(f"{k}={urllib.parse.quote(str(v), safe='(),/')}" for k, v in params.items())
    url = f"{ODA}/{path}?{q}&$format=json"
    for forsoeg in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "homeassistant-folketing/1"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as ex:
            if forsoeg == 2:
                raise
            log(f"ODA fejl ({ex}) — prøver igen")
            time.sleep(5)


def oda_alle(path, params):
    """Alle rækker: ODA pager med 100 og sender intet nextLink."""
    rows, skip = [], 0
    while True:
        side = oda_get(path, {**params, "$top": 100, "$skip": skip}).get("value", [])
        rows.extend(side)
        if len(side) < 100:
            return rows
        skip += 100


def hent_sager():
    typer = " or ".join(f"typeid eq {t}" for t in SAGSTYPER)
    return oda_alle(
        "Sag",
        {
            "$filter": f"periodeid ge {PERIODE_FRA} and ({typer})",
            "$expand": "Sagstrin/Afstemning",
        },
    )


def hent_perioder():
    rows = oda_get("Periode", {"$filter": f"id ge {PERIODE_FRA}"}).get("value", [])
    return {str(p["id"]): {"kode": p["kode"], "titel": p["titel"]} for p in rows}


def hent_stemmer(afstemning_id):
    rows = oda_alle("Stemme", {"$filter": f"afstemningid eq {afstemning_id}"})
    return {str(r["aktørid"]): r["typeid"] for r in rows}


def hent_aktoerer(ids):
    ud = {}
    ids = sorted(ids)
    for i in range(0, len(ids), 15):
        f = " or ".join(f"id eq {a}" for a in ids[i : i + 15])
        for a in oda_get("Akt%C3%B8r", {"$filter": f}).get("value", []):
            m = re.search(r"<partyShortname>(.*?)</partyShortname>", a.get("biografi") or "")
            ud[str(a["id"])] = {"navn": a.get("navn") or "", "parti": m.group(1) if m else ""}
    return ud


def parse_konklusion(tekst):
    """'For stemte 69 (S, SF, …), imod stemte 44 (V, …, Nadja … (UFG))' → partier pr. side.

    Kun parti-forkortelser tæller; navngivne løsgængere (UFG) står i medlems-
    opgørelsen. Et parti på BEGGE sider stemte splittet og tæller ikke som parti.
    """
    sider = {}
    for side, noegle in (
        ("for", r"for stemte"),
        ("imod", r"imod stemte"),
        ("hverken", r"hverken for eller imod stemte"),
    ):
        m = re.search(noegle + r"\s+\d+\s*\(", tekst or "", re.I)
        if not m:
            sider[side] = []
            continue
        i, dybde, start = m.end(), 1, m.end()
        while i < len(tekst) and dybde:
            dybde += {"(": 1, ")": -1}.get(tekst[i], 0)
            i += 1
        indhold = re.sub(r"\([^()]*\)", "", tekst[start : i - 1])
        dele = re.split(r",|\bog\b", indhold)
        sider[side] = [d.strip() for d in dele if re.fullmatch(r"[A-ZÆØÅ]{1,4}", d.strip())]
    splittet = set(sider["for"]) & set(sider["imod"])
    return {k: [p for p in v if p not in splittet] for k, v in sider.items()}


# --- Home Assistant -----------------------------------------------------------


def ha(method, path, payload=None, timeout=30):
    token = ha_secrets.get(ha_secrets.HA_API_TOKEN)
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        f"{HA_URL}{path}",
        data=data,
        method=method,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ha_states():
    return {s["entity_id"]: s for s in ha("GET", "/api/states")}


def _min(st, eid):
    a = (st.get(eid) or {}).get("attributes", {})
    if a.get("hour") is None:
        return None
    return a["hour"] * 60 + a.get("minute", 0)


def deliverable(st):
    """SPEJL af script.push_notify's gate_ok + targets for notif_id=folketing.

    Uden `_airbnb`-toggle gater AirBnB altid; uden `_parent_b` er Parent A eneste
    modtager. Ret BEGGE steder (packages/notifikationer.yaml).
    """
    on = lambda e: (st.get(e) or {}).get("state") == "on"  # noqa: E731
    if not on("input_boolean.notifikationer_master_enabled") or not on(
        f"input_boolean.notif_{NOTIF_ID}_enabled"
    ):
        return False
    if (st.get("input_select.house_mode") or {}).get("state") == "AirBnB" and not on(
        f"input_boolean.notif_{NOTIF_ID}_airbnb"
    ):
        return False
    if not on(f"input_boolean.notif_{NOTIF_ID}_parent_a"):
        return False
    s, e = (
        _min(st, f"input_datetime.notif_{NOTIF_ID}_start"),
        _min(st, f"input_datetime.notif_{NOTIF_ID}_slut"),
    )
    if s is None or e is None or s == e:
        return True
    n = datetime.now(TZ).hour * 60 + datetime.now(TZ).minute
    return (s <= n < e) if s < e else (n >= s or n < e)


# --- Cache og svar ------------------------------------------------------------


def load_cache():
    try:
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError, json.JSONDecodeError:
        return {"sager": {}, "aktoerer": {}, "perioder": {}, "pushes": {}, "sidst_scannet": None}


def save_cache(c):
    tmp = CACHE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    os.replace(tmp, CACHE)


def load_svar(fil=SVAR_FIL):
    """Seneste svar pr. sag (et nyt svar på samme sag erstatter det gamle).

    Vægt-rækker ({"vaegt": ...}, uden "svar") ligger i samme fil; den seneste
    pr. sag hænges på svaret som r["vaegt"] — også hvis svaret ændres bagefter.
    `fil`: en person udenfor huset har sin egen (ude_svar_fil).
    """
    ud, vaegt = {}, {}
    try:
        with open(fil, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if r.get("svar") in SVAR:
                    ud[str(r.get("sag"))] = r
                elif r.get("vaegt") in VAEGTE:
                    vaegt[str(r.get("sag"))] = r["vaegt"]
    except FileNotFoundError:
        pass
    for sid, v in vaegt.items():
        if sid in ud:
            ud[sid] = {**ud[sid], "vaegt": v}
    return ud


AI_PROMPT = """Skriv ÉN neutral sætning på højst 90 tegn på let dansk om hvad dette
forslag i Folketinget går ud på, så den kan stå alene i en notifikation (fx
"Hæver SU-fribeløbet for elever på ungdomsuddannelser"). Ingen partier, ingen
holdning, intet "Forslaget …". Svar med sætningen.{bf}
Linje 2: PAKKE hvis forslaget samler mindst 3 selvstændige politiske tiltag som
partier kunne mene forskelligt om hver for sig (fx finanslov, skattepakke, en
aftale med mange uafhængige elementer), ellers ENKELT. En teknisk ændring af
flere love om ét emne er ENKELT.

{type} {nummer}: {titel}
{resume}"""
AI_RESUME_TEGN = 1200  # resten af resuméet ændrer sjældent one-lineren


def ai_kort(sag):
    """One-lineren til pushen — kun for den sag der SKAL pushes (≤ pr_dag kald
    om dagen, ~0,01 kr stykket). Detaljen er Folketingets eget resumé: AI-
    afsnittene var 90 % af den første udgift (user 2026-11-04: "hold øje med
    costs"). Fejl eller nået loft → Folketingets titelkort, som før."""
    prompt = AI_PROMPT.format(
        bf=" Det er et beslutningsforslag: det pålægger regeringen at gøre noget."
        if sag["typeid"] == 5
        else "",
        type=SAGSTYPER[sag["typeid"]],
        nummer=sag["nummer"],
        titel=sag["titel"],
        resume=(sag.get("resume") or "")[:AI_RESUME_TEGN],
    )
    svar = ai_forbrug.generer(f"folketing {sag['nummer']}", prompt)
    linjer = [x.strip() for x in str(svar or "").strip().splitlines() if x.strip()]
    kort = linjer[0].strip('"') if linjer else ""
    if not kort:
        raise ValueError("tomt AI-svar")
    pakke = any(x.upper().startswith("PAKKE") for x in linjer[1:])
    return {"kort": kort[:120], "model": ai_forbrug.MODEL, "tid": now_iso(), "pakke": pakke}


def tekst(sag):
    """AI-one-lineren hvis sagen er pushet (ellers Folketingets titelkort) +
    Folketingets eget resumé. De 15 første sager har også et AI-afsnit (betalt)."""
    ai = sag.get("ai") or {}
    kort = ai.get("kort") or sag.get("titelkort") or sag["titel"][:110]
    detalje = ai.get("detalje") or sag.get("resume") or sag["titel"]
    return kort, detalje


def moden(c, s):
    """Resuméet er langt nok til at du kan tage stilling (MIN_RESUME_DEFAULT)."""
    if s.get("del_af"):
        return True  # Haikus afsnit står i stedet for Folketingets resumé
    return len(s.get("resume") or "") >= c.get("min_resume", MIN_RESUME_DEFAULT)


def pushtid(sid, s, pushet=None):
    """Hvornår sagen blev pushet: til dig (sagens eget stempel), eller til en
    person udenfor huset (`pushet` = hans {sag: tid})."""
    return s.get("pushet") if pushet is None else pushet.get(sid)


def koe(c, svar, pushet=None):
    """Sager der skal spørges om: ubesvarede, ikke pushet, ikke døde, modne.

    Uafgjorte først (1a: spørg FØR Folketinget stemmer), nyeste først; derefter
    de allerede afgjorte fra valgperioden, også nyeste først.
    """
    kand = [
        (sid, s)
        for sid, s in c["sager"].items()
        if sid not in svar
        and not pushtid(sid, s, pushet)
        and s.get("statusid") not in DOEDE_STATUS
        and not opdelt(c, s)
        and moden(c, s)
    ]
    uafgjort = sorted(
        [k for k in kand if not afgjort(c, k[1])],
        key=lambda x: x[1].get("fremsat") or "",
        reverse=True,
    )
    stemt = sorted(
        [k for k in kand if afgjort(c, k[1])],
        key=lambda x: x[1].get("fremsat") or "",
        reverse=True,
    )
    return uafgjort + stemt


def ft_url(c, sag):
    if sag.get("del_af"):  # en delsag linker til hele loven
        sag = c["sager"].get(sag["del_af"]) or sag
    kode = (c["perioder"].get(str(sag["periodeid"])) or {}).get("kode")
    if not kode:
        return ""
    slags = "lovforslag" if sag["typeid"] == 3 else "beslutningsforslag"
    return f"https://www.ft.dk/samling/{kode}/{slags}/{sag['nummer'].replace(' ', '')}/index.htm"


# --- Store love → delsager ----------------------------------------------------
# User-spec 2026-11-30: "når en ny finanslov eller andet stor lov vedtages skal
# haiku splitte den ad i elementer og attribuere den til partier ... så jeg ikke
# får regeringen som en stor blok. haiku må bruge usage credits."
# En stor lov (finansloven; eller en sag ai_kort kalder PAKKE) deles i delsager:
# egne id'er (forældre-id × 100 + k, stadig \d{1,9} for push-knapper og siderne),
# nummer "L 73.3", Haikus one-liner + afsnit, og partierne bag/imod elementet i
# afst (ai: True; ingen medlemsstemmer). Forælderen skjules i kø, liste og enighed.
# Delsagerne følger forælderens status og endelige afstemning (vedtaget, dato).

STOR_LOV = re.compile(r"\bfinanslov\b", re.I)
OPDEL_MAKS_MAANED = 4  # web-kald pr. måned, OVEN I ai_loft_kr_maaned (~2 kr stykket)
OPDEL_KILDER = re.compile(
    r"aftale|hovedbevægelser|fremsættelsestale|skriftlig fremsættelse|betænkning|ændringsforslag",
    re.I,
)
OPDEL_PROMPT = """Du hjælper en vælger med at tage stilling til de ENKELTE dele af en
stor lov i Folketinget, i stedet for at stemme på hele pakken som én blok.

Lov: {nummer} ({samling}): {titel}
Folketingets resumé: {resume}
Sagen på ft.dk: {url}
Dokumenter på sagen (hent de relevante): {kilder}

1. Find indholdet: brug dokumenterne og søg på nettet efter den politiske aftale
   bag loven (fx "aftale om finansloven for {aar}" på fm.dk). Hent selve
   AFTALETEKSTEN (pdf'en), ikke kun pressemeddelelser. Find også hvilke partier
   der er i regeringen, og partiernes reaktioner.
2. Del AFTALEN op i 10-30 selvstændige politiske elementer som partier kan være
   uenige om hver for sig (konkrete tiltag, besparelser, skatter, afgifter).
   Gå aftalens indholdsfortegnelse igennem, så alle større overskrifter er dækket,
   også finansieringskapitlet. Saml småposter under samme overskrift i ét element.
   Spring ren teknik og videreførte bevillinger over.
3. Tag KUN elementer med der står i aftaleteksten. Elementer der kun står i
   regeringens eget lovforslag eller i en ANDEN aftale (fx en særskilt skatte-,
   forsvars- eller klimaaftale) skal udelades.
4. For hvert element: BAG = regeringen + aftalepartierne — aftalepartierne står
   bag ALT i aftalen, også finansieringen — samt andre partier hvis de offentligt
   har krævet netop det. IMOD = kun partier som kilderne viser har kritiseret
   netop det element; gæt ikke. Et parti må ikke stå begge steder.
5. "kort" skal være en hel sætning (ikke afskåret).

Partikoder (brug KUN disse): {koder}

Svar KUN med JSON, ingen anden tekst:
{{"regering": ["S", ...], "aftale": "aftalens navn og partier, eller tom",
 "elementer": [{{"kort": "neutral sætning på højst 90 tegn på let dansk, fx
 'Afskaffer kaffeafgiften'", "detalje": "2-4 neutrale sætninger: hvad, hvor mange
 penge, hvem rammes — UDEN at nævne partier eller regeringen", "for": ["S", ...], "imod": ["EL", ...],
 "kilde": "aftalens overskrift"}}]}}"""


# Partinavne i en delsags tekst farver dit svar (user 30/11: "fjern teksten der
# nævner partier, det påvirker mit valg for meget") — sætninger med dem fjernes.
PARTI_ORD = re.compile(
    r"Socialdemokrat|Venstre|Enhedslist|Alternativet|Socialistisk Folkeparti|\bSF\b|"
    r"Moderat|Radikale|Konservative|Liberal Alliance|Dansk Folkeparti|Danmarksdemokrat|"
    r"Borgernes Parti|aftalepart|regeringen|regeringens|indgået af|\bpartie",
    re.I,
)


def uden_partier(tekst):
    saetn = re.split(r"(?<=[.!?])\s+", tekst.strip())
    return " ".join(x for x in saetn if not PARTI_ORD.search(x)).strip()


def er_stor(s):
    return bool(STOR_LOV.search(s.get("titel") or "") or (s.get("ai") or {}).get("pakke"))


def opdel_kilder(sid):
    """Dokumenterne der beskriver indholdet (ikke spørgsmål/svar), nyeste først."""
    try:
        rows = oda_alle("SagDokument", {"$filter": f"sagid eq {sid}", "$expand": "Dokument/Fil"})
    except Exception as ex:  # noqa: BLE001 — Haiku søger selv
        log(f"opdel: dokumentlisten fejlede ({ex})")
        return []
    ud = []
    for r in sorted(rows, key=lambda r: r["Dokument"].get("dato") or "", reverse=True):
        d = r["Dokument"]
        if OPDEL_KILDER.search(d.get("titel") or "") and d.get("Fil"):
            ud.append(f"{d['titel'][:100]}: {d['Fil'][0]['filurl']}")
    return ud[:8]


def parse_json(tekst):
    t = tekst if isinstance(tekst, str) else json.dumps(tekst)
    i, j = t.find("{"), t.rfind("}")
    if i < 0 or j <= i:
        raise ValueError("intet JSON i svaret")
    return json.loads(t[i : j + 1])


def delsag_afst(c, psid):
    """Delsagens afstemning: partierne fra opdelingen + forælderens udfald."""
    a = (c["sager"].get(psid) or {}).get("afst") or {}
    return {"ai": True, "id": f"ai-{psid}", "dato": a.get("dato"), "vedtaget": a.get("vedtaget")}


def synk_delsager(c):
    """Delsagerne følger forælderens status og endelige afstemning."""
    for s in c["sager"].values():
        p = c["sager"].get(s.get("del_af") or "")
        if p:
            s["statusid"] = p.get("statusid")
            s["afst"] = {**s.get("afst", {}), **delsag_afst(c, s["del_af"])}


def opdelt(c, s):
    """Forælderen er erstattet af sine delsager."""
    return bool(s.get("opdelt"))


def afgjort(c, s):
    """Folketinget har stemt (for en delsag: om hele loven)."""
    if s.get("del_af"):
        return (c["sager"].get(s["del_af"]) or {}).get("afst") is not None
    return s.get("afst") is not None


def opdel(c, psid, igen=False, svar=None):
    """Haiku (web) deler sagen i delsager. Besvarede delsager beholdes ved --igen."""
    p = c["sager"][psid]
    m = datetime.now(TZ).strftime("%Y-%m")
    brugt = [t for t in c.get("opdelinger", []) if t[:7] == m]
    if len(brugt) >= OPDEL_MAKS_MAANED:
        log(f"opdel {p['nummer']}: månedens {OPDEL_MAKS_MAANED} opdelinger er brugt")
        return 0
    gamle = [sid for sid, s in c["sager"].items() if s.get("del_af") == psid]
    if gamle and not igen:
        return 0
    c["opdelinger"] = [*brugt, now_iso()]
    aar = re.search(r"finansåret (\d{4})", p["titel"])
    prompt = OPDEL_PROMPT.format(
        nummer=p["nummer"],
        samling=(c["perioder"].get(str(p["periodeid"])) or {}).get("titel", ""),
        titel=p["titel"].strip(),
        resume=(p.get("resume") or "")[:AI_RESUME_TEGN],
        url=ft_url(c, p),
        kilder="; ".join(opdel_kilder(psid)) or "(ingen)",
        aar=aar.group(1) if aar else "",
        koder=", ".join(f"{k} = {v}" for k, v in PARTI_NAVNE.items()),
    )
    log(f"opdel {p['nummer']}: spørger Haiku (web)")
    try:
        svar_ai = ai_forbrug.generer(
            f"folketing_opdel {p['nummer']}", prompt, timeout=600, web=True
        )
    except ai_forbrug.AiLoft:
        c["opdelinger"].pop()  # intet kald → ingen plads brugt; næste scan prøver igen
        raise
    data = parse_json(svar_ai)
    elementer = [e for e in data.get("elementer") or [] if str(e.get("kort") or "").strip()]
    if not elementer:
        raise ValueError("ingen elementer i svaret")
    svar = load_svar() if svar is None else svar
    behold = {sid for sid in gamle if sid in svar or c["sager"][sid].get("pushet")}
    for sid in set(gamle) - behold:
        del c["sager"][sid]
    brugte_k = {int(sid) % 100 for sid in behold}
    ord_ = lambda t: set(re.findall(r"\w{4,}", t.lower()))  # noqa: E731
    k, ud, fornyet = 0, [], set()
    for e in elementer:
        # Samme element som en beholdt delsag (besvaret/pushet) → opdatér den i
        # stedet for at lave en dublet (30/11: tandplejen stod to gange).
        w = ord_(str(e["kort"]))
        mat = next(
            (
                b
                for b in sorted(behold - fornyet)
                if len(w & ord_(c["sager"][b]["ai"]["kort"]))
                / max(1, len(w | ord_(c["sager"][b]["ai"]["kort"])))
                >= 0.5
            ),
            None,
        )
        if mat:
            fornyet.add(mat)
            sid_k = int(mat) % 100
        else:
            k += 1
            while k in brugte_k:
                k += 1
            if k > 99:
                break
            sid_k = k
        partier = lambda x: [q for q in dict.fromkeys(x or []) if q in PARTI_NAVNE]  # noqa: E731
        for_, imod = partier(e.get("for")), partier(e.get("imod"))
        imod = [q for q in imod if q not in for_]
        kort = str(e["kort"]).strip().strip('"')[:120]
        detalje = str(e.get("detalje") or kort).strip()
        kilde = str(e.get("kilde") or "").strip()[:40]
        if PARTI_ORD.search(kilde):
            kilde = ""
        sid = str(int(psid) * 100 + sid_k)
        gammel = c["sager"].get(sid) or {}
        c["sager"][sid] = {
            **({"pushet": gammel["pushet"]} if gammel.get("pushet") else {}),
            "nummer": f"{p['nummer']}.{sid_k}",
            "typeid": p["typeid"],
            "periodeid": p["periodeid"],
            "titel": f"{p['titel'].strip()} — {kort}",
            "titelkort": kort,
            "resume": detalje,
            "statusid": p.get("statusid"),
            "fremsat": p.get("fremsat"),
            "del_af": psid,
            "ai": {
                "kort": kort,
                "detalje": f"{uden_partier(detalje)}\n\nDel af {p['nummer']} ({kilde or 'loven'}).",
                "model": ai_forbrug.WEB_MODEL,
                "tid": now_iso(),
            },
            "afst": {
                **delsag_afst(c, psid),
                "konklusion": "AI: for " + ", ".join(for_) + "; imod " + ", ".join(imod),
                "for": for_,
                "imod": imod,
                "hverken": [],
                "stemmer": {},
            },
        }
        if not mat:
            ud.append(sid)
    p["opdelt"] = {
        "tid": now_iso(),
        "delsager": sorted(behold) + ud,
        "regering": [q for q in data.get("regering") or [] if q in PARTI_NAVNE],
        "aftale": str(data.get("aftale") or "")[:200],
    }
    log(f"opdel {p['nummer']}: {len(ud)} delsager ({len(behold)} besvarede beholdt)")
    return len(ud)


def opdel_store(c, dry, kun=None):
    """Scan: nye store love (levende, ikke opdelt endnu) deles ad — én pr. kørsel.
    `kun`: kun den sag (ai_kort har netop kaldt den PAKKE)."""
    if dry:
        return
    for sid, s in sorted(c["sager"].items(), key=lambda x: x[1].get("fremsat") or "", reverse=True):
        if kun and sid != kun:
            continue
        if s.get("del_af") or opdelt(c, s) or s.get("statusid") in DOEDE_STATUS:
            continue
        if er_stor(s) and not s.get("opdel_fejl"):
            try:
                opdel(c, sid)
            except ai_forbrug.AiLoft as ex:  # månedsloftet: prøv igen næste måned
                log(f"opdel {s['nummer']}: {ex}")
            except Exception as ex:  # noqa: BLE001 — loven bliver én sag, som før
                s["opdel_fejl"] = f"{now_iso()} {type(ex).__name__}: {ex}"[:200]
                log(f"opdel {s['nummer']} fejlede: {ex}")
            return


def opdel_cmd(arg):
    """CLI: `opdel <nummer|id>` — fx `opdel "L 73"`. Kører igen hvis den er
    opdelt: besvarede/pushede delsager beholdes, resten erstattes."""
    lock = open(LOCK, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    c = load_cache()
    hits = [
        sid
        for sid, s in c["sager"].items()
        if not s.get("del_af") and (sid == arg or s["nummer"].strip() == arg.strip())
    ]
    hits.sort(key=lambda sid: c["sager"][sid].get("periodeid") or 0, reverse=True)
    if not hits:
        print(f"ingen sag {arg!r}")
        return 1
    sid = hits[0]
    c["sager"][sid].pop("opdel_fejl", None)
    n = opdel(c, sid, igen=True)
    save_cache(c)
    for d in c["sager"][sid].get("opdelt", {}).get("delsager", []):
        s = c["sager"][d]
        print(
            f"{s['nummer']:8} {s['ai']['kort'][:70]:70} for {','.join(s['afst']['for'])} imod {','.join(s['afst']['imod'])}"
        )
    try:
        ha("POST", "/api/services/homeassistant/update_entity", {"entity_id": SENSOR})
    except Exception:  # noqa: BLE001
        pass
    return 0 if n else 1


# --- Scan ---------------------------------------------------------------------


def opdater_sager(c, dry):
    nye = 0
    for s in hent_sager():
        sid = str(s["id"])
        trin = s.get("Sagstrin") or []
        fremsat = min(
            (t["dato"][:10] for t in trin if t.get("titel") == "Fremsættelse" and t.get("dato")),
            default=min((t["dato"][:10] for t in trin if t.get("dato")), default=None),
        )
        finale = sorted(
            (
                (t.get("dato") or "", a)
                for t in trin
                for a in t.get("Afstemning") or []
                if a.get("typeid") == 1
            ),
            key=lambda x: x[0],
        )
        gammel = c["sager"].get(sid) or {}
        if not gammel:
            nye += 1
        ny = {
            **gammel,
            "nummer": s["nummer"],
            "typeid": s["typeid"],
            "periodeid": s["periodeid"],
            "titel": s["titel"],
            "titelkort": s.get("titelkort") or "",
            "resume": (s.get("resume") or "").strip(),
            "statusid": s.get("statusid"),
            "fremsat": fremsat,
        }
        if finale:
            dato, a = finale[-1]
            if (gammel.get("afst") or {}).get("id") != a["id"]:
                k = parse_konklusion(a.get("konklusion") or "")
                ny["afst"] = {
                    "id": a["id"],
                    "dato": dato[:10],
                    "vedtaget": a.get("vedtaget"),
                    "konklusion": a.get("konklusion") or "",
                    "for": k["for"],
                    "imod": k["imod"],
                    "hverken": k["hverken"],
                    "stemmer": {} if dry else hent_stemmer(a["id"]),
                }
                log(f"afstemning {s['nummer']}: {'vedtaget' if a.get('vedtaget') else 'forkastet'}")
        c["sager"][sid] = ny
    return nye


def scan(dry=False, push=True):
    lock = open(LOCK, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("en scan kører allerede")
        return 0
    c = load_cache()
    c["perioder"] = hent_perioder() or c.get("perioder", {})
    nye = opdater_sager(c, dry)
    synk_delsager(c)
    opdel_store(c, dry)
    mangler = {
        a for s in c["sager"].values() for a in ((s.get("afst") or {}).get("stemmer") or {})
    } - set(c["aktoerer"])
    if mangler and not dry:
        c["aktoerer"].update(hent_aktoerer(mangler))
    log(f"{len(c['sager'])} sager ({nye} nye), {len(c['aktoerer'])} medlemmer")

    try:
        st = ha_states()
    except Exception as ex:
        log(f"HA svarer ikke ({ex}) — gemmer uden push")
        st = {}
    svar = load_svar()
    q = koe(c, svar)

    dag = datetime.now(TZ).date().isoformat()
    c["pushes"] = {dag: c.get("pushes", {}).get(dag, 0)}
    try:
        forrige = c.get("min_resume", MIN_RESUME_DEFAULT)
        c["min_resume"] = int(float((st.get(E_MIN_RESUME) or {}).get("state", forrige)))
    except ValueError:
        pass  # unavailable → behold den sidst læste
    try:
        pr_dag = int(float((st.get(E_PR_DAG) or {}).get("state", PR_DAG_DEFAULT)))
    except ValueError:
        pr_dag = PR_DAG_DEFAULT
    # Opdater-knappen på siden (push=False) må ikke sende dagens push midt i
    # at man sidder og svarer — den henter kun afstemningerne.
    if push and q and st and c["pushes"][dag] < pr_dag and deliverable(st):
        sid, s = q[0]
        if not s.get("ai") and not dry:
            try:
                s["ai"] = ai_kort(s)
                log(f"AI {s['nummer']}: {s['ai']['kort']}")
            except Exception as ex:  # AiLoft, timeout, tomt svar → titelkortet
                log(f"AI sprunget over for {s['nummer']}: {ex}")
        if er_stor(s) and not dry:  # PAKKE → delsagerne spørges i stedet
            opdel_store(c, dry, kun=sid)
            q = koe(c, svar)
        if q:
            sid, s = q[0]
            if not s.get("ai") and not dry:
                try:
                    s["ai"] = ai_kort(s)
                except Exception as ex:  # noqa: BLE001
                    log(f"AI sprunget over for {s['nummer']}: {ex}")
    if push and q and st and c["pushes"][dag] < pr_dag and deliverable(st):
        kort, _ = tekst(s)
        payload = {
            "tag": f"folketing_{sid}",
            "clickAction": "/folketing-dash/forslag",
            "url": "/folketing-dash/forslag",
            "actions": [
                {"action": f"FT_FOR_{sid}", "title": "👍 For"},
                {"action": f"FT_IMOD_{sid}", "title": "👎 Imod"},
                {"action": f"FT_NEUTRAL_{sid}", "title": "🤷 Neutral"},
            ],
        }
        titel = f"🏛️ {s['nummer']} · {SAGSTYPER[s['typeid']]}"
        if dry:
            log(f"DRY push: {titel} — {kort}")
        else:
            try:
                ha(
                    "POST",
                    "/api/services/script/push_notify",
                    {"notif_id": NOTIF_ID, "title": titel, "message": kort, "payload": payload},
                )
                s["pushet"] = now_iso()
                c["pushes"][dag] += 1
                log(f"push {s['nummer']}: {kort}")
            except Exception as ex:
                log(f"push fejlede: {ex}")

    c["sidst_scannet"] = now_iso()
    if dry:
        print(json.dumps(status_doc(c, svar), ensure_ascii=False, indent=1)[:4000])
        return 0
    try:  # personerne udenfor huset — før save_cache: en ny AI-one-liner lander i c
        ude(c, push=push, pr_dag=pr_dag)
    except Exception as ex:  # noqa: BLE001 — må aldrig vælte din scan
        log(f"ude fejlede: {type(ex).__name__}: {ex}")
    save_cache(c)
    try:
        ha("POST", "/api/services/homeassistant/update_entity", {"entity_id": SENSOR})
    except Exception as ex:
        log(f"update_entity fejlede: {ex}")
    return 0


# --- Status (sensor.folketing) ------------------------------------------------


def pct(e, u):
    return round(100 * e / (e + u)) if e + u else None


def parti_sider(c, a):
    """Partierne pr. side: konklusionen, ellers medlemmernes stemmer.

    Konklusionen kan være tom (L 23, 2025-26); så tæller et parti på den side
    ALLE dets fremmødte medlemmer stemte — et splittet parti tæller ikke.
    """
    if a.get("for") or a.get("imod"):
        return {"for": a.get("for", []), "imod": a.get("imod", [])}
    sider = {}
    for aid, t in (a.get("stemmer") or {}).items():
        p = (c["aktoerer"].get(aid) or {}).get("parti")
        if p and p != "UFG" and t in (1, 2):
            sider.setdefault(p, set()).add(t)
    return {
        "for": sorted(p for p, t in sider.items() if t == {1}),
        "imod": sorted(p for p, t in sider.items() if t == {2}),
    }


def status_doc(c, svar, pushet=None):
    """Siden og sensoren. `svar`/`pushet`: dine (default) eller en persons
    udenfor huset (ude_doc)."""
    partier, medlemmer = {}, {}
    sammenlignet = 0
    for sid, r in svar.items():
        s = c["sager"].get(sid)
        if not s or r["svar"] == "NEUTRAL" or not s.get("afst") or opdelt(c, s):
            continue
        sammenlignet += 1
        a, mit = s["afst"], r["svar"]
        w = VAEGTE[r.get("vaegt", "NORMAL")]
        sider = parti_sider(c, a)
        # [enig, uenig, vægtet enig, vægtet uenig]
        for side, kode in (("for", "FOR"), ("imod", "IMOD")):
            for p in sider[side]:
                d = partier.setdefault(p, [0, 0, 0.0, 0.0])
                i = 0 if mit == kode else 1
                d[i] += 1
                d[i + 2] += w
        for aid, t in (a.get("stemmer") or {}).items():
            if t not in (1, 2):
                continue  # fravær og "hverken" tæller ikke — som dit Neutral
            d = medlemmer.setdefault(aid, [0, 0, 0.0, 0.0])
            i = 0 if (t == 1) == (mit == "FOR") else 1
            d[i] += 1
            d[i + 2] += w

    pl = [
        {"parti": p, "navn": PARTI_NAVNE.get(p, p), "enig": e, "uenig": u, "pct": pct(we, wu)}
        for p, (e, u, we, wu) in partier.items()
    ]
    # Et parti med 1 af 1 (de nordatlantiske mandater stemmer sjældent) må ikke
    # stå øverst: under MIN_FAELLES fælles sager rangerer det efter de andre.
    pl.sort(
        key=lambda x: (
            x["enig"] + x["uenig"] < MIN_FAELLES,
            -(x["pct"] or 0),
            -(x["enig"] + x["uenig"]),
        )
    )
    maks = max((d[0] + d[1] for d in medlemmer.values()), default=0)
    # Medlemmer er fraværende ved mange afstemninger (pardannelse) → kræv en
    # tredjedel af dine sammenlignede sager, mindst MIN_FAELLES.
    graense = min(max(MIN_FAELLES, sammenlignet // 3), maks)
    ml = [
        {
            "navn": c["aktoerer"].get(aid, {}).get("navn", aid),
            "parti": c["aktoerer"].get(aid, {}).get("parti", ""),
            "enig": e,
            "uenig": u,
            "pct": pct(we, wu),
        }
        for aid, (e, u, we, wu) in medlemmer.items()
        if e + u >= graense and graense > 0
    ]
    ml.sort(key=lambda x: (-(x["pct"] or 0), -(x["enig"] + x["uenig"]), x["navn"]))

    ubesvarede = [
        (sid, s)
        for sid, s in c["sager"].items()
        if sid not in svar
        and s.get("statusid") not in DOEDE_STATUS
        and not opdelt(c, s)
        and moden(c, s)
    ]
    pushede = sorted(
        (x for x in ubesvarede if pushtid(*x, pushet)),
        key=lambda x: pushtid(*x, pushet),
        reverse=True,
    )
    q = koe(c, svar, pushet)
    aktuel = None
    if pushede or q:
        sid, s = (pushede or q)[0]
        kort, detalje = tekst(s)
        aktuel = {
            "id": sid,
            "nummer": s["nummer"],
            "type": SAGSTYPER[s["typeid"]],
            "titel": s.get("titelkort") or s["titel"][:150],
            "kort": kort,
            "detalje": detalje,
            "fremsat": s.get("fremsat"),
            "afgjort": afgjort(c, s),
            "url": ft_url(c, s),
        }
    seneste = []
    for sid, r in sorted(svar.items(), key=lambda x: x[1].get("tid", ""), reverse=True)[:10]:
        s = c["sager"].get(sid)
        if not s or opdelt(c, s):
            continue
        a = s.get("afst") or {}
        seneste.append(
            {
                "nummer": s["nummer"],
                "kort": tekst(s)[0],
                "svar": r["svar"],
                "vedtaget": a.get("vedtaget"),
                "for": parti_sider(c, a)["for"] if a else [],
                "imod": parti_sider(c, a)["imod"] if a else [],
                "url": ft_url(c, s),
            }
        )
    # Hele listen til Folketing-siden (custom:folketing-liste-card): ubesvarede
    # i kø-rækkefølge (uafgjorte først), så de besvarede, seneste svar først.
    # Korte nøgler — 170 sager; sensoren er udenfor recorderen.
    besvarede = sorted(
        ((sid, s) for sid, s in c["sager"].items() if sid in svar and not opdelt(c, s)),
        key=lambda x: svar[x[0]].get("tid", ""),
        reverse=True,
    )
    alle = []
    for sid, s in pushede + q + besvarede:
        a = s.get("afst")
        r = {"id": sid, "n": s["nummer"], "k": tekst(s)[0], "st": afgjort(c, s), "u": ft_url(c, s)}
        if a and a.get("dato"):
            r["d"] = a.get("dato")
        if sid in svar:
            r["s"] = svar[sid]["svar"]
            if svar[sid].get("vaegt", "NORMAL") != "NORMAL":
                r["w"] = svar[sid]["vaegt"]
            # Partiernes stemmer først EFTER dit svar (1a).
            if a:
                sider = parti_sider(c, a)
                r.update(v=a.get("vedtaget"), f=sider["for"], i=sider["imod"])
        alle.append(r)
    return {
        "state": len(ubesvarede),
        "alle": alle,
        "aktuel": aktuel,
        "naeste": [
            {"nummer": s["nummer"], "kort": tekst(s)[0]}
            for _, s in [x for x in q if not aktuel or x[0] != aktuel["id"]][:5]
        ],
        "besvaret": len(svar),
        "vigtige": sum(1 for r in svar.values() if r.get("vaegt") == "VIGTIG"),
        "uvigtige": sum(1 for r in svar.values() if r.get("vaegt") == "UVIGTIG"),
        "sammenlignet": sammenlignet,
        # Besvaret med For/Imod, men Folketinget har ikke stemt endnu.
        "venter": sum(
            1
            for sid, r in svar.items()
            if r["svar"] != "NEUTRAL"
            and sid in c["sager"]
            and not opdelt(c, c["sager"][sid])
            and not c["sager"][sid].get("del_af")
            and not afgjort(c, c["sager"][sid])
        ),
        "partier": pl,
        "politikere": ml[:10],
        # Bunden af listen, uden overlap med top 10 (ved få medlemmer: tom).
        "politikere_mindst": ml[10:][-5:][::-1],
        "seneste": seneste,
        "sidst_scannet": c.get("sidst_scannet"),
    }


def scan_forfalden(c):
    t = c.get("sidst_scannet")
    if not t:
        return True
    return (datetime.now(TZ) - datetime.fromisoformat(t)).total_seconds() > SCAN_HVER_MIN * 60


def start_scan(*ekstra):
    """Detached scan (logger til LOGFILE) — kalderen venter ikke på oda.ft.dk."""
    with open(LOGFILE, "a") as logf:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "scan", *ekstra],
            stdout=logf,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )


def status():
    c = load_cache()
    if scan_forfalden(c):
        start_scan()
    doc = status_doc(c, load_svar())
    doc["ude"] = ude_status()
    gem_tekster(c, doc)
    print(json.dumps(doc, ensure_ascii=False))
    return 0


def gem_tekster(c, doc):
    """Afsnittene til Folketing-listen (et tryk på en række folder den ud,
    user 2026-11-30): én fil under /local i stedet for 190 afsnit i sensorens
    attributter. Kun Folketingets/Haikus tekst — ingen svar."""
    tekster = {r["id"]: tekst(c["sager"][r["id"]])[1] for r in doc["alle"]}
    ny = json.dumps(tekster, ensure_ascii=False, sort_keys=True)
    try:
        with open(TEKST_FIL, encoding="utf-8") as f:
            if f.read() == ny:
                return
    except FileNotFoundError:
        pass
    try:
        with open(TEKST_FIL + ".tmp", "w", encoding="utf-8") as f:
            f.write(ny)
        os.replace(TEKST_FIL + ".tmp", TEKST_FIL)
    except OSError as ex:
        log(f"tekst-filen kunne ikke skrives: {ex}")


def gem_svar(sid, svar, kilde):
    svar = svar.upper()
    if not re.fullmatch(r"\d{1,9}", sid) or svar not in SVAR:
        log(f"ugyldigt svar: {sid!r} {svar!r}")
        return 1
    s = load_cache()["sager"].get(sid) or {}
    os.makedirs(os.path.dirname(SVAR_FIL), exist_ok=True)
    with open(SVAR_FIL, "a", encoding="utf-8") as f:
        rec = {
            "tid": now_iso(),
            "sag": sid,
            "nummer": s.get("nummer"),
            "svar": svar,
            "kilde": kilde,
        }
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # Svaret på siden mens pushen lå i hjemkomst-køen → ud af køen, ellers
    # leveres et allerede besvaret forslag ved ankomst (11-04: B 37/38).
    try:
        notif_queue.cmd_drop_tag(f"folketing_{sid}")
    except Exception as ex:  # noqa: BLE001
        log(f"kø-oprydning fejlede: {ex}")
    return 0


def gem_vaegt(sid, vaegt, kilde):
    vaegt = vaegt.upper()
    if not re.fullmatch(r"\d{1,9}", sid) or vaegt not in VAEGTE:
        log(f"ugyldig vægt: {sid!r} {vaegt!r}")
        return 1
    s = load_cache()["sager"].get(sid) or {}
    with open(SVAR_FIL, "a", encoding="utf-8") as f:
        rec = {
            "tid": now_iso(),
            "sag": sid,
            "nummer": s.get("nummer"),
            "vaegt": vaegt,
            "kilde": kilde,
        }
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return 0


# --- Personer udenfor huset (addons/folketing) ------------------------------------
# User-spec 2026-11-26: the second user får de samme spørgsmål. Han er aldrig på
# tailnet eller hjemme-wifi, og vi kender ikke hans telefon → add-on'et
# addons/folketing har sin egen Funnel-adresse: en side under hans eget link og
# Web Push. Et tryk på notifikationen åbner forslaget på ft.dk; han svarer på
# siden (user: "han kan evt bare svare inde på sin hjemmeside"), og
# notifikationen bliver til han har svaret. HER bestemmes alt: køen er din
# (koe), med hans egne svar og pushede; tallene er status_doc på hans svar.

UDE_URL = "http://local-folketing:8081"
UDE_STATE = "/config/.folketing_ude.json"  # hans pushede, pushes pr. dag, sidste push
UDE_LOCK = "/config/.folketing_ude.lock"
UDE_NOEGLE = "folketing_ude_noegle"  # add-on'ets interne nøgle OG webhook-id'et
UDE_TOKEN_SECOND_USER = "folketing_ude_token_second_user"  # hans link
UDE_PERSONER = ("second_user",)
# Push-timer, dansk tid. Hans telefon er ikke husets: AirBnB og din hjemkomst-kø
# gælder ikke.
UDE_VINDUE = (8, 21)
UDE_PAAMIND_TIMER = 24  # åbne spørgsmål uden ny push så længe → én påmindelse
UDE_FELTER = (
    "alle",
    "besvaret",
    "sammenlignet",
    "venter",
    "partier",
    "politikere",
    "politikere_mindst",
    "sidst_scannet",
)


def ude_token(pid):
    # secrets_contract.py: nøglen skal være en konstant, ikke et opslag.
    if pid == "second_user":
        return ha_secrets.get(UDE_TOKEN_SECOND_USER, required=False)
    return None


def ude_svar_fil(pid):
    return f"/config/ai_feedback/folketing_{pid}_feedback.jsonl"


def ude_kald(method, path, payload=None, timeout=20):
    data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
    req = urllib.request.Request(
        UDE_URL + path,
        data=data,
        method=method,
        headers={"X-Noegle": ha_secrets.get(UDE_NOEGLE), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ude_load():
    try:
        with open(UDE_STATE, encoding="utf-8") as f:
            u = json.load(f)
    except FileNotFoundError, json.JSONDecodeError:
        u = {}
    u.setdefault("personer", {})
    return u


def ude_save(u):
    tmp = UDE_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(u, f, ensure_ascii=False)
    os.replace(tmp, UDE_STATE)


def ude_gem_svar(pid, fra_side, c):
    """Svarene fra siden → hans egen fil. Idempotent: en række pr. (svar, tid)
    der ikke allerede er hans seneste for sagen."""
    fil = ude_svar_fil(pid)
    har = load_svar(fil)
    nye = []
    for sid, r in sorted(fra_side.items(), key=lambda x: str(x[1].get("tid", ""))):
        if not re.fullmatch(r"\d{1,9}", str(sid)) or r.get("svar") not in SVAR:
            continue
        gl = har.get(sid)
        if gl and gl.get("svar") == r["svar"] and gl.get("tid") == r.get("tid"):
            continue
        nye.append(
            {
                "tid": str(r.get("tid") or now_iso())[:40],
                "sag": sid,
                "nummer": (c["sager"].get(sid) or {}).get("nummer"),
                "svar": r["svar"],
                "kilde": "side",
            }
        )
    if nye:
        os.makedirs(os.path.dirname(fil), exist_ok=True)
        with open(fil, "a", encoding="utf-8") as f:
            for rec in nye:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log(f"ude {pid}: {len(nye)} nye svar")
    return len(nye)


def ude_aabne(c, svar, pushet):
    """Pushede, ubesvarede, levende sager, nyeste push først."""
    return sorted(
        (
            sid
            for sid in pushet
            if sid not in svar
            and sid in c["sager"]
            and c["sager"][sid].get("statusid") not in DOEDE_STATUS
        ),
        key=lambda sid: pushet[sid],
        reverse=True,
    )


def ude_doc(c, svar, pushet):
    """Hans side: status_doc på hans svar + de åbne notifikationer + resuméerne."""
    d = status_doc(c, svar, pushet)
    doc = {k: d[k] for k in UDE_FELTER}
    doc["push"] = []
    for sid in ude_aabne(c, svar, pushet):
        s = c["sager"][sid]
        doc["push"].append(
            {
                "id": sid,
                "nummer": s["nummer"],
                "type": SAGSTYPER[s["typeid"]],
                "kort": tekst(s)[0],
                "url": ft_url(c, s),
            }
        )
    tekster = {r["id"]: tekst(c["sager"][r["id"]])[1] for r in doc["alle"]}
    return doc, tekster


def timer_siden(iso):
    if not iso:
        return 1e9
    return (datetime.now(TZ) - datetime.fromisoformat(iso)).total_seconds() / 3600


def ude(c=None, push=False, pr_dag=PR_DAG_DEFAULT):
    """Hent svarene fra add-on'et, send siden tilbage, og (fra scan) push.

    push=True kun fra scan(), der holder LOCK og gemmer cachen bagefter (AI-
    one-lineren lander i den). Webhooken efter et svar synker kun: næste
    spørgsmål står allerede på siden, han sidder med.
    """
    if not ha_secrets.get(UDE_NOEGLE, required=False):
        return 0  # ikke sat op
    lockf = open(UDE_LOCK, "w")
    fcntl.flock(lockf, fcntl.LOCK_EX)  # webhook og scan efter hinanden
    try:
        status = ude_kald("GET", "/int/status")
    except Exception as ex:  # noqa: BLE001 — add-on'et stoppet; næste kørsel
        log(f"ude: add-on'et svarer ikke ({type(ex).__name__})")
        return 1
    if c is None:
        c = load_cache()
    u = ude_load()
    if status.get("public_url"):
        u["public_url"] = status["public_url"]
    nu = datetime.now(TZ)
    dag = nu.date().isoformat()
    sync, skal_pushes = {}, []
    for pid in UDE_PERSONER:
        token = ude_token(pid)
        if not token:
            log(f"ude {pid}: intet link-token (secret_set.py generate {UDE_TOKEN_SECOND_USER})")
            continue
        side = (status.get("personer") or {}).get(pid) or {}
        ude_gem_svar(pid, side.get("svar") or {}, c)
        svar = load_svar(ude_svar_fil(pid))
        p = u["personer"].setdefault(pid, {})
        pushet = p.setdefault("pushet", {})
        p["pushes"] = {dag: (p.get("pushes") or {}).get(dag, 0)}
        aabne = ude_aabne(c, svar, pushet)
        if push and side.get("enheder") and UDE_VINDUE[0] <= nu.hour < UDE_VINDUE[1]:
            q = koe(c, svar, pushet)
            if q and len(aabne) < pr_dag and p["pushes"][dag] < pr_dag:
                sid, s = q[0]
                if not s.get("ai"):
                    try:
                        s["ai"] = ai_kort(s)
                        log(f"AI {s['nummer']}: {s['ai']['kort']}")
                    except Exception as ex:  # noqa: BLE001 — titelkortet
                        log(f"AI sprunget over for {s['nummer']}: {ex}")
                pushet[sid] = now_iso()
                p["pushes"][dag] += 1
                skal_pushes.append((pid, "ny", sid))
            elif aabne and timer_siden(p.get("sidst_push")) >= UDE_PAAMIND_TIMER:
                skal_pushes.append((pid, "paamind", None))
        doc, tekster = ude_doc(c, svar, pushet)
        sync[pid] = {"token": token, "doc": doc, "tekster": tekster}
        p.update(
            besvaret=len(svar),
            aabne=len(doc["push"]),
            enheder=side.get("enheder", 0),
            sidst_set=side.get("sidst_set"),
        )
    try:
        ude_kald("POST", "/int/sync", {"personer": sync}, timeout=60)
    except Exception as ex:  # noqa: BLE001 — ingen push uden den nye side
        log(f"ude: sync fejlede ({type(ex).__name__})")
        return 1
    resync = {}
    for pid, grund, sid in skal_pushes:
        p = u["personer"][pid]
        try:
            r = ude_kald("POST", "/int/push", {"id": pid, "grund": grund}, timeout=60)
        except Exception as ex:  # noqa: BLE001
            r = {"sendt": 0, "fejl": [type(ex).__name__]}
        if r.get("sendt"):
            p["sidst_push"] = now_iso()
            log(f"ude {pid}: push {grund} {sid or ''} → {r['sendt']} enhed(er)")
        else:
            log(f"ude {pid}: push {grund} nåede ingen enhed ({r.get('fejl')})")
            if sid:  # ikke spurgt alligevel: tilbage i køen
                p["pushet"].pop(sid, None)
                p["pushes"][dag] -= 1
                resync[pid] = sync[pid]
    for pid, x in resync.items():
        svar = load_svar(ude_svar_fil(pid))
        x["doc"], x["tekster"] = ude_doc(c, svar, u["personer"][pid]["pushet"])
        u["personer"][pid]["aabne"] = len(x["doc"]["push"])
    if resync:
        try:
            ude_kald("POST", "/int/sync", {"personer": resync}, timeout=60)
        except Exception as ex:  # noqa: BLE001
            log(f"ude: resync fejlede ({type(ex).__name__})")
    u["sidst_synk"] = now_iso()
    ude_save(u)
    return 0


def ude_status():
    """Til sensor.folketing (attribut `ude`): kun tal — aldrig linket."""
    u = ude_load()
    ud = {
        pid: {
            "besvaret": p.get("besvaret", 0),
            "aabne": p.get("aabne", 0),
            "enheder": p.get("enheder", 0),
            "sidst_set": p.get("sidst_set"),
            "sidst_push": p.get("sidst_push"),
        }
        for pid, p in u["personer"].items()
    }
    ud["sidst_synk"] = u.get("sidst_synk")
    return ud


def ude_link(pid="second_user"):
    """Pusher del-siden (Del / SMS / Kopiér hans link) til DIN telefon.

    Linket skrives aldrig ud her (det er hans eneste nøgle) og står ikke i nogen
    state; det går kun i pushen. Ikke i AirBnB: telefonen kan være gæstens.
    """
    u = ude_load()
    base = (u.get("public_url") or "").rstrip("/")
    token = ude_token(pid)
    if not base or not token:
        print("ingen offentlig adresse eller intet token endnu (folketing.py ude)")
        return 1
    mode = (ha("GET", "/api/states/input_select.house_mode") or {}).get("state")
    if mode == "AirBnB":
        print("AirBnB-tilstand: ingen push")
        return 3
    url = f"{base}/t/{token}/?del=1"
    ha(
        "POST",
        "/api/services/notify/mobile_app_phone_a",
        {
            "title": "🏛️ Folketinget: linket til the second user",
            "message": "Tryk for at sende det (Del, SMS eller kopiér). Åbn ikke selve linket "
            "på din egen telefon: så tilmelder den sig som ham.",
            "data": {"clickAction": url, "url": url, "tag": "folketing_ude_link", "sticky": "true"},
        },
    )
    print("sendt til din telefon")
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "status":
        return status()
    if cmd == "scan":
        return scan(dry="--dry-run" in argv, push="--uden-push" not in argv)
    if cmd == "opdater":
        start_scan("--uden-push")
        return 0
    if cmd == "ude":
        return ude()
    if cmd == "opdel" and len(argv) >= 3:
        return opdel_cmd(argv[2])
    if cmd == "ude-link":
        return ude_link()
    if cmd == "svar" and len(argv) >= 4:
        return gem_svar(
            argv[2],
            argv[3],
            re.sub(r"[^a-z]", "", (argv[4] if len(argv) > 4 else "ukendt").lower())[:20],
        )
    if cmd == "vaegt" and len(argv) >= 4:
        return gem_vaegt(
            argv[2],
            argv[3],
            re.sub(r"[^a-z]", "", (argv[4] if len(argv) > 4 else "ukendt").lower())[:20],
        )
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
