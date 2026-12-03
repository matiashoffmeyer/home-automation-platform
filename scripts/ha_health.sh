#!/usr/bin/env bash
# ha_health.sh: the house's standing health checks, in one place.
#
# Replaces a 47-line shell block that used to live in CLAUDE.md. Commands in a
# file that is run cost no context, while commands in an instruction file are
# read in every session. Output is deliberately short: counts and deviations,
# not dumps. Dig afterwards if something shows up.
#
# Runs on the Home Assistant host and uses $SUPERVISOR_TOKEN.
#
#   ./scripts/ha_health.sh              # everything (weekly check)
#   ./scripts/ha_health.sh deploy       # after a deploy: automations that failed
#                                       #   validation (failure class #22) + blind
#   ./scripts/ha_health.sh blind        # blind presence channels; read this FIRST
#                                       #   when explaining presence behaviour
#   ./scripts/ha_health.sh kamera       # guest-mode camera compliance (a legal
#                                       #   requirement); deliberately not notified
#   ./scripts/ha_health.sh people       # people count fell without the front door
#                                       #   (user-spec; the rule leaked for months)
#   ./scripts/ha_health.sh nuc          # the NUC's health: SMART, wear window,
#                                       #   writes per day, temperature (B272)
#   ./scripts/ha_health.sh backstop     # lamps whose watchdog does the primary
#                                       #   exit's job (failure class #25, B290)
#   ./scripts/ha_health.sh parsere     # monitors that read logs they do not own:
#                                       #   0 matched of N = blind (failure class #32)
#   ./scripts/ha_health.sh log [n]      # the last n lines of the core log (200)
#   ./scripts/ha_health.sh flags|flipflop|lights|noisy|zha|docs|backup|sys

set -uo pipefail
API="http://supervisor/core/api"
AUTH=(-H "Authorization: Bearer ${SUPERVISOR_TOKEN:?SUPERVISOR_TOKEN mangler}")
DB=/config/home-assistant_v2.db

api() { curl -s -m 30 "${AUTH[@]}" "$API/$1"; }
hdr() { printf '\n=== %s ===\n' "$1"; }

# Fejlklasse #22: en automation i unavailable er valideringsfejlet og STUM.
# Skal køres efter HVER deploy. Skelner ægte fejl fra registry-orphans:
# orphans bærer restored: true, ægte fejl gør ikke.
check_deploy() {
  hdr "Fejlede automations (fejlklasse #22)"
  api states | python3 -c '
import json,sys
bad=[s for s in json.load(sys.stdin)
     if s["entity_id"].startswith("automation.") and s["state"]=="unavailable"
     and not s["attributes"].get("restored")]
print(f"{len(bad)} valideringsfejlet")
for s in bad: print("  FEJL:", s["entity_id"])
if bad: print("  -> aarsag: ./scripts/ha_health.sh log | grep validat")
'
  hdr "Template-fejl i loggen (sidste 200 linjer)"
  local n; n=$(curl -s -m 30 "${AUTH[@]}" "http://supervisor/core/logs?lines=200" 2>/dev/null \
    | grep -ciE "could not be validated|TemplateError") || true
  echo "${n:-0} linjer med validerings-/template-fejl"
}

check_blind() {
  # Blinde presence-kanaler forklarer en MASSE adfaerd: `unavailable` laeses som
  # `off` overalt (fejlklasse #9), saa et doedt instrument svarer "her er tomt"
  # med fuld selvsikkerhed. Naesten altid fordi en vaegkontakt er slukket —
  # normal brug, ikke en fejl, og derfor varsles der ikke om det (09-09f).
  # Staar her saa enhver session ser det UDEN at vide at den skulle spoerge.
  hdr "Presence-blindhed (laes FOER du forklarer presence-adfaerd)"
  api states | python3 -c '
import json,sys
d={s["entity_id"]:s for s in json.load(sys.stdin)}
c=d.get("sensor.presence_signal_confidence")
b=d.get("binary_sensor.presence_kanaler_blinde")
if not c: print("konfidens-sensor mangler"); raise SystemExit
a=c["attributes"]; n=int(a.get("blinde_antal") or 0)
print("konfidens", c["state"], "% |", n, "blinde kanaler")
if n:
    print("  blinde:    ", a.get("blinde"))
    if b: print("  forklaret: ", b["attributes"].get("forklaret"),
                " (vaegkontakt slukket = normalt)")
    print("  -> presence-logik i DISSE rum svarer tomt uanset virkeligheden")
'
}

