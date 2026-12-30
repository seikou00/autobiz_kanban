# -*- coding: utf-8 -*-
"""「自定义」工作流模板回归。

覆盖三件事：

1. **模板注册表**里真的有「自定义」这张卡（宿主按 ``templates`` 渲染单选卡片），
   固定主干，五个 Test 节点均可选。标准模板仅包含主干。
2. **没进流程的 Test 节点 = 这轮不做** —— 视为「人决定的跳过」，它负责的证据
   类别一并豁免（门禁不会点名要没人产出的证据）。
3. **准备阶段不再追问** —— 节点集合在创建特性时就定死了，不该再问一遍。

只用标准库，要求 Python 3.7+。
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.review import testselection  # noqa: E402
from board_core.workflow_compiler import (  # noqa: E402
    WorkflowCompileError,
    configured_template_options,
    configured_workflow_templates,
    load_record_effective_board_config,
    read_json,
    resolve_template_subset,
)
from hooks.init_workspace import create_feature, init_workspace  # noqa: E402
from hooks.inspect_workflow_templates import _closure_payload, _node_catalog  # noqa: E402

BOARD_CONFIG = ROOT / "board_core" / "board_config.json"

#: 自定义模板里**锁死**的节点（只有主干）。
#:
#: **Test 节点不在必选之列** —— 勾了就跑（且那时必需），
#: 一个都不勾就是「整个 Test 阶段不启用」（见 ``tests/test_test_stage_scope.py``）。
EXPECTED_REQUIRED = (
    "biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
    "ops.cicd", "ops.archive",
)
#: 5 个 Test 节点 —— 可勾可不勾。
TEST_NODES = ("test.prepare", "test.e2e", "test.review", "test.runtime", "dev.test")
#: 中间三个 Test 节点 —— 可勾可不勾。
OPTIONAL_TEST_NODES = ("test.e2e", "test.review", "test.runtime")


class _Project(object):
    """一个最小项目：``<tmp>/.autobizdevops/{state.json,features/F}``。"""

    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.project_dir = os.path.join(self.root, "P")
        self.feature_dir = os.path.join(
            self.project_dir, ".autobizdevops", "features", "F")
        os.makedirs(self.feature_dir, exist_ok=True)

    def write_state(self, record):
        state_dir = os.path.join(self.project_dir, ".autobizdevops")
        os.makedirs(state_dir, exist_ok=True)
        with open(os.path.join(state_dir, "state.json"), "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "features": {"F": record}}, handle,
                      ensure_ascii=False, indent=2)

    def write_feature(self, rel, payload):
        path = os.path.join(self.feature_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class CustomTemplateTests(unittest.TestCase):
    def test_自定义模板沿用本项目的旧口径(self):
        """本项目的 ``custom`` 是「已交付功能局部修复」用的旧模板。

        锁定项只有 ``dev.code`` 与 ``ops.archive``（其余节点由
        ``workflowNodes`` 决定）—— 这条口径被 feature-fix 流程依赖，
        不会为了 Test 阶段改成「锁死整条主干」。
        """
        subset = resolve_template_subset(
            read_json(BOARD_CONFIG), "custom",
            workflow_nodes=["dev.code", "ops.archive"],
        )
        self.assertEqual(["dev.code", "ops.archive"], subset)

    def test_标准模板仍在第一位(self):
        options = configured_template_options(read_json(BOARD_CONFIG))
        self.assertEqual(options[0]["id"], "standard")
        self.assertEqual(options[0]["templateType"], "classical")
        self.assertEqual(tuple(options[0]["nodes"]), EXPECTED_REQUIRED)
        self.assertEqual(options[0]["optionalNodes"], [])

    def test_标准预览与自选测试目录分离(self):
        base = read_json(BOARD_CONFIG)
        templates = configured_workflow_templates(base)
        standard = _closure_payload(base, None, auto_include=True, template=templates["standard"])
        self.assertEqual(tuple(standard["nodes"]), EXPECTED_REQUIRED)
        self.assertEqual(standard["transitions"]["code_done"], ["cicd_in_progress"])
        self.assertFalse(any(cp.startswith("test_") for cp in standard["transitions"]))
        self.assertEqual(tuple(n["id"] for n in _node_catalog(base) if n["testStage"]), TEST_NODES)
        for node_id in TEST_NODES:
            with self.subTest(node_id=node_id):
                with self.assertRaises(WorkflowCompileError):
                    _closure_payload(base, [node_id], auto_include=False, template=templates["standard"])
                preview = _closure_payload(base, [node_id], auto_include=False, template=templates["custom-v1"])
                self.assertEqual(preview["nodes"], [*EXPECTED_REQUIRED[:-2], node_id, *EXPECTED_REQUIRED[-2:]])
                effective = load_record_effective_board_config(
                    record={"workflowTemplate": "custom-v1", "workflowNodes": [node_id]})
                self.assertEqual(preview["transitions"], effective["workflow"]["checkpoints"]["transitions"])


class CustomCardTests(unittest.TestCase):
    """「自定义」卡（``custom-v1``）：独立 id，必选集照搬源项目。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name).resolve() / "demo"
        self.project.mkdir()
        init_workspace(self.project)
        self.addCleanup(self.tmp.cleanup)

    def _records(self):
        with open(self.project / ".autobizdevops" / "state.json", "r", encoding="utf-8") as handle:
            return json.load(handle)["features"]

    def test_注册表里有这张卡(self):
        options = configured_template_options(read_json(BOARD_CONFIG))
        by_id = {option["id"]: option for option in options}
        self.assertIn("custom-v1", by_id)
        card = by_id["custom-v1"]
        self.assertEqual(card["templateType"], "custom")
        self.assertEqual(card["label"], "自选测试环节")
        self.assertEqual(tuple(card["requiredNodes"]), EXPECTED_REQUIRED)
        # **Test 节点不在必选之列** —— 勾不勾由人定。
        for node_id in TEST_NODES:
            self.assertNotIn(node_id, card["requiredNodes"])

    def test_默认创建只带必选节点(self):
        create_feature(self.project, "demo-custom", workflow_template="custom-v1")
        record = self._records()["demo-custom"]
        self.assertEqual(record["workflowTemplate"], "custom-v1")
        self.assertEqual(tuple(record["workflowNodes"]), EXPECTED_REQUIRED)

    def test_标准模板拒绝添加测试节点(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            create_feature(self.project, "invalid", workflow_nodes=["test.review"])
        self.assertNotIn("invalid", self._records())

    def test_勾选可选节点后写进流程(self):
        create_feature(
            self.project, "demo-custom-pick", workflow_template="custom-v1",
            workflow_nodes=["test.e2e", "test.review"],
        )
        record = self._records()["demo-custom-pick"]
        self.assertEqual(
            set(record["workflowNodes"]),
            set(EXPECTED_REQUIRED) | {"test.e2e", "test.review"},
        )

    def test_旧custom仍是feature_fix口径(self):
        """新卡不占用旧 ``custom`` id —— 旧模板的必选集只有两个节点。"""
        subset = resolve_template_subset(
            read_json(BOARD_CONFIG), "custom",
            workflow_nodes=["dev.code", "ops.archive"],
        )
        self.assertEqual(["dev.code", "ops.archive"], subset)


class WorkflowScopeTests(unittest.TestCase):
    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)

    def _selection(self, workflow_nodes):
        record = {"feature": "F", "workflowProfile": "standard",
                  "workflowTemplate": "custom" if workflow_nodes else "standard"}
        if workflow_nodes is not None:
            record["workflowNodes"] = list(workflow_nodes)
        self.p.write_state(record)
        return testselection.read(self.p.feature_dir)

    def test_未进流程的节点算跳过并豁免门禁(self):
        selection = self._selection([
            "biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
            "test.prepare", "dev.test", "ops.cicd", "ops.archive",
        ])
        for node_id in OPTIONAL_TEST_NODES:
            self.assertEqual(testselection.node_state(selection, node_id), "skipped")
            self.assertIn(u"本轮流程未包含", testselection.node_skip_reason(selection, node_id))
        # 端到端节点负责的证据类别被豁免 —— 门禁不会点名要没人产出的证据。
        self.assertTrue(testselection.allows_skip(selection, "e2eTest"))
        self.assertTrue(testselection.allows_skip(selection, "browserTest"))
        self.assertTrue(testselection.allows_skip(selection, "abCompare"))
        self.assertEqual(selection["problem"], "")

    def test_进流程的节点照旧启用(self):
        """勾了的节点 = 人决定要做 —— 不被预设的自动判定盖掉。"""
        selection = self._selection([
            "biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
            "test.prepare", "test.e2e", "dev.test", "ops.cicd", "ops.archive",
        ])
        self.assertEqual(testselection.node_state(selection, "test.e2e"), "enabled")
        self.assertEqual(testselection.node_state(selection, "test.review"), "skipped")
        self.assertFalse(testselection.allows_skip(selection, "e2eTest"))

    def test_标准流程没有测试节点(self):
        selection = self._selection(None)
        self.assertTrue(selection["workflowFixed"])
        self.assertEqual(selection["required"], [])
        for item in testselection.NODE_REGISTRY:
            reason = testselection.node_skip_reason(selection, item["id"])
            self.assertEqual(reason, testselection.ABSENT_NODE_REASON)

    def test_用户自己写的跳过原因不被覆盖(self):
        self.p.write_state({
            "feature": "F", "workflowProfile": "standard",
            "workflowTemplate": "custom",
            "workflowNodes": ["biz.prd", "dev.specs", "dev.design", "dev.plan",
                              "dev.code", "test.prepare", "dev.test",
                              "ops.cicd", "ops.archive"],
        })
        self.p.write_feature("review/test-context.json", {
            "testNodes": {"test.review": {"state": "skipped", "reason": "纯文档改动"}},
        })
        selection = testselection.read(self.p.feature_dir)
        self.assertEqual(
            testselection.node_skip_reason(selection, "test.review"), u"纯文档改动")


