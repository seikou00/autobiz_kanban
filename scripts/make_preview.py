# -*- coding: utf-8 -*-
"""**生成一份演示用的交付报告页**（静态产物，双击就能看）。

**这不是造数据骗人** —— 页面里每一个数字、每一张表、每一张图，
都走插件真实的渲染链路（``review.build_delivery_model`` → ``report.render_html``），
数据是**演示数据**，但**渲染与真实运行完全一致**。

用法（插件根目录）::

    python scripts/make_preview.py

产物落在 ``preview/F-DEMO/``：

- ``review.html`` —— 自包含报告页（页面上还有「下载 Markdown」按钮）；
- ``AI_DELIVERY_REPORT.md`` —— 同一份数据的 Markdown 版；
- ``AI_DELIVERY_REPORT.json`` —— 机器可读版。

只用标准库，**要求 Python 3.7+**。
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
from board_core.review.model import make_finding, make_rule_result  # noqa: E402

PREVIEW_DIR = os.path.join(ROOT, "preview")
FEATURE_DIR = os.path.join(PREVIEW_DIR, "F-DEMO")
FEATURE_ID = "F-DEMO"

PRD = u"""# 需求：人员分页查询与批量导出

## 功能清单

| 类型 | 功能名称 | 功能描述 |
| --- | --- | --- |
| 新增 | 人员分页查询 | 按条件分页查询人员 |
| 新增 | 人员批量导出 | 按当前筛选条件导出人员 |

### 功能详情

##### FR1: 人员分页查询

###### 功能概述

> 后端提供分页查询接口，支持按姓名与部门筛选。

###### 验收标准

- 传入页码与页大小能正确分页
- 无数据时返回空列表而非报错
- 越权访问其他企业数据时拒绝并记录

##### FR2: 人员批量导出

###### 验收标准

- 导出内容与查询结果一致
- 单次导出上限 5000 条，超出时分批
"""

# 补写通道（review/delivery.json）—— 演示"宿主把拿不到的证据补进来"的样子。
OVERRIDE = {
    "acceptance": [
        {"id": "FR1-1", "status": "通过", "evidence": "UNIT_TEST_REPORT.md · UT-01"},
        {"id": "FR1-3", "status": "未通过",
         "evidence": "E2E_REPORT.md · E2E-07（越权请求未被拒绝）"},
    ],
    "scenarios": [
        {"name": "人员分页查询",
         "steps": "1. 打开人员列表\n2. 传 pageNo=2&pageSize=10",
         "expected": "返回第二页 10 条",
         "actual": "返回第二页 10 条",
         "evidence": "review/evidence/screenshots/list-p2.png"},
        {"name": "空结果查询",
         "steps": "1. 用不存在的姓名查询",
         "expected": "返回空列表",
         "actual": "返回空列表",
         "evidence": "review/evidence/screenshots/list-empty.png"},
    ],
    "traceability": [
        {"requirement": "FR1-1", "code": "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:42",
         "evidence": "UT-01", "note": ""},
        {"requirement": "FR1-2", "code": "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:58",
         "evidence": "", "note": "缺回归用例"},
    ],
    "compile": {"status": "通过", "evidence": "build.log"},
    "unitTest": {"status": "24 通过 / 0 失败 / 0 跳过", "evidence": "UNIT_TEST_REPORT.md"},
    "e2eTest": {"status": "6 通过 / 1 失败 / 0 跳过", "evidence": "E2E_REPORT.md"},
    "coverage": {"status": "变更行覆盖率 87%", "evidence": "coverage-report.md"},
    "performance": {"status": "未执行", "evidence": "本次不做生产吞吐与并发容量的结论"},
    "verification": {"status": "verify_done", "evidence": "VERIFY_REPORT.md"},
}

# **被引用的证据文件要真的存在** —— 报告只认可项目里真实存在的文件，
# 演示也不例外：下面这些文件会被真的写进 preview/F-DEMO/。
DEMO_FILES = {
    "build.log": u"[INFO] BUILD SUCCESS\n[INFO] Total time: 42s\n",
    "UNIT_TEST_REPORT.md": u"# 单元测试报告\n\n- 用例 24，通过 24，失败 0，跳过 0\n- UT-01 传入页码与页大小能正确分页\n",
    "E2E_REPORT.md": u"# E2E 测试报告\n\n- 用例 6，通过 6，失败 1，跳过 0\n- E2E-07 越权请求未被拒绝（失败）\n",
    "coverage-report.md": u"# 变更行覆盖率\n\n- 变更行覆盖率 87%（287 / 330）\n",
    "REQUIREMENTS_EVAL.md": u"# 独立代码评审\n\n结论：PASS\n",
    "VERIFY_REPORT.md": u"# 验证报告\n\nverify_done\n",
}

# 演示用的截图占位 —— **有尺寸的 PNG**（不是 1×1）。
#
# 1×1 的图在页面上是看不见的 —— 截图证据"直接出图 + 点开放大"这件事
# 就没法演示了。这里现拼一张纯色图（无第三方依赖）：白色底 + 灰边框 + 一条深色横杠。
def _png(width, height, rgb, bar_rgb=None, bar_height=0):
    """拼一张纯色 PNG（标准库 zlib + struct，不引第三方）。"""
    import struct
    import zlib

    raw = bytearray()
    for y in range(height):
        raw.append(0)  # 每行的过滤器字节（0 = None）
        row = bytearray()
        for x in range(width):
            edge = (x < 2 or y < 2 or x >= width - 2 or y >= height - 2)
            if bar_rgb and bar_height and height - 26 <= y < height - 26 + bar_height:
                row.extend(bar_rgb)
            elif edge:
                row.extend((0xD8, 0xDD, 0xE4))
            else:
                row.extend(rgb)
        raw.extend(row)

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))

# **实施计划**（``plan.md``）—— 演示「变更范围」指标能自动读到计划里的文件清单。
PLAN = u"""# 实施计划：人员分页查询与批量导出

