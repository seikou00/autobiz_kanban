# -*- coding: utf-8 -*-
"""Test 阶段拆分独立节点（testselection / 配置 / 预跳过 / 门禁）回归。"""

import importlib.util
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

from board_core import summary as summary_contract  # noqa: E402
from board_core.review import node_scope, preflight, testdepth, testselection  # noqa: E402
from board_core.workflow import (  # noqa: E402
    skippable_node_ids,
    validate_enable_request,
    validate_skip_request,
)
from board_core.workflow_compiler import compile_board_config, read_json  # noqa: E402
from hooks.update_checkpoint import prepare_enable_update, prepare_skip_update  # noqa: E402


class _Feature(object):
    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "F")

    def write(self, rel, payload):
        path = os.path.join(self.feature_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class TestSelectionTests(unittest.TestCase):
    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)

    def test_presets_match_legacy_testdepth(self):
        """预设展开仍与旧 testdepth 逐条等价。

        **豁免分两层**：
        - ``presetWaivedClasses`` —— 档位语义，与旧 testdepth 逐条等价；
        - ``waivedClasses`` —— 在档位之上叠加「**被显式确认**的节点跳过」。

        预设自动判定「不适用」的跳过**不算**显式确认 → 不放宽门禁
        （否则开了浏览器端到端却不校验 pageStep 这类检查会被整体绕开）。
        """
        classes = list(testdepth.CLASS_LABELS)
        for level in ("light", "standard", "deep"):
            self.f.write("review/test-context.json", {"depth": level})
            selection = testselection.read(self.f.feature_dir)
            depth = testdepth.read(self.f.feature_dir)
            self.assertEqual(
                sorted(selection.get("presetWaivedClasses") or []),
                sorted(testdepth.describe(level).get("skippableClasses") or []),
                "%s/preset" % level,
            )
            for name in classes:
                self.assertEqual(
                    testselection.allows_skip(selection, name),
                    testdepth.allows_skip(depth, name),
                    "%s/%s" % (level, name),
                )
            self.assertEqual(
                [item["path"] for item in testselection.extra_evidence(selection)],
                [item["path"] for item in testdepth.extra_evidence(depth)],
            )
            self.assertEqual(selection["problem"], "")

    def test_deep_options_required(self):
        self.f.write("review/test-context.json", {"depth": "deep"})
        selection = testselection.read(self.f.feature_dir)
        self.assertEqual(testselection.option(selection, "test.runtime", "ab"), "required")
        self.assertEqual(
            testselection.option(selection, "dev.test", "extraEvidence"),
            ["changed-line-coverage", "test-effectiveness"],
        )

    def test_custom_selection_overrides_depth_and_conflicts(self):
        self.f.write("review/test-context.json", {
            "depth": "standard",
            "testNodes": {
                "test.e2e": {"state": "skipped", "reason": "纯文档"},
                "options": {
                    "test.runtime": {"ab": "skipped"},
                    "dev.test": {"extraEvidence": ["test-effectiveness"]},
                },
            },
        })
        selection = testselection.read(self.f.feature_dir)
        self.assertIn("冲突", selection["problem"])
        self.assertIn("abReason", selection["problem"])

    def test_unknown_inputs_reported(self):
        self.f.write("review/test-context.json", {
            "testNodes": {"test.bad": "enabled", "test.e2e": "weird",
                          "options": {"test.runtime": {"ab": "xx"}}},
        })
        selection = testselection.read(self.f.feature_dir)
        self.assertTrue(any("test.bad" in p for p in selection["problems"]))
        self.assertTrue(any("weird" in p for p in selection["problems"]))
        self.assertTrue(any("test.runtime.ab" in p for p in selection["problems"]))

    def test_review_node_optional_skip_requires_reason(self):
        self.f.write("review/test-context.json", {"depth": "standard"})
        selection = testselection.read(self.f.feature_dir)
        self.assertEqual(testselection.node_state(selection, "test.review"), "enabled")
        self.assertNotIn("test.review", selection["required"])
        self.f.write("review/test-context.json", {
            "testNodes": {"test.review": "skipped"},
        })
        selection = testselection.read(self.f.feature_dir)
        self.assertIn("跳过 test.review 需写明原因", selection["problem"])
        self.f.write("review/test-context.json", {
            "testNodes": {"test.review": {"state": "skipped", "reason": "纯文档改动"}},
        })
        selection = testselection.read(self.f.feature_dir)
        self.assertEqual(selection["problem"], "")
        self.assertEqual(testselection.node_state(selection, "test.review"), "skipped")

    def test_stamp_keeps_testnodes_and_depth(self):
        self.f.write("review/test-context.json", {"depth": "light"})
        scope = {}
        selection = testselection.stamp(scope, self.f.feature_dir)
        self.assertEqual(scope["depth"]["level"], "light")
        self.assertEqual(scope["testNodes"]["preset"], "light")
        self.assertEqual(scope["testNodes"]["source"], "context")
        self.assertEqual(selection["preset"], "light")


