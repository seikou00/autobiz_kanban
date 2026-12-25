"""Collector CLI, document validation and session integration without intranet access."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hooks import collect_knowledge as collector
from hooks import render_collected_session_context as session


class CollectKnowledgeTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="知识 库 ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.knowledge = self.root / "sys"
        self.write("AGENTS.md", "# 示例")

    def write(self, name, content):
        path = self.knowledge / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def service(self, name, value, kind="Service Knowledge"):
        self.write(name, f"---\ntype: {kind}\ndeploy_unit: {value}\n---\n")

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            collector.cli(["--knowledgePath", str(self.knowledge), *args])
        return json.loads(stdout.getvalue()), stderr.getvalue()

    def test_list_and_prompt_share_validation_even_without_pyyaml(self):
        self.write("product.md", "---\ntype: Product Knowledge\n---\n")
        self.service("single.md", "U.1")
        self.service("shared.md", '[U.1, " U.2 ", U.2, 42, null, false, "", {id: U.3}, [U.4]]')
        self.service("block.md", "\n  - U.2\n  - U.5")
        self.service("invalid.md", "123")
        self.service("empty.md", "[]")
        self.service("broken.md", "[oops")
        self.service("long.md", '["U.2"]\ndescription: ' + "x" * 1200)
        self.service(".hidden/hidden.md", "Hidden")
        self.service("node_modules/ignored.md", "Ignored")

        def run(*args):
            result, log = self.cli(*args)
            for name, field in [("shared.md", "deploy_unit[3]=42"), ("invalid.md", "deploy_unit=123"),
                                ("empty.md", "deploy_unit=[]"), ("broken.md", "[oops")]:
                self.assertEqual(sum(name in line and field in line for line in log.splitlines()), 1, log)
            return result

        with patch.object(collector, "yaml", None), patch.object(collector, "get_app_type_info", return_value="backend") as api:
            self.assertEqual(sorted(run("--listDeployUnits")), ["U.1", "U.2", "U.5"])
            api.assert_not_called()
            for uid, names in [
                ("U.2", ["block.md", "long.md", "product.md", "shared.md"]),
                ("U.1", ["product.md", "shared.md", "single.md"]),
            ]:
                result = run("--deployUnit", uid)
                self.assertEqual([Path(path).name for path in result["fileLists"]], names)
                self.assertEqual(result["systemPrompt"].count("<knowledge>"), len(names))

    def test_batch_reads_each_header_once_and_isolates_api_errors(self):
        self.service("component.md", "[F, B, X]", "Component Reference")
        self.service("reference.md", "[F, B, X]", "Reference")
        self.write("架构.md", '\ufeff---\r\ntype: Product Knowledge\r\ntags: ["a,b", 中文]\r\n---\r\n正文')
        with patch.object(collector, "parse_markdown_header", wraps=collector.parse_markdown_header) as parse, \
                patch.object(collector.urllib.request, "urlopen", side_effect=[
                    io.BytesIO(b'{"returnCode":"SUC0000","body":{"buildEngineName":"NodeJS"}}'),
                    io.BytesIO(b'{"returnCode":"SUC0000","body":{}}'),
                    TimeoutError("offline"),
                ]) as api:
            payload, _ = self.cli("--batch", "F", "B", "X", "F", "UNKNOWN", "--timeout", "6")
        self.assertEqual(parse.call_count, 4)
        self.assertEqual(api.call_count, 3)
        self.assertLessEqual(api.call_args_list[0].kwargs["timeout"], 2)
        results = payload["results"]
        self.assertIn("Component Reference", results["F"]["systemPrompt"])
        self.assertNotIn("Component Reference", results["B"]["systemPrompt"])
        self.assertIn("type: Reference", results["B"]["systemPrompt"])
        self.assertIn('tags: ["a,b","中文"]', results["B"]["systemPrompt"])
        self.assertIn("offline", results["X"]["error"])
        self.assertNotIn("UNKNOWN", results)

    def test_exhausted_budget_skips_remaining_requests(self):
        self.service("service.md", "[A, B]")

        def consume_budget(uid, timeout):
            clock.return_value = 10
            return "backend"

        with patch.object(collector, "monotonic", return_value=5) as clock, \
                patch.object(collector, "get_app_type_info", side_effect=consume_budget) as api:
            _, result = collector.collect_session(["A", "B"], knowledge_path=self.knowledge, timeout=5)
        api.assert_called_once_with("A", 2.5)
        self.assertIn("service.md", result["A"]["systemPrompt"])
        self.assertIn("超时", result["B"]["error"])

    def test_mixed_session_uses_import_and_preserves_success_on_api_failure(self):
        self.service("service.md", '[A, "B"] # shared')
        self.write("product.md", "---\ntype: Product Knowledge\ntitle: 共用产品知识\n---\n")
        (self.root / "AGENTS.md").write_text("本地 B 知识", encoding="utf-8")
        with patch.object(subprocess, "Popen", side_effect=AssertionError("unexpected subprocess")), \
                patch.object(collector.urllib.request, "urlopen", side_effect=[
                    io.BytesIO(b'{"returnCode":"SUC0000","body":{}}'),
                    TimeoutError("B offline"),
                ]):
            result = session.render(
                [{"deployUnitId": uid, "localRepoPath": str(self.root)} for uid in ("A", "B")],
                knowledge_path=str(self.knowledge),
            )
        self.assertEqual([status["source"] for status in result["agentmdLoadStatus"]], ["remote", "local"])
        self.assertIn("共用产品知识", result["sessionContext"])
        self.assertIn("本地 B 知识", result["sessionContext"])
        self.assertIn("B offline", result["message"])

    def test_workspace_fallback_only_reads_root_agents(self):
        self.service("service.md", "A")
        (self.root / "AGENTS.md").write_text("本地正文", encoding="utf-8")
        with patch.object(collector.urllib.request, "urlopen", side_effect=TimeoutError("offline")):
            payload, log = self.cli("--deployUnit", "A", "--workspace", str(self.root))
            self.assertIn("offline", log)
            self.assertEqual(payload["fileLists"], [str(self.root / "AGENTS.md")])
            self.assertIn("本地正文", payload["systemPrompt"])
            self.assertEqual(self.cli("--deployUnit", "A")[0], [])

    def test_lookup_stays_in_selected_knowledge_root(self):
        self.service("sub/service.md", "A")
        with patch.object(collector, "get_app_type_info") as api:
            payload, log = self.cli("--knowledgePath", str(self.knowledge / "sub"), "--deployUnit", "A")
        self.assertEqual(payload, [])
        self.assertIn("未找到 AGENTS.md", log)
        api.assert_not_called()

    def test_real_cli_without_site_packages_and_real_session_fallback(self):
        self.service("service.md", "[A, B]")
        proc = subprocess.run(
            [sys.executable, "-S", "-X", "utf8", str(Path(collector.__file__).with_name("collect-knowledge.py")),
             "--listDeployUnits", "--knowledgePath", str(self.knowledge)],
            cwd=self.root, capture_output=True, encoding="utf-8", timeout=5, check=True,
        )
        self.assertEqual(json.loads(proc.stdout), ["A", "B"])
        (self.root / "AGENTS.md").write_text("本地正文", encoding="utf-8")
        result = session.render([{"deployUnitId": "C", "localRepoPath": str(self.root)}],
                                knowledge_path=str(self.knowledge))
        self.assertIn("列表共 2 个", result["message"])
        self.assertIn("本地正文", result["sessionContext"])
