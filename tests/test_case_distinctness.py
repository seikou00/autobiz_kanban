# -*- coding: utf-8 -*-
"""**逐用例差异化门禁** —— 「多条用例共用同一段脚本 / 同一组页面入参」的防复发单测。

**来源**：2026-12-24 那一轮 e2e 的现场结论（见
``D:\\workspace\\auto\\20261210\\模型解释.md``）：

    8 条客群用例 → 同一张截图 → 8 条全部记「通过」

根因不在数据、也不在环境，在执行侧把入参写死了：

- 脚本里的 ``openPage(indicator, tabName)`` 只收两个参数，支行与对比范围
  写成了**全局常量**「深圳罗湖支行」；
- 探索阶段已经抓到过不同结果（愉康支行「不及预期」、科苑支行「不均衡」），
  但那些结果只写进了探索笔记，**没有进入执行入参**；
- 断言写成四选一的宽正则 → 任何一屏都能命中。

「一图多用」按路径与 sha256 判重**两道都放行**（8 张图路径不同、
字节只差几百字节），所以新加了这道**更上游**的门禁：

1. **清单层**（收工门禁）：页面 + 筛选入参 + 改动点相同，期望却不同；
2. **脚本层**（注册时 + 收工门禁）：脚本体一模一样 / 断言同一批文本。

**跑法**::

    py -3 -m unittest tests.test_case_distinctness -v

不依赖网络、不依赖真实项目目录、不往仓库里写文件（临时目录用 ``tempfile``）。
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import casediff  # noqa: E402
from board_core.review import preflight  # noqa: E402


def _load_hook(module_name):
    path = os.path.join(PLUGIN_ROOT, "hooks", module_name + ".py")
    spec = importlib.util.spec_from_file_location(module_name + "_under_test",
                                                  path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_text(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def _write_json(path, payload):
    _write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _case(name, expected, actions=None, focus=u"话术区", **extra):
    payload = {
        "id": name,
        "name": name,
        "menu": "支行推动与赋能 > 支行分析报告",
        "page": "/CLDD/BranchIndexAna",
        "actions": actions if actions is not None else [
            "指标类型=客群", "分行=深圳罗湖支行", "点查询"],
        "expected": expected,
        "assertion": u"话术整句",
        "focus": focus,
        "data": "D1",
        "status": u"通过",
    }
    payload.update(extra)
    return payload


class _FeatureCase(unittest.TestCase):
    """在临时目录里造一个 feature 目录。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="autodev-casediff-")
        self.feature = "F-1"
        self.feature_dir = os.path.join(self.root, ".autobizdevops", "features",
                                        self.feature)
        os.makedirs(os.path.join(self.feature_dir, "review", "evidence"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def review(self, *parts):
        return os.path.join(self.feature_dir, "review", *parts)

    def write_cases(self, cases):
        _write_json(self.review("browser-cases.json"), {"cases": cases})

    def write_targets(self, browser=True):
        _write_json(self.review("test-targets.json"),
                    {"browser": {"enabled": browser}})

    def write_mode(self, **payload):
        base = {"mode": "script", "recordingTools": True,
                "probe": "调用 inAppBrowser_list_recordings",
                "probeResult": "返回 3 条历史脚本"}
        base.update(payload)
        _write_json(self.review("evidence", "browser-mode.json"), base)

    def write_spec(self, text):
        _write_text(self.review("browser-script.spec.ts"), text)


# ── 纯函数 ────────────────────────────────────────────────────────────


class TestCasediffHelpers(unittest.TestCase):
    def test_action_pairs_keeps_only_assignments(self):
        """没有 ``=`` 的动作（「点查询」）不算取值。"""
        pairs = casediff.action_pairs([u"指标类型=客群",
                                       u"分行=深圳罗湖支行 → 点查询"])
        self.assertEqual(pairs, [(u"指标类型", u"客群"),
                                 (u"分行", u"深圳罗湖支行")])

    def test_action_values_drops_generic_verbs(self):
        """「点查询」不改变画面 → 不进画面标识。"""
        values = casediff.action_values([u"指标类型=客群", u"点查询"])
        self.assertEqual(values, frozenset([u"客群"]))

    def test_iter_run_cases_reads_names_and_bodies(self):
        """``run("名字", async () => {...})`` → 名字 + 回调体。"""
        script = (
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("不及预期")).toBeVisible();\n'
            u'});\n'
        )
        bodies = casediff.iter_run_cases(script)
        self.assertEqual([name for name, _body in bodies],
                         [u"客群-罗湖", u"客群-愉康"])
        self.assertIn(u"较好", bodies[0][1])
        self.assertIn(u"不及预期", bodies[1][1])

    def test_iter_run_cases_ignores_run_inside_string(self):
        """字符串里的 ``run(`` 不算一条用例。"""
        script = u'const note = "await run(\\"假用例\\", async () => {})";\n'
        self.assertEqual(casediff.iter_run_cases(script), [])

    def test_string_literals_ignores_comments(self):
        """注释里的字面量不算断言。"""
        text = u'await expect(page.getByText("整体获客表现较好")).toBeVisible();\n' \
               u'// 备注 "整体获客表现较好"\n'
        self.assertEqual(casediff.string_literals(text),
                         frozenset([u"整体获客表现较好"]))


# ── ① 清单层：同一画面、期望不同 ──────────────────────────────────────


class TestScreenDuplicate(unittest.TestCase):
    def test_same_screen_different_expectation_is_named(self):
        cases = [
            _case(u"C1 客群-罗湖-排名1", u"整体获客表现较好"),
            _case(u"C2 客群-罗湖-排名2", u"整体获客表现一般"),
        ]
        pairs = casediff.screen_duplicate_pairs(cases)
        self.assertEqual(len(pairs), 1)

    def test_same_expectation_is_not_reported(self):
        """期望一样 → 是两条重复用例，交给别的规则，这里不报。"""
        cases = [
            _case(u"C1", u"整体获客表现较好"),
            _case(u"C2", u"整体获客表现较好"),
        ]
        self.assertEqual(casediff.screen_duplicate_pairs(cases), [])

    def test_different_focus_is_not_reported(self):
        """改动点不同 → 画面可能不同（滚到不同区域）→ 不报。"""
        cases = [
            _case(u"C1", u"整体获客表现较好", focus=u"话术区"),
            _case(u"C2", u"整体获客表现一般", focus=u"资金流区"),
        ]
        self.assertEqual(casediff.screen_duplicate_pairs(cases), [])

    def test_different_action_is_not_reported(self):
        """筛选入参不同 → 画面可能不同 → 不报。"""
        cases = [
            _case(u"C1", u"整体获客表现较好",
                  actions=[u"指标类型=客群", u"分行=深圳罗湖支行", u"点查询"]),
            _case(u"C2", u"整体获客表现不及预期",
                  actions=[u"指标类型=客群", u"分行=深圳愉康支行", u"点查询"]),
        ]
        self.assertEqual(casediff.screen_duplicate_pairs(cases), [])

    def test_shared_screen_reason_waives(self):
        """写了 ``sharedScreenReason`` → 放行。"""
        cases = [
            _case(u"C1", u"整体获客表现较好"),
            _case(u"C2", u"整体获客表现一般",
                  sharedScreenReason=u"这两条验的是同一屏里的两个字段"),
        ]
        self.assertEqual(casediff.screen_duplicate_pairs(cases), [])

    def test_interface_only_case_is_skipped(self):
        """纯接口契约用例没有页面画面 → 不参与判定。"""
        cases = [
            _case(u"C1", u"整体获客表现较好"),
            _case(u"C2", u"接口返回 comment 字段非空", dataIndependent=True,
                  dataNote=u"纯接口契约"),
        ]
        self.assertEqual(casediff.screen_duplicate_pairs(cases), [])


# ── ② ③ 脚本层 ───────────────────────────────────────────────────────


class TestScriptDuplicate(unittest.TestCase):
    def _bodies(self):
        script = (
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
        )
        return casediff.iter_run_cases(script)

    def _cases(self):
        return {
            u"客群-罗湖": {"name": u"客群-罗湖", "expected": u"整体获客表现较好"},
            u"客群-愉康": {"name": u"客群-愉康", "expected": u"整体获客表现一般"},
        }

    def test_same_body_is_reported(self):
        groups = casediff.script_duplicate_groups(self._bodies(), self._cases())
        self.assertEqual([item["reason"] for item in groups], ["same-body"])
        self.assertEqual(len(groups[0]["names"]), 2)

    def test_same_assertion_with_different_expectation_is_reported(self):
        """脚本体不同、但断言的是同一批文本，期望不同 → 点名。"""
        script = (
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await page.getByText("整体获客表现较好").count();\n'
            u'});\n'
        )
        groups = casediff.script_duplicate_groups(
            casediff.iter_run_cases(script), self._cases())
        self.assertEqual([item["reason"] for item in groups], ["same-assertion"])

    def test_same_assertion_with_same_expectation_is_not_reported(self):
        """期望也一样 → 是重复用例，交给别的规则，这里不报。"""
        cases = self._cases()
        cases[u"客群-愉康"]["expected"] = u"整体获客表现较好"
        groups = casediff.script_duplicate_groups(self._bodies(), cases)
        self.assertEqual(groups, [])

    def test_different_assertion_is_not_reported(self):
        """每条用例断言自己的那句话 → 不报。"""
        script = (
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("不及预期")).toBeVisible();\n'
            u'});\n'
        )
        groups = casediff.script_duplicate_groups(
            casediff.iter_run_cases(script), self._cases())
        self.assertEqual(groups, [])

    def test_shared_screen_reason_waives_script_side(self):
        cases = self._cases()
        cases[u"客群-愉康"]["sharedScreenReason"] = u"同一屏的两个字段"
        groups = casediff.script_duplicate_groups(self._bodies(), cases)
        self.assertEqual(groups, [])


