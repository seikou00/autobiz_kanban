# -*- coding: utf-8 -*-
"""冒烟：造一个 feature 目录，生成报告页（验证「各阶段总结」面板与缺口显示）。

跑法::

    py -3 scripts/smoke_summary_report.py
"""

import io
import json
import os
import shutil
import sys
import tempfile

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import report  # noqa: E402

FEATURE = "F-DEMO"


def _write(path, payload):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
    finally:
        handle.close()


SECTIONS = [
    {
        "key": "biz.prd", "label": "需求清洗",
        "headline": "澄清了人员分页查询的入参与越权口径。",
        "keyPoints": ["页大小上限待定", "越权按角色判定", "只查本人数据",
                      "导出走同一套校验", "空结果不报错"],
        "artifacts": ["PRD.md"],
        "markdown": "## 结论\n\n口径已澄清：导出与列表共用一套数据权限。\n\n"
                    "## 澄清与取舍\n\n- 导出只允许本人数据。\n\n"
                    "## 待用户确认\n\n- 管理员是否可导出全量数据，需产品确认。\n",
        "storedAt": "2026-11-12T10:00:00", "gitHead": "b82f6d1",
    },
    {
        "key": "dev.plan", "label": "任务计划",
        "headline": "分三步落地：接口、校验、导出。",
        "keyPoints": ["接口先行", "校验独立一步"],
        "artifacts": ["plan.md"],
        "markdown": "## 结论\n\n按接口 → 校验 → 导出三步走。\n",
        "storedAt": "2026-11-12T11:00:00", "gitHead": "b82f6d1",
    },
]


def main():
    root = tempfile.mkdtemp()
    feature_dir = os.path.join(root, FEATURE)
    _write(os.path.join(feature_dir, "flow.json"), {
        "flowKey": "111/F-DEMO",
        "requiredSections": ["biz.prd", "dev.specs", "dev.plan", "dev.code"],
        "requiredSectionLabels": {"biz.prd": "需求清洗", "dev.specs": "规格生成",
                                  "dev.plan": "任务计划", "dev.code": "增量编码"},
        "sections": SECTIONS,
    })
    html_path = report.write_report_html(feature_dir)
    print("报告页：%s" % html_path)
    print("FEATURE_DIR=%s" % feature_dir)

    html = io.open(html_path, encoding="utf-8").read()
    checks = [
        ("报告页已生成", os.path.isfile(html_path)),
        ("页面有「各阶段总结」面板", u"各阶段总结" in html),
        ("页面写了「需求清洗」这一节", u"需求清洗" in html),
        ("页面写了「任务计划」这一节", u"任务计划" in html),
        ("页面带出了 biz.prd 的结论",
         u"澄清了人员分页查询的入参与越权口径" in html),
        ("页面带出了 biz.prd 的正文（模型写的要让人看得见）",
         u"导出与列表共用一套数据权限" in html),
        ("缺的节（规格生成 / 增量编码）被点出来",
         (u"规格生成" in html and u"增量编码" in html)),
    ]

    print("")
    ok = True
    for name, passed in checks:
        print(("  ok  " if passed else "  FAIL") + " —— " + name)
        ok = ok and passed

    shutil.rmtree(root, ignore_errors=True)
    print("")
    print(u"通过 %d / %d" % (sum(1 for _n, passed in checks if passed),
                              len(checks)))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