# AirBnB-kamera-compliance. Kameraet i koekkenet (gestus-stakken) SKAL vaere
# fuldstaendigt deaktiveret under AirBnB — det er et lovkrav, ikke en praeference.
# Tjekket bor HER og ikke i en notifikation, fordi en push om at kameraet stadig
# koerer netop ville afsloere at der ER et kamera (docs/gesture_recognition.md).
# Samme loesning som blindheds-maalingen i 09-09f: et varsel uden en modtager
# blev rullet tilbage til ren diagnostik.
#
# Lagene er IKKE ligevaerdige. Kun mennesket kan bevise "pakket vaek" — en
# stroemloes Tapo der ligger paa bordpladen er usynlig for enhver maaling, og
# DET er grunden til at kvitteringen i packages/kamera_airbnb_vagt.yaml er
# ankeret. Alt herunder kan kun FALSIFICERE den kvittering, aldrig erstatte den.
check_kamera() {
  hdr "AirBnB-kamera-compliance (lovkrav)"
  local addons; addons=$(curl -s -m 30 "${AUTH[@]}" "http://supervisor/addons" 2>/dev/null)
  api states | ADDONS="$addons" python3 -c '
import json,re,socket,sys,os,urllib.request
st=json.load(sys.stdin)
d={s["entity_id"]:s for s in st}
mode=(d.get("input_select.house_mode") or {}).get("state","?")

kameraer=[s["entity_id"] for s in st if s["entity_id"].startswith("camera.")]
# Plug-heuristik: kameraet sidder (09-14) i en almindelig stikkontakt uden
# plug-styring, saa listen er tom. Pares der en plug, skal den hedde noget med
# "kamera" — ellers er den usynlig her.
plugs=[s for s in st if s["entity_id"].split(".")[0] in ("switch","light")
       and "kamera" in s["entity_id"]]
try:
    ad=json.loads(os.environ.get("ADDONS") or "{}")
    lst=ad["data"]["addons"] if isinstance(ad.get("data"),dict) else (ad.get("data") or [])
except Exception:
    lst=[]
def har(a,*ord_):
    s=(a.get("slug","")+" "+a.get("name","")).lower()
    return all(o in s for o in ord_)
hr=[a for a in lst if har(a,"hand","recognition")]
# Shimmen er den der FAKTISK aabner RTSP-forbindelsen; hand_recognition henter
# kun JPEGs fra den. Kigger man kun efter gestus-add-on\x27et, overser man altsaa
# praecis det lag der traekker video ud af kameraet.
shim=[a for a in lst if har(a,"frame","shim")]

print(f"house_mode={mode} | {len(kameraer)} camera-entities | "
      f"{len(plugs)} kamera-plug | {len(shim)} frame-shim | {len(hr)} hand-recognition")

if not kameraer and not plugs and not hr and not shim:
    print("  intet at haandhaeve — kamera-stakken findes ikke i huset endnu")
    raise SystemExit

if mode != "AirBnB":
    print("  ikke AirBnB — ingen restriktion aktiv")
    raise SystemExit

def sup(path):
    req=urllib.request.Request("http://supervisor"+path,
        headers={"Authorization":"Bearer "+os.environ.get("SUPERVISOR_TOKEN","")})
    with urllib.request.urlopen(req,timeout=15) as r: return json.load(r)["data"]

def kamera_endpoints():
    """host:port fra shimmens egne options — ét sted at vedligeholde IP\x27en.

    RTSP-URL\x27en baerer kamera-kontoens kodeord, saa kun host og port maa
    forlade denne funktion; resten af strengen roeres aldrig.
    """
    ud=set()
    for a in shim:
        try: opts=sup("/addons/%s/info" % a["slug"]).get("options") or {}
        except Exception: continue
        for cam in opts.get("cameras") or []:
            m=re.match(r"rtsps?://(?:[^@/]*@)?([^/:]+)(?::(\d+))?", cam.get("rtsp_url") or "")
            if m: ud.add((m.group(1), int(m.group(2) or 554)))
    return ud

# Under AirBnB skal ALLE lag vaere nede.
fejl=[]
kvit=(d.get("input_text.kamera_airbnb_status") or {}).get("state","")
if not kvit.startswith("pakket_vaek"):
    fejl.append("IKKE KVITTERET: mennesket har ikke bekraeftet pakket vaek (%s)" % (kvit or "tom"))
for p in plugs:
    if p["state"] == "on": fejl.append("PLUG TAENDT: " + p["entity_id"])
for a in shim:
    if a.get("state") == "started": fejl.append("SHIM KOERER — aabner RTSP: " + str(a.get("slug")))
for a in hr:
    if a.get("state") == "started": fejl.append("ADD-ON KOERER: " + str(a.get("slug")))
for k in kameraer:
    if d[k]["state"] not in ("unavailable","off","idle"): fejl.append("KAMERA AKTIVT: " + k)
# Ensrettet bevis: svarer den, er den stroemfoerende. Tavshed betyder derimod
# INTET (forkert DHCP-lease, wifi nede), saa proben maa kun kunne tilfoeje en
# fejl — aldrig frikende. Derfor staar den efter kvitterings-tjekket.
for host,port in sorted(kamera_endpoints()):
    try:
        with socket.create_connection((host,port),timeout=2): pass
        fejl.append("KAMERA SVARER PAA %s:%d — den er STROEMFOERENDE" % (host,port))
    except OSError:
        pass
if fejl:
    print("  ⛔ IKKE COMPLIANT under AirBnB:")
    for f in fejl: print("    ", f)
    print("    -> traek stikket FOERST (juridisk lag), derefter shim + add-on")
else:
    print("  ✅ compliant: kvitteret, add-ons nede, kameraet svarer ikke")
'
}

