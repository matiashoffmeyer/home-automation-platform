"""scan_hook: the edit hook reports only the edited file; the stop hook never loops."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import scan_hook as S  # noqa: E402


class Post(unittest.TestCase):
    def test_only_hits_in_the_edited_file(self):
        hits = [
            "[x] packages/a.yaml: u: bad",
            "[x] packages/ab.yaml: u: other file with a shared prefix",
        ]
        with mock.patch.object(
            S, "findings", side_effect=lambda rels: [h for h in hits if f" {rels[0]}:" in h]
        ):
            self.assertEqual(
                S.post({"tool_input": {"file_path": os.path.join(S.ROOT, "packages/a.yaml")}}), 2
            )
            self.assertEqual(
                S.post({"tool_input": {"file_path": os.path.join(S.ROOT, "packages/c.yaml")}}), 0
            )

    def test_ignores_outside_repo_and_other_types(self):
        with mock.patch.object(S, "findings", return_value=["boom"]) as f:
            self.assertEqual(S.post({"tool_input": {"file_path": "/tmp/x.yaml"}}), 0)
            self.assertEqual(S.post({"tool_input": {"file_path": os.path.join(S.ROOT, "x.md")}}), 0)
            f.assert_not_called()

    def test_findings_filters_by_prefix(self):
        import hazard_scan

        fake = {"c": lambda: ["packages/a.yaml: u: bad", "packages/ab.yaml: u: bad"]}
        with mock.patch.object(hazard_scan, "CHECKS", fake):
            self.assertEqual(S.findings(["packages/a.yaml"]), ["[c] packages/a.yaml: u: bad"])

    def test_sec_scan_sees_an_untracked_file(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "scripts"))
            with open(os.path.join(d, "scripts/n.sh"), "w") as f:
                f.write("set -x\n")
            import sec_scan

            self.assertTrue(sec_scan.scan(d, files=["scripts/n.sh"]))


class Stop(unittest.TestCase):
    def transcript(self, d, path):
        t = os.path.join(d, "t.jsonl")
        line = {
            "message": {
                "content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": path}}]
            }
        }
        with open(t, "w") as f:
            f.write(json.dumps(line) + "\n")
        return t

    def test_never_loops(self):
        self.assertEqual(S.stop({"stop_hook_active": True}), 0)

    def test_dirty_edited_file_blocks_once(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.transcript(d, os.path.join(S.ROOT, "packages/a.yaml"))

            def git(*a):
                return " M packages/a.yaml\n M ai_feedback/x.jsonl\n" if a[0] == "status" else "0\n"

            with (
                mock.patch.object(S, "_git", side_effect=git),
                mock.patch.object(S, "findings", return_value=[]),
            ):
                self.assertEqual(S.stop({"transcript_path": t}), 2)

    def test_foreign_dirty_file_is_not_ours(self):
        with tempfile.TemporaryDirectory() as d:
            t = self.transcript(d, os.path.join(S.ROOT, "packages/a.yaml"))

            def git(*a):
                return " M packages/other.yaml\n" if a[0] == "status" else "0\n"

            with mock.patch.object(S, "_git", side_effect=git):
                self.assertEqual(S.stop({"transcript_path": t}), 0)

    def test_unpushed_blocks(self):
        with mock.patch.object(S, "_git", side_effect=lambda *a: "" if a[0] == "status" else "2\n"):
            self.assertEqual(S.stop({"transcript_path": "/nonexistent"}), 2)


if __name__ == "__main__":
    unittest.main()