class ReportRowTests(unittest.TestCase):
    """报告 0.7「Test 节点执行情况」：没进流程的节点按「跳过」呈现。"""

    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)

    def test_未进流程的节点在报告里是跳过(self):
        from board_core.review import testnodes
        self.p.write_state({
            "feature": "F", "workflowProfile": "standard",
            "workflowTemplate": "custom",
            "workflowNodes": ["biz.prd", "dev.specs", "dev.design", "dev.plan",
                              "dev.code", "test.prepare", "dev.test",
                              "ops.cicd", "ops.archive"],
        })
        rows = dict((row["id"], row) for row in testnodes.node_rows(self.p.feature_dir))
        self.assertEqual(rows["test.e2e"]["decision"], u"跳过")
        self.assertIn(u"本轮流程未包含", rows["test.e2e"]["skipReason"])
        self.assertEqual(rows["test.e2e"]["execution"]["state"], "skipped")


class PrepareGapTests(unittest.TestCase):
    def setUp(self):
        self.p = _Project()
        self.addCleanup(self.p.cleanup)
        from hooks import prepare_test
        self.prepare_test = prepare_test

    def _gaps(self, workflow_nodes):
        record = {"feature": "F", "workflowProfile": "standard"}
        if workflow_nodes is None:
            record["workflowTemplate"] = "standard"
        else:
            record["workflowTemplate"] = "custom"
            record["workflowNodes"] = list(workflow_nodes)
        self.p.write_state(record)
        selection = testselection.read(self.p.feature_dir)
        return self.prepare_test.collect_gaps(
            {}, {}, {}, [],
            selection=selection,
            feature_dir=self.p.feature_dir,
        )

    def test_自定义流程不再追问节点选择(self):
        gaps = self._gaps([
            "biz.prd", "dev.specs", "dev.design", "dev.plan", "dev.code",
            "test.prepare", "dev.test", "ops.cicd", "ops.archive",
        ])
        gap_ids = [gap.get("id") for gap in gaps]
        self.assertNotIn("test-nodes", gap_ids)

    def test_标准流程不询问测试节点(self):
        gaps = self._gaps(None)
        gap_ids = [gap.get("id") for gap in gaps]
        self.assertNotIn("test-nodes", gap_ids)


if __name__ == "__main__":
    unittest.main()
