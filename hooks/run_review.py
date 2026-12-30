#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编码完成后跑一次代码检视，产物落进 feature 目录。

## 它做什么

1. 确认编码节点已完成（看板 checkpoint 推到 ``dev.code``）；
2. 找到代码仓库（优先 ``--repo``，否则读各节总结里的 ``repoRoot``）；
3. 用**插件自己的 Python 扫描器**跑一遍检视
   （规则是框架脚本规则的移植版，判定口径逐条对齐）；
4. 基于结果**机械生成**一份检视总结；
5. 把结果与总结落进 feature 目录，并生成**自包含的报告页**。

## 不依赖框架

这套流程**不需要装 ``crv``** —— 规则、扫描、总结、报告页全在插件里。
产物都在 feature 目录里：

- ``flow.json`` —— 本地流程记录（各节点总结 + 这次检视）；
- ``review/review.json`` —— 检视原始结果；
- ``review/summary.json`` —— 检视总结（宿主 agent 可以覆盖它）；
- ``review.html`` —— 自包含报告页（双击就能看，页面上能下载 Markdown）；
- ``CODE_REVIEW.md`` —— 人读的报告。

## 为什么总结是"机械生成"的

总结内容只有宿主 agent 知道（它这轮判断了什么）。
所以这里的总结是**机器口径**：问题数量、严重程度分布、最严重的几条。
它满足"结论先行、有主次、不要废话"，但**不代替 agent 的判断** ——
agent 可以用自己的总结覆盖（``--summary <你的总结.json>``）。

## 范围

**工作区未提交改动**（暂存区 + 工作区 + 未跟踪文件）。
编码完就提交的场景下这里会扫不到东西 —— 那种情况要显式传 ``--files``。

## 用法

```
python hooks/run_review.py --feature "<特性名>" [--repo <代码仓库根>] [--files a,b] [--summary 总结.json] [--json]
```

## 规则范围（`board_core/review/review_config.json`）

**开关是配置文件，不是环境变量** —— 改配置即生效：

- `rules.enabled` —— **规则 id 清单**，只开放清单里的规则（优先级高于 `allRules`）；
- `allRules: true`（默认）—— 开放全部规则包；
- `allRules: false` —— **只开放「明文密码检测」一条规则**（`plaintext-password`）。

开关作用在加载层：清单外的规则根本不会跑，`review.json` / `review.html` /
`CODE_REVIEW.md` 里都只剩清单里那些；实际范围随产物落盘（`review.json` 的
`ruleScope` 与 `ruleScopeSource`），后续 `refresh_report.py` 重渲染也是同一口径。
配置写坏时按默认开全部，并把原因写进报告。

## 版本与编码

