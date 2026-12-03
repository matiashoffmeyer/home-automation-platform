"""hazard_scan: every check fires on the bug it was written for, not on the fix."""

import os
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hazard_scan as H  # noqa: E402


class Tree:
    def __init__(self, files):
        self.files = files

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        for rel, text in self.files.items():
            p = os.path.join(self.tmp.name, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(text))
        self.old = H.ROOT
        H.ROOT = self.tmp.name
        H._CACHE.clear()
        return self

    def __exit__(self, *exc):
        H.ROOT = self.old
        H._CACHE.clear()
        self.tmp.cleanup()


def auto(body):
    return {"automations/a.yaml": body}


class Checks(unittest.TestCase):
    def hits(self, check, files):
        with Tree(files):
            return check()

    def test_button_unknown(self):
        bad = """
        - id: k
          trigger:
            - platform: state
              entity_id: input_button.kvitter
              not_from: [unknown, unavailable]
          action: []
        """
        good = bad.replace("[unknown, unavailable]", "[unavailable]")
        self.assertTrue(self.hits(H.check_button_unknown, auto(bad)))
        self.assertFalse(self.hits(H.check_button_unknown, auto(good)))

    def test_grace_after_off(self):
        bad = """
        - id: g
          trigger: []
          action:
            - service: light.turn_off
              target: {entity_id: light.x}
            - service: input_boolean.turn_on
              target: {entity_id: input_boolean.x_grace}
        """
        lines = bad.strip("\n").split("\n")
        good = "\n".join(lines[:4] + lines[6:8] + lines[4:6]) + "\n"
        self.assertTrue(self.hits(H.check_grace_after_off, auto(bad)))
        self.assertFalse(self.hits(H.check_grace_after_off, auto(good)))

    def test_context_parent(self):
        bad = """
        - id: hold
          trigger: []
          condition:
            - condition: template
              value_template: "{{ trigger.to_state.context.parent_id is none }}"
          action: []
        """
        good = bad.replace(
            "{{ trigger.to_state.context.parent_id is none }}",
            "{% from 'kontekst.jinja' import manuel %}{{ manuel(trigger.to_state.context) | trim == 'True' }}",
        )
        self.assertTrue(self.hits(H.check_context_parent, auto(bad)))
        self.assertFalse(self.hits(H.check_context_parent, auto(good)))
        # a comment saying it is not enough is fine, in YAML and in a macro
        commented = good.replace(
            "  action: []", "  # `parent_id is none` is not manual\n  action: []"
        )
        self.assertFalse(self.hits(H.check_context_parent, auto(commented)))
        self.assertFalse(
            self.hits(
                H.check_context_parent,
                {"custom_templates/k.jinja": "{# parent_id is none is wrong #}{{ 1 }}"},
            )
        )

    def test_datetime_as_ts(self):
        bad = """
        - id: d
          trigger: []
          condition:
            - condition: template
              value_template: "{{ as_timestamp(states('input_datetime.x'), 0) < 5 }}"
          action: []
        """
        good = bad.replace(
            "as_timestamp(states('input_datetime.x'), 0)",
            "state_attr('input_datetime.x', 'timestamp')",
        )
        self.assertTrue(self.hits(H.check_datetime_as_ts, auto(bad)))
        self.assertFalse(self.hits(H.check_datetime_as_ts, auto(good)))

    def test_repeat_index0(self):
        bad = """
        - id: r
          trigger: []
          action:
            - repeat:
                count: 2
                sequence:
                  - delay: "{{ repeat.index0 }}"
        """
        self.assertTrue(self.hits(H.check_repeat_index0, auto(bad)))
        self.assertFalse(self.hits(H.check_repeat_index0, auto(bad.replace("index0", "index"))))

    def test_house_mode_normal(self):
        bad = """
        - id: n
          trigger: []
          condition:
            - condition: state
              entity_id: input_select.house_mode
              state: "Normal"
            - condition: template
              value_template: "{{ is_state('input_select.house_mode', 'Normal') }}"
          action: []
        """
        good = """
        - id: n
          trigger: []
          condition:
            - condition: state
              entity_id: input_select.house_mode
              state: ["Normal", "Home Vacation"]
            - condition: template
              value_template: "{{ states('input_select.house_mode') in ['Normal', 'Home Vacation'] }}"
          action: []
        """
        self.assertEqual(len(self.hits(H.check_house_mode_normal, auto(bad))), 2)
        self.assertFalse(self.hits(H.check_house_mode_normal, auto(good)))
        # a frozen count lets the old ones through, but not one more
        old = dict(H.NORMAL_ONLY_ALLOW)
        try:
            H.NORMAL_ONLY_ALLOW["automations/a.yaml"] = (2, "test")
            self.assertFalse(self.hits(H.check_house_mode_normal, auto(bad)))
            H.NORMAL_ONLY_ALLOW["automations/a.yaml"] = (1, "test")
            self.assertTrue(self.hits(H.check_house_mode_normal, auto(bad)))
        finally:
            H.NORMAL_ONLY_ALLOW.clear()
            H.NORMAL_ONLY_ALLOW.update(old)

    def test_variables_bool(self):
        bad = """
        - id: v
          trigger: []
          action:
            - variables:
                aktiv: >-
                  {% if is_state('x.y', 'on') %}true{% else %}false{% endif %}
        """
        good = bad.replace("true{% else %}false", "{{ true }}{% else %}{{ false }}")
        self.assertTrue(self.hits(H.check_variables_bool, auto(bad)))
        self.assertFalse(self.hits(H.check_variables_bool, auto(good)))

    def test_retrigger_reads_trigger(self):
        files = {
            "automations/a.yaml": """
            - id: kalder
              trigger: []
              action:
                - service: automation.trigger
                  target: {entity_id: automation.mal}
                  data: {skip_condition: false}
            - id: maal
              alias: "Mål"
              trigger: []
              action:
                - service: light.turn_on
                  target:
                    entity_id: "{{ trigger.entity_id | default('light.x', true) }}"
            """
        }
        self.assertTrue(self.hits(H.check_retrigger_reads_trigger, files))
        fixed = files["automations/a.yaml"].replace(
            "{{ trigger.entity_id | default('light.x', true) }}",
            "{{ trigger.entity_id if trigger is defined else 'light.x' }}",
        )
        self.assertFalse(self.hits(H.check_retrigger_reads_trigger, {"automations/a.yaml": fixed}))
        # wait.trigger is not the automation's trigger
        waits = files["automations/a.yaml"].replace(
            "{{ trigger.entity_id | default('light.x', true) }}", "{{ wait.trigger.entity_id }}"
        )
        self.assertFalse(self.hits(H.check_retrigger_reads_trigger, {"automations/a.yaml": waits}))

    def test_tile_feature(self):
        bad = {
            "dashboards/d.yaml": "cards:\n  - type: tile\n    entity: input_number.x\n    features:\n      - type: slider\n"
        }
        good = {"dashboards/d.yaml": bad["dashboards/d.yaml"].replace("slider", "numeric-input")}
        self.assertTrue(self.hits(H.check_tile_feature, bad))
        self.assertFalse(self.hits(H.check_tile_feature, good))

    def test_airbnb_push(self):
        bad = """
        - id: p
          description: "nævner notify.mobile_app_x kun i teksten"
          trigger: []
          action:
            - service: notify.mobile_app_phone_a
              data: {message: hej}
        """
        gated = bad.replace(
            "action:",
            "condition:\n    - \"{{ not is_state('input_select.house_mode', 'AirBnB') }}\"\n  action:",
        )
        reply = bad.replace(
            "trigger: []",
            "trigger:\n    - platform: event\n      event_type: mobile_app_notification_action",
        )
        via_script = bad.replace("notify.mobile_app_phone_a", "script.push_notify")
        self.assertTrue(self.hits(H.check_airbnb_push, auto(bad)))
        for ok in (gated, reply, via_script):
            self.assertFalse(self.hits(H.check_airbnb_push, auto(ok)))
        self.assertFalse(
            self.hits(H.check_airbnb_push, {"packages/wifi_vagt.yaml": "automation:\n" + bad})
        )

    def test_bath_off_fugt(self):
        bad = """
        - id: b
          trigger: []
          action:
            - service: light.turn_off
              target: {entity_id: light.badevaerelse_spots}
        """
        good = bad.replace(
            "action:",
            "action:\n    - wait_template: \"{{ is_state('binary_sensor.badevaerelse_fugt_frisk', 'on') }}\"",
        )
        self.assertTrue(self.hits(H.check_bath_off_fugt, auto(bad)))
        self.assertFalse(self.hits(H.check_bath_off_fugt, auto(good)))
        other = bad.replace("badevaerelse_spots", "stue_loft")
        self.assertFalse(self.hits(H.check_bath_off_fugt, auto(other)))

    def test_ratchet_light_on_echo(self):
        one = """
        - id: e
          trigger:
            - platform: state
              entity_id: light.stue
              to: "on"
          action: []
        """
        two = one + one.replace("id: e", "id: f")
        fixed = one.replace('to: "on"', 'from: "off"\n      to: "on"')
        base = {"scripts/hazard_baseline.json": '{"light_on_echo": {"automations/a.yaml": 1}}'}
        self.assertFalse(self.hits(H.check_light_on_echo, {**auto(one), **base}))
        self.assertTrue(self.hits(H.check_light_on_echo, {**auto(two), **base}))
        self.assertTrue(self.hits(H.check_light_on_echo, auto(one)))  # no baseline = 0
        self.assertFalse(self.hits(H.check_light_on_echo, auto(fixed)))

    def test_ratchet_initial_and_attr_now(self):
        pkg = """
        input_boolean:
          x: {name: X, initial: false}
        template:
          - sensor:
              - name: A
                state: "1"
                attributes: {t: "{{ now() }}"}
          - trigger: [{platform: time_pattern, minutes: /5}]
            sensor:
              - name: B
                state: "1"
                attributes: {t: "{{ now() }}"}
        """
        with Tree({"packages/p.yaml": pkg}):
            self.assertEqual(H._count_initial_forced(), {"packages/p.yaml": 1})
            self.assertEqual(H._count_attr_now(), {"packages/p.yaml": 1})  # B is a trigger template

    def test_freeze_never_raises(self):
        one = """
        - id: e
          trigger:
            - platform: state
              entity_id: light.stue
              to: "on"
          action: []
        """
        base = '{"light_on_echo": {}, "initial_forced": {}, "attr_now": {}}'
        with Tree({**auto(one), "scripts/hazard_baseline.json": base}):
            self.assertEqual(H.freeze()["light_on_echo"], {})


class LiveTree(unittest.TestCase):
    def test_house_is_clean(self):
        H._CACHE.clear()
        hits = [h for c in H.CHECKS.values() for h in c()]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