class WorkflowConfigTests(unittest.TestCase):
    def test_test_nodes_and_transitions(self):
        config = read_json(ROOT / "board_core" / "board_config.json")
        effective = compile_board_config(config, repo_root=ROOT)
        workflow = effective["workflow"]
        test_nodes = [n for n in workflow["nodes"] if n.get("group") == "Test"]
        # **节点链顺序** —— 准备 → 端到端 → 检视 → 定向测试 → 验收收口。
        self.assertEqual(
            [n["id"] for n in test_nodes],
            ["test.prepare", "test.e2e", "test.review", "test.runtime", "dev.test"],
        )
        review = [n for n in test_nodes if n["id"] == "test.review"][0]
        self.assertEqual(review["skill"], "autodev-test-review")
        self.assertEqual(review["checkpoints"],
                         ["test_review_in_progress", "test_review_done"])
        self.assertTrue(review.get("summary") is False)
        # **只有准备与验收收口不可跳过** —— 定向测试改成可跳过。
        self.assertEqual(workflow["skipPolicy"]["lockedNodes"],
                         ["test.prepare", "dev.test"])
        trans = workflow["checkpoints"]["transitions"]
        # 编码完成直接进入测试准备：code_done → 测试准备。
        self.assertEqual(trans["code_done"], ["test_in_progress"])
        self.assertEqual(trans["test_in_progress"], ["test_prepare_done"])
        # **准备跑完直接进入端到端验证**（服务在准备节点已经起好）。
        self.assertEqual(trans["test_prepare_done"], ["test_e2e_in_progress"])
        self.assertEqual(trans["test_e2e_done"], ["test_review_in_progress"])
        self.assertEqual(trans["test_review_in_progress"], ["test_review_done"])
        # **定向测试在代码检视之后**，跑完进入验收收口。
        self.assertEqual(trans["test_review_done"], ["test_runtime_in_progress"])
        self.assertEqual(trans["test_runtime_done"], ["test_verify_in_progress"])
        self.assertEqual(trans["test_done"], ["cicd_in_progress"])
        self.assertEqual(test_nodes[-1]["validators"],
                         ["test_verification_json", "test_evidence_commands"])

    def test_prepare_owns_compile_and_process_evidence(self):
        """编译输出与服务进程登记归「测试准备」节点。"""
        config = read_json(ROOT / "board_core" / "board_config.json")
        nodes = compile_board_config(config, repo_root=ROOT)["workflow"]["nodes"]
        owners = {}
        for node in nodes:
            for item in (node.get("artifacts") or {}).get("outputs") or []:
                owners.setdefault(item.get("path"), []).append(node.get("id"))
        self.assertIn("test.prepare", owners.get("review/processes.json") or [])
        self.assertIn("test.prepare", owners.get("review/evidence/compile.txt") or [])
        self.assertNotIn("test.runtime", owners.get("review/processes.json") or [])
        self.assertNotIn("test.runtime", owners.get("review/evidence/compile.txt") or [])

    def test_skip_e2e_bridges_transitions(self):
        config = read_json(ROOT / "board_core" / "board_config.json")
        effective = compile_board_config(
            config, repo_root=ROOT, skipped_nodes=["test.e2e"])
        trans = effective["workflow"]["checkpoints"]["transitions"]
        self.assertEqual(trans["test_prepare_done"], ["test_review_in_progress"])
        self.assertEqual(trans["test_review_done"], ["test_runtime_in_progress"])
        self.assertNotIn("test_e2e_in_progress", trans)

    def test_skip_review_bridges_transitions(self):
        config = read_json(ROOT / "board_core" / "board_config.json")
        effective = compile_board_config(
            config, repo_root=ROOT, skipped_nodes=["test.review"])
        trans = effective["workflow"]["checkpoints"]["transitions"]
        self.assertEqual(trans["test_e2e_done"], ["test_runtime_in_progress"])
        self.assertNotIn("test_review_in_progress", trans)
        both = compile_board_config(
            config, repo_root=ROOT,
            skipped_nodes=["test.e2e", "test.review"])["workflow"]["checkpoints"]["transitions"]
        self.assertEqual(both["test_prepare_done"], ["test_runtime_in_progress"])
        self.assertNotIn("test_e2e_done", both)
        self.assertNotIn("test_review_in_progress", both)

    def test_skip_and_enable_validation(self):
        config = read_json(ROOT / "board_core" / "board_config.json")
        nodes = compile_board_config(config, repo_root=ROOT)["workflow"]["nodes"]
        locked = ["test.prepare", "dev.test"]
        self.assertTrue(validate_skip_request(
            nodes, "test_in_progress", ["dev.test"], locked_nodes=locked))
        self.assertEqual(validate_skip_request(
            nodes, "test_in_progress", ["test.e2e"], locked_nodes=locked), [])
        self.assertEqual(validate_skip_request(
            nodes, "test_in_progress", ["test.review"], locked_nodes=locked), [])
        # **定向测试现在可跳过**（它不再是锁定节点）。
        self.assertEqual(validate_skip_request(
            nodes, "test_in_progress", ["test.runtime"], locked_nodes=locked), [])
        self.assertIn("test.e2e", skippable_node_ids(
            nodes, "test_in_progress", locked_nodes=locked))
        self.assertIn("test.review", skippable_node_ids(
            nodes, "test_in_progress", locked_nodes=locked))
        self.assertIn("test.runtime", skippable_node_ids(
            nodes, "test_in_progress", locked_nodes=locked))
        skipped = compile_board_config(
            config, repo_root=ROOT, skipped_nodes=["test.e2e"])["workflow"]["nodes"]
        self.assertEqual(validate_enable_request(
            skipped, "test_in_progress", ["test.e2e"], locked_nodes=locked), [])
        self.assertTrue(validate_enable_request(
            skipped, "test_verify_in_progress", ["test.e2e"], locked_nodes=locked))


