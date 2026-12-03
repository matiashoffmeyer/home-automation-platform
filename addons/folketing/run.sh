#!/usr/bin/with-contenv bashio
# Folketinget add-on: start our own Tailscale node, publish ONLY the public page
# (port 8080) with Funnel, then run the server. The internal port 8081 (Home
# Assistant's sync) is never published: it is reachable on the Docker network only.
set -e

export DATA_DIR=/data WWW_DIR=/www PORT=8080 INTERN_PORT=8081
export INTERN_NOEGLE="$(bashio::config 'intern_noegle')"
HOSTNAME_TS="$(bashio::config 'tailscale_hostname')"
AUTHKEY="$(bashio::config 'tailscale_authkey')"

# Joined before (state in /data) → the key can be cleared from the options.
if [ -n "${AUTHKEY}" ] || [ -s /data/tailscale/tailscaled.state ]; then
  mkdir -p /data/tailscale /var/run/tailscale
  tailscaled --tun=userspace-networking --statedir=/data/tailscale \
             --socket=/var/run/tailscale/tailscaled.sock >/proc/1/fd/1 2>&1 &
  for _ in $(seq 1 30); do [ -S /var/run/tailscale/tailscaled.sock ] && break; sleep 1; done
  # The auth key is only needed the first time; state in /data keeps the node.
  if [ -n "${AUTHKEY}" ]; then
    tailscale up --authkey="${AUTHKEY}" --hostname="${HOSTNAME_TS}" --accept-dns=false || \
      tailscale up --hostname="${HOSTNAME_TS}" --accept-dns=false
  else
    tailscale up --hostname="${HOSTNAME_TS}" --accept-dns=false
  fi
  if bashio::config.true 'funnel'; then
    funnel_on() {
      tailscale serve reset >/dev/null 2>&1 || true
      # Without the funnel node attribute the CLI waits forever for an admin
      # (seen 26/11: the server never started) → give up after 30 s.
      timeout 30 tailscale funnel --bg --https=443 8080
    }
    funnel_on || bashio::log.error "Funnel failed: the node's tag needs the funnel node attribute in the Tailscale admin console (README.md)"
    PUBLIC="https://$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
    bashio::log.info "Public address: ${PUBLIC}"
    # Home Assistant reads it from GET :8081/int/status, so the tailnet name is
    # never written into its config.
    export PUBLIC_URL="${PUBLIC}"
    # Funnel watchdog (Trail Buddy, 2026-11-05): Funnel can say "running" while the
    # relay drops every outside TLS handshake. Every 30 min fetch our own public
    # /health the way an outsider does; two misses in a row → re-register Funnel.
    (
      ok() { curl -fsS -o /dev/null --max-time 20 "${PUBLIC}/health"; }
      sleep 300
      while true; do
        if ! ok && { sleep 60; ! ok; }; then
          echo "[funnel-watchdog] ${PUBLIC} unreachable from outside: re-registering Funnel"
          sleep 3
          funnel_on >/dev/null 2>&1 || echo "[funnel-watchdog] funnel on failed"
          sleep 30
          if ok; then echo "[funnel-watchdog] reachable again"; else echo "[funnel-watchdog] still unreachable"; fi
        fi
        sleep 1800
      done
    ) >/proc/1/fd/1 2>&1 &
  else
    tailscale serve reset >/dev/null 2>&1 || true
  fi
else
  bashio::log.warning "No tailscale_authkey: only reachable inside HA as http://local-folketing:8080"
fi

exec python3 /server.py
