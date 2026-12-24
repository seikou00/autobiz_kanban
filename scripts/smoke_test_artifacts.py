# -*- coding: utf-8 -*-
"""**端到端冒烟** —— 造一个带新测试产物的 feature 目录，真出一次报告。

盯的是：新产物（env-probe / skipped-tests / test-plan）进了报告，
页面也生成了，没有异常。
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


def _write(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def _write_json(path, payload):
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def main():
    tmp = tempfile.mkdtemp(prefix="autodev-smoke-")
    feature_dir = os.path.join(tmp, "F-1")
    review_dir = os.path.join(feature_dir, "review")
    evidence_dir = os.path.join(review_dir, "evidence")
    os.makedirs(evidence_dir)

    _write_json(os.path.join(review_dir, "test-targets.json"), {
        "backend": {"path": "D:/work/backend", "launch": "mvn run",
                    "baseUrl": "http://localhost:8080"},
        "codeRef": {"branch": "feature/staff-export", "commit": "abc1234"},
        "envName": "测试环境 A",
        "envResources": [
            {"type": "ddl", "name": "t_staff_export 表",
             "howToCreate": "手工跑 DB 流水线", "check": "查 information_schema"},
        ],
    })
    _write_json(os.path.join(evidence_dir, "env-probe.json"), {
        "checkedAt": "2026-11-19T10:20:00",
        "resources": [{"type": "ddl", "name": "t_staff_export 表",
                       "ready": False,
                       "method": "查 information_schema.tables（只读）",
                       "detail": "查不到该表"}],
    })
    _write_json(os.path.join(evidence_dir, "skipped-tests.json"), {
        "cases": [{"name": "StaffExportApiTest#export",
                   "reason": "t_staff_export 表未建（DB 流水线还没跑）",
                   "blockedBy": ["env:ddl:t_staff_export 表"]}],
        "blockedClasses": {"unitTest": {
            "reason": "t_staff_export 表未建（DB 流水线还没跑）",
            "blockedBy": ["env:ddl:t_staff_export 表"]}},
    })
    _write(os.path.join(evidence_dir, "unit-test.junit.xml"),
           '<?xml version="1.0" encoding="UTF-8"?>\n'
           '<testsuite name="s" tests="2" failures="0" errors="0" skipped="0">\n'
           '  <testcase name="a"/>\n'
           '  <testcase name="b"/>\n'
           '</testsuite>\n')
    _write(os.path.join(review_dir, "test-plan.md"),
           "# 本次测试方案\n\n## 测什么\n- 后端 ruoyi-admin\n\n"
           "## 判定标准\n- 全绿\n\n## 明确不测\n- 性能压测\n\n"
           "## 回归范围\n- 只跑改动模块\n\n## 阻塞项\n- 表未建\n")

    data = report.collect_report_data(feature_dir)
    markdown = report.render_delivery_markdown(data)
    html = report.render_html(data)

    checks = [
        ("报告有测试方案行", "test-plan.md" in markdown),
        ("报告有未执行用例行", "未执行用例" in markdown),
        ("报告有逐条明细", "StaffExportApiTest#export" in markdown),
        ("报告标了资源未就绪", "资源未就绪" in markdown),
        ("报告带被测代码版本", "abc1234" in markdown),
        ("页面有测试方案", "测试方案" in html),
        ("页面有未执行用例", "未执行用例" in html),
    ]
    ok = True
    for name, passed in checks:
        print(("  ok  " if passed else "  FAIL") + " —— " + name)
        ok = ok and passed
    shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