class PreflightSelectionTests(unittest.TestCase):
    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)

    def _levels(self, problems):
        return sorted(item["level"] for item in problems)

    def test_light_relaxes_and_custom_e2e_skip_notes(self):
        self.f.write("review/test-scope.json",
                     {"frontend": {"changedFiles": ["a.js"]}})
        self.f.write("review/test-targets.json",
                     {"browser": {"enabled": False}})
        self.f.write("review/test-context.json", {"depth": "light"})
        self.assertEqual(self._levels(preflight.check_targets_scope(self.f.feature_dir)),
                         ["note"])
        self.assertEqual(self._levels(preflight.check_ab_compare(self.f.feature_dir)),
                         ["note"])
        self.f.write("review/test-context.json", {
            "depth": "standard",
            "testNodes": {"test.e2e": {"state": "skipped", "reason": "纯文档"}},
        })
        self.assertEqual(self._levels(preflight.check_targets_scope(self.f.feature_dir)),
                         ["note"])

    def test_standard_and_deep_ab(self):
        self.f.write("review/test-context.json", {"depth": "standard"})
        self.assertEqual(self._levels(preflight.check_ab_compare(self.f.feature_dir)),
                         ["error"])
        self.f.write("review/test-context.json", {"depth": "deep"})
        self.assertIn("error", self._levels(preflight.check_ab_compare(self.f.feature_dir)))
        self.f.write("review/evidence/skipped-tests.json",
                     {"blockedClasses": {"abCompare": {"reason": "没时间"}}})
        self.assertEqual(self._levels(preflight.check_ab_compare(self.f.feature_dir)),
                         ["error"])

    def test_check_test_selection_reports_conflict(self):
        self.f.write("review/test-context.json", {
            "depth": "standard",
            "testNodes": {
                "options": {
                    "test.runtime": {"ab": "skipped", "abReason": "x"},
                    "dev.test": {"extraEvidence": ["test-effectiveness"]},
                },
            },
        })
        problems = preflight.check_test_selection(self.f.feature_dir)
        self.assertIn("error", self._levels(problems))


