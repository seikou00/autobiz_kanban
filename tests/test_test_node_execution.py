# -*- coding: utf-8 -*-
"""「Test 节点执行情况」—— 报告页上逐节点列口径与实况。

**要防住的事**：选了「启用」但实际没跑的节点，在报告上必须有痕迹。
以前报告页只有「Test 节点选择」一行（口径）与「各阶段总结」（只有跑了并
交了总结的节点）—— 中间那层「选了却没跑」在页面上一个字都没有。
"""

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

from board_core.review import delivery, overview, report, testnodes  # noqa: E402
from board_core.review import node_scope  # noqa: E402


def _write_json(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


class _Feature(object):
    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "F")

    def write_json(self, rel, payload):
        _write_json(os.path.join(self.feature_dir, *rel.split("/")), payload)

    def write_text(self, rel, text):
        path = os.path.join(self.feature_dir, *rel.split("/"))
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def _selection(decisions, source="context"):
    """造一份 testNodes 快照（插件解析它靠的就是这份）。"""
    return {
        "preset": "standard",
        "source": source,
        "origin": source,
        "custom": True,
        "explicitNodes": [node_id for node_id, entry in decisions.items()
                          if entry.get("state") == "skipped"],
        "decisions": decisions,
        "options": {},
        "required": ["test.prepare", "dev.test"],
        "waivedClasses": [],
        "requiredEvidence": [],
    }


class NodeRowsTests(unittest.TestCase):
    def setUp(self):
        self.f = _Feature()
        self.decisions = {
            "test.prepare": {"state": "enabled"},
            "test.e2e": {"state": "skipped", "reason": u"没有浏览器环境"},
            "test.review": {"state": "skipped", "reason": u"只改配置项"},
            "test.runtime": {"state": "enabled"},
            "dev.test": {"state": "enabled"},
        }
        self.f.write_json("review/test-context.json",
                          {"testNodes": self.decisions})
        self.f.write_json("review/test-scope.json",
                          {"testNodes": _selection(self.decisions)})

    def tearDown(self):
        self.f.cleanup()

    def _rows(self):
        return testnodes.node_rows(self.f.feature_dir, [])

    def test_五个节点逐个都有行(self):
        rows = self._rows()
        self.assertEqual(5, len(rows))
        self.assertEqual(["测试准备", "端到端验证", "代码检视", "定向测试",
                          "测试验收与收口"],
                         [row["label"] for row in rows])

    def test_口径_启用与跳过分开(self):
        rows = self._rows()
        by_id = dict((row["id"], row) for row in rows)
        self.assertEqual(u"启用", by_id["test.prepare"]["decision"])
        self.assertEqual(u"跳过", by_id["test.e2e"]["decision"])
        self.assertEqual(u"没有浏览器环境", by_id["test.e2e"]["skipReason"])

    def test_选了启用但没跑_判为未执行(self):
        """**核心** —— 选了启用但什么都没留下，报告上必须看得出来。"""
        rows = self._rows()
        by_id = dict((row["id"], row) for row in rows)
        self.assertEqual(testnodes.NOT_RUN,
                         by_id["test.runtime"]["execution"]["state"])
        self.assertEqual(testnodes.NOT_RUN,
                         by_id["dev.test"]["execution"]["state"])

    def test_跳过的节点算已跳过而不是未执行(self):
        rows = self._rows()
        by_id = dict((row["id"], row) for row in rows)
        self.assertEqual(testnodes.SKIPPED,
                         by_id["test.e2e"]["execution"]["state"])

    def test_交了总结_判为已执行并有结论(self):
        self.f.write_json("summaries/test.runtime.json", {
            "key": "test.runtime", "label": u"定向测试",
            "headline": u"定向单测 12 通过",
        })
        rows = self._rows()
        by_id = dict((row["id"], row) for row in rows)
        execution = by_id["test.runtime"]["execution"]
        self.assertEqual(testnodes.EXECUTED, execution["state"])
        self.assertEqual(u"定向单测 12 通过", execution["headline"])

    def test_有产物但没总结_判为已执行但没交总结(self):
        self.f.write_json("review/evidence/unit-test.json", {"total": 12})
        rows = self._rows()
        by_id = dict((row["id"], row) for row in rows)
        self.assertEqual(testnodes.PARTIAL,
                         by_id["test.runtime"]["execution"]["state"])

    def test_未执行的节点写明缺哪些产物(self):
        rows = self._rows()
        by_id = dict((row["id"], row) for row in rows)
        missing = by_id["test.runtime"]["execution"]["missingEvidence"]
        self.assertIn("review/evidence/unit-test.json", missing)

    def test_汇总按执行情况计(self):
        self.f.write_json("summaries/test.prepare.json", {"key": "test.prepare"})
        rows = self._rows()
        line = testnodes.summary_line(rows)
        self.assertIn(u"已执行并有结论 1", line)
        self.assertIn(u"未执行 2", line)
        self.assertIn(u"已跳过 2", line)

    def test_读不到选择快照时按默认口径(self):
        """**没有快照不等于「口径不明」** —— 默认预设就是五个节点都启用。

        显示「未记录」会误导读者以为没人决定过；按默认口径显示实际决定
        才是真实情况（门禁也按默认口径走）。

        **端到端验证例外** —— 默认预设按「本项目有没有 UI」自动判它做不做，
        这是既有行为（``testselection._feature_e2e_trigger``）。
        """
        feature_dir = os.path.join(self.f.root, "F-empty")
        os.makedirs(feature_dir)
        rows = testnodes.node_rows(feature_dir, [])
        self.assertEqual(5, len(rows))
        by_id = dict((row["id"], row) for row in rows)
        self.assertEqual(u"启用", by_id["test.prepare"]["decision"])
        self.assertEqual(u"启用", by_id["test.review"]["decision"])
        self.assertEqual(u"启用", by_id["test.runtime"]["decision"])
        self.assertEqual(u"启用", by_id["dev.test"]["decision"])
        # 端到端按默认预设自动判定 —— 要么启用，要么带原因跳过。
        self.assertIn(by_id["test.e2e"]["decision"], (u"启用", u"跳过"))
        if by_id["test.e2e"]["decision"] == u"跳过":
            self.assertTrue(by_id["test.e2e"]["skipReason"])


