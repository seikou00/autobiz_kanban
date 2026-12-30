from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from board_core.workflow_compiler import WorkflowCompileError, compile_board_config
from board_core.state_store import load_state_json_records, write_state_records
from hooks.init_workspace import create_feature, init_workspace
from hooks.update_checkpoint import main, validate_workflow_decision_updates
from hooks.route_checkpoint import resolve_route
from hooks.parallel_runtime import manifest_path


class UpdateCheckpointFixedWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.plugin_workspace = Path(self.tmp.name).resolve()
        self.project = self.plugin_workspace / "demo"
        self.project.mkdir()
        init_workspace(self.project)
        self.feature = "direct-code-entry"
        create_feature(self.project, self.feature)

        records, errors, exists = load_state_json_records(self.project)
        self.assertTrue(exists)
        self.assertEqual(errors, [])
        record = dict(records[self.feature])
        record["checkpoint"] = "plan_done"
        record["stage"] = "Plan 完成"
        record["workflowDecisions"] = {}
        records[self.feature] = record
        write_state_records(self.project, records)

        self.env = {
            "PLUGIN_WORKSPACE": str(self.plugin_workspace),
            "PROJECT_DIR": "demo",
            "FEATURE_ID": self.feature,
        }

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _enter_code(self) -> int:
        stdout = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True):
            with patch("hooks.update_checkpoint.validate_lifecycle", return_value=[]), patch(
                "hooks.update_checkpoint.write_hook_logs"
            ), contextlib.redirect_stdout(stdout):
                exit_code = main(["--checkpoint", "code_in_progress"])
        self.assertEqual(exit_code, 0, stdout.getvalue())
        return exit_code

    def _assert_code_entry_persisted(self) -> None:
        records, errors, exists = load_state_json_records(self.project)
        self.assertTrue(exists)
        self.assertEqual(errors, [])
        record = records[self.feature]
        self.assertEqual(record["checkpoint"], "code_in_progress")
        self.assertEqual(
            record["workflowDecisions"],
            {},
        )

    def test_direct_code_entry_does_not_add_decisions(self) -> None:
        self._enter_code()
        self._assert_code_entry_persisted()

    def test_existing_code_entry_does_not_add_decisions(self) -> None:
        records, errors, exists = load_state_json_records(self.project)
        self.assertTrue(exists)
        self.assertEqual(errors, [])
        record = dict(records[self.feature])
        record["checkpoint"] = "code_in_progress"
        record["stage"] = "代码实现"
        record["workflowDecisions"] = {}
        records[self.feature] = record
        write_state_records(self.project, records)

        self._enter_code()
        self._assert_code_entry_persisted()

    def test_dynamic_decision_updates_are_rejected(self) -> None:
        errors = validate_workflow_decision_updates(
            old_checkpoint="plan_done", updates={"removed_stage": "enabled"}
        )
        self.assertTrue(errors)

    def test_plan_done_routes_directly_to_code_without_choice(self) -> None:
        route, exit_code = resolve_route(self.project, self.feature)
        self.assertEqual(exit_code, 0, route)
        self.assertEqual(route["allowedNextCheckpoints"], ["code_in_progress"])
        self.assertEqual(route["recommendedNextSkill"], "autodev-code")
        self.assertFalse(route["requiresWorkflowChoice"])
        self.assertEqual(route["workflowChoices"], [])

    def test_legacy_decision_does_not_insert_nodes(self) -> None:
        config = json.loads((Path(__file__).resolve().parents[1] / "board_core" / "board_config.json").read_text())
        effective = compile_board_config(
            config, workflow_decisions={"detail_design_before_code": "enabled"},
        )
        self.assertEqual(effective["workflow"]["nodes"], compile_board_config(config)["workflow"]["nodes"])
        self.assertEqual(effective["workflow"]["checkpoints"]["transitions"]["plan_done"], ["code_in_progress"])

    def test_fixed_nodes_can_still_be_skipped(self) -> None:
        config = json.loads((Path(__file__).resolve().parents[1] / "board_core" / "board_config.json").read_text())
        effective = compile_board_config(config, skipped_nodes=["dev.plan"])
        self.assertEqual(effective["workflow"]["checkpoints"]["transitions"]["design_done"], ["code_in_progress"])
        plan = next(node for node in effective["workflow"]["nodes"] if node["id"] == "dev.plan")
        self.assertTrue(plan["skipped"])

    def test_dynamic_stage_configuration_is_rejected(self) -> None:
        with self.assertRaisesRegex(WorkflowCompileError, "no longer supported"):
            compile_board_config({"workflow": {"dynamicStages": [{"id": "extra"}], "nodes": []}})

    def test_overlay_node_insertion_is_rejected(self) -> None:
        config = {"workflow": {"nodes": []}}
        with self.assertRaisesRegex(WorkflowCompileError, "no longer supported"):
            compile_board_config(config, overlays=[{"nodes": [{"id": "extra"}]}])
        config["workflow"]["profiles"] = {"extra": {"nodes": [{"id": "extra"}]}}
        with self.assertRaisesRegex(WorkflowCompileError, "no longer supported"):
            compile_board_config(config, profile="extra")
        overlay_dir = self.project / ".autobizdevops" / "workflow.d"
        overlay_dir.mkdir()
        (overlay_dir / "extra.json").write_text(json.dumps({"nodes": [{"id": "extra"}]}))
        with self.assertRaisesRegex(WorkflowCompileError, "no longer supported"):
            compile_board_config({"workflow": {"nodes": []}}, workspace=self.project, profile="extra")

    def test_code_done_is_persisted_and_routes_to_the_next_stage(self) -> None:
        self._enter_code()
        stdout = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), patch(
            "hooks.update_checkpoint.validate_lifecycle", return_value=[]
        ), patch("hooks.update_checkpoint.write_hook_logs"), contextlib.redirect_stdout(stdout):
            exit_code = main(["--checkpoint", "code_done", "--json"])
        self.assertEqual(exit_code, 0, stdout.getvalue())
        records, errors, _ = load_state_json_records(self.project)
        self.assertEqual(errors, [])
        self.assertEqual(records[self.feature]["checkpoint"], "code_done")
        route, exit_code = resolve_route(self.project, self.feature)
        self.assertEqual(exit_code, 0, route)
        self.assertEqual(route["allowedNextCheckpoints"], ["cicd_in_progress"])
        self.assertEqual(route["recommendedNextSkill"], "autoops-cicd")
        self.assertEqual(route["nextAction"]["slashSkill"], "autoops-cicd")
        self.assertEqual(json.loads(stdout.getvalue())["summaryRequired"]["testStage"], "absent")

    def test_code_done_respects_the_bound_workflow_status(self) -> None:
        self._enter_code()
        manifest = manifest_path(self.project, self.feature, "cw-test")
        manifest.parent.mkdir(parents=True)
        command = ["--checkpoint", "code_done", "--json", "--code-run-id", "cw-test"]
        for status, expected in (("rolled_back", "code_in_progress"), ("succeeded", "code_done")):
            manifest.write_text(json.dumps({"runId": "cw-test", "status": status}))
            stdout = io.StringIO()
            with patch.dict(os.environ, self.env, clear=True), patch(
                "hooks.update_checkpoint.validate_lifecycle", return_value=[]
            ), patch("hooks.update_checkpoint.write_hook_logs"), contextlib.redirect_stdout(stdout):
                self.assertEqual(main(command), int(status == "rolled_back"))
            records, errors, _ = load_state_json_records(self.project)
            self.assertEqual(errors, [])
            self.assertEqual(records[self.feature]["checkpoint"], expected)
            if status == "rolled_back":
                self.assertEqual(json.loads(stdout.getvalue())["status"], "rolled_back")


if __name__ == "__main__":
    unittest.main()
