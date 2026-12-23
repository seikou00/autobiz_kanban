"""Feature Fix discovery and approval protocol."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from board_core.state_store import write_state_records
from hooks.feature_fix_match import _score, locate
from hooks.human_gate_design_done import should_request_human_gate


class FeatureFixMatchTest(unittest.TestCase):
    def test_read_only_discovery_respects_explicit_injected_and_all_features(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp).resolve()
            features = workspace / ".autobizdevops" / "features"
            for slug in ("alpha", "beta", "archived"):
                base = features / slug
                base.mkdir(parents=True)
                (base / "PRD.md").write_text("# 结账失败\n\n## 行为\n退款流程。\n")
            records = {slug: {"feature": slug, "owner": "test", "checkpoint": checkpoint, "stage": "Code",
                              "iteration": "1", "updated_at": "2026-12-10 10:00:00"}
                       for slug, checkpoint in (("alpha", "code_done"), ("beta", "code_done"), ("archived", "archived"))}
            write_state_records(workspace, records)
            before = {str(p): p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
            with patch.dict(os.environ, {"FEATURE_ID": "alpha"}):
                self.assertEqual([row["feature"] for row in locate(
                    workspace, None, query="结账", files=[], refs=[])["candidates"]], ["alpha"])
                self.assertEqual([row["feature"] for row in locate(
                    workspace, "beta", query="结账", files=[], refs=[])["candidates"]], ["beta"])
                result = locate(workspace, None, query="结账", files=[], refs=[], all_features=True)
            self.assertEqual([row["feature"] for row in result["candidates"]], ["alpha", "beta"])
            self.assertTrue(result["ambiguous"])
            self.assertEqual(result["candidates"][0]["matches"][0]["path"], "PRD.md")
            self.assertEqual(before, {str(p): p.read_bytes() for p in workspace.rglob("*") if p.is_file()})

    def test_repo_qualified_paths_do_not_match_other_repositories(self):
        row = {"repo": "/tmp/api", "workspaceRef": "backend", "changedFiles": ["src/main.py"], "_text": ""}
        self.assertGreater(_score(row, set(), ["backend:src/main.py"], set())[0],
                           _score(row, set(), ["src/main.py"], set())[0])
        self.assertEqual(_score(row, set(), ["frontend:src/main.py"], set())[0], 0)
        lite_row = {**row, "repo": "/checkouts/backend", "scope": ["."]}
        self.assertGreater(_score(lite_row, set(), ["/checkouts/backend/src/main.py"], set())[0], 0)
        self.assertEqual(_score(lite_row, set(), ["/checkouts/frontend/src/main.py"], set())[0], 0)


class FeatureFixApprovalTest(unittest.TestCase):
    def test_pure_command_and_registration(self):
        prefix = "python hooks/batch_fix.py finish --fix-id fix-" + "a" * 32 + " --review-summary"
        flag = "--expected-lite-plan-sha256 " + "c" * 64
        cases = (
            (f'{prefix} "reviewed" {flag}', True),
            (f'{prefix}="mentions --dry-run" {flag}', True),
            (f'digest={"c" * 64}; env PYTHONUTF8=1 {prefix} "reviewed" --expected-lite-plan-sha256 "$digest"', True),
            (f'{prefix} "reviewed" {flag} --dry-run', False),
            (f'{prefix} "reviewed" -- {flag}', False),
            (f'{prefix} "describes {flag}"', False),
            (f'echo {prefix} "reviewed" {flag}', False),
        )
        with patch.dict(os.environ, {}, clear=True):
            for command, expected in cases:
                with self.subTest(command=command):
                    self.assertEqual(should_request_human_gate({"tool_name": "execute",
                                                               "tool_input": {"command": command}}), expected)
        config = json.loads((Path(__file__).resolve().parents[1] / "hooks/hooks.json").read_text())
        hooks = next(item["hooks"] for item in config["PreToolUse"] if item["matcher"] == "execute")
        self.assertIn("execute(*batch_fix.py*)", {item.get("if") for item in hooks})
        writes = next(item["hooks"] for item in config["PreToolUse"] if "write_file" in item["matcher"])
        self.assertTrue(writes[-1]["command"].endswith("hooks/frontend_route_write_guard.py"))


if __name__ == "__main__":
    unittest.main()
