---
paths:
  - "addons/**"
---

> *Danish. A path-scoped rule file: Claude Code loads it the first time a
> file matching `paths:` is read. See
> [docs/methodology.md](../../docs/methodology.md).*

# Lokale add-ons

Path-scopet fra CLAUDE.md (Permanente fakta) — loades når du læser en fil
der matcher `paths:`. Samme genkendelses-lag: regel, signatur, entity-navn.
Den lange version (måledata, incidents): `docs/permanente_fakta.md`
(`grep -n "<nøgleord>"`). Ændrer virkeligheden sig, ret BEGGE lag.

- **Lokale add-ons deployes fra `/addons/<slug>/`, ikke fra git-kopien i
  `/config/addons/<slug>/`** — to uafhængige filtræer. **Signatur: rebuild
  svarer `{"result":"ok"}`, alt ser rigtigt ud, og `info` melder stadig den
  GAMLE `version`.** → `cp` FØRST, så `/store/reload`, så **`update` UDEN body**.
  Verificér på `version` i `/addons/<slug>/info`, aldrig på et sundt log.
- **`tailscale funnel --bg` uden funnel-attributten på nodens tag venter FOR
  EVIGT på en admin** — add-on'ets `run.sh` når aldrig `exec` af serveren.
  **Signatur: loggen slutter med "the list of allowed nodes … does not include",
  og port 8080/8081 svarer ikke.** → `timeout 30` på kaldet (Folketing, Trail
  Buddy); en nøgle uden tag giver en utagget node: Machines → Edit ACL tags.
- **SSH-add-on'et kan ikke opdatere sig selv** — Supervisor svarer `403 Forbidden`
  på `/addons/a0d7b954_ssh/update` fra add-on'et selv (de andre add-ons går fint).
  → kald Core-servicen `hassio.addon_update` (`addon: a0d7b954_ssh`, `backup: true`)
  via `/core/api/services/…`; genstarten lukker Claude-terminalen (B304, 6/11).
- **SSH-add-on'ets `packages:` springes HELT over hvis `apk update` fejler ved
  start** (DNS ikke klar efter boot). **Signatur: `No module named 'websockets'`,
  ingen `node`, og add-on-loggen siger "Skipping installation of custom packages".**
  → `scripts/ssh_pakker.sh` (init_commands) prøver igen hvert 30 s i 30 min og
  læser listen fra add-on'ets egne options; log `/tmp/ssh_pakker.log` (12/11).
- **Et add-on's host-port er en dør UDEN login på LAN + tailnet** — ingress
  beskytter kun UI-vejen, og add-ons taler sammen over Docker-nettet
  (`core-mosquitto`, `local-gesture-frame-shim:8090`). **Signatur: en `ports:`-
  linje som ingen enhed uden for NUC'en forbinder til** → `null` (8090, 8099 og
  MQTT lukket 25/10, B251: kamera-billeder + MQTT-password lå åbne).
- **Intet add-on får systemdisken** — Supervisor blokerer `/dev/sda` tavst
  (`tried to access blocked device sda` i Supervisor-loggen, add-on'et dør med
  exit 2). HA Core-containeren ER privilegeret → disk-/hardware-læsning hører i
  en command_line-sensor (`scripts/nuc_smart.py`, B272), ikke i et add-on.
- **Skrive-bytes pr. add-on: Docker-socket'ens blkio** (`/containers/<navn>/stats?
  stream=false&one-shot=true` → `io_service_bytes_recursive`) — Supervisor-API'ets
  `blk_write` er altid 0, og `docker stats` er for grov. Hosten med (journald
  m.fl.): `scripts/nuc_skrivere.py`. **En fil der slettes
  < 30 s efter den er skrevet, når aldrig disken** (`dirty_expire` 30 s) → et
  ringbuffer-galleri skal rulle inden for 30 s (hand_recognition, B273).
- **Music Assistant (`d5369777_music_assistant`) kræver login; boot er `manual`,
  og `input_boolean.hoejttaler_spotify_via_ha` ejer start/stop** (B204). API'et
  kaldes med `scripts/ma_api.py` (password i secrets, printes aldrig). Streams-
  `bind_ip` = LAN-IP'en, ellers annoncerer Spotify Connect Tailscale-adressen
  først. **Signatur: "Højttaler via HA" ses, men forbinder aldrig.** Under DLNA er
  Volumios metadata stale → kilden læses i MPD (`kilde=ha`), også når strømmen
  er SLUT (Volumio bliver stående på `play`). Shell_command-svar med JSON-
  `true` native-parses ikke → `| from_json` (B205).
- **Pause fra Spotify-appen på "Music Assistant Playback" (MA's soloist) når
  ikke højttaleren. MA springer til næste nummer efter ~20 s stall, og Connect-
  pluginnets dealer hænger for evigt.** → `scripts/ma_watch.py` (daemon i
  SSH-add-on'en) oversætter begge fra MA's DEBUG-log (B207). Appens play virker
  kun ~20 s efter pausen (så lukker soloisten); kø-nummeret står i
  `media_item.uri`, IKKE `current_item.uri`.
