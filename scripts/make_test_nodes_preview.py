# -*- coding: utf-8 -*-
"""**生成一份「Test 节点执行情况」演示报告页** —— 五个节点五种状态全覆盖。

**为什么单独写一个脚本** —— ``scripts/make_preview.py`` 的演示数据里，
五个 Test 节点全是「启用」，看不出这张表要表达什么。这份脚本把五种状态
都摆出来，读者一眼就能看懂表里每列在说什么。

**这不是造数据骗人** —— 页面走插件真实的渲染链路
（``review.build_delivery_model`` → ``report.render_html``），
数据是**演示数据**，但渲染与真实运行完全一致。

跑法（插件根目录）::

    python scripts/make_test_nodes_preview.py

产物落在 ``preview/F-TEST-NODES/``：

- ``review.html`` —— 自包含报告页（双击就能看）；
- ``AI_DELIVERY_REPORT.md`` —— 同一份数据的 Markdown 版。
"""

import io
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import delivery, report  # noqa: E402
from board_core.review import run as review_run  # noqa: E402

import make_preview as demo  # noqa: E402  （复用演示数据：PRD / 检视结果 / 证据）


PREVIEW_DIR = os.path.join(ROOT, "preview")
FEATURE_DIR = os.path.join(PREVIEW_DIR, "F-TEST-NODES")
FEATURE_ID = "F-TEST-NODES"


#: 五个节点五种状态 —— **每一列都摆出样本**。
#:
#: - 测试准备 → 已执行并有结论（交了总结，必需产物齐）
#: - 端到端验证 → 已跳过（用户决定不做，写了原因）
#: - 代码检视 → 已执行但没交节点总结（有产物，没总结）
#: - 定向测试 → 未执行（选了启用，磁盘上什么都没留下）
#: - 测试验收与收口 → 未执行（流程还没走到这一节点）
NODE_DECISIONS = {
    "test.prepare": {"state": "enabled"},
    "test.e2e": {"state": "skipped",
                 "reason": u"本项目后台管理端无新增页面，本次不做浏览器端到端"},
    "test.review": {"state": "enabled"},
    "test.runtime": {"state": "enabled"},
    "dev.test": {"state": "enabled"},
}

TEST_NODES_SNAPSHOT = {
    "preset": "standard",
    "source": "context",
    "origin": "context",
    "custom": True,
    "explicitNodes": ["test.e2e"],
    "decisions": NODE_DECISIONS,
    "options": {
        "test.runtime": {"ab": "enabled", "abReason": ""},
        "test.e2e": {"required": False},
        "dev.test": {"extraEvidence": []},
    },
    "required": ["test.prepare", "dev.test"],
    "waivedClasses": ["e2eTest", "browserTest"],
    "presetWaivedClasses": [],
    "requiredEvidence": [],
}

#: 测试准备节点的总结（交了 → 判「已执行并有结论」）。
PREPARE_SUMMARY = {
    "key": "test.prepare",
    "label": u"测试准备",
    "headline": u"范围已算清，编译通过，服务托管在 8080",
    "keyPoints": [
        u"受影响模块 2 个（ruoyi-admin / ruoyi-system）",
        u"编译通过（mvn -q -pl ruoyi-admin -am compile）",
        u"后端服务已起（pid 24501，端口 8080）",
        u"影响分析：分页入口被 3 处调用",
    ],
    "artifacts": [
        "review/test-scope.json",
        "review/test-plan.md",
        "review/evidence/compile.txt",
        "review/processes.json",
    ],
    "markdown": (
        u"## 结论\n\n"
        u"测试范围按本次改动算清，编译通过，后端服务已托管在 8080，"
        u"供后续端到端与定向测试复用。\n\n"
        u"## 范围\n\n"
        u"- 受影响模块：ruoyi-admin、ruoyi-system\n"
        u"- 需覆盖入口：人员列表页分页、批量导出按钮\n\n"
        u"## 服务托管\n\n"
        u"服务在**本节点**起（`hooks/start_service.py`），"
        u"端到端验证与定向测试都复用它，不重复启动。"
    ),
}


