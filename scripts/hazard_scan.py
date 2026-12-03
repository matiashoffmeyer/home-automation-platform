#!/usr/bin/env python3
"""Mechanical checks for bugs that hit the house 19/11-3/12 (pre-commit, blocking).

Each check is a failure that a review found by hand and that a parser can find
by itself. They all exit 1 on a new hit; deliberate cases go in the ALLOWLIST
of that check, with a reason.

  button_unknown   A trigger on an ``input_button``/``button`` with ``from:`` or
                   ``not_from: unknown`` swallows the FIRST press ever (a button
                   sits on ``unknown`` until then). Cyber-Kvittér 23/11
                   (3814db27). Write ``not_from: [unavailable]`` +
                   ``not_to: [unavailable, unknown]``.
  grace_after_off  A grace/hold flag set AFTER the off call in the same
                   sequence: another path can turn the light back on in
                   between (#35, "sluk alt" 5 of 13 presses re-lit, 4cba9c7e).
                   Set the grace FIRST.
  clamp_direct     A slider with a physical ceiling is clamped in ONE helper;
                   reading it directly bypasses the clamp (stue vest ran to the
                   bottom 2/12 on 19.95 s, 7d819659). See ``CLAMPED``.
  tile_feature     A dashboard ``features:`` type that does not exist, or does
                   not fit the entity's domain, renders as an error tile
                   (8be6bef0: 'slider' instead of numeric-input).
  context_parent   ``parent_id is none`` as "manual": a time-triggered automation
                   has no parent either (terrace hold set by its own 00:00 on,
                   27/11). → ``manuel()``/``enhed()`` in kontekst.jinja.
  datetime_as_ts   ``as_timestamp(states('input_datetime.X'))`` parses the naive
                   local string as UTC (+1 h in winter). → ``state_attr(x,
                   'timestamp')``.
  repeat_index0    ``repeat.index0`` does not exist (``repeat.index``, 1-based).
  house_mode_normal  ``house_mode == 'Normal'`` also excludes Home Vacation;
                   per-file count ratchet in ``NORMAL_ONLY_ALLOW`` (B341).
  variables_bool   A ``variables:`` value rendering bare true/false is a truthy
                   STRING. → ``{{ true }}``/``{{ false }}``.
  retrigger_reads_trigger  An automation fired via ``automation.trigger`` has no
                   ``trigger``; reading ``trigger.x`` aborts it unless guarded by
                   ``trigger is defined``.
  airbnb_push      A direct ``notify.mobile_app_*`` without a house_mode gate
                   pushes to a guest's phone (AirBnB = silent). See
                   ``AIRBNB_PUSH_FILES``/``AIRBNB_PUSH_ALLOW``.
  bath_off_fugt    A bathroom light off without ``badevaerelse_fugt_frisk`` (#21).
  light_on_echo, initial_forced, attr_now  RATCHETS: a count per file that may
                   only fall (``scripts/hazard_baseline.json``; ``--freeze``
                   lowers it, ``baseline_grew`` blocks raising it by hand).

    python3 scripts/hazard_scan.py [--check NAME] [--freeze]
"""

import argparse
import glob
import os
import re
import sys

import yaml