class DirectNodeSelectionGapTests(unittest.TestCase):
    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)
        spec = importlib.util.spec_from_file_location(
            "prepare_test_gap", str(ROOT / "hooks" / "prepare_test.py"))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_gap_asks_nodes_directly_not_depth_presets(self):
        self.f.write("review/test-scope.json", {"frontend": {"changedFiles": ["a.vue"]}})
        selection = testselection.read(self.f.feature_dir)
        gaps = self.module.collect_gaps(
            {}, {}, {}, [], {}, selection=selection,
            include_e2e=True, feature_dir=self.f.feature_dir)
        node_gaps = [item for item in gaps if item.get("id") == "test-nodes"]
        self.assertEqual(len(node_gaps), 1)
        self.assertFalse([item for item in gaps if item.get("id") == "test-depth"])
        gap = node_gaps[0]
        self.assertTrue(gap.get("blocking"))
        self.assertTrue(gap.get("customOption"))
        options = gap.get("options") or []
        self.assertGreaterEqual(len(options), 2)
        self.assertTrue(all(option.get("testNodes") for option in options))
        labels = [item.get("label") or "" for item in options]
        self.assertFalse(any("轻量" in label or "标准" in label or "深度" in label
                             for label in labels))
        nodes = {item["id"]: item for item in (gap.get("nodes") or [])}
        self.assertEqual(set(nodes), set(testselection.NODE_ORDER))
        self.assertTrue(nodes["dev.test"]["required"])
        self.assertFalse(nodes["test.e2e"]["required"])
        self.assertFalse(nodes["test.review"]["required"])
        self.assertTrue(all("test.review" in option["testNodes"] for option in options))

    def test_explicit_test_nodes_removes_gap(self):
        self.f.write("review/test-context.json", {
            "testNodes": {"test.e2e": {"state": "skipped", "reason": "纯接口"}},
        })
        selection = testselection.read(self.f.feature_dir)
        gaps = self.module.collect_gaps(
            {}, {}, {}, [], {}, selection=selection,
            include_e2e=True, feature_dir=self.f.feature_dir)
        self.assertFalse([item for item in gaps if item.get("id") in ("test-nodes", "test-depth")])

    def test_direct_options_expose_ab_and_extra_evidence_choices(self):
        self.f.write("review/test-scope.json", {"frontend": {"changedFiles": ["a.vue"]}})
        selection = testselection.read(self.f.feature_dir)
        gaps = self.module.collect_gaps(
            {}, {}, {}, [], {}, selection=selection,
            include_e2e=True, feature_dir=self.f.feature_dir)
        gap = [item for item in gaps if item.get("id") == "test-nodes"][0]
        by_id = {item.get("id"): item for item in (gap.get("options") or [])}
        self.assertIn("skip-ab", by_id)
        self.assertIn("extra-coverage", by_id)
        self.assertIn("extra-effectiveness", by_id)

        for option_id, item in by_id.items():
            resolved = testselection.resolve(
                context={"testNodes": json.loads(json.dumps(item["testNodes"]))},
                feature_dir=self.f.feature_dir)
            self.assertEqual(resolved.get("problem"), "", option_id)
            self.assertTrue(resolved.get("enabled"), option_id)

        skip_ab = by_id["skip-ab"]["testNodes"]["options"]["test.runtime"]
        self.assertEqual(skip_ab.get("ab"), "skipped")
        self.assertTrue(skip_ab.get("abReason"))
        self.assertEqual(
            by_id["extra-coverage"]["testNodes"]["options"]["dev.test"]["extraEvidence"],
            ["changed-line-coverage"])
        effectiveness = by_id["extra-effectiveness"]["testNodes"]["options"]
        self.assertEqual(effectiveness["test.runtime"].get("ab"), "required")
        self.assertEqual(effectiveness["dev.test"].get("extraEvidence"),
                         ["test-effectiveness"])

    def test_explicit_ab_required_option_is_accepted(self):
        selection = testselection.resolve(
            context={"testNodes": {"options": {
                "test.runtime": {"ab": "required"},
                "dev.test": {"extraEvidence": ["test-effectiveness"]},
            }}},
            feature_dir=self.f.feature_dir)
        self.assertEqual(selection.get("problem"), "")
        self.assertEqual(testselection.option(selection, "test.runtime", "ab"), "required")
        self.assertTrue(testselection.ab_required(selection))