def _write(path, text):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_json(path, payload):
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def main():
    if os.path.isdir(FEATURE_DIR):
        shutil.rmtree(FEATURE_DIR, ignore_errors=True)

    # ── 底稿：复用演示数据（PRD / 计划 / 检视结果 / 证据文件）──
    _write(os.path.join(FEATURE_DIR, "PRD.md"), demo.PRD)
    _write(os.path.join(FEATURE_DIR, "plan.md"), demo.PLAN)
    _write(os.path.join(FEATURE_DIR, "hooks.ndjson"),
           u"".join(json.dumps(item, ensure_ascii=False) + u"\n"
                    for item in demo.HOOK_EVENTS))
    _write_json(os.path.join(FEATURE_DIR, "review", "delivery.json"), demo.OVERRIDE)
    for name, text in demo.DEMO_FILES.items():
        _write(os.path.join(FEATURE_DIR, name), text)
    for name, text in demo.DEMO_EVIDENCE.items():
        _write(os.path.join(FEATURE_DIR, "review", "evidence", name), text)
    for name, rgb in (("list-p2.png", (0xEE, 0xF3, 0xFA)),
                      ("list-empty.png", (0xF6, 0xF1, 0xE8))):
        demo._write_bytes(
            os.path.join(FEATURE_DIR, "review", "evidence", "screenshots", name),
            demo._png(320, 180, rgb, bar_rgb=(0x6B, 0x7A, 0x8F), bar_height=14))
    _write_json(os.path.join(FEATURE_DIR, "review", "test-targets.json"),
                demo.DEMO_TARGETS)
    _write_json(os.path.join(FEATURE_DIR, "review", "timeline.json"),
                demo.DEMO_TIMELINE)

    # ── Test 节点相关的数据（**这张表要展示的东西**）──
    # 用户自己写的选择（context 是事实源）。
    _write_json(os.path.join(FEATURE_DIR, "review", "test-context.json"),
                {"testNodes": NODE_DECISIONS})
    # 盖章后的快照。
    scope = dict(demo.DEMO_SCOPE)
    scope["testNodes"] = TEST_NODES_SNAPSHOT
    _write_json(os.path.join(FEATURE_DIR, "review", "test-scope.json"), scope)

    # 测试准备节点的必需产物 —— 全在 → 判「已执行并有结论」。
    _write(os.path.join(FEATURE_DIR, "review", "test-plan.md"),
           u"# 测试方案\n\n## 测什么\n\n分页查询与批量导出。\n\n"
           u"## 判定标准\n\n分页边界正确、越权被拒。\n")
    _write_json(os.path.join(FEATURE_DIR, "review", "prepare-gaps.json"),
                {"gaps": []})
    _write_json(os.path.join(FEATURE_DIR, "review", "impact-analysis.json"),
                {"entries": [{"api": "/system/person/list",
                              "callers": ["PersonController.list"]}]})
    _write(os.path.join(FEATURE_DIR, "review", "evidence", "compile.txt"),
           u"[INFO] BUILD SUCCESS\n[INFO] Total time: 12.4 s\n")
    _write_json(os.path.join(FEATURE_DIR, "review", "processes.json"),
                {"processes": [{"name": "backend", "pid": 24501,
                                "port": 8080, "status": "running"}]})

    # 测试准备的总结 —— **只有它交了总结** → 判「已执行并有结论」。
    _write_json(os.path.join(FEATURE_DIR, "summaries", "test.prepare.json"),
                PREPARE_SUMMARY)

    # 代码检视节点：产物在（review/review.json），但**故意不交总结**
    # → 判「已执行但没交节点总结」。
    _write_json(os.path.join(FEATURE_DIR, "review", "review.json"), {
        "runId": "demo-run-nodes-001",
        "startedAt": "2026-12-22T17:41:10",
        "finishedAt": "2026-12-22T17:42:02",
        "results": [],
        "stats": {"filesScanned": 18, "rulesTotal": 2, "rulesFailed": 0,
                  "scanBlocked": False},
        "summary": {},
        "gitState": {"head": "dace704aaaa", "shortHead": "dace704",
                     "branch": "feature/F-TEST-NODES", "dirtyFiles": 5},
    })

    # 定向测试节点：什么都不留 → 判「未执行」。
    # 测试验收与收口节点：证据在（演示数据带的 verification.json），
    # 但没交节点总结 → 判「已执行但没交节点总结」。

    # ── 渲染（走插件真实链路）──
    results = demo._results()
    stats = demo._stats()
    sections = list(demo.SECTIONS) + [PREPARE_SUMMARY]
    summary = review_run.build_summary(results, stats, sections=sections,
                                       files=stats["filesInScope"])
    data = {
        "featureId": FEATURE_ID,
        "generatedAt": "2026-12-22T18:10:00",
        "featureDir": FEATURE_DIR,
        "repoRoot": "",
        "sections": sections,
        "review": {
            "runId": "demo-run-nodes-001",
            "startedAt": "2026-12-22T17:40:11",
            "finishedAt": "2026-12-22T17:42:02",
            "results": results,
            "stats": stats,
            "summary": summary,
            "gitState": {"head": "dace704aaaa", "shortHead": "dace704",
                         "branch": "feature/F-TEST-NODES", "dirtyFiles": 5},
        },
    }
    model = delivery.build_model(data, feature_dir=FEATURE_DIR)
    delivery.write_delivery_artifacts(FEATURE_DIR, model)
    html = report.render_html(data)
    _write(os.path.join(FEATURE_DIR, "review.html"), html)

    print(os.path.join(FEATURE_DIR, "review.html"))
    print(os.path.join(FEATURE_DIR, "AI_DELIVERY_REPORT.md"))


if __name__ == "__main__":
    sys.exit(main())