class RequiredArtifactSourceTests(unittest.TestCase):
    """必需产物的事实源是 ``board_config.json``，不是另抄一份清单。"""

    def test_必需产物从board_config读(self):
        specs = node_scope.node_artifact_specs("test.runtime")
        paths = [item["path"] for item in specs]
        self.assertIn("review/evidence/unit-test.json", paths)
        required = [item["path"] for item in specs if item["required"]]
        self.assertIn("review/evidence/unit-test.json", required)

    def test_每个Test节点都有必需产物(self):
        for node_id in ("test.prepare", "test.e2e", "test.review",
                        "test.runtime", "dev.test"):
            specs = node_scope.node_artifact_specs(node_id)
            self.assertTrue([item for item in specs if item["required"]],
                            u"%s 没有必需产物" % node_id)


class ReportPageTests(unittest.TestCase):
    """报告页上要真的有这张表。"""

    def setUp(self):
        self.f = _Feature()
        decisions = {
            "test.prepare": {"state": "enabled"},
            "test.e2e": {"state": "skipped", "reason": u"没有浏览器环境"},
            "test.review": {"state": "skipped", "reason": u"只改配置项"},
            "test.runtime": {"state": "enabled"},
            "dev.test": {"state": "enabled"},
        }
        self.f.write_json("review/test-context.json",
                          {"testNodes": decisions})
        self.f.write_json("review/test-scope.json",
                          {"testNodes": _selection(decisions)})
        self.f.write_json("summaries/test.prepare.json", {
            "key": "test.prepare", "label": u"测试准备",
            "headline": u"编译通过，服务已起",
        })
        self.f.write_text("PRD.md", u"# 需求\n")

    def tearDown(self):
        self.f.cleanup()

    def test_页面有Test节点执行情况面板(self):
        html = report.render_html(report.collect_report_data(self.f.feature_dir))
        self.assertIn(u"Test 节点执行情况", html)

    def test_页面把没跑的节点标成未执行(self):
        html = report.render_html(report.collect_report_data(self.f.feature_dir))
        self.assertIn(u"未执行", html)
        self.assertIn(u"review/evidence/unit-test.json", html)

    def test_Markdown版同源(self):
        markdown = report.render_delivery_markdown(
            report.collect_report_data(self.f.feature_dir))
        self.assertIn(u"Test 节点执行情况", markdown)
        for label in (u"测试准备", u"端到端验证", u"代码检视", u"定向测试",
                      u"测试验收与收口"):
            self.assertIn(label, markdown)

    def test_跳过原因用显示名而不是节点id(self):
        """同一句话里出现两套叫法，读者要自己对得上。"""
        html = report.render_html(report.collect_report_data(self.f.feature_dir))
        self.assertIn(u"端到端验证", html)
        visible = html
        for token in ("<script", "<pre"):
            index = visible.find(token)
            while index >= 0:
                end = visible.find(">", index)
                visible = visible[:index] + visible[end:]
                index = visible.find(token)
        self.assertNotIn(u"test.e2e：", visible)