## Task 1: 人员分页查询接口

**Files likely touched:**
- `ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java`
- `ruoyi-admin/src/main/java/com/ruoyi/web/service/system/PersonService.java`
- `ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java`

## Task 2: 分页查询的回归用例

**Files likely touched:**
- `ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java`
"""

# **Hook 事件流水**（``hooks.ndjson``）—— 演示「过程受控」指标能自动读到流水。
HOOK_EVENTS = [
    {"ts": "2026-11-16T18:12:03", "eventId": "evt-001", "from": "draft",
     "to": "spec", "nodeId": "biz.prd", "sessionId": "demo-session",
     "message": "需求澄清完成"},
    {"ts": "2026-11-16T18:15:41", "eventId": "evt-002", "from": "spec",
     "to": "plan", "nodeId": "dev.plan", "sessionId": "demo-session",
     "message": "实施计划已生成"},
    {"ts": "2026-11-16T18:20:11", "eventId": "evt-003", "from": "plan",
     "to": "dev", "nodeId": "dev.code", "sessionId": "demo-session",
     "message": "进入增量编码"},
    {"ts": "2026-11-16T18:21:02", "eventId": "evt-004", "from": "dev",
     "to": "review", "nodeId": "dev.delivery", "sessionId": "demo-session",
     "message": "交付总结已入库"},
]

# **约定证据产物**（``review/evidence/``）—— 演示插件**自动收编**这条通道。
# 这里的文件是给插件解析的，解析出来的结论会进对应章节。
DEMO_EVIDENCE = {
    # 幂等的语义层证据 —— 7.4 幂等与重复提交。
    "property-test.json": json.dumps({
        "property": "同一次提交重复执行，结果与只执行一次相同",
        "cases": 500, "violations": 0,
    }, ensure_ascii=False, indent=2),
    # 验证环境 —— 报告元信息。
    "environment.md": u"# 验证环境\n\n- 测试库：Testcontainers MySQL 8.0\n- 构建：JDK 17 / Maven 3.9\n",
    # **浏览器端到端**（1.14.0）—— 宿主 agent 用内置浏览器跑的那一轮。
    # ``manualSteps`` 是**用户手动完成**的步骤（登录），报告里要写明。
    # **1.15.0** —— 每条用例带 ``page``（要完成的页面）与 ``shot``（截图）。
    # **遮挡不进产物** —— 「画面别被挡住」是提示词对 agent 的要求，
    # 插件没有视觉能力，报告里也没有「遮挡」这一栏。
    "browser-test.json": json.dumps({
        "total": 3, "passed": 2, "failed": 1, "skipped": 0,
        "cases": [
            {
                "name": u"人员列表分页（第 2 页）",
                "status": u"通过",
                "page": u"/staff/list?page=2",
                "shot": u"screenshots/list-p2.png",
                # **截图里可见的业务数据行数** —— 空页面截图不算证据。
                "dataRows": 10,
                # **截图时的就绪凭据** —— 判「通过」就得证明截图时
                # 组件渲染完了、浮层收起了、滚到改动点了。
                "readyEvidence": {"ready": True, "overlayClosed": True,
                                  "focusReached": True},
            },
            {
                "name": u"导出人员报表",
                "status": u"未通过",
                "page": u"/staff/export",
                "shot": u"screenshots/list-empty.png",
                "dataRows": 0,
            },
            {
                "name": u"人员详情页字段展示",
                "status": u"通过",
                "page": u"/staff/detail/1024",
                # **这一条没附截图** —— 报告如实写「未附截图」。
                "dataRows": 1,
            },
        ],
        "manualSteps": [u"登录（用户在宿主内置浏览器里手动完成，agent 复用会话继续）"],
    }, ensure_ascii=False, indent=2),
}

# 最新代码后验证链路的演示证据：全部走真实收编/渲染，不是手写报告结论。
DEMO_EVIDENCE.update({
    "independent-review.json": json.dumps({
        "verdict": "pass", "reviewer": "demo-reviewer",
        "reviewedAt": "2026-11-25T23:31:00", "base": "dace704", "head": "dace704",
        "codeFingerprint": "demo-current-workspace", "strengths": ["分页与导出契约清晰"],
        "findings": [], "cannotVerify": ["并发容量未验证"],
    }, ensure_ascii=False, indent=2),
    "quality-floor.json": json.dumps({
        "outcome": "pass", "summary": "通过", "findings": [],
    }, ensure_ascii=False, indent=2),
    "verification.json": json.dumps({
        "outcome": "pass", "summary": "通过（命令、日志与当前代码版本一致）",
        "stage": "test", "commands": [
            {"phase": "compile", "command": "mvn -q -DskipTests compile",
             "exitCode": 0, "fresh": True},
            {"phase": "tests", "command": "mvn -q test",
             "exitCode": 0, "fresh": True},
        ],
    }, ensure_ascii=False, indent=2),
    "changed-line-coverage.json": json.dumps({
        "total": 330, "covered": 287, "missed": 43, "percent": 87,
        "scope": "changed", "method": "coverage/lcov.info",
        "files": [{"file": "PersonController.java", "total": 120,
                   "covered": 110, "missed": 10}],
    }, ensure_ascii=False, indent=2),
    "test-effectiveness.json": json.dumps({
        "required": True, "outcome": "pass", "cases": [{
            "name": "越权请求被拒", "file": "PersonController.java",
            "mutation": "临时去掉角色校验", "testCommand": "mvn -q -Dtest=PersonControllerTest test",
            "redObserved": True, "restored": True, "greenObserved": True,
            "greenExitCode": 0, "evidence": "review/logs/effectiveness-red.log",
        }],
    }, ensure_ascii=False, indent=2),
    "runtime-check.json": json.dumps({
        "required": True, "outcome": "pass", "checks": [
            {"kind": "console", "status": "pass", "detail": "0 error / 0 warning"},
            {"kind": "network", "status": "pass", "detail": "关键请求状态码正确"},
            {"kind": "a11y", "status": "pass", "detail": "键盘与标签检查通过"},
            {"kind": "security", "status": "pass", "detail": "越权与非法输入用例通过"},
            {"kind": "observability", "status": "pass", "detail": "requestId 与超时存在"},
            {"kind": "performance", "status": "pass", "detail": "LCP 2.1s / CLS 0.03"},
        ],
    }, ensure_ascii=False, indent=2),
    "auto-run.json": json.dumps({
        "outcome": "pass", "summary": "自动验证通过", "stack": "maven",
        "compile": {"failed": 0}, "tests": {"counts": {"total": 24, "passed": 24,
                                                       "failed": 0, "skipped": 0}},
    }, ensure_ascii=False, indent=2),
    "integration.json": json.dumps({
        "outcome": "pass", "summary": "通过", "baseUrl": "http://localhost:18090",
        "cases": [{"name": "health", "path": "/api/health", "ok": True,
                   "statuses": [200, 200, 200], "p50Ms": 4.2, "p95Ms": 5.1}],
        "boundary": "只验证可达性与状态码，不代表完整业务联调或容量结论",
    }, ensure_ascii=False, indent=2),
    "performance-baseline.json": json.dumps({
        "outcome": "pass", "summary": "已采集轻量基线", "repeat": 3,
        "cases": [{"name": "staff", "path": "/api/staff", "p50Ms": 18.0,
                   "p95Ms": 24.0, "samples": [16, 18, 24]}],
        "boundary": "小样本冒烟基线，不是压测、SLA 或生产性能结论",
    }, ensure_ascii=False, indent=2),
    "security-scan.json": json.dumps({
        "outcome": "pass", "summary": "已运行工具未发现阻断项",
        "checks": [{"name": "gitleaks", "status": "pass", "exitCode": 0},
                   {"name": "npm-audit", "status": "pass", "exitCode": 0}],
    }, ensure_ascii=False, indent=2),
    "traceability-candidates.json": json.dumps({
        "items": [
            {"requirement": "FR1-1", "code": "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:42",
             "evidence": "UT-01", "note": "高置信候选：编号显式出现，仍需人工确认", "confidence": "high"},
            {"requirement": "FR2-1", "code": "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonExportController.java:31",
             "evidence": "E2E-02", "note": "中置信候选：关键词匹配，需人工确认", "confidence": "medium"},
        ], "summary": "2 条候选映射",
    }, ensure_ascii=False, indent=2),
    "boundary-test-plan.json": json.dumps({
        "outcome": "planned", "summary": "已生成 8 条边界/属性测试建议（未执行）",
        "cases": [
            {"file": "PersonController.java", "scenario": "空值/缺省", "status": "未执行"},
            {"file": "PersonController.java", "scenario": "最大值", "status": "未执行"},
            {"file": "PersonExportController.java", "scenario": "重复提交/幂等", "status": "未执行"},
        ],
    }, ensure_ascii=False, indent=2),
    "copy-files.json": json.dumps({
        "items": [{"source": "PersonController.java", "target": "PersonExportController.java",
                   "similarity": 0.78, "method": "content-similarity"}],
        "summary": "1 个复制候选",
    }, ensure_ascii=False, indent=2),
    "release-record.json": json.dumps({
        "outcome": "partial", "summary": "已采集本地版本；发布冻结与 CI 状态未提供",
        "branch": "feature/F-DEMO", "shortHead": "dace704", "head": "dace704aaaa",
        "commitTime": "2026-11-25T23:20:00+08:00", "commitMessage": "feat: staff export",
        "tags": [], "freezeStatus": "unknown", "ciStatus": "unknown",
    }, ensure_ascii=False, indent=2),
    "observability-check.json": json.dumps({
        "outcome": "pass", "summary": "通过", "scannedFiles": 3, "findings": [],
        "boundary": "静态检查不能证明日志、指标和追踪已真实生效",
    }, ensure_ascii=False, indent=2),
    "next-actions.json": json.dumps({
        "actions": [
            {"action": "修复越权校验", "object": "E2E-07", "detail": "越权请求未被拒绝",
             "command": "mvn -q -Dtest=PersonControllerTest test", "owner": "开发同学", "blockedBy": []},
            {"action": "确认复制候选", "object": "PersonExportController.java",
             "detail": "与 PersonController.java 相似度 78%", "command": "",
             "owner": "评审人", "blockedBy": []},
        ], "summary": "2 条后续动作",
    }, ensure_ascii=False, indent=2),
    "differential-test.json": json.dumps({
        "outcome": "完成", "reason": "", "cases": 3,
        "diffs": [{"name": "人员分页", "kind": "body", "detail": "字段 name 不一致"}],
        "comparisons": [
            {"name": "人员分页", "method": "GET", "path": "/api/staff",
             "oldStatus": 200, "newStatus": 200, "bodyEqual": False,
             "bodyDiffFields": ["name"], "oldMedianMs": 18, "newMedianMs": 20,
             "deltaPct": 11.1},
            {"name": "慢接口", "method": "GET", "path": "/api/slow",
             "oldStatus": 200, "newStatus": 200, "bodyEqual": True,
             "bodyDiffFields": [], "oldMedianMs": 32, "newMedianMs": 76,
             "deltaPct": 137.5},
        ],
        "timing": {"oldTotalMs": 54, "newTotalMs": 96, "deltaPct": 77.8,
                   "thresholdPct": 20,
                   "slower": [{"name": "慢接口", "oldMedianMs": 32,
                               "newMedianMs": 76, "deltaPct": 137.5,
                               "thresholdPct": 20}]},
        "baseline": {"ref": "HEAD", "commit": "dace704"},
        "current": {"port": 60195},
    }, ensure_ascii=False, indent=2),
})

# **测试目标与测试范围** —— 演示「范围按代码改动算出来、没测到的改动也写出来」。
#
# ``test-targets.json`` 是技能交互时问用户得到的；``test-scope.json`` 是插件
# 按 git 改动算出来的（``hooks/test_scope.py``）。两者都是演示数据。
DEMO_TARGETS = {
    "backend": {
        "path": u"D:\\workspace\\demo\\ruoyi-backend",
        "launch": u"mvn spring-boot:run -pl ruoyi-admin -am",
        "baseUrl": u"http://localhost:8080",
        "auth": {
            "enabled": True,
            "type": u"jwt",
            "howToGet": u"用测试用户登录拿 token，不硬编码在配置里",
        },
    },
    "frontend": {
        "path": u"D:\\workspace\\demo\\ruoyi-ui",
        "launch": u"npm run dev",
        "baseUrl": u"http://localhost:80",
    },
    "browser": {
        "enabled": True,
        "manualLogin": True,
        "note": u"登录这一步由用户在宿主内置浏览器里手动完成",
    },
}

DEMO_SCOPE = {
    "backend": {
        "repoRoot": u"D:\\workspace\\demo\\ruoyi-backend",
        "changedFiles": [
            "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java",
            "ruoyi-system/src/main/java/com/ruoyi/system/service/system/PersonService.java",
            "ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java",
            "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonExportController.java",
        ],
        "modules": [
            {"name": "ruoyi-admin",
             "marker": "pom.xml",
             "changedFiles": [
                 "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java",
                 "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonExportController.java",
             ],
             "tests": ["ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java"],
             "commands": ["mvn -q -pl ruoyi-admin -am test -Dtest=PersonControllerTest"]},
            {"name": "ruoyi-system",
             "marker": "pom.xml",
             "changedFiles": [
                 "ruoyi-system/src/main/java/com/ruoyi/system/service/system/PersonService.java",
                 "ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java",
             ],
             "tests": ["ruoyi-system/src/test/java/com/ruoyi/system/service/system/PersonServiceTest.java"],
             "commands": ["mvn -q -pl ruoyi-system -am test -Dtest=PersonServiceTest"]},
        ],
        "suggestedTests": [
            "ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java",
            "ruoyi-system/src/test/java/com/ruoyi/system/service/system/PersonServiceTest.java",
        ],
        "untested": [
            "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonExportController.java",
        ],
        "commands": [
            "mvn -q -pl ruoyi-admin -am test -Dtest=PersonControllerTest",
            "mvn -q -pl ruoyi-system -am test -Dtest=PersonServiceTest",
        ],
        "stack": "java",
    },
    "frontend": {
        "repoRoot": u"D:\\workspace\\demo\\ruoyi-ui",
        "changedFiles": ["src/views/person/index.vue", "src/api/person.js"],
        "modules": [
            {"name": "(仓库根)", "marker": "package.json",
             "changedFiles": ["src/views/person/index.vue", "src/api/person.js"],
             "tests": ["src/views/person/__tests__/index.test.js"],
             "commands": ["npm test -- src/views/person/__tests__/index.test.js"]},
        ],
        "suggestedTests": ["src/views/person/__tests__/index.test.js"],
        "untested": ["src/api/person.js"],
        "commands": ["npm test -- src/views/person/__tests__/index.test.js"],
        "stack": "node",
    },
    "targets": DEMO_TARGETS,
}

SECTIONS = [
    {
        "key": "biz.prd", "label": "需求清洗",
        "headline": "澄清了人员分页查询的入参与越权口径。",
        "keyPoints": ["页大小上限待定"], "artifacts": ["PRD.md"],
        "markdown": "## 结论\n口径已澄清。\n\n## 澄清\n- 页大小上限按 100 封顶，需产品确认。\n",
    },
    {
        "key": "dev.code", "label": "增量编码",
        "headline": "新增人员分页查询接口 POST /system/person/list。",
        "keyPoints": ["新增 8 个文件", "既有用户列表接口零改动"],
        "artifacts": ["PRD.md", "plan.md"],
        "markdown": ("## 结论\n做完了。\n\n## 待用户确认\n"
                     "- 权限初始化脚本授权给哪个角色，需在实施阶段确定。\n"
                     "- 导出上限 5000 条是否需要可配置，需产品确认。\n"),
    },
    {
        # 收尾总结（`dev.delivery`）—— **四块**：结论 / 风险与遗留 /
        # 待用户确认 / 下一步。它们分别落到 0.1 / 12.3 / 13.1 / 12.4。
        #
        # **与证据对得上** —— 单测证据本次是有的（delivery.json 里给了 24 通过），
        # 收尾总结不能再说"单测证据未提供" —— 两处对不上会被读成编证据。
        "key": "dev.delivery", "label": "交付总结",
        "headline": "本次交付大部分可收，但 E2E 里的越权用例失败，需修复后再上。",
        "keyPoints": ["分页查询与导出已实现", "E2E-07 越权用例失败，待修复"],
        "artifacts": [],
        "markdown": ("## 结论\n\n"
                     "分页查询与批量导出已实现，编译、单元测试与变更行覆盖率证据齐备；"
                     "E2E 有一例失败（越权请求未被拒绝），修复后再上。\n\n"
                     "## 风险与遗留\n\n"
                     "- E2E-07 越权请求未被拒绝（失败），需修复越权校验后重跑 E2E。\n\n"
                     "## 待用户确认\n\n"
                     "- 导出上限 5000 条是否需要可配置，需产品确认。\n\n"
                     "## 下一步\n\n"
                     "- 修复越权校验并重跑 E2E，由开发同学负责。\n"),
    },
]


def _finding(severity, dimension, title, path, line, detail, suggestion,
             check_id="demo-rule"):
    return make_finding(severity=severity, category="bug", dimension=dimension,
                        title=title, path=path, line=line, checkId=check_id,
                        detail=detail, suggestion=suggestion)


def _results():
    """演示用的检视结果 —— 覆盖多个严重度与多个维度。"""
    findings = [
        _finding("critical", "architecture-redline",
                 "业务代码直接调用 Mapper 越过 Service 层",
                 "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57",
                 57,
                 "Controller 里注入并直接调用了 PersonMapper，跨过了 Service 的边界。",
                 "把数据访问收回 Service，Controller 只做参数与返回。",
                 "layering-violation"),
        _finding("high", "code-style",
                 "用 == 比较字符串",
                 "ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:91",
                 91, "Java 的 == 比较的是引用。", "改成 a.equals(b)。",
                 "string-equality"),
        _finding("high", "architecture-complexity",
                 "方法过长，混合了参数校验、分页与结果拼装",
                 "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:63",
                 63, "单方法超过 120 行，分支超过 8 个。",
                 "拆成校验 / 查询 / 拼装三段。", "method-too-long"),
        _finding("medium", "code-style",
                 "响应字段没有用驼峰命名",
                 "ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:44",
                 44, "响应 Map 里放了 user_name 这类下划线字段。",
                 "统一成驼峰。", "api-a6"),
        _finding("low", "architecture-complexity",
                 "定时器用完没有清理",
                 "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:12",
                 12, "setInterval 没有对应的 clearInterval。", "补上清理。",
                 "front-rule002"),
    ]
    # **一条问题只归一条规则** —— 重复计入会让"检出数"与严重度分布对不上。
    return [
        make_rule_result("api-spec", "API 技术规范",
                         findings=[findings[1], findings[3], findings[4]],
                         files_scanned=18),
        make_rule_result("system-architecture-redline", "系统架构红线规范",
                         findings=[findings[0], findings[2]], files_scanned=18),
    ]


def _stats():
    file_list = [
        {"path": "ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java",
         "status": "added", "added": 186, "deleted": 0},
        {"path": "ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java",
         "status": "modified", "added": 42, "deleted": 17},
        {"path": "ruoyi-admin/src/main/java/com/ruoyi/web/service/system/PersonService.java",
         "status": "added", "added": 128, "deleted": 0},
        {"path": "ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java",
         "status": "added", "added": 64, "deleted": 0},
        {"path": "ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java",
         "status": "added", "added": 96, "deleted": 0},
    ]
    return {
        "scope": "changed",
        "scannedFiles": 18,
        "rulesTotal": 54,
        "rulesFailed": 2,
        "findingsBySeverity": {"critical": 1, "high": 2, "medium": 1, "low": 1, "info": 0},
        "findingsByDimension": {"code-style": 3, "architecture-complexity": 1,
                                "cloud-architecture": 0, "architecture-redline": 1},
        "totalFiles": 18,
        "filesInScope": [item["path"] for item in file_list],
        "fileList": file_list,
        "changeScale": {"files": 5, "added": 516, "deleted": 17},
    }


def _write(path, text):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with io.open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _write_bytes(path, blob):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    handle = open(path, "wb")
    try:
        handle.write(blob)
    finally:
        handle.close()


# **耗时账本** —— 演示「测试耗时与命令日志」这一章。
#
# 条数给到 14 条（超过一页 10 条），好演示分页与按状态/阶段筛选。
DEMO_TIMELINE = []
for _index in range(14):
    _status = ["ok", "ok", "ok", "failed", "ok", "timeout",
               "ok", "skipped", "ok", "ok", "ok", "running",
               "ok", "ok"][_index]
    _phase = ["compile", "compile", "test", "test", "test",
              "service", "service", "service", "e2e", "e2e",
              "verify", "verify", "compare", "compare"][_index]
    DEMO_TIMELINE.append({
        "step": u"步骤 %d · mvn -q -pl ruoyi-admin -am test" % (_index + 1),
        "phase": _phase,
        "status": _status,
        "startedAt": "2026-11-16T18:%02d:%02d" % (20 + _index, _index),
        "endedAt": "2026-11-16T18:%02d:%02d" % (20 + _index, _index + 30),
        "durationSeconds": 30.0 + _index * 17.5,
        "detail": u"退出码 %d" % (0 if _status == "ok" else 1),
    })


def main():
    if os.path.isdir(FEATURE_DIR):
        shutil.rmtree(FEATURE_DIR, ignore_errors=True)
    _write(os.path.join(FEATURE_DIR, "PRD.md"), PRD)
    _write(os.path.join(FEATURE_DIR, "plan.md"), PLAN)
    # Hook 事件流水 —— 看板状态每次推进追加一条（见 board_core/runtime.py）。
    _write(os.path.join(FEATURE_DIR, "hooks.ndjson"),
           u"".join(json.dumps(item, ensure_ascii=False) + u"\n" for item in HOOK_EVENTS))
    _write(os.path.join(FEATURE_DIR, "review", "delivery.json"),
           json.dumps(OVERRIDE, ensure_ascii=False, indent=2))
    # **被引用的证据文件真的写出来** —— 报告只显示项目里真实存在的文件。
    for name, text in DEMO_FILES.items():
        _write(os.path.join(FEATURE_DIR, name), text)
    # **约定证据产物** —— 插件会自动收编进报告。
    for name, text in DEMO_EVIDENCE.items():
        _write(os.path.join(FEATURE_DIR, "review", "evidence", name), text)
    # 演示截图 —— 两张不同底色的占位图，肉眼能看出是"两张不同的图"。
    for name, rgb in (("list-p2.png", (0xEE, 0xF3, 0xFA)),
                      ("list-empty.png", (0xF6, 0xF1, 0xE8))):
        _write_bytes(os.path.join(FEATURE_DIR, "review", "evidence", "screenshots", name),
                     _png(320, 180, rgb, bar_rgb=(0x6B, 0x7A, 0x8F), bar_height=14))
    # **测试范围** —— 演示"范围按代码改动算出来、没测到的改动也写出来"。
    _write(os.path.join(FEATURE_DIR, "review", "test-targets.json"),
           json.dumps(DEMO_TARGETS, ensure_ascii=False, indent=2))
    _write(os.path.join(FEATURE_DIR, "review", "test-scope.json"),
           json.dumps(DEMO_SCOPE, ensure_ascii=False, indent=2))
    # **耗时账本** —— 演示「测试耗时与命令日志」这一章（按阶段汇总 + 命令明细）。
    # 条数故意给多（超过一页），好演示分页与筛选。
    _write(os.path.join(FEATURE_DIR, "review", "timeline.json"),
           json.dumps(DEMO_TIMELINE, ensure_ascii=False, indent=2))

    results = _results()
    stats = _stats()
    summary = review_run.build_summary(results, stats, sections=SECTIONS,
                                       files=stats["filesInScope"])
    data = {
        "featureId": FEATURE_ID,
        "generatedAt": "2026-11-25T23:40:00",
        "featureDir": FEATURE_DIR,
        "repoRoot": "",
        "sections": SECTIONS,
        "review": {
            "runId": "demo-run-001",
            "startedAt": "2026-11-16T18:20:11",
            "finishedAt": "2026-11-16T18:21:02",
            "results": results,
            "stats": stats,
            "summary": summary,
            "gitState": {"head": "dace704aaaa", "shortHead": "dace704",
                         "branch": "feature/F-DEMO", "dirtyFiles": 5},
        },
    }
    model = delivery.build_model(data, feature_dir=FEATURE_DIR)
    delivery.write_delivery_artifacts(FEATURE_DIR, model)
    html = report.render_html(data)
    _write(os.path.join(FEATURE_DIR, "review.html"), html)

    print(os.path.join(FEATURE_DIR, "review.html"))
    print(os.path.join(FEATURE_DIR, "AI_DELIVERY_REPORT.md"))
    print(os.path.join(FEATURE_DIR, "AI_DELIVERY_REPORT.json"))


if __name__ == "__main__":
    main()