check_flags() {
  # Kun TILSTANDS-flag. De ~150 konfig-flag (*_enabled, notif_*, *_spot_N) er
  # on by design og drukner signalet — de er ikke "stuck", de er indstillinger.
  hdr "Stuck-kandidater: tilstands-flag der staar on"
  api states | python3 -c '
import json,sys,re,datetime
skip=re.compile(r"_enabled$|^notif_|^dance_room_|_spot_\d+$|^user_prefs_")
now=datetime.datetime.now(datetime.timezone.utc)
rows=[]
for s in json.load(sys.stdin):
    if not s["entity_id"].startswith("input_boolean.") or s["state"]!="on": continue
    n=s["entity_id"][14:]
    if skip.search(n): continue
    age=(now-datetime.datetime.fromisoformat(s["last_changed"])).total_seconds()/3600
    rows.append((age,n))
print(len(rows),"tilstands-flag on (konfig-flag filtreret fra)")
for age,n in sorted(rows,reverse=True):
    print(f"  {age:6.1f} t  {n}" + ("   <-- gammelt, tjek" if age>36 else ""))
'
}

check_lights() {
  hdr "Lys taendt af automations seneste 24 t"
  local start; start=$(date -u -d "@$(( $(date +%s) - 86400 ))" '+%Y-%m-%dT%H:%M:%SZ')
  api "logbook/$start" | python3 -c '
import json,sys,collections
try: ev=json.load(sys.stdin)
except Exception: print("logbook tomt/fejl"); raise SystemExit
c=collections.Counter(e.get("context_name","?") for e in ev
    if str(e.get("entity_id","")).startswith("light.")
    and e.get("context_event_type")=="automation_triggered")
for name,n in c.most_common(12): print(f"  {n:4d}x {name}")
'
}

