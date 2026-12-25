import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from functools import partial
from pathlib import Path
from unittest.mock import patch

from hooks import collect_knowledge as collector
from hooks import render_collected_session_context as session
from hooks import sync_agents


class SessionCollectorTimeoutTest(unittest.TestCase):
    def test_one_budget_covers_scan_and_both_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "AGENTS.md").write_text("---\ntype: Service Knowledge\ndeploy_unit: [A,B]\n---", encoding="utf-8")
            now = 0
            timeouts = []

            def parse(path):
                nonlocal now
                now += 2
                return original(path)

            def request(uid, timeout):
                nonlocal now
                timeouts.append(timeout)
                now += 1
                return "backend"

            original = collector.parse_markdown_header
            with (
                patch.object(collector, "monotonic", side_effect=lambda: now),
                patch.object(collector, "parse_markdown_header", side_effect=parse) as read,
                patch.object(collector, "get_app_type_info", side_effect=request),
                patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected subprocess")),
            ):
                result = session.render([{"deployUnitId": uid, "localRepoPath": ""} for uid in ("A", "B")],
                                        knowledge_path=directory, collector_timeout_seconds=10)
            read.assert_called_once()
            self.assertEqual(timeouts, [4, 7])
            self.assertTrue(all(item["loaded"] for item in result["agentmdLoadStatus"]))

    def test_timeout_arguments_reject_invalid_seconds(self):
        for value in ("0", "-1", "nan", "inf", "bad"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    session.main(["--collector-timeout-seconds", value])
                self.assertEqual(result.exception.code, 2)

    def test_pull_knowledge_falls_back_on_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            knowledge_path = root / "sys"
            knowledge_path.mkdir()
            manifest = {"systems": [{"systemId": "SYS", "deployUnits": [{"deployUnitId": "UNIT"}]}]}
            (knowledge_path / "agents.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            config_path = root / "board_config.json"
            platform = sync_agents._platform_key()
            config_path.write_text(json.dumps({
                "supported_deploy_units": ["OLD"],
                "inspectCommands": {platform: {"knowledge_path": "${pluginPath}/sys"}},
            }), encoding="utf-8")
            with (
                patch.object(sync_agents, "_resolve_repo", return_value=("repo", "main", "")),
                patch.object(sync_agents, "_log_environment"),
                patch.object(sync_agents, "sync_repo", return_value={"commit": "test"}) as clone,
                patch.object(sync_agents, "get_agents_root", return_value=knowledge_path),
                patch.object(sync_agents, "build_sync_payload", partial(sync_agents.build_sync_payload, root)),
                patch.object(sync_agents.time, "monotonic", return_value=0),
                patch.object(collector, "monotonic", side_effect=[0, 5]),
                patch.object(collector, "scan", wraps=collector.scan) as scan,
                patch.object(sync_agents, "BOARD_CONFIG_PATH", config_path),
                redirect_stderr(io.StringIO()),
                redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(sync_agents.main(["--write-board-config"]), 0)

            self.assertEqual(clone.call_args.kwargs["deadline"], 10)
            scan.assert_called_once_with(knowledge_path, 5)
            result = json.loads(stdout.getvalue())
            self.assertTrue(result["boardConfigWritten"])
            self.assertEqual(result["supported_deploy_units_source"], "agents.manifest.json")
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["supported_deploy_units"], ["UNIT"])
            self.assertEqual(config["inspectCommands"][platform]["knowledge_path"], str(knowledge_path))

    def test_collector_timeouts_fall_back_to_platform_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            platform = root / "platform knowledge"
            platform.mkdir()
            (platform / "agents.manifest.json").write_text(json.dumps({
                "schemaVersion": "v1",
                "systems": [{
                    "systemId": "SYS",
                    "deployUnits": [
                        {"deployUnitId": "UNIT", "agentsPath": "unit.md"},
                        {"deployUnitId": "DUP"},
                        {"deployUnitId": "DUP"},
                    ],
                }],
            }), encoding="utf-8")
            (platform / "unit.md").write_text("Platform unit knowledge", encoding="utf-8")
            plugin_sys = root / "sys"
            plugin_sys.mkdir()
            (plugin_sys / "agents.manifest.json").write_text(json.dumps({
                "schemaVersion": "v1",
                "systems": [{"systemId": "SYS", "deployUnits": [{"deployUnitId": "UNIT"}]}],
            }), encoding="utf-8")
            with (
                patch.object(collector, "monotonic", side_effect=[0, 60]),
                redirect_stderr(io.StringIO()),
                redirect_stdout(io.StringIO()) as stdout,
            ):
                self.assertEqual(session.main([
                    "--selected-deployUnit", '[{"deployUnitId": "UNIT"}]',
                    "--knowledge-path", str(plugin_sys),
                    "--knowledge-path-platform", json.dumps([{"path": str(platform)}]),
                ]), 0)

            result = json.loads(stdout.getvalue())
            self.assertIn("知识收集已超时", result["message"])
            self.assertTrue(result["ok"])
            self.assertIn(str(platform), result["message"])
            self.assertIn("Platform unit knowledge", result["sessionContext"])
            self.assertEqual(result["agentmdLoadStatus"][0]["source"], "remote")

    def test_scan_timeout_loads_local_file_without_starting_api_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "AGENTS.md").write_text("本地回退正文", encoding="utf-8")
            with patch.object(collector, "monotonic", side_effect=[0, 0.2]), \
                    patch.object(collector, "get_app_type_info") as api:
                result = session.render([{"deployUnitId": "U", "localRepoPath": directory}],
                                        knowledge_path=directory, collector_timeout_seconds=0.2)
            api.assert_not_called()
            self.assertIn("超时", result["message"])
            self.assertIn("本地回退正文", result["sessionContext"])