class TableRowClassTests(unittest.TestCase):
    """**行的 class 不能与别的表撞** —— 页面的分页脚本按 class 接管行。

    实测踩过的坑：新表复用了 ``verification-row vfunc-row``，
    0.4 验证覆盖表的分页脚本 ``initPagination({rows: '.vfunc-row'})``
    把**别的表的行**也收进自己的集合并隐藏 —— 页面上表头在、行不见了。
    单测抓不到（HTML 里行是在的），只有真跑页面才暴露。
    """

    def setUp(self):
        self.f = _Feature()
        decisions = {
            "test.prepare": {"state": "enabled"},
            "test.e2e": {"state": "skipped", "reason": u"没有浏览器环境"},
            "test.review": {"state": "enabled"},
            "test.runtime": {"state": "enabled"},
            "dev.test": {"state": "enabled"},
        }
        self.f.write_json("review/test-context.json", {"testNodes": decisions})
        self.f.write_json("review/test-scope.json",
                          {"testNodes": _selection(decisions)})
        self.f.write_text("PRD.md", u"# 需求\n")

    def tearDown(self):
        self.f.cleanup()

    def test_行的class不与验证覆盖表撞(self):
        html = report.render_html(report.collect_report_data(self.f.feature_dir))
        self.assertIn(u"test-node-row", html)
        # **不能**带 vfunc-row / verification-row —— 那两个 class 归
        # 0.4 验证覆盖表的分页脚本管。
        for row in html.split("<tr")[1:]:
            if "test-node-row" not in row:
                continue
            self.assertNotIn("vfunc-row", row)
            self.assertNotIn("verification-row", row)

    def test_表有独立的列宽定义(self):
        """固定列宽 —— 不定宽的话长原因会把表撑出横向滚动条。"""
        html = report.render_html(report.collect_report_data(self.f.feature_dir))
        self.assertIn(u"test-node-table", html)


class PanelPositionTests(unittest.TestCase):
    """**面板挂在哪一节下面** —— 位置是需求的一部分，不能被挪走。

    用户要求：**单独成 0.7「Test 节点执行情况」** 小节
    （交付速览篇里，读者先看的部分），不是挂在 0.6 下面，也不是 11.4。
    """

    def setUp(self):
        self.f = _Feature()
        decisions = {
            "test.prepare": {"state": "enabled"},
            "test.e2e": {"state": "skipped", "reason": u"没有浏览器环境"},
            "test.review": {"state": "enabled"},
            "test.runtime": {"state": "enabled"},
            "dev.test": {"state": "enabled"},
        }
        self.f.write_json("review/test-context.json", {"testNodes": decisions})
        self.f.write_json("review/test-scope.json",
                          {"testNodes": _selection(decisions)})
        self.f.write_text("PRD.md", u"# 需求\n")

    def tearDown(self):
        self.f.cleanup()

    def _html(self):
        return report.render_html(report.collect_report_data(self.f.feature_dir))

    @staticmethod
    def _sections(html):
        import re
        out = {}
        for chunk in re.split(r'<div class="md-sec"', html)[1:]:
            title = re.search(r'<span class="md-sec-title">([^<]*)</span>', chunk)
            if title:
                out[title.group(1).strip()] = chunk
        return out

    def test_面板单独成0_7小节(self):
        sections = self._sections(self._html())
        self.assertIn(u"test-node-row", sections.get(u"Test 节点执行情况", ""))

    def test_面板不在0_6浏览器端到端用例清单里(self):
        sections = self._sections(self._html())
        self.assertNotIn(u"test-node-row",
                         sections.get(u"浏览器端到端用例清单", ""))

    def test_面板不在11_4开发过程记录里(self):
        sections = self._sections(self._html())
        self.assertNotIn(u"test-node-row", sections.get(u"开发过程记录", ""))

    def test_小节目录里有0_7(self):
        from board_core.review import outline
        nos = [item[1] for item in outline.all_sections()]
        self.assertIn(u"0.7", nos)


if __name__ == "__main__":
    unittest.main()
