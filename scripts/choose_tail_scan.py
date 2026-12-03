#!/usr/bin/env python3
"""Find service calls after a ``choose:`` that run on every tick (failure class #34).

A ``choose:`` with no matching branch and no ``default:`` simply continues, so
every top-level step after it runs on EVERY trigger, including a
``time_pattern`` backstop or a ``homeassistant`` start trigger. 25/11 this
killed the morning ramp within 60 s of every arming for three months
(``morgenrampe_slut``'s shared clean-up).

    python3 scripts/choose_tail_scan.py

Exit 1 if an automation with a tick/start trigger AND other triggers has a service call after its
last top-level ``choose:`` (without ``default:``) and is not in ``ALLOWLIST``.
Allowlist an id only when the tail is correct for every trigger, with the reason.
"""

import glob
import os
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ALLOWLIST = {
    # Backstop-grenen bruger choose'en som filter (wait + conditions der
    # aborterer); sluk + logbog er rigtige for både template- og tick-trigger.
    "presence_koekken_spots_dagslys_off": "choose = backstop-filter, hale gælder alle",
    # Logbog + push efter sluk-valget: rapporterer hvad der blev slukket, alle ticks.
    "nat_lysvagt_openplan": "hale = rapport, gælder hvert tick der nåede hertil",
    # 25/11-fixet: en condition kræver at en udgang faktisk gælder før halen.
    "morgenrampe_slut": "condition kræver aktiv udgang (fix 10ffd7f3)",
}

TICK_PLATFORMS = {"time_pattern", "homeassistant"}
CALL_KEYS = ("service", "action", "scene")


class _Loader(yaml.SafeLoader):
    pass


def _any_tag(loader, _suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_mapping(node)


_Loader.add_multi_constructor("!", _any_tag)


def _automations(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.load(f, Loader=_Loader)  # noqa: S506 - a SafeLoader subclass
    except Exception:  # noqa: BLE001 — ha_offline.py validerer syntaksen
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("automation"), list):
        return data["automation"]
    return []


def _as_list(x):
    if isinstance(x, dict):
        return [x]
    return x if isinstance(x, list) else []


def scan():
    hits = []
    files = sorted(glob.glob(os.path.join(ROOT, "automations", "*.yaml")))
    files += sorted(glob.glob(os.path.join(ROOT, "packages", "*.yaml")))
    for path in files:
        for auto in _automations(path):
            if not isinstance(auto, dict):
                continue
            triggers = _as_list(auto.get("triggers") or auto.get("trigger"))
            # Én trigger = halen er skrevet til den; faren er en hale skrevet
            # til ÉN vej der også kører på tick/start-vejen.
            if len(triggers) < 2 or not any(
                isinstance(t, dict) and (t.get("platform") or t.get("trigger")) in TICK_PLATFORMS
                for t in triggers
            ):
                continue
            actions = _as_list(auto.get("actions") or auto.get("action"))
            chooses = [i for i, s in enumerate(actions) if isinstance(s, dict) and "choose" in s]
            if not chooses or any("default" in actions[i] for i in chooses):
                continue
            tail = [
                s.get("service") or s.get("action") or "scene"
                for s in actions[chooses[-1] + 1 :]
                if isinstance(s, dict) and any(k in s for k in CALL_KEYS)
            ]
            aid = auto.get("id", "?")
            if tail and aid not in ALLOWLIST:
                hits.append((os.path.relpath(path, ROOT), aid, tail))
    return hits


def main():
    hits = scan()
    for path, aid, tail in hits:
        print(f"{path}: {aid}: kald efter choose kører på hvert tick: {', '.join(tail[:3])}")
    if hits:
        print(
            "Fejlklasse #34: flyt kaldet ind i grenene/default:, eller kræv en udgang i "
            "condition: — er halen rigtig for HVER trigger, så ALLOWLIST id'et med et HVORFOR.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