class TestNodeCompletionGuidanceTests(unittest.TestCase):
    def test_no_test_human_gate_and_skills_follow_continuation_guide(self):
        hooks = read_json(ROOT / "hooks" / "hooks.json")
        serialized = json.dumps(hooks, ensure_ascii=False)
        self.assertNotIn("human_gate_test_done", serialized)
        self.assertFalse((ROOT / "hooks" / "human_gate_test_done.py").exists())
        self.assertIn("human_gate_design_done", serialized)
        for skill in ("autodev-test-prepare",
                      "autodev-test-runtime", "autodev-test-e2e",
                      "autodev-test-review", "autodev-test-verify"):
            text = (ROOT / "skills" / "autodev" / skill / "SKILL.md").read_text(
                encoding="utf-8")
            self.assertIn("ui-continuation-guide.md", text, skill)
            self.assertNotIn("Human Gate", text, skill)
        total = (ROOT / "skills" / "autodev" / "autodev-test" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertIn("ui-continuation-guide.md", total)
        self.assertNotIn("Human Gate", total)

    def test_board_config_prompts_do_not_ask_depth_presets(self):
        text = (ROOT / "board_core" / "board_config.json").read_text(encoding="utf-8")
        self.assertNotIn("轻量 / 标准 / 深度", text)
        self.assertNotIn("默认标准", text)
        self.assertIn("autodev-test-prepare", text)


class ReviewNodeGatingTests(unittest.TestCase):
    def setUp(self):
        self.board = summary_contract.load_board(
            str(ROOT / "board_core" / "board_config.json"))
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)

    def test_review_required_only_after_entering_review_node(self):
        # **代码检视在端到端之后、定向测试之前** —— 进入检视节点之前不要求检视结果。
        for checkpoint in ("code_done",
                           "test_in_progress", "test_prepare_done",
                           "test_e2e_in_progress", "test_e2e_done"):
            self.assertFalse(summary_contract.review_required(
                self.board, checkpoint, self.f.feature_dir), checkpoint)
        for checkpoint in ("test_review_in_progress", "test_review_done",
                           "test_runtime_in_progress", "test_runtime_done",
                           "test_verify_in_progress", "test_done"):
            self.assertTrue(summary_contract.review_required(
                self.board, checkpoint, self.f.feature_dir), checkpoint)

    def test_review_skipped_in_selection_or_runtime_is_exempt(self):
        self.f.write("review/test-context.json", {
            "testNodes": {"test.review": {"state": "skipped", "reason": "纯文档"}},
        })
        self.assertFalse(summary_contract.review_required(
            self.board, "test_verify_in_progress", self.f.feature_dir))
        self.f.write("review/test-context.json", {"depth": "standard"})
        self.assertTrue(summary_contract.review_required(
            self.board, "test_verify_in_progress", self.f.feature_dir))
        record = {"workflowSkippedNodes": ["test.review"]}
        self.assertFalse(summary_contract.review_required(
            self.board, "test_verify_in_progress", self.f.feature_dir, record))

    def test_delivery_required_waits_for_review_result(self):
        self.assertFalse(summary_contract.delivery_required(
            self.board, "test_review_in_progress", self.f.feature_dir))
        self.assertFalse(summary_contract.delivery_required(
            self.board, "test_done", self.f.feature_dir))
        self.f.write("review/review.json", {"results": []})
        self.assertTrue(summary_contract.delivery_required(
            self.board, "test_review_done", self.f.feature_dir))
        self.assertTrue(summary_contract.delivery_required(
            self.board, "test_done", self.f.feature_dir))


