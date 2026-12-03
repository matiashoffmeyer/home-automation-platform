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

    python3 scripts/hazard_scan.py [--check NAME]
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


CHECKS = {
    "button_unknown": check_button_unknown,
    "grace_after_off": check_grace_after_off,
    "clamp_direct": check_clamp_direct,
    "tile_feature": check_tile_feature,
}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", choices=sorted(CHECKS), action="append")
    args = ap.parse_args()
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
