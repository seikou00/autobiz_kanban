# -*- coding: utf-8 -*-
"""「被测项目不在本机」的降级行为 —— 准备阶段硬阻塞 + 运行期如实记未执行。

**为什么要有这些用例** —— 插件以前对「路径填了但本机没有这个目录」
几乎没反应：准备阶段照样打印「没有缺口 —— 可以直接进入执行阶段」，
运行阶段让命令去撞一个不存在的目录，看上去像「代码编译不过」。
本轮的口径是：**如实记为阻塞并留证据，绝不出现「什么都没测却判通过」**。

真跑：

    python -m unittest tests.test_local_repo_unavailable -v
"""

import io
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
HOOKS = os.path.join(ROOT, "hooks")
if HOOKS not in sys.path:
    sys.path.insert(0, HOOKS)

from board_core.review import gate  # noqa: E402
from board_core.review import skipped as review_skipped  # noqa: E402


class LocalRepoUnavailableTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.project = os.path.join(self.root, "proj")
        self.feature = os.path.join(self.project, ".autobizdevops", "features", "F")
        os.makedirs(os.path.join(self.feature, "review"))

    def _write_targets(self, backend_path):
        payload = {
            "backend": {"path": backend_path, "baseUrl": "http://localhost:8080"},
            "frontend": {"path": backend_path},
            "browser": {"enabled": False},
        }
        with io.open(os.path.join(self.feature, "review", "test-targets.json"),
                     "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False))

    # ── 准备阶段 ────────────────────────────────────────────────────────
    def test_prepare_reports_hard_block_when_repo_absent(self):
        import prepare_test as pt

        missing = os.path.join(self.root, "not-on-this-machine")
        self._write_targets(missing)
        targets = pt.load_targets(self.feature)
        gaps = pt.collect_gaps(targets, {}, {}, [], None,
                               selection={"source": "explicit", "custom": True})
        ids = [item.get("id") for item in gaps]
        self.assertIn("backend.repoUnavailable", ids)
        gap = [item for item in gaps if item.get("id") == "backend.repoUnavailable"][0]
        self.assertTrue(gap.get("fatal"))
        self.assertTrue(gap.get("blocking"))
        self.assertIn(missing, gap.get("ask") or "")

    def test_prepare_does_not_report_block_when_repo_exists(self):
        import prepare_test as pt

        present = os.path.join(self.root, "repo")
        os.makedirs(present)
        self._write_targets(present)
        targets = pt.load_targets(self.feature)
        gaps = pt.collect_gaps(targets, {}, {}, [], None,
                               selection={"source": "explicit", "custom": True})
        ids = [item.get("id") for item in gaps]
        self.assertNotIn("backend.repoUnavailable", ids)

    def test_empty_path_is_not_treated_as_missing_repo(self):
        import prepare_test as pt

        self._write_targets("")
        targets = pt.load_targets(self.feature)
        gaps = pt.collect_gaps(targets, {}, {}, [], None,
                               selection={"source": "explicit", "custom": True})
        ids = [item.get("id") for item in gaps]
        # 空路径是「还没给」（准备阶段的普通缺口），不是「给了但找不到」。
        self.assertIn("backend.path", ids)
        self.assertNotIn("backend.repoUnavailable", ids)

    # ── 运行期 ──────────────────────────────────────────────────────────
    def test_pipeline_marks_build_blocked_with_repo_unavailable(self):
        import run_test_pipeline as pipeline

        missing = os.path.join(self.root, "not-on-this-machine")
        node = {"id": "build", "kind": "build", "timeoutSeconds": 10,
                "payload": {"builds": [{"name": "backend", "cwd": missing,
                                        "commands": ["mvn -q test"]}]}}
        context = {"feature_dir": self.feature, "repo_root": missing,
                   "args": {}, "plan_by_id": {}, "state": {}}
        result = pipeline._run_build(node, context)
        self.assertTrue(result.get("blocked"))
        self.assertIn("code:%s" % review_skipped.REPO_UNAVAILABLE,
                      result.get("blockedBy") or [])
        self.assertIn(missing, result.get("reason") or "")

    def test_pipeline_marks_test_and_service_blocked(self):
        import run_test_pipeline as pipeline

        missing = os.path.join(self.root, "not-on-this-machine")
        context = {"feature_dir": self.feature, "repo_root": missing,
                   "args": {"test_budget": 60, "test_timeout": 30},
                   "plan_by_id": {}, "state": {}}
        test_node = {"id": "test", "kind": "test", "timeoutSeconds": 30,
                     "payload": {"repoRoot": missing, "commands": ["mvn test"]}}
        result = pipeline._run_test(test_node, context)
        self.assertTrue(result.get("blocked"))
        service_node = {"id": "service", "kind": "service", "timeoutSeconds": 30,
                        "payload": {"name": "backend", "cwd": missing,
                                    "command": "java -jar target/app.jar"}}
        service = pipeline._run_service(service_node, context)
        self.assertTrue(service.get("blocked"))

    def test_scheduler_treats_blocked_result_as_blocked_not_failed(self):
        from board_core.review import testpipeline

        status, _ = testpipeline._normalize_result(
            {"ok": False, "skipped": True, "blocked": True,
             "blockedBy": ["code:%s" % review_skipped.REPO_UNAVAILABLE]})
        self.assertEqual(status, "blocked")

    def test_gate_accepts_repo_unavailable_as_blocked_reference(self):
        self.assertEqual(gate.blocked_ref_problem("code:repo-unavailable"), "")

    def test_exempt_prefix_says_repo_not_local_not_code_gap(self):
        text = review_skipped.exempt_prefix(["code:repo-unavailable"], False)
        self.assertIn(u"不在本机", text)
        self.assertNotIn(u"代码缺口", text)

    # ── 端到端 ──────────────────────────────────────────────────────────
    def test_e2e_records_browser_not_executed(self):
        import prepare_e2e

        missing = os.path.join(self.root, "not-on-this-machine")
        self._write_targets(missing)
        detail = u"前端仓库不在本机（%s）" % missing
        self.assertTrue(prepare_e2e._record_browser_blocked(self.feature, detail))
        path = os.path.join(self.feature, "review", "evidence", "skipped-tests.json")
        with io.open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        record = payload.get("blockedClasses", {}).get("browserTest", {})
        self.assertIn(u"不在本机", record.get("reason") or "")
        self.assertIn("code:%s" % review_skipped.REPO_UNAVAILABLE,
                      record.get("blockedBy") or [])


if __name__ == "__main__":
    unittest.main()