class SkipStateTests(unittest.TestCase):
    def _workspace(self, checkpoint="test_in_progress"):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(str(root), ignore_errors=True))
        ws = root / "proj"
        (ws / ".autobizdevops" / "features" / "F" / "review").mkdir(parents=True)
        state = {
            "schemaVersion": "autobizdevops.state.v3",
            "features": {"F": {
                "feature": "F", "checkpoint": checkpoint, "stage": "",
                "workflowProfile": "standard", "workflowTemplate": "standard",
                "workflowDecisions": {},
            }},
        }
        (ws / ".autobizdevops" / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return ws

    def test_skip_future_e2e_and_enable(self):
        ws = self._workspace()
        result = prepare_skip_update(
            workspace=ws, feature="F", skip_nodes=["test.e2e"])
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.records["F"]["workflowSkippedNodes"], ["test.e2e"])
        self.assertEqual(result.records["F"]["checkpoint"], "test_in_progress")
        from board_core.state_store import write_state_records_preserving_raw
        write_state_records_preserving_raw(
            ws, result.records, raw_records=result.raw_records)
        enable = prepare_enable_update(
            workspace=ws, feature="F", enable_nodes=["test.e2e"])
        self.assertTrue(enable.ok, enable.errors)
        self.assertEqual(enable.records["F"].get("workflowSkippedNodes", []), [])

    def test_skip_locked_rejected(self):
        ws = self._workspace()
        result = prepare_skip_update(
            workspace=ws, feature="F", skip_nodes=["dev.test"])
        self.assertFalse(result.ok)

    def test_skip_reason_is_recorded_and_cleared_on_enable(self):
        ws = self._workspace()
        result = prepare_skip_update(
            workspace=ws, feature="F", skip_nodes=["test.review"],
            skip_reasons={"test.review": "纯文档改动"})
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.records["F"].get("workflowSkipReasons"),
                         {"test.review": "纯文档改动"})
        from board_core.state_store import write_state_records_preserving_raw
        write_state_records_preserving_raw(
            ws, result.records, raw_records=result.raw_records)
        enable = prepare_enable_update(
            workspace=ws, feature="F", enable_nodes=["test.review"])
        self.assertTrue(enable.ok, enable.errors)
        self.assertFalse(enable.records["F"].get("workflowSkipReasons"))


class NodeWaiverTests(unittest.TestCase):
    """节点被跳过 → 该节点负责的证据类别一并豁免（gate 与 preflight 同源）。"""

    def setUp(self):
        self.f = _Feature()
        self.addCleanup(self.f.cleanup)

    def test_skipped_e2e_node_waives_e2e_evidence(self):
        self.f.write("review/test-context.json", {
            "depth": "standard",
            "testNodes": {"test.e2e": {"state": "skipped", "reason": "纯接口改动"}},
        })
        selection = testselection.read(self.f.feature_dir)
        self.assertTrue(testselection.allows_skip(selection, "e2eTest"))
        self.assertTrue(testselection.allows_skip(selection, "browserTest"))

    def test_runtime_skip_also_waives_and_keeps_reason(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(str(root), ignore_errors=True))
        project = root / "proj"
        feature_dir = project / ".autobizdevops" / "features" / "F"
        (feature_dir / "review").mkdir(parents=True)
        state = {
            "schemaVersion": "autobizdevops.state.v3",
            "features": {"F": {
                "feature": "F", "checkpoint": "test_in_progress", "stage": "",
                "workflowProfile": "standard", "workflowTemplate": "standard",
                "workflowDecisions": {},
                "workflowSkippedNodes": ["test.e2e"],
                "workflowSkipReasons": {"test.e2e": "本次无页面改动"},
            }},
        }
        (project / ".autobizdevops" / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        selection = testselection.read(str(feature_dir))
        self.assertTrue(testselection.allows_skip(selection, "e2eTest"))
        self.assertTrue(testselection.is_node_skipped(
            str(feature_dir), "test.e2e"))
        self.assertEqual(testselection.node_skip_reason_of(
            str(feature_dir), "test.e2e"), "本次无页面改动")


if __name__ == "__main__":
    unittest.main()
