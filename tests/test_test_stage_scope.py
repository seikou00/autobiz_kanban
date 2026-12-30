# -*- coding: utf-8 -*-
"""**Test 阶段整体可配置** —— 「一个 Test 节点都没勾」的回归。

覆盖三件事：

1. **判定口径**（``board_core.review.teststage``）：本轮流程里有没有 Test 节点；
2. **各层一致响应**：摘要层不要求、证据门禁不点名、preflight 不查、
   Stop hook 不入库也不出报告；
3. **缺席 ≠ 跳过** —— 跳过一个 Test 节点时，Test 阶段仍然启用。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core import summary as summary_contract  # noqa: E402
from board_core.review import gate, preflight, testselection, teststage  # noqa: E402

#: 自定义模板里锁死的主干节点（Test 节点不在必选之列）。
TRUNK = ("biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
         "ops.cicd", "ops.archive")
#: 5 个 Test 节点。
TEST_NODES = ("test.prepare", "test.e2e", "test.review", "test.runtime", "dev.test")


class _Project(object):
    """最小项目：``<tmp>/P/.autobizdevops/{state.json,features/F}``。"""

    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.project_dir = os.path.join(self.root, "P")
        self.feature_dir = os.path.join(
            self.project_dir, ".autobizdevops", "features", "F")
        os.makedirs(self.feature_dir, exist_ok=True)

    def write_state(self, record):
        state_dir = os.path.join(self.project_dir, ".autobizdevops")
        os.makedirs(state_dir, exist_ok=True)
        with io.open(os.path.join(state_dir, "state.json"), "w",
                     encoding="utf-8") as handle:
            json.dump({"version": 1, "features": {"F": record}}, handle,
                      ensure_ascii=False, indent=2)

    def write_json(self, rel, payload):
        path = os.path.join(self.feature_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with io.open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def _record(template, nodes=None, **extra):
    record = {"feature": "F", "workflowProfile": "standard",
              "workflowTemplate": template}
    if nodes is not None:
        record["workflowNodes"] = list(nodes)
    record.update(extra)
    return record


class TestStageScopeTests(unittest.TestCase):
    """判定口径：``teststage`` 是「有没有 Test 阶段」的唯一出口。"""

    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)

    def test_标准模板没有Test阶段(self):
        self.p.write_state(_record("standard"))
        self.assertFalse(teststage.test_stage_enabled(self.p.feature_dir))
        self.assertTrue(teststage.test_stage_absent(self.p.feature_dir))
        self.assertEqual(teststage.effective_node_ids(self.p.feature_dir), set(TRUNK))
        self.assertEqual(gate.required_classes(ROOT, self.p.feature_dir), [])
        self.assertEqual(preflight.check_all(self.p.feature_dir), [])

    def test_自定义模板一个Test节点都没勾时缺席(self):
        self.p.write_state(_record("custom-v1", TRUNK))
        self.assertFalse(teststage.test_stage_enabled(self.p.feature_dir))
        self.assertTrue(teststage.test_stage_absent(self.p.feature_dir))
        self.assertEqual(teststage.test_nodes_in_scope(self.p.feature_dir), set())

    def test_自定义模板勾了Test节点时启用(self):
        self.p.write_state(_record("custom-v1", TRUNK + ("test.prepare",)))
        self.assertTrue(teststage.test_stage_enabled(self.p.feature_dir))
        self.assertEqual(teststage.test_nodes_in_scope(self.p.feature_dir),
                         {"test.prepare"})

    def test_固定链模板本来就没有Test节点(self):
        self.p.write_state(_record("lite-v1"))
        self.assertTrue(teststage.test_stage_absent(self.p.feature_dir))

    def test_读不到记录时保守当作启用(self):
        # 没有 state.json → 判不出 → 按"有"处理（宁可多要求，不漏门禁）。
        self.assertTrue(teststage.test_stage_enabled(self.p.feature_dir))


class AbsentStageEffectsTests(unittest.TestCase):
    """Test 阶段缺席时，各层要一致地「什么都不要求」。"""

    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)
        self.p.write_state(_record("custom-v1", TRUNK))
        self.board = summary_contract.load_board()

    def test_摘要层不要求Test相关总结(self):
        sections = summary_contract.required_sections(
            self.board, "code_done", self.p.feature_dir)
        ids = [node["id"] for node in sections]
        self.assertNotIn("dev.test", ids)
        self.assertNotIn("dev.delivery", ids)

    def test_缺席时任何节点总结都不要求(self):
        """**「全关」口径 —— 连主干节点也不要求**。

        少了这一条就会出这样的事：流程提示还让 agent 交 ``biz.prd`` 的总结，
        而收工门禁早就整体跳过了 —— 提示说"缺了会被拦"，实际没人拦，
        agent 白写一节总结，页面上还什么都没有。
        """
        for checkpoint in ("prd_done", "specs_done", "design_done",
                           "plan_done", "code_done"):
            sections = summary_contract.required_sections(
                self.board, checkpoint, self.p.feature_dir)
            self.assertEqual(sections, [], "checkpoint=%s 仍然要求总结" % checkpoint)

    def test_缺席时不提示要交总结(self):
        """``update_checkpoint`` 的输出不能再说"接下来要交几节总结"。"""
        from hooks import update_checkpoint

        payload = update_checkpoint.summary_required(
            Path(self.p.project_dir), "F", "code_done")
        self.assertEqual(payload["sections"], [])
        lines = update_checkpoint.render_summary_required(payload)
        text = "\n".join(lines)
        self.assertIn("不要写任何节点总结", text)
        self.assertNotIn("接下来要交", text)

    def test_收尾节也不要求(self):
        self.assertFalse(summary_contract.delivery_required(
            self.board, "code_done", self.p.feature_dir))

    def test_证据门禁没有必需类别(self):
        self.assertEqual(gate.required_classes(ROOT, self.p.feature_dir), [])

    def test_preflight没有前置要查(self):
        self.assertEqual(preflight.check_all(self.p.feature_dir), [])

    def test_节点选择把Test节点记成缺席而不是跳过(self):
        selection = testselection.read(self.p.feature_dir)
        self.assertEqual(selection["problem"], "")
        self.assertEqual(selection["required"], [])
        for node_id in TEST_NODES:
            self.assertEqual(testselection.node_state(selection, node_id), "skipped")
            self.assertEqual(
                testselection.node_skip_reason(selection, node_id),
                testselection.ABSENT_NODE_REASON)


class SkippedIsNotAbsentTests(unittest.TestCase):
    """**跳过 ≠ 缺席** —— 跳过一个 Test 节点时，Test 阶段仍然启用。"""

    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)

    def test_跳过一个Test节点后阶段仍启用(self):
        self.p.write_state(_record(
            "custom-v1", TRUNK + ("test.prepare", "dev.test"),
            workflowSkippedNodes=["test.e2e"],
            workflowSkipReasons={"test.e2e": "本次没有前端改动"}))
        self.assertTrue(teststage.test_stage_enabled(self.p.feature_dir))
        selection = testselection.read(self.p.feature_dir)
        self.assertTrue(testselection.is_node_skipped(
            self.p.feature_dir, "test.e2e"))
        # 它负责的证据类别照旧豁免 —— 没人产出，就别点名要。
        self.assertTrue(testselection.allows_skip(selection, "e2eTest"))
        self.assertTrue(testselection.allows_skip(selection, "browserTest"))


class StopHookSkipsTests(unittest.TestCase):
    """Stop hook 链路：Test 阶段缺席 → 不入库、不出报告、退出码 0。"""

    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)
        self.p.write_state(_record("custom-v1", TRUNK))
        # 一份写好的总结 —— 正常流程下它会被入库。
        self.p.write_json("summaries/dev.code.json", {
            "headline": "编码完成", "markdown": "## 结论\n做完了。\n",
            "keyPoints": ["一"], "repoRoot": str(ROOT)})

    def test_collect_summary整个跳过(self):
        script = os.path.join(ROOT, "hooks", "collect_summary.py")
        env = dict(os.environ)
        env["PROJECT_DIR"] = self.p.project_dir
        env["FEATURE_ID"] = "F"
        process = subprocess.run(
            [sys.executable, "-X", "utf8", script, "--feature", "F",
             "--project-dir", self.p.project_dir],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=300)
        self.assertEqual(process.returncode, 0)
        # 没入库、没出报告。
        self.assertFalse(os.path.exists(
            os.path.join(self.p.feature_dir, "flow.json")))
        self.assertFalse(os.path.exists(
            os.path.join(self.p.feature_dir, "review.html")))


class SummaryRequiredTests(unittest.TestCase):
    """``summaryRequired`` —— 「该交哪节」清单跟着本轮有效节点集走。"""

    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)
        self.board = summary_contract.load_board()

    def test_缺席时清单是空的(self):
        """缺席 → 一节都不该交（主干节点也不交）。"""
        self.p.write_state(_record("custom-v1", TRUNK))
        sections = summary_contract.summary_required(
            self.board, "code_done", self.p.feature_dir)
        self.assertEqual(sections, [])

    def test_启用时清单里有dev_test(self):
        self.p.write_state(_record("custom-v1", TRUNK + ("test.prepare", "dev.test")))
        sections = summary_contract.summary_required(
            self.board, "test_done", self.p.feature_dir)
        self.assertIn("dev.test", [item["id"] for item in sections])

    def test_每一节都带文件路径与写法提示(self):
        self.p.write_state(_record("custom-v1", TRUNK + ("dev.test",)))
        sections = summary_contract.summary_required(
            self.board, "code_done", self.p.feature_dir)
        self.assertTrue(sections)
        for item in sections:
            self.assertTrue(item["file"].endswith(
                os.path.join("summaries", "%s.json" % item["id"])))
            self.assertTrue(item["hint"].strip())

    def test_hook返回里带缺席标记(self):
        from hooks import update_checkpoint

        self.p.write_state(_record("custom-v1", TRUNK))
        payload = update_checkpoint.summary_required(
            Path(self.p.project_dir), "F", "code_done")
        self.assertEqual(payload["testStage"], "absent")
        self.assertEqual(payload["sections"], [])

        self.p.write_state(_record("custom-v1", TRUNK + ("dev.test",)))
        payload = update_checkpoint.summary_required(
            Path(self.p.project_dir), "F", "test_done")
        self.assertEqual(payload["testStage"], "enabled")
        self.assertIn("dev.test", [item["id"] for item in payload["sections"]])


if __name__ == "__main__":
    unittest.main()