# ── 收工门禁 ──────────────────────────────────────────────────────────


class TestPreflightDistinctness(_FeatureCase):
    def test_manifest_level_problem_is_reported(self):
        self.write_targets()
        self.write_cases([
            _case(u"C1 客群-罗湖-排名1", u"整体获客表现较好"),
            _case(u"C2 客群-罗湖-排名2", u"整体获客表现一般"),
        ])
        problems = preflight.check_case_distinctness(self.feature_dir)
        self.assertTrue(problems)
        self.assertIn(u"只可能产出同一张画面",
                      u" ".join(problem.get("message", u"") for problem in problems))

    def test_script_level_problem_is_reported(self):
        self.write_targets()
        self.write_mode()
        self.write_cases([
            _case(u"客群-罗湖", u"整体获客表现较好"),
            _case(u"客群-愉康", u"整体获客表现一般",
                  actions=[u"指标类型=客群", u"分行=深圳愉康支行", u"点查询"]),
        ])
        self.write_spec(
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
        )
        problems = preflight.check_case_distinctness(self.feature_dir)
        self.assertTrue(problems)
        self.assertIn(u"内容完全一样",
                      u" ".join(problem.get("message", u"") for problem in problems))

    def test_stepwise_mode_skips_script_side(self):
        """逐步模式的结果来自手动操作，权威副本里的旧脚本不能拿来判。"""
        self.write_targets()
        self.write_mode(mode="stepwise", fallbackType="script-retry-exhausted",
                        fallbackReason="回放上下文无登录态")
        self.write_cases([
            _case(u"客群-罗湖", u"整体获客表现较好"),
            _case(u"客群-愉康", u"整体获客表现一般",
                  actions=[u"指标类型=客群", u"分行=深圳愉康支行", u"点查询"]),
        ])
        self.write_spec(
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
        )
        self.assertEqual(preflight.check_case_distinctness(self.feature_dir), [])