check_noisy() {
  hdr "Mest skiftende entities (24 t) — stoej/flap-jagt"
  sqlite3 "$DB" "SELECT sm.entity_id, COUNT(*) c FROM states_meta sm
    JOIN states s ON sm.metadata_id = s.metadata_id
    WHERE s.last_updated_ts > strftime('%s','now','-1 day')
    GROUP BY sm.entity_id ORDER BY c DESC LIMIT 15;" 2>/dev/null \
    || echo "  (DB laast — HA skriver; proev igen)"
}

check_zha() {
  hdr "Utilgaengelige devices (batteri/mesh)"
  api states | python3 -c '
import json,sys
u=[s["entity_id"] for s in json.load(sys.stdin)
   if s["state"]=="unavailable" and not s["attributes"].get("restored")
   and s["entity_id"].split(".")[0] in ("light","binary_sensor","sensor","cover","switch")]
print(len(u),"unavailable")
for e in sorted(u)[:20]: print("  ",e)
'
}

# Rum-dossiers + dependency_map er genererede; er de stale, svarer de FORKERT.
# (entity_catalog.md er vaek 2026-10-05: "hvor bruges X" = `hq.py where X`,
# som scanner LIVE og derfor aldrig er stale.)
check_docs() {
  hdr "Auto-docs friskhed"
  local cat=docs/auto/dependency_map.md
  [ -f "$cat" ] || { echo "  MANGLER: $cat -> python3 scripts/gen_docs.py"; return; }
  local nyest; nyest=$(find automations packages dashboards -name '*.yaml' -newer "$cat" 2>/dev/null | wc -l)
  echo "$nyest yaml-filer er nyere end dependency_map.md"
  if [ "$nyest" -gt 0 ]; then echo "  -> python3 scripts/gen_docs.py && git add docs/auto"; fi
}

# User-spec: people count falder KUN efter hoveddøren (eller brugerens egen
# rettelse). Reglen lækkede i tre måneder fordi intet tjekkede det viste tal.
check_people() { hdr "People count kun ned ved hoveddør"; python3 "$(dirname "$0")/people_invariant.py" --dage 2; }

# Fejlklasse #25: en udgang der venter på at radaren siger ÉN ting, arver dens
# løgn den anden vej — og så tager watchdog'en over, en halv time for sent
# (B290: sove-loftet slukket 29× af spøgelses-watchdog'en mod 13× af "tomt").
check_backstop() { hdr "Backstop gør den primære vejs arbejde (7 døgn)"; python3 "$(dirname "$0")/backstop_share.py" --dage 7; }

check_nuc() {
  # B272: SMART-tallene er HA's 6-timers aflæsning (scripts/nuc_smart.py kan kun
  # køre i den privilegerede HA-container); temperatur og skrivninger læses live.
  hdr "NUC-helbred"
  local oppe gb temp
  oppe=$(awk '{printf "%.1f", $1/86400}' /proc/uptime)
  gb=$(awk -v d="$oppe" '{printf "%.1f", (d > 0 ? $7*512/1e9/d : 0)}' /sys/block/sda/stat)
  for h in /sys/class/hwmon/hwmon*; do [ "$(cat "$h/name")" = coretemp ] && temp=$(( $(cat "$h/temp1_input") / 1000 )); done
  # Maskine og disk læses live (OptiPlex 3040 + TOSHIBA THNSNK12 fra 27/11; NUC'en er kold reserve).
  echo "$(cat /sys/class/dmi/id/product_name 2>/dev/null) (BIOS $(cut -d/ -f3 /sys/class/dmi/id/bios_date 2>/dev/null)) · $(cat /sys/block/sda/device/model 2>/dev/null) $(awk '{printf "%.0f", $1*512/1e9}' /sys/block/sda/size) GB · oppe $oppe døgn · load $(cut -d' ' -f1-3 /proc/loadavg)"
  echo "CPU ${temp:-?} °C · skrevet $gb GB/døgn siden boot"
  api states | python3 -c '
import json,sys
st={s["entity_id"]:s for s in json.load(sys.stdin)}
g=lambda e:st.get("sensor."+e,{}).get("state","mangler")
a=st.get("sensor.nuc_smart",{}).get("attributes",{})
al=st.get("binary_sensor.nuc_helbred_alarm",{})
ts=str(a.get("ts","?"))[5:16].replace("T"," ")
print("SMART %s (læst %s) · slid %s %% · vindue %s år" % (g("nuc_smart"),ts,g("nuc_ssd_slid"),g("nuc_ssd_vindue")))
print("  skrevet i alt %s GiB (NAND %s) · slettecyklus snit/max %s/%s · liv tilbage %s %% · disk %s °C (max %s)" % (a.get("host_writes_gib"),a.get("nand_writes_gib"),a.get("avg_erase"),a.get("max_erase"),a.get("liv_tilbage_pct"),a.get("disk_temp"),a.get("disk_temp_max")))
fejl=["bad_blocks_later","retired_blocks","pending","uncorrectable","crc_errors","error_log"]
print("  fejl-tællere: "+" · ".join("%s %s" % (k,a.get(k)) for k in fejl)+" · kernel "+g("nuc_kernel_fejl"))
print("  strøm: %s power cycles, heraf %s usikre nedlukninger · POH %s" % (a.get("power_cycles"),a.get("unsafe_shutdowns"),a.get("power_on_hours")))
grunde=al.get("attributes",{}).get("grunde","")
print("Alarm: "+al.get("state","mangler")+(" -> "+grunde if grunde else ""))
'
  echo "Uden tæller (B272.7): strømforsyning · kølepasta/blæser · CMOS-batteri"
}

