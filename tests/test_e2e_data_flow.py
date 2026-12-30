# -*- coding: utf-8 -*-
"""**报告 2.2「数据处理逻辑验证」的三格复用** —— 抽取、优先级与门禁分档。

**这个文件为什么存在**：以前 2.2 的三格只认 ``review/evidence/acceptance.json``
里人工写的 ``input`` / ``expected`` / ``actual`` —— E2E 阶段明明造了数据、
跑了接口用例，报告里却整张表都是「未提供」。现在多了一条通道：
``review/evidence/e2e-data.json``（接口 / E2E 用例的入参、断言与实测结果），
**人工写的优先，插件兜底**。

判定分支必须单独钉住：

1. 抽取：别名都认，**只认显式 ``criteria``**；
2. 优先级：``acceptance.json`` > ``e2e-data.json``；
3. 门禁分档：**接口 / E2E 类必填**（缺 → ERROR），**UI 类不强制**；
4. 报告：2.2 如实显示三格与出处，接口类缺格要点名。

**跑法**::

    python -m unittest tests.test_e2e_data_flow -v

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

from board_core.review import acceptance as review_acceptance  # noqa: E402
from board_core.review import delivery  # noqa: E402
from board_core.review import evcheck  # noqa: E402

PRD = """## FR1 人员分页查询

###### 验收标准