# ── 注册时（save hook）─────────────────────────────────────────────────


class TestSaveHookDistinctness(unittest.TestCase):
    def test_same_body_is_blocked_at_registration(self):
        hook = _load_hook("save_browser_script")
        script = (
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
        )
        planned = [
            {"name": u"客群-罗湖", "expected": u"整体获客表现较好"},
            {"name": u"客群-愉康", "expected": u"整体获客表现一般"},
        ]
        problems = hook._case_distinctness_problems(script, planned)
        self.assertTrue(problems)
        self.assertIn(u"内容完全一样", problems[0])

    def test_distinct_cases_pass(self):
        hook = _load_hook("save_browser_script")
        script = (
            u'await run("客群-罗湖", async () => {\n'
            u'  await expect(page.getByText("整体获客表现较好")).toBeVisible();\n'
            u'});\n'
            u'await run("客群-愉康", async () => {\n'
            u'  await expect(page.getByText("不及预期")).toBeVisible();\n'
            u'});\n'
        )
        planned = [
            {"name": u"客群-罗湖", "expected": u"整体获客表现较好"},
            {"name": u"客群-愉康", "expected": u"整体获客表现不及预期"},
        ]
        self.assertEqual(hook._case_distinctness_problems(script, planned), [])


if __name__ == "__main__":
    unittest.main()
