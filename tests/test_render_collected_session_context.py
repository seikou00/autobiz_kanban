"""Tests for the collector adapter without changing legacy renderer tests."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.render_collected_session_context import _main, render  # noqa: E402
from hooks.init_workspace import create_feature, init_workspace  # noqa: E402
from hooks.lite_delivery import feature_base, write_runtime  # noqa: E402


def _proc(payload, *, returncode=0, stderr=""):
    stdout = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _legacy_plugin_root() -> Path:
    root = Path(tempfile.mkdtemp())
    sys_dir = root / "sys"
    unit_dir = sys_dir / "LF3918"
    unit_dir.mkdir(parents=True)
    manifest = {
        "schemaVersion": "v1",
        "systems": [
            {
                "systemId": "LF39",
                "description": "外联系统",
                "agentsPath": "",
                "deployUnits": [
                    {
                        "deployUnitId": "LF39.18_wg_flow",
                        "description": "中台导航",
                        "agentsPath": "LF3918/description.md",
                    }
                ],
            }
        ],
    }
    (sys_dir / "agents.manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (unit_dir / "description.md").write_text("# 旧知识库正文\n", encoding="utf-8")
    return root


class CollectedSessionContextTest(unittest.TestCase):
    def test_collector_keeps_component_path_and_injects_lite_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            workspace = root / "project"
            workspace.mkdir()
            init_workspace(workspace)
            create_feature(workspace, "alpha", workflow_template="lite-v1")
            repo = root / "mono"
            component = "后台服务/A"
            write_runtime(feature_base(workspace, "alpha"), {
                "version": 2, "bindingMode": "bound",
                "candidateRepos": [{"repoId": "R01", "repoRoot": str(repo), "deployUnitIds": ["A"],
                                    "components": {component: ["A"]}}],
                "scope": {"R01": {component: "edit"}},
            })
            selected = [{"deployUnitId": "A", "localRepoPath": str(repo / component)}]
            with patch("hooks.render_collected_session_context._run_with_timeout",
                       side_effect=[_proc(""), _proc(["A"]), _proc({"systemPrompt": "# 单元约束\n"})]):
                context = render(selected, collector_script=str(root / "collect-knowledge.js"),
                                 plugin_workspace=str(root), project="project", feature="alpha")["sessionContext"]
            self.assertIn(str(repo / component), context)
            self.assertIn(f'"{component}": "edit"', context)
            self.assertIn("--subdir <Git 根相对目录>", context)

    def test_installs_missing_dependency_once_then_reuses_files(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            collector = Path(directory) / "collect-knowledge.js"
            collector.write_text("", encoding="utf-8")

            def fake_run(command, **kwargs):
                calls.append(command)
                if command[-1] == "install":
                    self.assertEqual(kwargs["cwd"], str(collector.resolve().parent))
                    package = collector.parent / "node_modules" / "gray-matter"
                    package.mkdir(parents=True)
                    (package / "package.json").write_text("{}", encoding="utf-8")
                    (package / "index.js").write_text("", encoding="utf-8")
                    return _proc("")
                if "--listDeployUnits" in command:
                    return _proc(["U1"])
                if "--deployUnit" in command:
                    return _proc({"systemPrompt": "# 远端知识\n"})
                self.fail("不应额外启动依赖检查进程: {}".format(command))

            with patch(
                "hooks.render_collected_session_context._run_with_timeout", side_effect=fake_run
            ):
                for _ in range(2):
                    result = render(
                        [{"deployUnitId": "U1", "localRepoPath": ""}],
                        collector_script=str(collector),
                    )
                    self.assertEqual(result["message"], "remote 1 / local 0 / 缺 0")
                    self.assertIn("# 远端知识", result["sessionContext"])

        self.assertEqual(sum(command[-1] == "install" for command in calls), 1)
        self.assertEqual(len(calls), 5)

    def test_incomplete_dependency_files_still_trigger_install(self):
        for files in ((), ("package.json",), ("index.js",)):
            with self.subTest(files=files), tempfile.TemporaryDirectory() as directory:
                collector = Path(directory) / "collect-knowledge.js"
                package = collector.parent / "node_modules" / "gray-matter"
                package.mkdir(parents=True)
                for name in files:
                    (package / name).write_text("", encoding="utf-8")
                with patch(
                    "hooks.render_collected_session_context._run_with_timeout",
                    side_effect=[_proc(""), _proc(["U1"]), _proc({"systemPrompt": "知识"})],
                ) as run:
                    result = render(
                        [{"deployUnitId": "U1", "localRepoPath": ""}],
                        collector_script=str(collector),
                    )
                self.assertTrue(result["ok"])
                self.assertEqual(run.call_args_list[0][0][0][-1], "install")

    def test_calls_list_then_deploy_and_injects_system_prompt(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs.get("cwd")))
            if command[-1] == "install":
                return _proc("")
            if "--listDeployUnits" in command:
                return _proc(["LF39.18_wg_flow"])
            return _proc(
                {
                    "systemPrompt": (
                        "<knowledge>\n"
                        "path: D:\\back\\LF39_Product_Knowledge\\architecture.md\n"
                        "type: Product Knowledge\n"
                        "title: 架构设计\n"
                        "</knowledge>"
                    )
                }
            )

        selected = [
            {
                "deployUnitId": "LF39.18_wg_flow",
                "localRepoPath": "D:\\repo\\wg-flow",
                "description": "中台导航",
            }
        ]
        with patch(
            "hooks.render_collected_session_context._run_with_timeout", side_effect=fake_run
        ):
            result = render(
                selected,
                collector_script="collect-knowledge.js",
                knowledge_path="D:\\back\\LF39_Product_Knowledge",
                platform="win32",
            )

        self.assertTrue(result["ok"])
        self.assertIn("<knowledge>", result["sessionContext"])
        self.assertIn("title: 架构设计", result["sessionContext"])
        self.assertEqual(result["message"], "remote 1 / local 0 / 缺 0")
        self.assertEqual(result["agentmdLoadStatus"][0]["source"], "remote")
        self.assertEqual(calls[0][0][-1], "install")
        self.assertEqual(calls[0][1], str(Path("collect-knowledge.js").resolve().parent))
        self.assertEqual(
            [command for command, _cwd in calls[1:]],
            [
                [
                    "node",
                    "collect-knowledge.js",
                    "--listDeployUnits",
                    "--knowledgePath",
                    "D:\\back\\LF39_Product_Knowledge",
                ],
                [
                    "node",
                    "collect-knowledge.js",
                    "--deployUnit",
                    "LF39.18_wg_flow",
                    "--knowledgePath",
                    "D:\\back\\LF39_Product_Knowledge",
                ],
            ],
        )

    def test_list_interface_failure_delegates_to_legacy_renderer(self):
        plugin_root = _legacy_plugin_root()
        with patch(
            "hooks.render_collected_session_context._run_with_timeout",
            return_value=_proc("", returncode=1, stderr="collector unavailable"),
        ):
            result = render(
                [{"deployUnitId": "LF39.18_wg_flow", "localRepoPath": ""}],
                plugin_root=plugin_root,
                collector_script="collect-knowledge.js",
            )

        self.assertTrue(result["ok"])
        self.assertIn("# 旧知识库正文", result["sessionContext"])
        self.assertIn("已回退旧逻辑", result["message"])
        self.assertTrue(result["agentmdLoadStatus"][0]["loaded"])

    def test_supported_unit_invalid_payload_falls_back_to_local_agents(self):
        local = Path(tempfile.mkdtemp())
        (local / "AGENTS.md").write_text("# 本地知识\n", encoding="utf-8")
        responses = [_proc(""), _proc(["U1"]), _proc({"unexpected": "value"})]
        with patch(
            "hooks.render_collected_session_context._run_with_timeout", side_effect=responses
        ):
            result = render(
                [{"deployUnitId": "U1", "localRepoPath": str(local)}],
                collector_script="collect-knowledge.js",
            )

        self.assertIn("# 本地知识", result["sessionContext"])
        self.assertEqual(result["agentmdLoadStatus"][0]["source"], "local")
        self.assertTrue(result["agentmdLoadStatus"][0]["loaded"])
        self.assertIn("缺少非空 systemPrompt", result["agentmdLoadStatus"][0]["message"])

    def test_empty_array_payload_falls_back_to_local_and_logs_reason(self):
        local = Path(tempfile.mkdtemp())
        (local / "AGENTS.md").write_text("# 本地知识\n", encoding="utf-8")
        responses = [
            _proc(""),
            _proc(["U1"]),
            _proc([], stderr="[WARN] 获取应用类型信息失败: 请求超时"),
        ]
        stderr = io.StringIO()
        with patch(
            "hooks.render_collected_session_context._run_with_timeout", side_effect=responses
        ), contextlib.redirect_stderr(stderr):
            result = render(
                [{"deployUnitId": "U1", "localRepoPath": str(local)}],
                collector_script="collect-knowledge.js",
            )

        self.assertIn("remote 0 / local 1 / 缺 0", result["message"])
        self.assertIn("部署单元 U1 已回退本地 AGENTS.md", result["message"])
        self.assertIn("获取应用类型信息失败: 请求超时", result["message"])
        self.assertIn("# 本地知识", result["sessionContext"])
        status = result["agentmdLoadStatus"][0]
        self.assertEqual(status["source"], "local")
        self.assertTrue(status["loaded"])
        self.assertIn("已回退本地 AGENTS.md", status["message"])
        self.assertIn("空数组", status["message"])
        self.assertIn("获取应用类型信息失败: 请求超时", status["message"])
        log = stderr.getvalue()
        self.assertIn("collector.env info script=", log)
        self.assertIn("collector.--deployUnit U1 stderr [WARN] 获取应用类型信息失败: 请求超时", log)
        self.assertIn('render.summary done remote=[] local=["U1"] miss=[]', log)

    def test_unlisted_unit_reports_similar_ids(self):
        responses = [_proc(""), _proc(["LF39.18_WG_FLOW", "OTHER"])]
        stderr = io.StringIO()
        with patch(
            "hooks.render_collected_session_context._run_with_timeout", side_effect=responses
        ), contextlib.redirect_stderr(stderr):
            result = render(
                [{"deployUnitId": "LF39.18_wg_flow", "localRepoPath": ""}],
                collector_script="collect-knowledge.js",
            )

        message = result["agentmdLoadStatus"][0]["message"]
        self.assertIn("列表共 2 个，相近: LF39.18_WG_FLOW", message)
        self.assertIn('collector.listDeployUnits result count=2 ids=["LF39.18_WG_FLOW", "OTHER"]',
                      stderr.getvalue())

    def test_silent_collector_failure_mentions_missing_knowledge_path(self):
        missing = str(Path(tempfile.mkdtemp()) / "missing")
        responses = [_proc(""), _proc(["U1"]), _proc("", returncode=1)]
        with patch(
            "hooks.render_collected_session_context._run_with_timeout", side_effect=responses
        ), contextlib.redirect_stderr(io.StringIO()):
            result = render(
                [{"deployUnitId": "U1", "localRepoPath": ""}],
                collector_script="collect-knowledge.js",
                knowledge_path=missing,
            )

        message = result["message"]
        self.assertIn("返回码 1", message)
        self.assertIn(f"knowledgePath 不存在: {missing}", message)

    def test_cli_reports_silent_empty_result_and_missing_files_in_message(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            local = root / "repo"
            responses = [_proc(""), _proc(["U1"]), _proc([])]
            args = [
                "--selected-deployUnit", json.dumps([{"deployUnitId": "U1", "localRepoPath": str(local)}]),
                "--knowledge-path", str(root / "sys"),
                "--plugin-workspace", str(root), "--project", "demo",
            ]
            stdout = io.StringIO()
            with patch(
                "hooks.render_collected_session_context._run_with_timeout", side_effect=responses,
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(_main(args), 0)

            message = json.loads(stdout.getvalue())["message"]
            self.assertIn("collector 为部署单元 U1 返回空数组", message)
            self.assertIn(str(root / "sys" / "agents.manifest.json"), message)
            self.assertIn(str(local / "AGENTS.md"), message)
            self.assertIn(str(root / "demo" / ".autobizdevops" / "CONTEXT.md"), message)

    def test_npm_install_failure_still_allows_collector(self):
        def fake_run(command, **_kwargs):
            if command[-1] == "install":
                return _proc("", returncode=1, stderr="registry unreachable")
            if "--listDeployUnits" in command:
                return _proc(["U1"])
            return _proc({"systemPrompt": "# 远端知识\n"})

        with patch(
            "hooks.render_collected_session_context._run_with_timeout", side_effect=fake_run
        ):
            result = render(
                [{"deployUnitId": "U1", "localRepoPath": ""}],
                collector_script="collect-knowledge.js",
            )

        self.assertIn("# 远端知识", result["sessionContext"])
        self.assertEqual(result["agentmdLoadStatus"][0]["source"], "remote")

    def test_npm_install_failure_is_reported_when_collector_also_fails(self):
        plugin_root = _legacy_plugin_root()
        with patch(
            "hooks.render_collected_session_context._run_with_timeout",
            return_value=_proc("", returncode=1, stderr="registry unreachable"),
        ):
            result = render(
                [{"deployUnitId": "LF39.18_wg_flow", "localRepoPath": ""}],
                plugin_root=plugin_root,
                collector_script="collect-knowledge.js",
            )

        self.assertIn("npm install 失败", result["message"])
        self.assertIn("已回退旧逻辑", result["message"])

    def test_empty_selection_does_not_start_collector(self):
        with patch("hooks.render_collected_session_context._run_with_timeout") as run:
            result = render([])
        run.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertEqual(result["sessionContext"], "")

    def test_cli_knowledge_path_platform_takes_precedence_or_falls_back(self):
        cases = (
            (["--knowledge-path", "legacy path"], "legacy path"),
            (["--knowledge-path", "legacy path", "--knowledge-path-platform", ""], "legacy path"),
            (["--knowledge-path", "legacy path", "--knowledge-path-platform", "  "], "legacy path"),
            (["--knowledge-path", "legacy path", "--knowledge-path-platform", "platform path"], "platform path"),
            # 宿主未替换占位符时会原样传入，不能当成相对路径使用。
            (["--knowledge-path", "legacy path", "--knowledge-path-platform", "${knowledgePath}"], "legacy path"),
            (["--knowledge-path", "${pluginPath}/sys", "--knowledge-path-platform", "${knowledgePath}"], ""),
            (["--knowledge-path", "${pluginPath}/sys", "--knowledge-path-platform", "platform path"], "platform path"),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                stderr = io.StringIO()
                with patch(
                    "hooks.render_collected_session_context.render",
                    return_value={"ok": True, "message": "", "sessionContext": ""},
                ) as mocked_render, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr):
                    self.assertEqual(_main(args), 0)
                self.assertEqual(mocked_render.call_args.kwargs["knowledge_path"], expected)
                if "${knowledgePath}" in args:
                    self.assertIn("未替换的宿主占位符", stderr.getvalue())

    def test_platform_json_array_selects_entry_indexing_selected_unit(self):
        from hooks.render_collected_session_context import _resolve_knowledge_path

        with tempfile.TemporaryDirectory(prefix="kp-json-中文 ") as tmp:
            root = Path(tmp)
            decoy = root / "decoy"
            platform = root / "platform"
            decoy.mkdir()
            platform.mkdir()
            (decoy / "agents.manifest.json").write_text(json.dumps({"systems": []}), encoding="utf-8")
            (platform / "agents.manifest.json").write_text(json.dumps({"systems": [{
                "systemId": "SYS",
                "agentsPath": "SYS/AGENTS.md",
                "deployUnits": [{
                    "deployUnitId": "DEMO.api",
                    "description": "description.md",
                    "agentsPath": "DEMO/AGENTS.md",
                }],
            }]}, ensure_ascii=False), encoding="utf-8")
            value = json.dumps([
                {"name": "无关知识库", "path": str(decoy)},
                {"name": "平台知识库", "path": str(platform)},
            ], ensure_ascii=False)
            resolved = _resolve_knowledge_path("", value, ["DEMO.api"])
            self.assertEqual(resolved, str(platform))
            self.assertEqual(_resolve_knowledge_path("", value, []), str(decoy))

    def test_platform_json_array_drops_only_unexpanded_entries(self):
        from hooks.render_collected_session_context import _resolve_knowledge_path

        value = json.dumps([
            {"name": "未替换", "path": "${pluginPath}/kb"},
            {"name": "平台知识库", "path": "platform path"},
        ], ensure_ascii=False)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(_resolve_knowledge_path("legacy path", value), "platform path")
        self.assertIn("数组项含未替换的宿主占位符: ${pluginPath}/kb", stderr.getvalue())

        only_unexpanded = json.dumps([{"name": "未替换", "path": "${pluginPath}/kb"}])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(_resolve_knowledge_path("legacy path", only_unexpanded), "legacy path")

    def test_cli_unexpanded_platform_placeholder_still_loads_plugin_knowledge(self):
        plugin_root = _legacy_plugin_root()
        args = [
            "--selected-deployUnit",
            json.dumps([{"deployUnitId": "LF39.18_wg_flow", "localRepoPath": ""}]),
            "--knowledge-collector", str(plugin_root / "collect-knowledge.js"),
            "--knowledge-path", str(plugin_root / "sys"),
            "--knowledge-path-platform", "${knowledgePath}",
        ]
        stdout = io.StringIO()
        with patch(
            "hooks.render_collected_session_context._run_with_timeout",
            return_value=_proc("", returncode=1, stderr="collector unavailable"),
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(_main(args), 0)

        payload = json.loads(stdout.getvalue())
        self.assertIn("# 旧知识库正文", payload["sessionContext"])
        self.assertIn("remote 1 / local 0 / 缺 0", payload["message"])
        self.assertNotIn("${knowledgePath}", payload["message"])

    def test_board_config_routes_session_hook_to_adapter(self):
        config = json.loads(
            (ROOT / "board_core" / "board_config.json").read_text(encoding="utf-8")
        )
        for platform in ("darwin", "linux", "win32"):
            command = config["inspectCommands"][platform]["session_context_inject"]
            separator = "\\" if platform == "win32" else "/"
            self.assertIn("render_collected_session_context.py", command)
            self.assertIn("--collector-timeout-seconds 60", command)
            self.assertIn("--npm-install-timeout-seconds 15", command)
            self.assertIn('--knowledge-path-platform "${knowledgePath}"', command)
            self.assertIn(
                "--knowledge-collector ${{pluginPath}}{0}hooks{0}collect-knowledge.js".format(
                    separator
                ),
                command,
            )
            self.assertIn(
                '--knowledge-path "${{pluginPath}}{0}sys"'.format(separator),
                command,
            )
        self.assertTrue((ROOT / "hooks" / "collect-knowledge.js").is_file())
        self.assertTrue((ROOT / "hooks" / "package.json").is_file())


if __name__ == "__main__":
    unittest.main()
