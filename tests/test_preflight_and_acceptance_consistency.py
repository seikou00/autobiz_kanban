# -*- coding: utf-8 -*-
"""**门禁口径一致性单测** —— 人工补写、用例上限、分册清单、验收结论。

**这个文件为什么存在**：这几处判定以前互相打架或与人工口径矛盾，
现场被连拦多轮（人工补写「通过」被判错、10 条上限把「未执行」也算进去、
B 批用例被算成「没覆盖」）。判定分支必须单独钉住。

**跑法**::

    python -m unittest tests.test_preflight_and_acceptance_consistency -v

不依赖网络、不依赖真实项目目录、不往仓库里写文件（临时目录用 ``tempfile``）。
"""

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

from board_core.review import evcheck  # noqa: E402
from board_core.review import preflight  # noqa: E402


def _write_json(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False))


class _FeatureCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.feature_dir = os.path.join(self.root, ".autobizdevops", "features", "F")
        os.makedirs(os.path.join(self.feature_dir, "review"))

    def review(self, *parts):
        return os.path.join(self.feature_dir, "review", *parts)

    def write(self, name, payload):
        _write_json(self.review(name), payload)

    def enable_browser(self):
        """端到端相关的检查都要求「浏览器端到端是开的」。"""
        self.write("test-targets.json", {
            "backend": {"path": os.path.join(self.root, "backend"),
                        "baseUrl": "http://localhost:8080"},
            "browser": {"enabled": True},
        })


class AffectedPagesAliasTests(_FeatureCase):
    """``affectedPages`` 的键名别名 —— 人工常写 ``name`` / ``menuPath``。"""

    def test_name_and_menupath_are_accepted_as_aliases(self):
        self.enable_browser()
        self.write("impact-analysis.json", {
            "frontend": {"affectedPages": [
                {"name": "支行分析报告", "menuPath": "支行推动与赋能 > 支行分析报告",
                 "source": "agent"},
            ]},
        })
        problems = preflight.check_impact_analysis(self.feature_dir)
        messages = " ".join(item.get("message") or "" for item in problems)
        self.assertNotIn("没写 page", messages)
        self.assertNotIn("没写 menu", messages)

    def test_missing_page_is_still_reported(self):
        self.enable_browser()
        self.write("impact-analysis.json", {
            "frontend": {"affectedPages": [{"menu": "菜单", "source": "agent"}]},
        })
        problems = preflight.check_impact_analysis(self.feature_dir)
        messages = " ".join(item.get("message") or "" for item in problems)
        self.assertIn("没写 page", messages)


class BrowserCaseLimitTests(_FeatureCase):
    """回放上限只数「本轮真要跑」的用例。"""

    def _cases(self, count, not_executed=0):
        cases = []
        for index in range(count):
            cases.append({"id": "C%d" % index, "name": "用例%d" % index,
                          "menu": "菜单", "page": "/p",
                          "criteria": ["AC-1"], "assertion": "真实文本",
                          "status": "通过"})
        for index in range(not_executed):
            cases.append({"id": "N%d" % index, "name": "未执行%d" % index,
                          "menu": "菜单", "page": "/p",
                          "assertion": "真实文本", "status": "未执行"})
        return {"cases": cases}

    def test_not_executed_cases_do_not_count_towards_ten(self):
        self.enable_browser()
        self.write("browser-cases.json", self._cases(10, not_executed=3))
        self.write("impact-analysis.json", {"frontend": {"affectedPages": []}})
        problems = preflight.check_browser_cases(self.feature_dir)
        messages = " ".join(item.get("message") or "" for item in problems)
        self.assertNotIn("超过宿主回放上限", messages)

    def test_executable_cases_over_ten_are_still_reported(self):
        self.enable_browser()
        self.write("browser-cases.json", self._cases(11))
        self.write("impact-analysis.json", {"frontend": {"affectedPages": []}})
        problems = preflight.check_browser_cases(self.feature_dir)
        messages = " ".join(item.get("message") or "" for item in problems)
        self.assertIn("超过宿主回放上限", messages)

    def test_batch_b_criteria_count_as_covered(self):
        self.enable_browser()
        self.write("browser-cases.json", self._cases(1))
        self.write("browser-cases.batchB.json", {"cases": [
            {"id": "B1", "name": "B批用例", "criteria": ["FR-2"],
             "assertion": "真实文本", "status": "未执行"},
        ]})
        self.write("impact-analysis.json", {"frontend": {"affectedPages": []}})
        problems = preflight.check_browser_cases(self.feature_dir)
        messages = " ".join(item.get("message") or "" for item in problems)
        self.assertNotIn("FR-2", messages)


class HumanAcceptanceVerdictTests(_FeatureCase):
    """人工补写「通过」不再被判错（但机器结论照样并列显示）。"""

    def test_human_pass_is_not_reported_as_error(self):
        # **人工补写写在 ``review/delivery.json``** —— 自检的一致性核对
        # 认的是补写通道（delivery.json），不是证据文件。
        with io.open(os.path.join(self.feature_dir, "PRD.md"), "w",
                     encoding="utf-8") as handle:
            handle.write(u"# 需求\n\n## 验收标准\n\n- AC-1 支行分析报告输出正确\n")
        self.write("delivery.json", {
            "acceptance": [{"id": "AC-1", "status": "通过"}],
        })
        self.write("evidence/acceptance.json", [
            {"id": "AC-1", "status": "通过", "machineVerdict": "未通过"},
        ])
        problems = evcheck.check_acceptance_verdicts(self.feature_dir)
        errors = [item for item in problems
                  if item.get("level") == evcheck.ERROR]
        notes = [item for item in problems
                 if item.get("level") == evcheck.NOTE]
        self.assertEqual(errors, [])
        self.assertTrue(any("人工补写" in (item.get("message") or "")
                            for item in notes))


if __name__ == "__main__":
    unittest.main()