- FR1-1 传入页码与页大小能正确分页
"""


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
        os.makedirs(os.path.join(self.feature_dir, "review", "evidence"))
        with io.open(os.path.join(self.feature_dir, "PRD.md"), "w",
                     encoding="utf-8") as handle:
            handle.write(PRD)

    def evidence(self, name):
        return os.path.join(self.feature_dir, "review", "evidence", name)

    def write_evidence(self, name, payload):
        _write_json(self.evidence(name), payload)

    def write_e2e_case(self, criteria=("FR1-1",), status="passed"):
        self.write_evidence("e2e-results.json", {
            "cases": [{"name": "E2E-01 人员分页查询", "status": status,
                       "criteria": list(criteria)}],
        })

    def write_browser_case(self, criteria=("FR1-1",), status="通过"):
        self.write_evidence("browser-cases.json", {
            "cases": [{"id": "C1", "name": "人员列表分页", "criteria": list(criteria),
                       "page": "/staff/list", "expected": "返回第 2 页 10 条",
                       "assertion": "共 23 条", "status": status}],
        })
        self.write_evidence("browser-test.json", {
            "cases": [{"name": "人员列表分页", "status": status, "page": "/staff/list",
                       "shot": "screenshots/01.png"}],
        })

    def write_acceptance(self, items):
        self.write_evidence("acceptance.json", items)

    def problems(self):
        return evcheck.check_data_flow_records(self.feature_dir, "")

    def data_flow_problems(self):
        return [item for item in self.problems()
                if item.get("area") == u"数据处理验证"]


class E2eDataExtractionTest(_FeatureCase):
    """抽取 —— 别名都认，只认显式 criteria。"""

    def test_aliases_are_accepted(self):
        self.write_evidence("e2e-data.json", {
            "cases": [{"name": "E2E-01", "criteria": ["FR1-1"],
                       "request": "pageNo=2", "expect": "返回 10 条",
                       "result": "返回 10 条"}],
        })
        rows = review_acceptance.read_e2e_data(self.feature_dir)
        self.assertEqual(1, len(rows))
        self.assertEqual("pageNo=2", rows[0]["input"])
        self.assertEqual("返回 10 条", rows[0]["expected"])
        self.assertEqual("返回 10 条", rows[0]["actual"])

    def test_only_explicit_criteria_are_linked(self):
        self.write_evidence("e2e-data.json", {
            "cases": [
                {"name": "E2E-01", "criteria": ["FR1-1"], "input": "a",
                 "expected": "b", "actual": "c"},
                {"name": "E2E-02", "input": "x", "expected": "y", "actual": "z"},
            ],
        })
        mapping = review_acceptance.e2e_data_by_criterion(self.feature_dir)
        self.assertIn("FR1-1", mapping)
        self.assertEqual(1, len(mapping))

    def test_first_record_wins_and_blanks_get_filled(self):
        self.write_evidence("e2e-data.json", {
            "cases": [
                {"name": "E2E-01", "criteria": ["FR1-1"], "input": "第一条输入",
                 "expected": "", "actual": ""},
                {"name": "E2E-02", "criteria": ["FR1-1"], "input": "第二条输入",
                 "expected": "补的预期", "actual": "补的实际"},
            ],
        })
        mapping = review_acceptance.e2e_data_by_criterion(self.feature_dir)
        self.assertEqual("第一条输入", mapping["FR1-1"]["input"])
        self.assertEqual("补的预期", mapping["FR1-1"]["expected"])
        self.assertEqual("补的实际", mapping["FR1-1"]["actual"])


class MergePrecedenceTest(_FeatureCase):
    """优先级 —— 人工 / 模型写的优先，e2e-data.json 兜底。"""

    def _merge(self):
        criteria = delivery.extract_acceptance_criteria(PRD)
        facts = review_acceptance.build_facts(self.feature_dir, "", criteria)
        e2e_data = review_acceptance.e2e_data_by_criterion(self.feature_dir)
        merged = review_acceptance.merge_verdicts(
            criteria, [], facts, "", e2e_data)
        return merged[0]

    def test_e2e_data_is_used_as_fallback(self):
        self.write_evidence("e2e-data.json", {
            "cases": [{"name": "E2E-01", "criteria": ["FR1-1"], "input": "pageNo=2",
                       "expected": "返回 10 条", "actual": "返回 10 条"}],
        })
        item = self._merge()
        self.assertEqual("pageNo=2", item["input"])
        self.assertEqual("e2e-data.json", item["dataFlowSource"])

    def test_written_verdict_wins_over_e2e_data(self):
        self.write_evidence("e2e-data.json", {
            "cases": [{"name": "E2E-01", "criteria": ["FR1-1"], "input": "自动输入",
                       "expected": "自动预期", "actual": "自动实际"}],
        })
        self.write_acceptance([{"id": "FR1-1", "status": "通过",
                                "evidence": "e2e-results.json · E2E-01",
                                "input": "人工输入"}])
        criteria = delivery.extract_acceptance_criteria(PRD)
        facts = review_acceptance.build_facts(self.feature_dir, "", criteria)
        merged = review_acceptance.merge_verdicts(
            criteria,
            [{"id": "FR1-1", "status": "通过", "evidence": "e2e-results.json · E2E-01",
              "input": "人工输入"}],
            facts, "acceptance.json",
            review_acceptance.e2e_data_by_criterion(self.feature_dir))
        self.assertEqual("人工输入", merged[0]["input"])
        # **没写的那两格仍然兜底** —— 人工写一格不等于其余两格作废。
        self.assertEqual("自动预期", merged[0]["expected"])
        self.assertEqual("acceptance.json", merged[0]["dataFlowSource"])


class GateByScenarioTest(_FeatureCase):
    """门禁分档 —— 接口 / E2E 类必填，UI 类不强制。"""

    def test_e2e_criterion_without_cells_is_error(self):
        self.write_e2e_case()
        self.write_acceptance([{"id": "FR1-1", "status": "通过",
                                "evidence": "e2e-results.json · E2E-01"}])
        errors = [item for item in self.data_flow_problems()
                  if item.get("level") == evcheck.ERROR]
        self.assertTrue(errors, "接口 / E2E 类缺三格必须报 ERROR")
        self.assertIn("FR1-1", errors[0]["message"])

    def test_e2e_criterion_filled_by_e2e_data_passes(self):
        self.write_e2e_case()
        self.write_acceptance([{"id": "FR1-1", "status": "通过",
                                "evidence": "e2e-results.json · E2E-01"}])
        self.write_evidence("e2e-data.json", {
            "cases": [{"name": "E2E-01", "criteria": ["FR1-1"], "input": "pageNo=2",
                       "expected": "返回 10 条", "actual": "返回 10 条"}],
        })
        errors = [item for item in self.data_flow_problems()
                  if item.get("level") == evcheck.ERROR]
        self.assertEqual([], errors)

    def test_browser_only_criterion_is_not_required(self):
        self.write_browser_case()
        self.write_acceptance([{"id": "FR1-1", "status": "通过",
                                "evidence": "browser-test.json · 人员列表分页"}])
        errors = [item for item in self.data_flow_problems()
                  if item.get("level") == evcheck.ERROR]
        self.assertEqual([], errors, "UI 类不强制填三格")

    def test_e2e_data_entry_without_criteria_is_warn_only(self):
        self.write_e2e_case()
        self.write_acceptance([{"id": "FR1-1", "status": "通过",
                                "evidence": "e2e-results.json · E2E-01"}])
        self.write_evidence("e2e-data.json", {
            "cases": [{"name": "E2E-01", "input": "pageNo=2", "expected": "返回 10 条",
                       "actual": "返回 10 条"}],
        })
        problems = self.data_flow_problems()
        self.assertTrue([item for item in problems
                         if item.get("level") == evcheck.WARN
                         and "criteria" in item.get("message")])
        # **条目本身的问题只点名不拦** —— ERROR 只针对「这条验收标准缺三格」。
        self.assertEqual([], [item for item in problems
                              if item.get("level") == evcheck.ERROR
                              and "没写 criteria" in item.get("message")])


class ReportSectionTest(_FeatureCase):
    """报告 2.2 —— 如实显示三格与出处，接口类缺格要点名。"""

    def _render(self, criteria):
        return "\n".join(delivery._sec_data_flow({"criteria": criteria}))

    def test_missing_cells_are_named_for_e2e_criteria(self):
        text = self._render([{"id": "FR1-1", "kind": "e2e", "status": "通过"}])
        self.assertIn("接口 / E2E 类的 1 条缺输入 / 预期 / 实际", text)
        self.assertIn("未提供", text)

    def test_browser_criteria_missing_cells_are_not_named(self):
        text = self._render([{"id": "FR1-1", "kind": "browser", "status": "通过"}])
        self.assertNotIn("接口 / E2E 类的", text)

    def test_filled_cells_are_shown_with_source(self):
        text = self._render([{"id": "FR1-1", "kind": "e2e", "status": "通过",
                              "input": "pageNo=2", "expected": "返回 10 条",
                              "actual": "返回 10 条",
                              "dataFlowSource": "e2e-data.json"}])
        self.assertIn("pageNo=2", text)
        self.assertIn("e2e-data.json", text)
        self.assertNotIn("缺输入", text)


if __name__ == "__main__":
    unittest.main()