ROOT = os.environ.get("HAZARD_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

YAML_GLOBS = (
    "automations/**/*.yaml",
    "packages/**/*.yaml",
    "script_pkg/**/*.yaml",
    "scripts.yaml",
)

# --- grace_after_off ---------------------------------------------------------
GRACE_ALLOWLIST: dict[str, str] = {
    # "<automation/script id>": "why the order is correct",
}

# --- clamp_direct ------------------------------------------------------------
# slider -> files allowed to read it (the definition, the clamp helper, the tile).
CLAMPED = {
    "input_number.gardin_vest_ned_sekunder": {
        "packages/broadlink_gardiner.yaml",
        "custom_templates/gardin_vest.jinja",
        "dashboards/settings.yaml",
        "scripts/helpers_export.py",
    },
}

# --- tile_feature ------------------------------------------------------------
# feature type -> entity domains it works on (None = any). A new type that HA
# really has: add it here with its domains — check the frontend docs first.
FEATURE_DOMAINS = {
    "numeric-input": {"input_number", "number"},
    "select-options": {"input_select", "select"},
    "light-brightness": {"light"},
    "light-color-temp": {"light"},
    "cover-open-close": {"cover"},
    "cover-position": {"cover"},
    "cover-tilt": {"cover"},
    "cover-tilt-position": {"cover"},
    "toggle": {
        "switch",
        "input_boolean",
        "light",
        "fan",
        "siren",
        "humidifier",
        "automation",
        "script",
    },
    "counter-actions": {"counter"},
    "vacuum-commands": {"vacuum"},
    "media-player-playback": {"media_player"},
    "media-player-volume-slider": {"media_player"},
    "media-player-volume-buttons": {"media_player"},
    "climate-hvac-modes": {"climate"},
    "climate-preset-modes": {"climate"},
    "climate-fan-modes": {"climate"},
    "target-temperature": {"climate", "water_heater"},
    "fan-speed": {"fan"},
    "fan-preset-modes": {"fan"},
    "fan-oscillate": {"fan"},
    "fan-direction": {"fan"},
    "lock-commands": {"lock"},
    "lock-open-door": {"lock"},
    "update-actions": {"update"},
    "valve-open-close": {"valve"},
    "valve-position": {"valve"},
    "alarm-modes": {"alarm_control_panel"},
    "lawn-mower-commands": {"lawn_mower"},
    "trend-graph": None,
    "area-controls": None,
}


class _Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    pass


def _any_tag(loader, _suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_Loader.add_multi_constructor("!", _any_tag)


_CACHE: dict = {}


def _load(path):
    if path in _CACHE:
        return _CACHE[path]
    _CACHE[path] = None
    try:
        with open(path, encoding="utf-8") as f:
            _CACHE[path] = yaml.load(f, Loader=_Loader)  # noqa: S506 - a SafeLoader subclass
    except Exception:  # noqa: BLE001 — ha_offline.py validates syntax
        pass
    return _CACHE[path]


def _yaml_files():
    seen = set()
    for g in YAML_GLOBS:
        for p in glob.glob(os.path.join(ROOT, g), recursive=True):
            if p not in seen:
                seen.add(p)
                yield p


def _units(path):
    """Yield (kind, id, body) for every automation and script in a file."""
    data = _load(path)
    if isinstance(data, list):
        for a in data:
            if isinstance(a, dict):
                yield "automation", str(a.get("id") or a.get("alias")), a
        return
    if not isinstance(data, dict):
        return
    autos = data.get("automation")
    if isinstance(autos, list):
        for a in autos:
            if isinstance(a, dict):
                yield "automation", str(a.get("id") or a.get("alias")), a
    scripts = data.get("script")
    if isinstance(scripts, dict):
        for sid, s in scripts.items():
            if isinstance(s, dict):
                yield "script", str(sid), s
    if os.path.basename(path) == "scripts.yaml":
        for sid, s in data.items():
            if isinstance(s, dict) and "sequence" in s:
                yield "script", str(sid), s


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _rel(p):
    return os.path.relpath(p, ROOT)


# ---------------------------------------------------------------------------
def check_button_unknown():
    hits = []
    for path in _yaml_files():
        for kind, uid, body in _units(path):
            if kind != "automation":
                continue
            for t in _as_list(body.get("trigger") or body.get("triggers")):
                if not isinstance(t, dict):
                    continue
                if (t.get("platform") or t.get("trigger")) != "state":
                    continue
                ents = [str(e) for e in _as_list(t.get("entity_id"))]
                if not any(e.startswith(("input_button.", "button.")) for e in ents):
                    continue
                nf = [str(v) for v in _as_list(t.get("not_from"))]
                if "from" in t or "unknown" in nf:
                    hits.append(
                        f"{_rel(path)}: {uid}: knap-trigger på {', '.join(ents)} med "
                        f"{'from:' if 'from' in t else 'not_from: unknown'} sluger det første tryk "
                        "→ not_from: [unavailable] + not_to: [unavailable, unknown]"
                    )
    return hits


# ---------------------------------------------------------------------------
OFF_SERVICES = {"light.turn_off", "switch.turn_off", "homeassistant.turn_off"}
GRACE_SET = {"input_boolean.turn_on", "input_datetime.set_datetime", "timer.start"}


def _svc(step):
    s = step.get("service") or step.get("action")
    return s if isinstance(s, str) else ""


def _targets(step):
    out = []
    for src in (step.get("target"), step.get("data"), step):
        if isinstance(src, dict):
            out += [str(e) for e in _as_list(src.get("entity_id"))]
    return out


def _sequences(seq):
    """Yield every step list reachable from a sequence (itself included)."""
    seq = _as_list(seq)
    yield seq
    for step in seq:
        if not isinstance(step, dict):
            continue
        for opt in _as_list(step.get("choose")):
            if isinstance(opt, dict):
                yield from _sequences(opt.get("sequence"))
        for key in ("default", "then", "else", "sequence"):
            if key in step:
                yield from _sequences(step[key])
        for br in _as_list(step.get("parallel")):
            yield from _sequences(
                br.get("sequence") if isinstance(br, dict) and "sequence" in br else br
            )
        rep = step.get("repeat")
        if isinstance(rep, dict):
            yield from _sequences(rep.get("sequence"))


def check_grace_after_off():
    hits = []
    for path in _yaml_files():
        for _kind, uid, body in _units(path):
            if uid in GRACE_ALLOWLIST:
                continue
            for seq in _sequences(
                body.get("action") or body.get("actions") or body.get("sequence")
            ):
                off_at = None
                for i, step in enumerate(seq):
                    if not isinstance(step, dict):
                        continue
                    svc = _svc(step)
                    if svc in OFF_SERVICES and off_at is None:
                        off_at = i
                    elif off_at is not None and svc in GRACE_SET:
                        grace = [e for e in _targets(step) if "grace" in e]
                        if grace:
                            hits.append(
                                f"{_rel(path)}: {uid}: {', '.join(grace)} sættes EFTER {_svc(seq[off_at])} "
                                "(trin {}→{}) — sæt grace FØR sluk'et (#35)".format(
                                    off_at + 1, i + 1
                                )
                            )
    return hits


# ---------------------------------------------------------------------------
def check_clamp_direct():
    hits = []
    files = list(_yaml_files())
    files += glob.glob(os.path.join(ROOT, "custom_templates/*.jinja"))
    files += glob.glob(os.path.join(ROOT, "dashboards/*.yaml"))
    files += glob.glob(os.path.join(ROOT, "scripts/*.py"))
    me = os.path.abspath(__file__)
    for path in files:
        if os.path.abspath(path) == me:
            continue
        rel = _rel(path)
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            continue
        for ent, allowed in CLAMPED.items():
            if rel in allowed or ent not in text:
                continue
            for n, line in enumerate(text.splitlines(), 1):
                code = line.split("#", 1)[0] if path.endswith((".yaml", ".py")) else line
                if ent in code:
                    hits.append(
                        f"{rel}:{n}: læser {ent} direkte — brug clamp-helperen (se CLAMPED)"
                    )
    return hits


# ---------------------------------------------------------------------------
def _walk_cards(o, inherited=None):
    if isinstance(o, dict):
        ent = o.get("entity") if isinstance(o.get("entity"), str) else inherited
        if isinstance(o.get("features"), list):
            for f in o["features"]:
                if isinstance(f, dict):
                    yield ent, f.get("type")
        for v in o.values():
            yield from _walk_cards(v, ent)
    elif isinstance(o, list):
        for v in o:
            yield from _walk_cards(v, inherited)


def check_tile_feature():
    hits = []
    for path in glob.glob(os.path.join(ROOT, "dashboards/*.yaml")):
        data = _load(path)
        for ent, ftype in _walk_cards(data):
            if ftype not in FEATURE_DOMAINS:
                hits.append(
                    f"{_rel(path)}: ukendt tile-feature '{ftype}' ({ent}) — findes den i HA? så i FEATURE_DOMAINS"
                )
                continue
            doms = FEATURE_DOMAINS[ftype]
            if doms and ent and not re.search(r"[{}]", ent) and ent.split(".", 1)[0] not in doms:
                hits.append(
                    f"{_rel(path)}: feature '{ftype}' virker ikke på {ent} (kun {', '.join(sorted(doms))})"
                )
    return hits


# ---------------------------------------------------------------------------
# Template checks: every string in the YAML (comments are gone after parsing)
# plus the custom_templates/*.jinja macros (with {# #} stripped).


def _strings(o, path=()):
    if isinstance(o, str):
        yield path, o
    elif isinstance(o, dict):
        for k, v in o.items():
            yield from _strings(v, (*path, str(k)))
    elif isinstance(o, list):
        for i, v in enumerate(o):
            yield from _strings(v, (*path, i))


def _template_sources():
    """Yield (rel, data) for every config YAML and (rel, text) for macros."""
    files = list(_yaml_files())
    files += glob.glob(os.path.join(ROOT, "dashboards/*.yaml"))
    files += glob.glob(os.path.join(ROOT, "entities/**/*.yaml"), recursive=True)
    files.append(os.path.join(ROOT, "configuration.yaml"))
    for p in dict.fromkeys(files):
        yield _rel(p), _load(p)
    for p in glob.glob(os.path.join(ROOT, "custom_templates/*.jinja")):
        try:
            text = open(p, encoding="utf-8").read()
        except OSError:
            continue
        yield _rel(p), re.sub(r"\{#.*?#\}", "", text, flags=re.S)


def _template_hits(pattern, why, allow=None):
    rx = re.compile(pattern)
    hits = []
    for rel, data in _template_sources():
        if allow and rel in allow:
            continue
        for path, s in _strings(data):
            if rx.search(s):
                where = ".".join(str(x) for x in path[:4])
                hits.append(f"{rel}: {where}: {why}")
    return hits


def check_context_parent():
    # #3: a time/time_pattern/start-triggered automation writes with NO
    # parent_id, so `parent_id is none` calls its writes "manual". The terrace
    # hold was set 27/11 by an unavailable → off echo; the controller's 00:00
    # turn-on has an empty parent too (3/12).
    return _template_hits(
        r"parent_id\s*(?:\)\s*)?(?:is\s+none|==\s*none)",
        "`parent_id is none` er ikke 'manuel' (time-triggede automationer har heller "
        "ingen parent) → {% from 'kontekst.jinja' import manuel, enhed %}",
    )


def check_datetime_as_ts():
    return _template_hits(
        r"as_timestamp\(\s*states\(\s*['\"]input_datetime\.",
        "as_timestamp(states('input_datetime.X')) parser den naive lokale streng som UTC "
        "(+1 t i vintertid) → state_attr(x, 'timestamp')",
    )


def check_repeat_index0():
    return _template_hits(
        r"repeat\.index0", "repeat.index0 findes ikke i HA (kun repeat.index, 1-baseret)"
    )


# house_mode == 'Normal' alone also excludes Home Vacation — the family at home.
# file -> (hits allowed, why). A count, not a pass for the file: a NEW Normal-only
# gate in the same file still blocks. B341 (user 3/12): the six below are
# deliberately Normal-only — not when the family is home on holiday.
NORMAL_ONLY_ALLOW = {
    "packages/house_modes.yaml": (1, "arbejdsdag: på ferie er det ingen arbejdsdag"),
    "packages/parent_b_alarm.yaml": (1, "reserve-vækning: ingen vækning på ferie"),
    "automations/wakeup_kids.yaml": (1, "vækning: ingen på ferie"),
    "automations/wakeup_adults.yaml": (1, "vækning: ingen på ferie"),
    "automations/wakeup_alarm_driven.yaml": (
        2,
        "vækning: 'ikke AirBnB, ikke Vacation' (kommentaren)",
    ),
    "automations/godnat_auto_declare.yaml": (1, "'skip vacation' (kommentaren)"),
    "packages/airbnb_checkin.yaml": (1, "trigger: tilbage til Normal efter et ophold"),
    "automations/godmorgen_godnat.yaml": (1, "bevidst (user, B341)"),
    "automations/styrbar_battery_refresh.yaml": (1, "bevidst (user, B341)"),
    "packages/gaesteaften.yaml": (1, "bevidst (user, B341): følger flagermus-lagenes Normal-gate"),
    "packages/fest_ankomst.yaml": (1, "bevidst (user, B341): følger flagermus-lagenes Normal-gate"),
    "packages/boernevaerelse_manual_off_lock.yaml": (1, "bevidst (user, B341)"),
    "packages/gardin_dormant_pause.yaml": (2, "bevidst (user, B341)"),
}


def check_house_mode_normal():
    found = _template_hits(
        r"house_mode['\"]\s*\)\s*[!=]=\s*['\"]Normal['\"]"
        r"|is_state\(\s*['\"]input_select\.house_mode['\"]\s*,\s*['\"]Normal['\"]\s*\)",
        "house_mode == 'Normal' udelukker også Home Vacation",
    )
    # The structured form: a state condition/trigger on house_mode with only Normal.
    for rel, data in _template_sources():
        if not isinstance(data, (dict, list)):
            continue
        stack = [data]
        while stack:
            o = stack.pop()
            if isinstance(o, list):
                stack.extend(o)
            elif isinstance(o, dict):
                stack.extend(o.values())
                ents = [str(e) for e in _as_list(o.get("entity_id"))]
                st = [str(s) for s in _as_list(o.get("state", o.get("to")))]
                kind = (
                    "condition"
                    if o.get("condition") == "state"
                    else ("trigger" if (o.get("platform") or o.get("trigger")) == "state" else None)
                )
                if ents == ["input_select.house_mode"] and st == ["Normal"] and kind:
                    found.append(
                        f"{rel}: state-{kind} på house_mode = kun 'Normal' (udelukker Home Vacation)"
                    )
    per_file: dict[str, list[str]] = {}
    for h in found:
        per_file.setdefault(h.split(":", 1)[0], []).append(h)
    hits = []
    for rel, hs in sorted(per_file.items()):
        allowed = NORMAL_ONLY_ALLOW.get(rel, (0, ""))[0]
        if len(hs) > allowed:
            hits += [
                f"{h} — {len(hs)} i filen, {allowed} tilladt → in ['Normal', 'Home Vacation'] "
                "eller NORMAL_ONLY_ALLOW med et hvorfor"
                for h in hs
            ]
    return hits


def check_variables_bool():
    # `{% if x %}true{% else %}false{% endif %}` renders the bare word, and HA's
    # native parsing only turns True/False into a bool → 'false' is a truthy string.
    hits = []
    for rel, data in _template_sources():
        if rel.endswith(".jinja"):
            continue
        for path, s in _strings(data):
            if "variables" not in path[:-1] or "{{" in s or "{%" not in s:
                continue
            rest = re.sub(r"\{%.*?%\}|\{#.*?#\}", " ", s, flags=re.S).split()
            if rest and set(rest) <= {"true", "false"}:
                hits.append(
                    f"{rel}: {'.'.join(str(x) for x in path[:5])}: variabel renderer bar "
                    "true/false = en truthy STRENG → {{ true }}/{{ false }}"
                )
    return hits


def _slug(s):
    s = s.lower()
    for a, b in (("æ", "ae"), ("ø", "o"), ("å", "a")):
        s = s.replace(a, b)
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]", "_", s)).strip("_")


# automation entity_id -> automation id, where the alias slug is not the entity.
RETRIGGER_ENTITY_IDS = {
    "automation.lysnet_stue_taend": "presence_light_stue_on",
}


def check_retrigger_reads_trigger():
    # automation.trigger runs the target WITHOUT a `trigger` variable; any
    # `trigger.x` (even `| default`) raises UndefinedError and aborts it.
    by_entity, by_id = {}, {}
    for path in _yaml_files():
        for kind, uid, body in _units(path):
            if kind == "automation":
                by_id[uid] = (path, uid, body)
                by_entity["automation." + _slug(str(body.get("alias") or uid))] = (path, uid, body)
    targets = set()
    for path in _yaml_files():
        for _kind, _uid, body in _units(path):
            stack = [body]
            while stack:
                o = stack.pop()
                if isinstance(o, list):
                    stack.extend(o)
                elif isinstance(o, dict):
                    stack.extend(o.values())
                    if (o.get("service") or o.get("action")) == "automation.trigger":
                        for e in _as_list(
                            (o.get("target") or {}).get("entity_id") or o.get("entity_id")
                        ):
                            targets.add(str(e))
    hits = []
    for e in sorted(targets):
        unit = by_entity.get(e) or by_id.get(RETRIGGER_ENTITY_IDS.get(e, ""))
        if not unit:
            if "{" not in e:
                hits.append(
                    f"automation.trigger-mål {e} findes ikke i YAML — omdøbt? → RETRIGGER_ENTITY_IDS"
                )
            continue
        path, uid, body = unit
        parts = {
            k: body.get(k) for k in ("condition", "conditions", "action", "actions", "variables")
        }
        for spath, s in _strings(parts):
            if re.search(r"(?<![.\w])trigger\.", s) and "trigger is defined" not in s:
                hits.append(
                    f"{_rel(path)}: {uid}: kaldes via automation.trigger ({e}) men læser trigger.* i "
                    f"{'.'.join(str(x) for x in spath[:3])} → `if trigger is defined`-guard"
                )
    return hits


# --- airbnb_push -------------------------------------------------------------
# CLAUDE.md (user-spec 2026-07-13): AirBnB = SILENT, the phone may be the guest's.
AIRBNB_PUSH_FILES = {  # the four deliberate exceptions in CLAUDE.md
    "packages/kamera_airbnb_vagt.yaml",
    "packages/airbnb_udtjekning.yaml",
    "packages/airbnb_velkomst.yaml",
    "packages/wifi_vagt.yaml",
}
AIRBNB_PUSH_ALLOW = {
    "roegalarm_udloest": "brandsikkerhed — pusher altid",
    "sky_notify_nightly": "sky_notify.py gater selv",
    "koekken_gestus_timer_slut": "featuren er gatet til ikke-AirBnB; kameraet fjernes i AirBnB",
    "boern_ankomst_spoerg": "script — kalderen gater",
    "trainer_aktivitet_send": "script — kalderen gater",
    "folketing_svar": "script — kalderen gater",
    "koekken_gestus_telefon_timer": "script — kalderen gater",
}


def _dump(o):
    return "\n".join(s for _p, s in _strings(o)) + "\n" + repr(o)


def check_airbnb_push():
    hits = []
    for path in _yaml_files():
        rel = _rel(path)
        if rel in AIRBNB_PUSH_FILES:
            continue
        for kind, uid, body in _units(path):
            text = _dump(body)
            if not any(
                re.match(r"notify\.mobile_app_", str(s))
                for _p, s in _strings(body)
                if _p and _p[-1] in ("service", "action")
            ):
                continue
            if "house_mode" in text or "mobile_app_notification_action" in text:
                continue  # gated, or a reply to a button the user just pressed
            if uid in AIRBNB_PUSH_ALLOW:
                continue
            hits.append(
                f"{rel}: {kind} {uid}: direkte notify.mobile_app_* uden house_mode-gate — "
                "AirBnB = TAVS (telefonen kan være gæstens) → gate eller AIRBNB_PUSH_ALLOW med et hvorfor"
            )
    return hits


# --- bath_off_fugt -----------------------------------------------------------
# CLAUDE.md: EVERY automatic bathroom off waits for badevaerelse_fugt_frisk (#21).
BATH_OFF_ALLOW = {
    "presence_light_badevaerelse_watchdog": "max-on-watchdog — undtaget med vilje (CLAUDE.md)",
    "badevaerelse_spots_confirm_off": "Matter-følger: gruppen ER allerede slukket af en gated vej",
    "water_leak_clear": "vandlæk-alarmens gendannelse",
    "notif_action_vandlaek_falsk": "vandlæk-alarmens gendannelse (knap-svar)",
}


def _off_targets_bath(o):
    stack = [o]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            stack.extend(x.values())
            if (x.get("service") or x.get("action")) in (
                "light.turn_off",
                "homeassistant.turn_off",
            ):
                ents = _as_list((x.get("target") or {}).get("entity_id") or x.get("entity_id"))
                if any("light.badevaerelse" in str(e) for e in ents):
                    return True
    return False


def check_bath_off_fugt():
    hits = []
    for path in _yaml_files():
        for kind, uid, body in _units(path):
            if uid in BATH_OFF_ALLOW or not _off_targets_bath(body):
                continue
            if "fugt_frisk" in _dump(body):
                continue
            hits.append(
                f"{_rel(path)}: {kind} {uid}: slukker badeværelseslys uden at vente på "
                "binary_sensor.badevaerelse_fugt_frisk (#21) → blokken, eller BATH_OFF_ALLOW med et hvorfor"
            )
    return hits


# --- ratchet: counts per file that may only fall ------------------------------
# scripts/hazard_baseline.json: {check: {file: count}}. A file above its baseline
# blocks; `--freeze` lowers the baseline to today (never raises it), and
# `baseline_grew` blocks a hand-raised baseline against HEAD.


def _baseline_path():
    return os.path.join(ROOT, "scripts", "hazard_baseline.json")


INPUT_DOMAINS = ("input_boolean", "input_number", "input_select", "input_text", "input_datetime")


def _count_light_on_echo():
    # A Matter node coming back reappears with its LAST value → unavailable → on
    # is an echo; an ON trigger on a light needs from: "off" (CLAUDE.md, Radio).
    out = {}
    for path in _yaml_files():
        for _kind, _uid, body in _units(path):
            for t in _as_list(body.get("trigger") or body.get("triggers")):
                if not isinstance(t, dict) or (t.get("platform") or t.get("trigger")) != "state":
                    continue
                ents = [str(e) for e in _as_list(t.get("entity_id"))]
                if (
                    any(e.startswith("light.") for e in ents)
                    and str(t.get("to")) == "on"
                    and "from" not in t
                    and "not_from" not in t
                ):
                    out[_rel(path)] = out.get(_rel(path), 0) + 1
    return out


def _count_initial_forced():
    # `initial:` does not restore — it FORCES the value at every HA start.
    out = {}
    for path in _yaml_files():
        data = _load(path)
        if not isinstance(data, dict):
            continue
        for dom in INPUT_DOMAINS:
            for conf in (data.get(dom) or {}).values() if isinstance(data.get(dom), dict) else ():
                if isinstance(conf, dict) and "initial" in conf:
                    out[_rel(path)] = out.get(_rel(path), 0) + 1
    return out


def _count_attr_now():
    # #24: an attribute with now() on a NON-trigger template writes a row every minute.
    out = {}
    for path in _yaml_files():
        data = _load(path)
        if not isinstance(data, dict):
            continue
        for block in _as_list(data.get("template")):
            if not isinstance(block, dict) or block.get("trigger") or block.get("triggers"):
                continue
            for dom, ents in block.items():
                for ent in _as_list(ents) if dom not in ("trigger", "triggers") else ():
                    if not isinstance(ent, dict):
                        continue
                    for _p, s in _strings(ent.get("attributes") or {}):
                        if re.search(r"\bnow\(\)", s):
                            out[_rel(path)] = out.get(_rel(path), 0) + 1
    return out


RATCHETS = {
    "light_on_echo": (
        _count_light_on_echo,
        'light-trigger `to: "on"` uden from/not_from — en Matter-node der kommer tilbage '
        'ekkoer sit sidste on → from: "off"',
    ),
    "initial_forced": (
        _count_initial_forced,
        "`initial:` på en input_*-helper PÅTVINGER værdien ved hver start → udelad den",
    ),
    "attr_now": (
        _count_attr_now,
        "now() i en attribut på en ikke-trigger-template = én DB-række i minuttet (#24) "
        "→ gate/kvantisér eller trigger-template",
    ),
}


def _read_baseline(text=None):
    import json

    try:
        if text is None:
            with open(_baseline_path(), encoding="utf-8") as f:
                text = f.read()
        return json.loads(text)
    except OSError, ValueError:
        return {}


def _ratchet(name):
    fn, why = RATCHETS[name]
    base = _read_baseline().get(name, {})
    hits = []
    for rel, n in sorted(fn().items()):
        if n > base.get(rel, 0):
            hits.append(
                f"{rel}: {n} > baseline {base.get(rel, 0)}: {why} "
                "(færre end baseline → `hazard_scan.py --freeze`)"
            )
    return hits


def check_light_on_echo():
    return _ratchet("light_on_echo")


def check_initial_forced():
    return _ratchet("initial_forced")


def check_attr_now():
    return _ratchet("attr_now")


def check_baseline_grew():
    import subprocess

    try:
        head = subprocess.run(
            ["git", "-C", ROOT, "show", "HEAD:scripts/hazard_baseline.json"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except OSError, subprocess.CalledProcessError:
        return []  # no git or first commit of the file
    old, new = _read_baseline(head), _read_baseline()
    hits = []
    for check, files in new.items():
        for rel, n in files.items():
            was = old.get(check, {}).get(rel, 0)
            if n > was:
                hits.append(
                    f"scripts/hazard_baseline.json: {check}/{rel} hævet {was} → {n} — "
                    "baseline må kun falde; ret koden i stedet"
                )
    return hits


def freeze():
    import json

    cur = _read_baseline()
    new = {}
    for name, (fn, _why) in RATCHETS.items():
        counts = fn()
        old = cur.get(name)
        new[name] = {
            rel: (n if old is None else min(n, old.get(rel, 0)))
            for rel, n in sorted(counts.items())
            if old is None or old.get(rel, 0) > 0
        }
        new[name] = {k: v for k, v in new[name].items() if v > 0}
    with open(_baseline_path(), "w", encoding="utf-8") as f:
        json.dump(new, f, indent=1, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    return new


CHECKS = {
    "airbnb_push": check_airbnb_push,
    "bath_off_fugt": check_bath_off_fugt,
    "light_on_echo": check_light_on_echo,
    "initial_forced": check_initial_forced,
    "attr_now": check_attr_now,
    "baseline_grew": check_baseline_grew,
    "button_unknown": check_button_unknown,
    "grace_after_off": check_grace_after_off,
    "clamp_direct": check_clamp_direct,
    "tile_feature": check_tile_feature,
    "context_parent": check_context_parent,
    "datetime_as_ts": check_datetime_as_ts,
    "repeat_index0": check_repeat_index0,
    "house_mode_normal": check_house_mode_normal,
    "variables_bool": check_variables_bool,
    "retrigger_reads_trigger": check_retrigger_reads_trigger,
}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", choices=sorted(CHECKS), action="append")
    ap.add_argument(
        "--freeze", action="store_true", help="sænk ratchet-baselinen til i dag (hæver aldrig)"
    )
    args = ap.parse_args()
    if args.freeze:
        for name, files in freeze().items():
            print(f"{name}: {sum(files.values())} i {len(files)} filer")
        return 0
    total = 0
    for name in args.check or CHECKS:
        hits = CHECKS[name]()
        total += len(hits)
        for h in hits:
            print(f"[{name}] {h}")
    if total:
        print(
            f"\n{total} fund. Bevidst? → ALLOWLIST/CLAMPED/FEATURE_DOMAINS i scripts/hazard_scan.py med et hvorfor."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
