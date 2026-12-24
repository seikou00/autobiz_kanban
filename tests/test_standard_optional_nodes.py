import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from board_core.contracts import load_board_config
from board_core.state_store import load_state_json_records
from board_core.workflow_compiler import (
    WorkflowCompileError,
    configured_template_options,
    configured_workflow_templates,
    load_record_effective_board_config,
)
from hooks.init_workspace import create_feature, init_workspace
from hooks.inspect_workflow_templates import _closure_payload


class StandardOptionalNodesTest(unittest.TestCase):
    def setUp(self):
        self.config = load_board_config()
        self.standard = self.config["workflow"]["templates"]["standard"]
        # Only the test fixture opts existing nodes into checkbox selection.
        self.standard["optionalNodes"] = [
            {"id": "dev.design"},
            {"id": "ops.cicd", "defaultChecked": False},
        ]

    def test_options_and_validation(self):
        standard = configured_template_options(self.config)[0]
        self.assertEqual(standard["optionalNodes"], [
            {"id": "dev.design", "defaultChecked": True},
            {"id": "ops.cicd", "defaultChecked": False},
        ])
        options = self.standard["optionalNodes"]
        for invalid in ({"id": "unknown"}, {"id": "dev.design"}, {"id": "dev.code", "defaultChecked": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(WorkflowCompileError):
                self.standard["optionalNodes"] = [*options, invalid]
                configured_workflow_templates(self.config)

    def test_defaults_do_not_change_existing_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "board_config.json"
            path.write_text(json.dumps(self.config), encoding="utf-8")
            for record in ({}, {"workflowTemplate": "standard", "workflowSkippedNodes": ["dev.design"]}):
                workflow = load_record_effective_board_config(path, record=record)["workflow"]
                skipped = [node["id"] for node in workflow["nodes"] if node.get("skipped")]
                self.assertEqual(skipped, record.get("workflowSkippedNodes", []))

    def test_preview_creation_and_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp).resolve()
            init_workspace(project)
            create_feature(project, "legacy")
            template = configured_workflow_templates(self.config)["standard"]
            cases = [
                (None, ["ops.cicd"]),
                ([], ["dev.design", "ops.cicd"]),
                (["ops.cicd"], ["dev.design"]),
                (["dev.design", "ops.cicd"], []),
            ]
            for index, (selected, skipped) in enumerate(cases):
                name = f"feature-{index}"
                preview = _closure_payload(self.config, selected, template=template, auto_include=False)
                with patch("hooks.init_workspace.load_board_config", return_value=self.config):
                    create_feature(project, name, workflow_nodes=selected)
                records, errors, _ = load_state_json_records(project)
                self.assertFalse(errors)
                self.assertNotIn("workflowSkippedNodes", records["legacy"])
                record = records[name]
                self.assertEqual(record.get("workflowSkippedNodes", []), skipped)
                self.assertNotIn("workflowNodes", record)
                workflow = load_record_effective_board_config(record=record)["workflow"]
                active = [node["id"] for node in workflow["nodes"] if not node.get("skipped")]
                self.assertEqual(preview["nodes"], active)
                self.assertEqual(preview["transitions"], workflow["checkpoints"]["transitions"])