# Per location (B252): HA counts a backup as successful even when a location
# was unavailable, so the age per location is the real check.
check_backup() {
  hdr "Backups pr. placering"
  python3 "$(dirname "$0")/backup_db_ugentlig.py" status | python3 -c '
import json,sys
d=json.load(sys.stdin)
t=lambda x:"ingen" if x is None else "%s t" % x
for a,v in d["agenter"].items():
  print("  %-40s %d kopier · nyeste %s · nyeste med DB %s%s" % (a,v["antal"],t(v["nyeste_alder_t"]),t(v["nyeste_db_alder_t"]),"" if v["konfigureret"] else " (IKKE konfigureret)"))
print("  DB-flag nu: %s (sættes 03:00) · DB-backup på alle placeringer: %s" % (d["include_database"],t(d["nyeste_db_alder_t"])))
for a in d["agent_fejl"]: print("  FEJL: %s svarer ikke" % a)
'
}
check_flipflop() {
  # Fejlklasse #29: en tilstand der ryddes og sættes igen inden for få minutter
  # er to automatik-veje der overskriver hinanden — typisk en soak/backstop der
  # tæller tid fra FØR clear'et (2026-11-02: godmorgen-clear 05:39, auto-godnat
  # 05:45 → open plan kulsort). Kører over 7 døgn; hit = læs `hq.py who <flag>`.
  hdr "Flip-flop: tilstands-flag sat igen < 30 min efter clear (7 døgn)"
  local start end; start=$(date -u -d "@$(( $(date +%s) - 7*86400 ))" '+%Y-%m-%dT%H:%M:%SZ'); end=$(date -u '+%Y-%m-%dT%H:%M:%SZ')
  local ids="input_boolean.godnat_active,input_boolean.godnat_voksne_active,input_boolean.godnat_boern_active,input_boolean.putning_sove_active,input_boolean.sleepover_i_nat,input_boolean.kalde_active,input_boolean.open_plan_fuldt_lys"
  api "history/period/$start?end_time=$end&filter_entity_id=$ids&minimal_response&no_attributes" | python3 -c '
import json,sys,datetime
from zoneinfo import ZoneInfo
tz=ZoneInfo("Europe/Copenhagen"); n=0
for rows in json.load(sys.stdin):
    eid=rows[0]["entity_id"] if rows else "?"
    seq=[(r["state"],datetime.datetime.fromisoformat(r["last_changed"])) for r in rows if r["state"] in ("on","off")]
    for (a,_),(b,tb),(c,tc) in zip(seq,seq[1:],seq[2:]):
        if a=="on" and b=="off" and c=="on" and (tc-tb).total_seconds()<1800:
            n+=1; print(f"  {eid}: off {tb.astimezone(tz):%m-%d %H:%M} → on igen {tc.astimezone(tz):%H:%M} ({(tc-tb).total_seconds()/60:.0f} min)")
print(f"  {n} flip-flop(s)" + ("" if n else " — rent"))
'
}