只用标准库，**要求 Python 3.7+**。
stdout 一律输出 ASCII 转义的 JSON（``--json`` 时）。
"""

import io
import json
import os
import sys
import time

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core import summary as summary_contract  # noqa: E402 - 需要在 sys.path 调整之后
from board_core.review import run as review_run  # noqa: E402 - 同上

STRING_TYPES = summary_contract.STRING_TYPES


def emit(stream, text):
    """往 stdout / stderr 写文本。"""
    text = summary_contract.to_text(text)
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


# **证据产物 → 展示名** —— 与 ``board_core/review/evidence.py`` 的约定表同源。
_EVIDENCE_LABELS = {
    "compile": "编译构建",
    "unitTest": "单元测试",
    "e2eTest": "E2E 测试",
    "coverage": "变更行覆盖率",
    "acceptance": "验收标准",
    "scenarios": "业务场景",
    "traceability": "需求追溯",
    "propertyTest": "属性测试（幂等 / 边界）",
    "differentialTest": "差分测试（与既有实现）",
    "independentReview": "独立代码评审",
    "qualityFloor": "质量底线",
    "freshVerification": "新鲜验证",
    "testEffectiveness": "测试有效性",
    "runtimeCheck": "运行时与安全检查",
    "autoRun": "自动编译/测试",
    "integration": "真实环境联调",
    "performanceBaseline": "轻量性能基线",
    "securityScan": "依赖/密钥安全扫描",
    "boundaryTestPlan": "边界/属性测试计划",
    "copyFiles": "复制文件候选",
    "releaseRecord": "版本与发布记录",
    "observabilityCheck": "可观测性静态检查",
    "nextActions": "结构化后续动作",
    "environment": "验证环境",
    # **浏览器端到端** —— 宿主 agent 用内置浏览器跑的那一轮（不是门禁必需类）。
    "browserTest": "浏览器端到端测试",
}


def _print_evidence_hint(feature_dir, repo_root):
    """告诉宿主 agent：**证据怎么补、落哪、该跑什么命令**。

    **只写事实** —— 探测不到构建入口就明说"没有可跑的命令"，不编。
    """
    try:
        from board_core.review import evidence as review_evidence
    except Exception:
        return
    try:
        detected = review_evidence.detect_commands(repo_root)
    except Exception:
        detected = {}

    evidence_dir = os.path.join(feature_dir, "review", "evidence")
    template_path = os.path.join(PLUGIN_ROOT, "board_core", "review",
                                 "delivery.template.json")

    emit(sys.stdout, "交付报告里拿不到的证据（验收裁定、独立评审、单测/E2E）"
                     "默认显示「未提供」。补法有两种：\n")
    emit(sys.stdout, "  ① **落证据产物**（推荐，插件会自动收编进报告）：\n")
    emit(sys.stdout, "     目录：%s\n" % evidence_dir)
    for name in sorted(review_evidence.EVIDENCE_FILES):
        key = review_evidence.EVIDENCE_FILES[name]
        label = _EVIDENCE_LABELS.get(key) or key
        if name == "coverage-summary.json":
            label = "行覆盖率（范围未声明）"
        elif name == "coverage.xml":
            label = "全量行覆盖率"
        emit(sys.stdout, "       %-24s → %s\n" % (name, label))
    emit(sys.stdout, "  ② **人工补写结论**：%s\n"
                     "     模板：%s\n"
                     "     人工写的优先级**高于**自动收编 —— 同名以人工为准。\n"
                     % (os.path.join(feature_dir, "review", "delivery.json"),
                        template_path))
    emit(sys.stdout, "  ③ **本项目压根没有的证据类别**：写 %s\n"
                     "     {\"classes\": [\"e2eTest\"], \"reason\": \"...\"} —— "
                     "整类不出现，门禁也认这个。\n"
                     % os.path.join(evidence_dir, "not-applicable.json"))
    emit(sys.stdout, "  ④ **测试前置条件**（启动方式 / 接口权限 / 认证信息 / 环境资源）：写 %s\n"
                     "     {\"backend\": {\"path\": \"...\", \"launch\": \"...\", "
                     "\"baseUrl\": \"...\", \"auth\": {\"enabled\": true, "
                     "\"type\": \"jwt\", \"howToGet\": \"...\"}}, "
                     "\"frontend\": {...}, \"browser\": {...}, "
                     "\"codeRef\": {\"branch\": \"...\", \"commit\": \"...\"}, "
                     "\"envName\": \"...\", "
                     "\"envResources\": [{\"type\": \"ddl\", \"name\": \"...\", "
                     "\"howToCreate\": \"...\", \"check\": \"...\"}]} —— "
                     "**问过用户才写，别猜**；没问过就留空。\n"
                     "     envResources 是只能走流水线手工建的资源（DDL / ES 索引 / "
                     "Kafka topic…）：**清单里不写「已就绪」** —— 就绪状态以 "
                     "review/evidence/env-probe.json 的探测结果为准；"
                     "没建好就把受影响用例记「未执行」，**不 mock**。\n"
                     % os.path.join(feature_dir, "review", "test-targets.json"))
    emit(sys.stdout, "  ⑤ **未执行的用例**（有就写）：review/evidence/skipped-tests.json\n"
                     "     {\"cases\": [{\"name\": \"...\", \"reason\": \"...\", "
                     "\"blockedBy\": [\"env:ddl:<资源名>\"]}], "
                     "\"blockedClasses\": {\"unitTest\": {\"reason\": \"...\", "
                     "\"blockedBy\": [\"env:ddl:<资源名>\"]}}} —— "
                     "**逐条写清楚哪几条没跑、为什么**；报告 0.4 会逐条列。\n"
                     "     blockedClasses 的键是**证据类别名**（compile / unitTest / "
                     "e2eTest / runtimeCheck / abCompare / browserTest）；"
                     "**门禁类别必须带 blockedBy**（env:<类型>:<资源名> 指回未就绪资源，"
                     "或 code:missing-writer / code:missing-data-template / "
                     "code:dependency-failed / code:budget-exceeded / "
                     "code:repo-unavailable 写清代码缺口或编排原因；"
                     "**被测项目不在本机**就用 code:repo-unavailable），"
                     "只写一句原因不算正当未执行；abCompare / browserTest 写清 reason 就行。\n")
    emit(sys.stdout, "  ⑥ **本次测试方案**（跑之前定下的）：review/test-plan.md\n"
                     "     五块：测什么 / 判定标准 / 明确不测 / 回归范围 / 阻塞项 —— "
                     "没有的写「无」。\n")
    emit(sys.stdout, "  ⑦ **浏览器端到端**用宿主 agent 的**内置浏览器**跑 —— "
                     "遇登录让**用户手动完成**，把手动步骤记进 "
                     "`browser-test.json` 的 `manualSteps`，报告里会写明是人做的。\n")
    emit(sys.stdout, "  ⑧ **截图前先说清要完成的页面**（路径/URL，写进 `browser-test.json` "
                     "的 `page`）—— 读者要知道这张图拍的是哪一页。\n"
                     "     **画面别被挡住**：弹窗 / 遮罩层 / 悬浮提示 / cookie 横幅 / "
                     "骨架屏 / 开发者工具面板压着页面，**都要避开**；能关的先关，"
                     "关不掉的换个画面，实在避不开就别拿这张当证据。\n")

    stack = detected.get("stack") or ""
    if stack and stack != u"未识别":
        emit(sys.stdout, "\n  本次仓库探测到的构建入口（%s）：\n" % stack)
        for key, caption in (("compile", "编译"), ("unitTest", "单元测试"),
                             ("e2e", "E2E")):
            commands = detected.get(key) or []
            for command in commands:
                emit(sys.stdout, "    %s：`%s`\n" % (caption, command))
    else:
        emit(sys.stdout, "\n  **没探测到可识别的构建入口** —— "
                         "没有可跑的命令，别编。\n")


def parse_args(argv):
    """极简参数解析（不想为一个脚本引入 argparse）。"""
    parsed = {
        "feature": None,
        "project_dir": None,
        "repo": None,
        "files": None,
        "summary": None,
        "json": False,
    }
    mapping = {
        "--feature": "feature",
        "--project-dir": "project_dir",
        "--repo": "repo",
        "--files": "files",
        "--summary": "summary",
    }
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in mapping:
            value = argv[index + 1] if index + 1 < len(argv) else ""
            parsed[mapping[token]] = value.strip()
            index += 2
            continue
        if token == "--json":
            parsed["json"] = True
            index += 1
            continue
        if token.startswith("--") and "=" in token:
            key, value = token[2:].split("=", 1)
            if key in mapping:
                parsed[mapping[key]] = value.strip()
            index += 1
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    """项目目录（插件状态所在的地方）。"""
    raw = args.get("project_dir") or os.environ.get("PROJECT_DIR") or os.environ.get("PROJECT_CODE")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def find_repo_root(args, feature_dir):
    """代码仓库根。

    优先 ``--repo``；否则从各节总结里的 ``repoRoot`` 取（agent 写总结时给了就有）。
    """
    if args.get("repo"):
        return os.path.normpath(args["repo"])
    summaries_dir = os.path.join(feature_dir, "summaries")
    if not os.path.isdir(summaries_dir):
        return None
    for name in sorted(os.listdir(summaries_dir)):
        if not name.endswith(".json"):
            continue
        raw = summary_contract.read_json(os.path.join(summaries_dir, name))
        if not isinstance(raw, dict):
            continue
        body = raw.get("section") if isinstance(raw.get("section"), dict) else raw
        repo_root = body.get("repoRoot") if isinstance(body, dict) else None
        if isinstance(repo_root, STRING_TYPES) and repo_root.strip():
            return os.path.normpath(repo_root.strip())
    return None


def collect_sections(feature_dir, done):
    """把各节总结读出来（总体结论里的"实现了什么功能"与"遗留项"来自它们）。

    **收尾节（交付总结）也要算进来** —— 它不是看板节点，
    看板已完成节点（``done``）里没有它；但它入库了就是这次流程的一部分。
    少了它，"交付结论"会退回编码节点的一句话，第 6 章的「收尾结论」档
    也会整段掉出去 —— 与 ``report.recompute_overall`` 的口径必须一致。

    **入库时间与当时的代码版本要从流程记录里带出来** ——
    这两个字段是入库时（``summary_store.py``）写进 ``flow.json`` 的，
    总结文件本身没有。少带就会在下面 ``merge_section`` 覆盖时抹掉，
    报告页上的"入库于 X；对应代码版本 Y"就没了。
    """
    flow = review_run.load_flow(feature_dir)
    known = {}
    for item in (flow.get("sections") or []):
        if isinstance(item, dict) and item.get("key"):
            known[item["key"]] = item

    # 收尾节：文件在才算（没写就不能凭空造一节出来）。
    nodes = list(done)
    delivery_path = summary_contract.summary_path(
        feature_dir, summary_contract.DELIVERY_SECTION_ID)
    if os.path.exists(delivery_path) \
            and summary_contract.DELIVERY_SECTION_ID not in [n["id"] for n in nodes]:
        nodes.append(summary_contract.delivery_node())

    sections = []
    for node in nodes:
        raw = summary_contract.read_json(
            summary_contract.summary_path(feature_dir, node["id"]))
        if not isinstance(raw, dict):
            continue
        body = raw.get("section") if isinstance(raw.get("section"), dict) else raw
        parsed, _ = summary_contract.parse_summary(raw)
        if parsed is None:
            continue
        section = {
            "key": node["id"],
            "label": node["label"],
            "headline": parsed["headline"],
            "markdown": parsed["markdown"],
        }
        if parsed.get("keyPoints"):
            section["keyPoints"] = parsed["keyPoints"]
        if parsed.get("artifacts"):
            section["artifacts"] = parsed["artifacts"]
        # 入库时间与代码版本 —— 从流程记录里带过来，别被覆盖掉。
        old = known.get(node["id"]) or {}
        if old.get("storedAt"):
            section["storedAt"] = old["storedAt"]
        if old.get("gitHead"):
            section["gitHead"] = old["gitHead"]
        sections.append(section)
    return sections


def load_agent_summary(path):
    """读宿主 agent 自己写的总结（覆盖机器总结）。"""
    if not path:
        return None
    raw = summary_contract.read_json(path)
    if not isinstance(raw, dict):
        return None
    return raw


def _write_archguard_context(feature_dir, repo_root, deploy_unit):
    """把 archguard 规则包要的编译上下文落盘（``review/archguard-context.json``）。

    **规则在扫描时读它** —— 发布单元编码是「有没有资格查这 8 条 CAR 规则」
    的前提；编译目录用来把字节码交给 archguard（ArchUnit 要字节码，
    源码文本算不出组件度量）。

    编译目录按常见布局**探测**：``BOOT-INF/classes`` / ``target/classes`` 优先，
    拿不到就留空 —— **不编路径**，规则会如实判「未完成」。

    失败**不阻塞检视**：这条规则查不了，其它规则照跑。
    """
    payload = {
        "deployUnit": deploy_unit or "",
        "compileDir": _detect_compile_dir(repo_root),
        "repoRoot": repo_root,
    }
    target = os.path.join(feature_dir, "review", "archguard-context.json")
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with io.open(target, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
    except Exception as error:
        emit(sys.stderr, "[run_review] 写不进 archguard 上下文：%s\n" % error)
    return payload


def _detect_compile_dir(repo_root):
    """编译产物目录 —— 只认已有的常见布局，都找不到返回空串。"""
    candidates = [
        "BOOT-INF/classes",
        os.path.join("target", "classes"),
        os.path.join("build", "classes", "java", "main"),
        "classes",
    ]
    for relative in candidates:
        full = os.path.join(repo_root, relative)
        if os.path.isdir(full):
            return full
    return ""


def _write_test_scope(feature_dir, repo_root):
    """按本次代码改动算测试范围并落盘（``review/test-scope.json``）。

    **测试阶段照着它跑** —— 范围是算出来的，不是临场决定的。

    失败**不阻塞检视**：算不出范围就当没算过，报告里会如实写「未提供」。
    """
    try:
        from board_core.review import testscope as review_testscope
    except Exception:
        return None
    try:
        targets = review_testscope.read_targets(feature_dir)
    except Exception:
        targets = {}
    backend = targets.get("backend") or {}
    frontend = targets.get("frontend") or {}
    backend_repo = backend.get("path") if isinstance(backend, dict) else ""
    if not backend_repo:
        backend_repo = repo_root
    frontend_repo = frontend.get("path") if isinstance(frontend, dict) else ""
    try:
        scope, path = review_testscope.compute_scope(
            feature_dir, backend_repo=backend_repo, frontend_repo=frontend_repo)
    except Exception:
        return None
    return path


def main(argv):
    args = parse_args(argv)

    feature = args.get("feature") or os.environ.get("FEATURE_ID")
    if not feature:
        emit(sys.stderr, "[run_review] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1

    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[run_review] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1

    state = summary_contract.read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))
    if not isinstance(state, dict):
        emit(sys.stderr, "[run_review] 读不到 state.json，本次不跑检视\n")
        return 0
    features = state.get("features")
    record = features.get(feature) if isinstance(features, dict) else None
    if not isinstance(record, dict):
        emit(sys.stderr, "[run_review] state.json 里没有 feature %s\n" % feature)
        return 0
    checkpoint = record.get("checkpoint")
    if not isinstance(checkpoint, STRING_TYPES) or not checkpoint:
        return 0

    board = summary_contract.load_board()
    if board is None:
        emit(sys.stderr, "[run_review] 看板配置读不到，本次不跑检视\n")
        return 0

    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    # **整个 Test 阶段都不启用 → 本轮没有检视节点** ——
    # 代码检视（``test.review``）是 Test 阶段的节点；Test 阶段不启用时
    # 不该产出 ``review.json`` / 报告页（口径见 ``board_core/review/teststage``）。
    try:
        from board_core.review import teststage
        test_stage_absent = teststage.test_stage_absent(feature_dir)
    except Exception:
        test_stage_absent = False
    if test_stage_absent:
        emit(sys.stdout,
             "本轮未启用 Test 阶段（创建特性时一个 Test 节点都没勾）—— "
             "没有代码检视节点，这次不跑检视、不生成报告。\n")
        return 0

    done = summary_contract.completed_nodes(board, checkpoint)
    done_ids = [node["id"] for node in done]
    # 流程记录里"该有哪几节"的中文名（收尾节也在其中）。
    delivery_labels = dict((node["id"], node["label"]) for node in done)
    delivery_labels[summary_contract.DELIVERY_SECTION_ID] = summary_contract.DELIVERY_SECTION_LABEL
    if "dev.code" not in done_ids:
        emit(sys.stdout, "编码节点还没完成（当前：%s），这次不跑检视。\n" % checkpoint)
        return 0

    repo_root = find_repo_root(args, feature_dir)
    if not repo_root:
        emit(sys.stderr,
             "[run_review] 找不到代码仓库根 —— 传 --repo <目录>，"
             "或在某一节总结里写 \"repoRoot\"。\n")
        return 1
    if not os.path.isdir(repo_root):
        emit(sys.stderr, "[run_review] 代码仓库不存在：%s\n" % repo_root)
        return 1

    # 项目编码：**统一口径**（宿主载荷 → 本地缓存 → 环境变量 → 记录 → 目录名）。
    # 缓存里是 hook 写下的宿主编码 —— CLI 侧靠它与 collect / require 对齐。
    project_code = summary_contract.resolve_project_code(project_dir)
    deploy_unit = None
    for node in done:
        raw = summary_contract.read_json(summary_contract.summary_path(feature_dir, node["id"]))
        if not isinstance(raw, dict):
            continue
        body = raw.get("section") if isinstance(raw.get("section"), dict) else raw
        if isinstance(body, dict) and body.get("deployUnit"):
            deploy_unit = body["deployUnit"]
            break

    # **测试节点写的用户上下文也收** —— 发布单元在 test 阶段是必需信息，
    # 编码节点没写总结时，它就是唯一来源。
    if not deploy_unit:
        context_payload = summary_contract.read_json(
            os.path.join(feature_dir, "review", "test-context.json"))
        if isinstance(context_payload, dict):
            deploy_unit = context_payload.get("deployUnit") or ""

    # archguard 规则包要的编译上下文 —— **落盘**：规则在检视进程里跑，
    # 只传一个环境变量在跨进程/重渲染时就会丢。
    try:
        _write_archguard_context(feature_dir, repo_root, deploy_unit or "")
    except Exception as error:
        emit(sys.stderr, "[run_review] archguard 上下文写入失败（不影响其它规则）：%s\n" % error)

    context = {
        "subProduct": project_code or "",
        "deployUnit": deploy_unit or "",
        "workspace": project_dir,
    }

    # 流程标识：与 collect_summary.py / require_summary.py 同一份口径 ——
    # 算成另一个 key 的话，同一次流程会分裂成两条（实测踩过）。
    flow_key = summary_contract.build_flow_key(
        feature_dir, feature, project_code, os.path.basename(project_dir))

    files = None
    if args.get("files"):
        files = [item.strip() for item in args["files"].split(",") if item.strip()]

    # ── 1. 跑检视（插件自己的 Python 扫描器） ──────────────────────────
    run = review_run.run_review(repo_root, feature_dir=feature_dir,
                                context=context, files=files)
    findings = review_run.collect_findings(run["results"])

    # ── 2. 各节点总结（总体结论要用它们） ──────────────────────────────
    # **收尾节（交付总结）也在这里面** —— 它不是看板节点，
    # 看板已完成节点里没有它，但入库了就是这次流程的一部分（见 collect_sections）。
    sections = collect_sections(feature_dir, done)

    # ── 3. 总结（机器生成；宿主给了自己的就用宿主的） ──────────────────
    summary = review_run.build_summary(
        run["results"], run["stats"],
        sections=sections,
        files=run["stats"].get("filesInScope") or [])
    agent_summary = load_agent_summary(args.get("summary"))
    summary = review_run.apply_agent_summary(summary, agent_summary)

    # ── 4. 各节点总结并进本地流程记录 ──────────────────────────────────
    # **该交哪几节**：看板已完成的节点 + 收尾节（交付总结）。
    # 这次跑完检视，收尾总结就变成必需 —— 流程记录里先把它记下来，
    # 报告页才能点出"还缺一节交付总结"。
    required_ids = list(done_ids)
    if summary_contract.DELIVERY_SECTION_ID not in required_ids:
        required_ids.append(summary_contract.DELIVERY_SECTION_ID)
    for section in sections:
        review_run.merge_section(
            feature_dir, section,
            context=context,
            required_sections=required_ids,
            flow_key=flow_key,
            required_labels=delivery_labels,
        )

    # ── 4.5 测试范围（按本次改动算） ─────────────────────────────────────
    # **中间版报告里就带着范围** —— 不用等到测试节点才知道该测什么。
    _write_test_scope(feature_dir, repo_root)

    # ── 4.6 代码生成后的可信验证（不改变前置流程） ──────────────────────
    # 规则扫描回答“确定性规则有没有命中”；独立审查包回答“实现是否满足
    # 需求/计划、审查者能否独立挑战作者结论”。插件只打包，语义判断仍由
    # 宿主 agent / 独立 reviewer 完成。
    post_verify_result = None
    review_package = None
    try:
        from board_core.review import postverify
        from board_core.review import postverify_actions
        post_verify_result = postverify_actions.run_extended_checks(
            feature_dir, repo_root, stage="code", write_coverage=True)
        review_package = postverify.build_independent_review_package(
            feature_dir, repo_root, review=run, base=None)
    except Exception as error:
        emit(sys.stderr, "[run_review] 代码后验证准备失败（不阻塞检视）：%s\n" % error)

    # ── 5. 落盘 + 出报告页 ─────────────────────────────────────────────
    # **与 refresh_report.py 互斥** —— 两者写同一批产物，共用一把锁，
    # 免得交叉写出半张页面（原子写保证不写坏，但避免内容前后不一致）。
    # 锁拿不到就报错退出，**不降级成无锁写**。
    try:
        from board_core.review import report as review_report
        with review_report.report_lock(feature_dir):
            artifacts = review_run.write_review_artifacts(feature_dir, run, summary,
                                             section_order=required_ids,
                                             flow_key=flow_key)
    except ValueError as error:
        emit(sys.stderr, "[run_review] %s\n" % error)
        return 1
    except Exception as error:
        # **报告页渲染失败不该让整轮白跑** —— 检视本身已经做完了，
        # ``review.json`` / ``summary.json`` 也在崩之前就落盘了（顺序见
        # ``board_core/review/run.py``）。以前这里只接 ``ValueError``，
        # 一个 ``TypeError``（例如手写的 ``differential-test.json`` 里
        # ``oldMs`` 写成数字而不是列表）就冲出去，整轮 280 秒全白跑，
        # 只留下「报告页没出来」这个现象，看不出是渲染阶段的问题。
        #
        # 现在：把原因写进产物（``review/evidence/report-render-error.json``），
        # 保住已落盘的产物，退出码非 0（**如实说没生成报告页**，
        # 但不要再让人以为检视没做）。
        import traceback
        detail = u"%s: %s" % (type(error).__name__, error)
        emit(sys.stderr,
             "[run_review] **报告页没生成**（检视结论已落盘）：%s\n"
             u"  已保留：review.json、summary.json；缺的是报告页 / Markdown / 交付产物。\n"
             u"  原因已写进 review/evidence/report-render-error.json。\n"
             % detail)
        try:
            from board_core.review import safewrite
            safewrite.atomic_write_json(
                os.path.join(feature_dir, "review", "evidence",
                             "report-render-error.json"),
                {"failedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                 "stage": "report-render",
                 "error": detail,
                 "traceback": traceback.format_exc(),
                 "keptArtifacts": ["review/review.json", "review/summary.json"],
                 "note": u"检视本身已完成，缺的是报告页与交付产物；"
                         u"修掉这个错误后重跑 run_review.py 即可补出报告页。"})
        except Exception:
            pass
        return 1

    try:
        from board_core.review import process
        process.append_event(feature_dir, "review.completed", "代码检视完成",
                             runId=run["runId"], findings=len(findings),
                             independentReviewPackage=review_package.get("package") if review_package else "")
    except Exception:
        pass

    payload = {
        "ok": True,
        "feature": feature,
        "flowKey": flow_key,
        "repoRoot": repo_root,
        "runId": run["runId"],
        # **本次开放了哪些规则 / 是怎么定的** —— all / plaintext-password
        "ruleScope": run.get("ruleScope") or "",
        "ruleScopeSource": run.get("ruleScopeSource") or "",
        "ruleScopeConfig": run.get("ruleScopeConfig") or "",
        "verdict": summary["verdict"],
        "headline": summary["headline"],
        "totalFindings": len(findings),
        "scannedFiles": run["stats"].get("scannedFiles") or 0,
        "legacyIssues": run.get("legacyIssues") or 0,
        "artifacts": artifacts,
        "postVerify": {
            "qualityFloor": ((post_verify_result or {}).get("records", {}).get("base", {})
                             .get("qualityFloor")),
            "verification": ((post_verify_result or {}).get("records", {}).get("base", {})
                             .get("verification")),
            "paths": (post_verify_result or {}).get("paths") or {},
        },
        "independentReviewPackage": review_package.get("package") if review_package else "",
    }

    if args.get("json"):
        emit(sys.stdout, json.dumps(payload, ensure_ascii=True, indent=2))
        return 0

    emit(sys.stdout, "代码检视完成：%s\n" % summary["headline"])
    emit(sys.stdout, "  检视 id：%s\n" % run["runId"])
    emit(sys.stdout, "  问题：%d 个\n" % len(findings))
    # **规则范围要说出来** —— 只开放了部分规则时，
    # "未检出问题"只代表开放的那些规则没命中，不能让人读成"全查过、没问题"。
    scope_label = run["stats"].get("ruleScope") or "all"
    if scope_label != "all":
        from board_core.review import rules as rule_packages
        scope_origin = run.get("ruleScopeConfig") or "board_core/review/review_config.json"
        names = rule_packages.scope_rule_names_text(scope_label)
        emit(sys.stdout, "  规则范围：只开放了 %s（%s → rules.enabled），报告里也只有这些\n"
             % (names or "部分规则", scope_origin))
    scope = run["stats"].get("scope") or "changed"
    if run["stats"].get("scanBlocked"):
        emit(sys.stderr,
             "[run_review] **警告：本次改动定了 %d 个文件，但一个都没真正扫到**"
             "（文件读不出内容，规则全部空转）—— "
             "未检出不代表没问题，结论不能当作「没问题」。\n"
             "  常见原因：--repo 指的是仓库里的模块目录，"
             "而路径基准按 git 工作树根算，两边不一致。\n"
             % int(run["stats"].get("filesInScopeCount") or 0))
    elif scope == "unavailable":
        emit(sys.stderr,
             "[run_review] 警告：%s 不是可用的 git 仓库（或 git 不可用）—— "
             "这次**没有真正查过任何文件**，结论不能当作「没问题」。\n" % repo_root)
    elif scope == "clean":
        emit(sys.stderr,
             "[run_review] 提示：工作区没有未提交改动，这次没有可检视的内容。\n")
    if run.get("legacyIssues"):
        emit(sys.stdout, "  另有 %d 处同类问题在本次未改动的代码里（只计数，不报）\n"
             % run["legacyIssues"])
    emit(sys.stdout, "  报告页：%s\n" % artifacts["html"])
    emit(sys.stdout, "  Markdown：%s\n" % artifacts["markdown"])
    emit(sys.stdout, "  交付报告：%s\n" % artifacts["deliveryMarkdown"])
    emit(sys.stdout, "  原始结果：%s\n" % artifacts["review"])
    if review_package:
        emit(sys.stdout, "  独立审查包：%s\n" % review_package["package"])
        emit(sys.stdout, "  审查 diff：%s\n" % review_package["diff"])
        emit(sys.stdout, "  审查模板：%s\n" % review_package["template"])
        emit(sys.stdout, "  把模板复制到 review/evidence/independent-review.json 并填写；"
                         "模板本身不算证据。\n")
    emit(sys.stdout, "\n报告页是自包含的：双击打开就能看，页面右下角能下载 Markdown。\n")
    _print_evidence_hint(feature_dir, repo_root)
    # ── 下一步：交一节交付总结 ─────────────────────────────────────────
    # 收尾总结要**基于这次检视的结果**写（问题、没验证的地方），所以排在检视之后。
    delivery_path = summary_contract.summary_path(
        feature_dir, summary_contract.DELIVERY_SECTION_ID)
    emit(sys.stdout, "\n还差最后一节：**%s**（%s）——\n"
                     "  它是整个流程的收尾：这次交付**能不能收**、"
                     "**要用户拍板什么**、**下一步先做什么**。\n"
                     "  只写报告里拿不到的东西：问题清单、覆盖率这些"
                     "**报告自己会写**（6.3 / 7.1），不用复述。\n"
                     "  依据：这次的检视结果 %s 与报告页 %s（问题清单、验证覆盖、"
                     "各阶段结论都在里面）。\n"
                     "  文件：%s\n"
                     "%s\n"
                     "  写完跑一次入库：\n"
                     "  python \"<插件根目录>/hooks/collect_summary.py\" --feature \"%s\" "
                     "--node %s\n"
                     % (summary_contract.DELIVERY_SECTION_LABEL,
                        summary_contract.DELIVERY_SECTION_ID,
                        artifacts["review"],
                        artifacts["html"],
                        delivery_path,
                        summary_contract.template_hint_text(
                            summary_contract.delivery_node()),
                        feature,
                        summary_contract.DELIVERY_SECTION_ID))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback

        emit(sys.stderr, "[run_review] 脚本出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        sys.exit(1)