check_parsere() {
  # Fejlklasse #32 (B340): en vagt der parser et fremmed format og matcher INTET
  # ligner "alt roligt". Hver linje her er en vagt der var/er blind.
  hdr "Log-parsere (#32: 0 genkendt af N = blind, ikke rolig)"
  api states/sensor.cyber_status | python3 -c '
import json,sys
a=json.load(sys.stdin).get("attributes",{})
p=a.get("parser") or {}
bad=[k + ": " + str(v.get("afvigere")) + " af " + str(v.get("relevante")) for k,v in p.items() if isinstance(v,dict) and v.get("afvigere")]
blind=[g for g in a.get("grunde",[]) if "format" in g]
print("cyber_vagt: " + ("BLIND — " + "; ".join(bad+blind) if bad or blind else ("ok " + json.dumps(p) if p else "ingen parser-attribut endnu")))'
  # ma_watch (B207) læser soloistens DEBUG-linjer; Spotify-provideren skal stå på
  # DEBUG (sat 3/12 — havde stået på GLOBAL=INFO siden MA-genstarten 27/11).
  local pid strm dbg
  pid=$(cat /data/ma_watch/daemon.pid 2>/dev/null)
  if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then echo "ma_watch: daemon KØRER IKKE"
  elif command -v docker >/dev/null; then
    # Tæl fra seneste niveau-skift (MA logger "Log level configured to X" ved
    # provider-start): niveau ≠ DEBUG, eller strømme uden en eneste
    # Spotify-DEBUG-linje efter skiftet = blind.
    local niv
    read -r strm dbg niv < <(docker logs app_d5369777_music_assistant 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | awk '
      /\[music_assistant\.Spotify\] Log level configured to/ {niv=$NF; strm=0; dbg=0; next}
      /Start Queue Flow stream/ {strm++}
      /DEBUG .*\[music_assistant\.Spotify\]/ {dbg++}
      END {print strm+0, dbg+0, (niv=="" ? "ukendt" : niv)}')
    if [ "$niv" != "DEBUG" ] || { [ "$strm" -gt 0 ] && [ "$dbg" -eq 0 ]; }; then
      echo "ma_watch: BLIND — Spotify-provideren logger $niv; $strm MA-strømme, $dbg Spotify-DEBUG-linjer (sæt log_level DEBUG via ma_api.py config/providers/save)"
    else echo "ma_watch: ok (DEBUG; $strm strømme, $dbg Spotify-DEBUG-linjer siden)"; fi
  fi
  if [ -s /data/otbr_selfheal/zombie_format.json ] && [ "$(cat /data/otbr_selfheal/zombie_format.json)" != "{}" ]; then
    echo "thread_zombie_kick: BLIND — $(cat /data/otbr_selfheal/zombie_format.json)"
  else echo "thread_zombie_kick: ok"; fi
}

check_sys()    { hdr "Ressourcer"; free -h | head -2; df -h /config | tail -1; uptime; }

case "${1:-all}" in
  deploy) check_deploy; check_blind ;;
  blind)  check_blind ;;
  kamera) check_kamera ;;
  people) check_people ;;
  backstop) check_backstop ;;
  flags)  check_flags ;;
  lights) check_lights ;;
  noisy)  check_noisy ;;
  zha)    check_zha ;;
  docs)   check_docs ;;
  backup) check_backup ;;
  sys)    check_sys ;;
  flipflop) check_flipflop ;;
  nuc)    check_nuc ;;
  parsere) check_parsere ;;
  log)    curl -s -m 30 "${AUTH[@]}" "http://supervisor/core/logs?lines=${2:-200}" ;;
  all)    check_deploy; check_blind; check_kamera; check_people; check_flags; check_flipflop; check_backstop; check_lights; check_noisy; check_zha; check_docs; check_backup; check_sys; check_nuc; check_parsere ;;
  *)      sed -n '2,20p' "$0"; exit 1 ;;
esac
