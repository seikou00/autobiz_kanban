#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**一次探索，把要用的都准备好** —— 测试节点（dev.test）的准备入口。

**什么时候跑**：测试节点刚开始、``update_checkpoint.py --checkpoint
test_in_progress`` 之后，**跑测试之前**。

**它做什么**：把原本散在流程中间的四段探索（范围 / 影响分析 / 环境资源 /
启动方式）**一次跑完**，并把后续要写的三份东西（测试方案 / 端到端用例清单 /
数据前提清单）**生成骨架**，最后吐一份**缺口清单** —— 只列「必须人来补」的
字段，一次问完就完了，之后直接执行。

**它不做什么**（重要）：

- **不跑任何测试**、不编译、不起服务 —— 准备阶段碰一下构建系统就等于
  把这一轮的时间预算烧光了。跑测试是后面 ``run_tests.py`` 的事。
- **不覆盖已有产物** —— 已有的产物是人的劳动，重新算一遍冲掉它就是倒退。
  要强制重算用 ``--refresh``。
- **不替人做决定** —— 探测出来的启动命令、端口标 ``source: "detected"``，
  等确认才算数；菜单路径、按钮、认证方式这类**探测不出来**的直接列进缺口。

## 用法

```bash
python hooks/prepare_test.py --feature <feature> [--project-dir <目录>]
                             [--backend <后端仓库路径>] [--frontend <前端仓库路径>]
                             [--refresh]
```

- ``--backend`` / ``--frontend`` —— 直接给仓库路径（省得先写
  ``test-targets.json``）。**不给就只算后端**。
- ``--refresh`` —— 强制重算已有产物（默认跳过，不覆盖）。

产物：``review/test-scope.json`` / ``review/impact-analysis.json`` /
``review/evidence/env-probe.json`` / ``review/test-plan.md`` /
``review/browser-cases.json`` / ``review/prepare-gaps.json``。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import browserplan  # noqa: E402
from board_core.review import envprobe  # noqa: E402
from board_core.review import impact  # noqa: E402
from board_core.review import plan_gen  # noqa: E402
from board_core.review import probe  # noqa: E402
from board_core.review import repoexplore  # noqa: E402
from board_core.review import safewrite  # noqa: E402
from board_core.review import testdepth  # noqa: E402
from board_core.review import testselection  # noqa: E402
from board_core.review import testscope  # noqa: E402
from board_core.review import uservisible  # noqa: E402

TARGETS_NAME = "test-targets.json"
CONTEXT_NAME = "test-context.json"
SCOPE_NAME = "test-scope.json"
IMPACT_NAME = "impact-analysis.json"
CASES_NAME = "browser-cases.json"
DATA_NAME = "test-data.json"
PLAN_NAME = "test-plan.md"
GAPS_NAME = "prepare-gaps.json"
# **脚本计划与草稿** —— 草稿**不叫** browser-script.spec.ts（那是权威副本）
PLAN_FILE = "browser-script-plan.json"
DRAFT_FILE = "browser-script-draft.spec.ts"


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": "",
              "backend": "", "frontend": "", "refresh": False,
              "stage": "all"}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--backend" and index + 1 < len(argv):
            parsed["backend"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--frontend" and index + 1 < len(argv):
            parsed["frontend"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--refresh":
            parsed["refresh"] = True
            index += 1
            continue
        if token == "--stage" and index + 1 < len(argv):
            parsed["stage"] = (argv[index + 1] or "all").strip().lower()
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    """项目目录。"""
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


# ── 读 / 写 test-targets.json ──────────────────────────────────────────


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return None
    try:
        return json.load(handle)
    except Exception:
        return None
    finally:
        handle.close()


def _targets_path(feature_dir):
    return os.path.join(feature_dir, "review", TARGETS_NAME)


def load_targets(feature_dir):
    """读 ``test-targets.json`` —— 读不到就是空字典（不猜路径）。"""
    payload = _read_json(_targets_path(feature_dir))
    return payload if isinstance(payload, dict) else {}


def save_targets(feature_dir, payload):
    """写 ``test-targets.json``。"""
    path = _targets_path(feature_dir)
    safewrite.atomic_write_json(path, payload)
    return path


# ── 读 test-context.json（用户上下文） ──────────────────────────────────


def _context_path(feature_dir):
    return os.path.join(feature_dir, "review", CONTEXT_NAME)


def load_user_context(feature_dir):
    """读 ``test-context.json`` —— 用户在主 agent 会话里给的上下文。

    **读不到就是空字典**（不猜）：这个文件由主 agent 在派发阶段子代理前落盘，
    阶段子代理拿不到主 agent 的对话，**全靠这份文件拿到用户口径**。

    它与 ``test-targets.json`` 的分工见
    ``skills/autodev/autodev-test-prepare/references/workflow.md`` 的「用户上下文落盘」。
    """
    payload = _read_json(_context_path(feature_dir))
    return payload if isinstance(payload, dict) else {}


def _merge_user_context(targets, context):
    """把用户上下文里**已确认**的口径合并进 ``targets``。

    **用户说过的算已确认** —— 用户在主 agent 里说了签名算法、密钥来源、
    前后端地址，主 agent 落进了 ``test-context.json``，那就**不该再进缺口清单**
    再问一遍。

    合并规则：

    - **上下文覆盖 ``test-targets.json``** —— 上下文是用户的原话，
      ``test-targets.json`` 是口径化结果；两者冲突时**以上下文为准**
      （用户后来改了说法就该按新的来）；
    - **上下文里没有的字段不动** —— 不拿上下文去「补全」空字段，
      也不覆盖上下文本就没提到的字段；
    - **``auth`` 按字段逐个覆盖** —— 只覆盖上下文里**确实给了值**的字段，
      上下文没提的 ``auth`` 字段保留原值；
    - **``signature`` / ``headersFromEnv`` 按 key 合并** —— 上下文里的同名 key
      覆盖，``test-targets.json`` 里手工加的其它条目（额外 header、白名单）保留；
      整段替换会在重跑 prepare 时把它们冲掉；
    - ``detected`` 段（脚本探测出的候选）**不受影响** —— 上下文是人工口径，
      探测线索仍留在 ``detected`` 里供核对。

    返回合并了哪些字段的说明（给产物与控制台看）。
    """
    applied = []
    if not isinstance(targets, dict) or not isinstance(context, dict):
        return applied

    for section in ("backend", "frontend"):
        source = context.get(section)
        if not isinstance(source, dict):
            continue
        target = _target_path(targets, section)
        for field in ("path", "launch", "baseUrl", "probeBaseUrl", "note"):
            value = source.get(field)
            if not isinstance(value, str) or not value.strip():
                continue
            target[field] = value.strip()
            applied.append(u"%s.%s" % (section, field))

        auth = source.get("auth")
        if isinstance(auth, dict) and auth:
            current = target.get("auth")
            current = current if isinstance(current, dict) else {}
            merged = dict(current)
            for field, value in auth.items():
                if value is None:
                    continue
                if field in ("signature", "headersFromEnv"):
                    # **按 key 合并** —— 上下文里的同名 key 覆盖，targets 里手工加的
                    # 其它条目（额外 header、白名单）保留。整段替换会在重跑 prepare
                    # 时把它们冲掉，用户看到的现象就是「我加的条目被还原了」。
                    if not isinstance(value, dict):
                        continue
                    merged[field] = _merge_mapping(merged.get(field), value)
                    applied.append(u"%s.auth.%s" % (section, field))
                    continue
                merged[field] = value
                applied.append(u"%s.auth.%s" % (section, field))
            if merged:
                target["auth"] = merged

    browser = context.get("browser")
    if isinstance(browser, dict) and browser:
        current = targets.get("browser")
        current = current if isinstance(current, dict) else {}
        merged = dict(current)
        for field, value in browser.items():
            if value is None:
                continue
            merged[field] = value
            applied.append(u"browser.%s" % field)
        if merged:
            targets["browser"] = merged

    # ── 顶层口径（被测版本 / 环境名 / 环境资源）────────────────────────
    #
    # **以前这三项只认 targets，写进 test-context.json 会被丢掉** ——
    # 用户在对话里说了「分支是 master_v5、环境是 dev」，主 agent 落进
    # context，准备阶段又问一遍「被测版本是哪个」，问了两轮还是问不清。
    # 顶层字段同样遵守「上下文覆盖 targets、只覆盖确实给了值的」。
    for field in ("codeRef", "envName"):
        value = context.get(field)
        if value is None:
            continue
        if isinstance(value, str):
            if not value.strip():
                continue
            targets[field] = value.strip()
            applied.append(field)
            continue
        if isinstance(value, dict):
            if not value:
                continue
            current = targets.get(field)
            current = current if isinstance(current, dict) else {}
            merged = _merge_mapping(current, value)
            if merged:
                targets[field] = merged
                applied.append(field)

    resources = context.get("envResources")
    if isinstance(resources, list) and resources:
        # **环境资源按「名字」合并** —— 上下文里点名的资源覆盖同名条目，
        # 上下文没提的条目保留（用户手工加的资源不该被冲掉）。
        current = targets.get("envResources")
        merged = []
        index = {}
        for item in (current if isinstance(current, list) else []):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            merged.append(dict(item))
            index[name.lower()] = len(merged) - 1
        for item in resources:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            position = index.get(name.lower())
            if position is None:
                merged.append(dict(item))
                index[name.lower()] = len(merged) - 1
            else:
                merged[position] = _merge_mapping(merged[position], item)
        if merged:
            targets["envResources"] = merged
            applied.append(u"envResources")

    return applied


def _merge_mapping(base, incoming):
    """按 key 合并 dict（遇到两边都是 dict 再深一层）。

    ``incoming`` 的同名 key 覆盖 ``base``；``base`` 独有的键保留 —— 这样重跑
    prepare 不会把用户手工加进 ``headersFromEnv`` / ``signature`` 的条目冲掉。
    """
    merged = dict(base) if isinstance(base, dict) else {}
    for key, value in (incoming or {}).items():
        if value is None:
            continue
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_mapping(merged[key], value)
        else:
            merged[key] = value
    return merged


def _target_path(targets, section):
    part = targets.get(section)
    if not isinstance(part, dict):
        part = {}
        targets[section] = part
    return part


# ── 骨架生成 ───────────────────────────────────────────────────────────


def _case_skeleton(pages, criteria=None):
    """派生端到端用例骨架。

    ## **优先按 PRD 验收标准派生**（不是按受影响页面）

    验收标准的**真实来源是 PRD 的验收标准**，不是「哪些页面被影响」。
    按页面派生会漏掉同一个页面上的多个分支 —— 本次实测就是：
    7 条验收标准分布在 1 个页面的 7 个分支上，按页面派生只给出 2 条，
    「页面能打开」以外一条话术分支都没验到。

    所以：
    - **有验收标准** → 每条验收标准一条用例（``criteria`` 记编号）；
    - **没有验收标准** → 退回按受影响页面派生（每页一条）。

    **只给能从代码/PRD 确定的部分** —— 页面路径、验收标准原文；
    菜单路径、要点的按钮、预期结果、依赖数据**留空等人补**
    （脚本认不出菜单挂在哪，见 ``skills/autodev/autodev-test-prepare/references/workflow.md``
    的「一次探索准备」一节）。
    """
    cases = []
    criteria = [item for item in (criteria or [])
                if isinstance(item, dict) and (item.get("text") or "").strip()]
    if criteria:
        for index, item in enumerate(criteria):
            cases.append({
                "id": "C%d" % (index + 1),
                "name": (item.get("text") or "").strip()[:80],
                "criteria": [item.get("id")] if item.get("id") else [],
                "menu": "",
                "page": "",
                "actions": [],
                "expected": "",
                # **断言目标** —— 期望出现的那段具体文本。
                # **留空等人补** —— 插件猜不出「这句话该变成什么样」。
                "assertion": "",
                # **改动点位置** —— 截图前要滚动到哪一处才看得见改动。
                # 留空等人补：只有读了页面才知道改动长什么样。
                "focus": "",
                # **纯接口契约用例的替代说明** —— 页面上没有对应改动点时，
                # 写清这条用例验的是什么（不写 focus 硬凑一个）。
                "focusNote": "",
                "data": "",
                "status": "",
                "reason": "",
            })
        # **被动波及的页面不能只看 PRD 验收标准就漏掉** ——
        # 验收标准只覆盖改动主路径，后端接口调用链 / 路由代理配置带到的
        # 页面属于「被动波及」，同样要有用例、造数并截图核对。
        for page in pages or []:
            if not isinstance(page, dict):
                continue
            name = page.get("page") or ""
            if not name or not _is_collateral_page(page):
                continue
            cases.append(_collateral_case(name, len(cases) + 1))
        return cases

    for index, page in enumerate(pages or []):
        if not isinstance(page, dict):
            continue
        name = page.get("page") or ""
        if not name:
            continue
        collateral = _is_collateral_page(page)
        cases.append({
            "id": "C%d" % (index + 1),
            "name": (u"波及页面：%s" % name) if collateral else name,
            "criteria": [],
            "menu": "",
            "page": name,
            "actions": [],
            "expected": "",
            "assertion": "",
            "focus": "",
            "focusNote": "",
            "data": "",
            "status": "",
            "reason": "",
            "impactPage": name,
            "collateral": collateral,
            "source": "impact",
        })
    return cases


def _is_collateral_page(page):
    if not isinstance(page, dict):
        return False
    if page.get("collateral") is True:
        return True
    return (page.get("impactKind") or "").strip().lower() == "collateral"


def _collateral_case(name, index):
    return {
        "id": "C%d" % index,
        "name": u"波及页面：%s" % name,
        "criteria": [],
        "menu": "",
        "page": name,
        "actions": [],
        "expected": "",
        "assertion": "",
        "focus": "",
        "focusNote": "",
        "data": "",
        "status": "",
        "reason": "",
        "impactPage": name,
        "collateral": True,
        "source": "impact",
    }


def _acceptance_criteria(feature_dir):
    """PRD 的验收标准 → ``[{"id", "text"}]``（没有 PRD 就空列表）。

    **抽不到就空着** —— 抽不出验收标准不该让用例清单凭空多出条目。
    """
    try:
        from board_core.review import delivery
    except Exception:
        return []
    prd_path = os.path.join(feature_dir, "PRD.md")
    try:
        text = delivery.read_text_file(prd_path)
    except Exception:
        return []
    try:
        items = delivery.extract_acceptance_criteria(text)
    except Exception:
        return []
    return [item for item in (items or [])
            if isinstance(item, dict) and (item.get("text") or "").strip()]


# ── 缺口清单 ───────────────────────────────────────────────────────────


def _gap(gap_id, ask, why, candidate="", blocking=False, options=None,
         fatal=False):
    """一条缺口。

    ``blocking`` = 跑之前必须有人回答（主 agent 问用户后重跑即可）。
    ``fatal`` = **这一轮跑不成**：环境本身不满足（典型：被测项目不在本机）。
    只有 ``fatal`` 才让 ``prepare_test.py`` 返回非 0 —— 普通缺口靠问用户解决，
    返回非 0 会让主 agent 误以为整个节点失败。
    """
    gap = {"id": gap_id, "ask": ask, "why": why,
           "candidate": candidate, "blocking": bool(blocking),
           "fatal": bool(fatal)}
    if options:
        gap["options"] = [dict(item) for item in options]
    return gap


def _node_selection_options(feature_dir=None, selection=None):
    """直接选择 Test 节点的选项（不再让用户选 light/standard/deep 档位）。"""
    e2e_applicable, e2e_reason = testselection._feature_e2e_trigger(
        feature_dir, scope=_read_scope_for_gap(feature_dir))

    def _e2e_decision():
        return ({"state": "enabled"} if e2e_applicable else
                {"state": "skipped",
                 "reason": e2e_reason or u"本次无需端到端验证"})

    def _choice(option_id, label, description, ab="enabled", ab_reason="",
                extra_evidence=None):
        """节点组合选项的统一形状：含 test.e2e / test.review 与节点内选项。"""
        runtime_options = {"ab": ab}
        if ab_reason:
            runtime_options["abReason"] = ab_reason
        return {
            "id": option_id,
            "label": label,
            "description": description,
            "testNodes": {
                "test.e2e": _e2e_decision(),
                "test.review": {"state": "enabled"},
                "options": {
                    "test.runtime": runtime_options,
                    "dev.test": {"extraEvidence": list(extra_evidence or [])},
                },
            },
        }

    all_option = _choice(
        "all", u"全部运行",
        u"运行 test.runtime（定向单测与版本回归测试）+ "
        u"test.e2e（端到端验证）+ test.review（代码检视）+ dev.test（测试验收与收口）。")
    skip_option = _choice(
        "skip-e2e", u"跳过端到端（test.e2e）",
        u"运行 test.runtime（定向单测与版本回归测试）+ test.review（代码检视）+ "
        u"dev.test（测试验收与收口），跳过 test.e2e 并写明原因（本次无需页面端到端）。")
    skip_option["testNodes"]["test.e2e"] = {
        "state": "skipped",
        "reason": u"用户选择跳过端到端（test.e2e）节点",
    }
    review_skip_option = _choice(
        "skip-review", u"跳过代码检视（test.review）",
        u"跳过 test.review 并写明原因（本次无需代码检视）；"
        u"其余 Test 节点按适用性运行（test.runtime + dev.test）。")
    review_skip_option["testNodes"]["test.review"] = {
        "state": "skipped",
        "reason": u"用户选择跳过代码检视（test.review）节点",
    }
    skip_ab_option = _choice(
        "skip-ab", u"跳过版本回归测试（test.runtime.ab）",
        u"运行 test.runtime（定向测试，不做版本回归测试并写明原因）+ "
        u"test.e2e / test.review / dev.test 按适用性运行；仅本次无需新旧版本对比时选。",
        ab="skipped", ab_reason=u"用户选择跳过版本回归测试（test.runtime.ab）")
    extra_coverage_option = _choice(
        "extra-coverage", u"加做变更行覆盖率（dev.test）",
        u"在 test.runtime + test.e2e / test.review + dev.test 基础上，额外生成 "
        u"review/evidence/changed-line-coverage.json（dev.test.extraEvidence）；"
        u"缺产物会被收工门禁点名。",
        extra_evidence=["changed-line-coverage"])
    extra_effectiveness_option = _choice(
        "extra-effectiveness", u"加做测试有效性抽查（dev.test）",
        u"在 test.runtime + test.e2e / test.review + dev.test 基础上，额外做 "
        u"RED→GREEN 测试有效性抽查并生成 review/evidence/test-effectiveness.json"
        u"（required=true）；因需要新老对比产物，test.runtime.ab 自动要求为 required。",
        ab="required", extra_evidence=["test-effectiveness"])
    if e2e_applicable:
        all_option["label"] = u"全部运行 (Recommended)"
        options = [all_option, skip_option, review_skip_option]
    else:
        skip_option["label"] = u"跳过端到端（test.e2e）(Recommended)"
        skip_option["description"] = u"本次未发现前端改动或用户可见输出，推荐跳过 test.e2e；" \
                                     u"运行 test.runtime + test.review（代码检视）+ dev.test。"
        options = [skip_option, all_option, review_skip_option]
    options.extend([skip_ab_option, extra_coverage_option, extra_effectiveness_option])
    return options, e2e_reason


def _read_scope_for_gap(feature_dir):
    if not feature_dir:
        return None
    try:
        return testselection._read_json(testdepth.scope_path(feature_dir))
    except Exception:
        return None


def _node_choice_gap(feature_dir, selection):
    options, e2e_reason = _node_selection_options(feature_dir, selection)
    nodes = []
    for item in testselection.NODE_REGISTRY:
        nodes.append({
            "id": item["id"],
            "label": item["label"],
            "required": item["policy"] == "required",
            "skill": item["skill"],
            "description": item["description"],
            "checkpoints": list(item["checkpoints"]),
        })
    why = u"还没选 Test 要运行哪些节点。直接选节点组合（不再选 light / standard / deep 档位）："
    why += u"test.prepare 与 dev.test 为必需节点；test.runtime 跑定向单测与版本回归测试"
    why += u"（可选，可跳过并写明原因）；test.e2e 可选" + (u"（%s）" % e2e_reason if e2e_reason else u"")
    why += u"，test.review（代码检视）可选且可跳过（须写原因）。"
    why += u"节点内可选开关也已列出：跳过版本回归测试、加做变更行覆盖率、加做测试有效性抽查。"
    gap = _gap(
        "test-nodes",
        u"这轮 Test 要运行哪些节点？（直接选节点，不再选 light / standard / deep 模式）",
        why, options[0]["label"], True, options=options)
    gap["nodes"] = nodes
    gap["customOption"] = {
        "id": "custom",
        "label": u"自定义节点组合",
        "description": u"在 review/test-context.json 写 testNodes：逐节点 enabled / skipped，"
                       u"并可在 options 里设置 test.runtime.ab（跳过须 abReason）与 "
                       u"dev.test.extraEvidence；可直接组合多个节点开关。",
        "schema": {
            "testNodes": {
                "test.e2e": "enabled | skipped",
                "test.review": "enabled | skipped",
                "reason": "跳过节点时的原因（也可写在各节点对象里）",
                "options": {
                    "test.runtime": {"ab": "enabled | skipped | required", "abReason": "..."},
                    "dev.test": {"extraEvidence": ["changed-line-coverage", "test-effectiveness"]},
                },
            }
        },
    }
    return gap


def _auth_confirmed(auth):
    """``auth={}`` 不算确认；必须明确开/关，并给出可用获取方式。"""
    if not isinstance(auth, dict) or not auth:
        return False
    enabled = auth.get("enabled")
    if enabled is False:
        return True
    if enabled is not True:
        return False
    return bool((isinstance(auth.get("howToGet"), str) and auth["howToGet"].strip())
                or (isinstance(auth.get("headersFromEnv"), dict)
                    and bool(auth["headersFromEnv"])))


def _signature_confirmed(auth):
    signature = auth.get("signature") if isinstance(auth, dict) else None
    return (isinstance(signature, dict)
            and isinstance(signature.get("algorithm"), str)
            and bool(signature["algorithm"].strip())
            and isinstance(signature.get("keySource"), str)
            and bool(signature["keySource"].strip()))


def _replay_confirmed(auth, kinds):
    signature = auth.get("signature") if isinstance(auth, dict) else None
    signature = signature if isinstance(signature, dict) else {}
    for kind in kinds:
        value = signature.get(kind) or auth.get(kind)
        if not value:
            return False
    return True


def _clue_candidate(clues):
    items = clues.get("items") if isinstance(clues, dict) else None
    values = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        location = "%s:%s" % (item.get("file") or u"?", item.get("line") or u"?")
        values.append(u"%s %s" % (location, item.get("detail") or item.get("kind") or u"线索"))
    return u"\n".join(values[:8])


def collect_gaps(targets, explored, scope, cases, user_visible=None,
                 auth_clues=None, proxy_clues=None, depth=None,
                 selection=None, include_e2e=True, feature_dir=None):
    """算「还差什么」—— 只列**必须人来补**的。

    **探测出来的不是缺口** —— 是候选。候选要人确认，确认才是缺口。

    **前端这一段要看着改动说** —— 前端零改动**且**后端没有用户可见输出时，
    不问前端启动与认证；**后端话术等页面输出仍要保留端到端**。

    ``user_visible`` 是 :mod:`board_core.review.uservisible` 的判定结果
    （后端改动里有没有「话术 / 文案」迹象）。**它与
    ``browser.userVisibleOutput`` 取并集** —— 人工声明过的算，
    静态认出迹象的也算（要人确认，但**不能当没发生**）。

    ``depth`` 只作兼容留参 —— **档位提问已由 testNodes 节点组合选择接管**
    （不再有 ``test-depth`` 缺口）；档位口径仍写进 scope 供下游读。
    """
    gaps = []

    backend = _target_path(targets, "backend")
    frontend = _target_path(targets, "frontend")

    def _part(name):
        part = scope.get(name) if isinstance(scope, dict) else None
        return part if isinstance(part, dict) else {}

    backend_part = _part("backend")
    frontend_part = _part("frontend")
    backend_changed = bool(backend_part.get("changedFiles"))
    frontend_changed = bool(frontend_part.get("changedFiles"))
    browser = targets.get("browser") if isinstance(targets.get("browser"), dict) else {}
    detected = targets.get("detected") if isinstance(targets.get("detected"), dict) else {}
    auth_clues = auth_clues if isinstance(auth_clues, dict) else (
        detected.get("authClues") if isinstance(detected.get("authClues"), dict) else {})
    proxy_clues = proxy_clues if isinstance(proxy_clues, dict) else (
        detected.get("proxyClues") if isinstance(detected.get("proxyClues"), dict) else {})

    # **后端有用户可见输出的迹象** → 这次**有**端到端要做。
    # 只看前端 git 改动会漏掉「后端生成话术」这一整类改动。
    uv = user_visible if isinstance(user_visible, dict) else {}
    uv_signals = uv.get("visible") is True
    declared_uv = browser.get("userVisibleOutput") is True
    user_visible_output = declared_uv or uv_signals

    # **前端要不要问** —— 前端真改了，或者**后端输出会展示给用户**（那时
    # 页面照样要跑起来被点）。
    frontend_relevant = frontend_changed or user_visible_output

    # ── 测试节点组合没选 / 认不出来 —— 必须问，不能悄悄按默认跑 ────────────
    #
    # **只认 testNodes 选择，不再问 light/standard/deep 档位** —— 档位已经降级成
    # 节点组合预设，问「档位」是上一版的旧模型（`test-depth` 缺口与
    # `_depth_options()` 已删除）。`prepare()` 保证 `selection` 非 None，
    # 所以这里没有「完全没选」的分支。
    missing_selection = False
    selection_problem = ""
    # **自定义模板下，Test 节点集合在创建特性时就定死了** —— 没进流程的节点这轮
    # 本来就不做（门禁也已按「跳过」豁免），不该再问一遍「这轮跑哪些节点」。
    workflow_fixed = testselection.workflow_scope_node_ids(feature_dir) is not None
    if isinstance(selection, dict):
        missing_selection = (selection.get("source") == "default"
                             and not selection.get("custom"))
        selection_problem = selection.get("problem") or ""
    if selection is not None:
        need_gap = (missing_selection and not workflow_fixed) or bool(selection_problem)
        if selection_problem:
            # 选择配置本身有问题时，仍要带回问题原文，不能静默按默认跑。
            gaps.append(_gap(
                "test-nodes", u"Test 节点选择配置有无效或冲突项，请修正后重跑：",
                selection_problem, u"修正 review/test-context.json 的 testNodes", True))
        elif need_gap:
            gaps.append(_node_choice_gap(feature_dir, selection))

    frameworks = []
    for part in (backend_part, frontend_part):
        for module in part.get("modules") or []:
            if isinstance(module, dict) and module.get("testFramework") in ("junit4", "mixed"):
                frameworks.append(module.get("name") or "(仓库根)")

    # **静态判定 JUnit 4 能不能被 surefire 发现** ——
    # 缺 vintage engine 时 JUnit 4 的类会被**静默跳过**（「绿但 0 条」）。
    # 以前只能靠 ``-X`` 日志反推，现在准备阶段就查 pom.xml。
    junit_discovery = None
    for part in (backend_part, frontend_part):
        if isinstance(part, dict) and part.get("junitDiscovery"):
            junit_discovery = part["junitDiscovery"]
            break
    if junit_discovery and junit_discovery.get("verdict") in ("risky", "unknown"):
        gaps.append(_gap(
            "backend.junitDiscovery",
            u"JUnit 4 的测试类**能不能被 surefire 发现**？",
            u"%s\n    **确认命令**：\n    `%s`"
            % (junit_discovery.get("detail") or u"静态认不出来",
               (junit_discovery.get("commands") or [""])[0]),
            u"、".join(frameworks) or u"后端", True))

    if frameworks:
        gaps.append(_gap(
            "backend.testFramework",
            u"确认 JUnit 4 / 混合测试能被 surefire 发现（Vintage 或 provider）？",
            u"检测到 JUnit 4 写法；@RunWith(JUnit4.class) **不保证**会被发现。\n"
            u"    **怎么确认（一条命令）**：\n"
            u"    `mvn -o dependency:tree -Dincludes=org.junit.vintage:junit-vintage-engine,"
            u"org.junit.platform:junit-platform-surefire-provider`\n"
            u"    看到 ``junit-vintage-engine`` 才认 JUnit 4 可跑；"
            u"只看到 ``junit:junit`` 而没有 vintage → **JUnit 4 会被静默跳过**。\n"
            u"    **零条不算通过** —— 「Tests run: 0, BUILD SUCCESS」是假绿。",
            u"、".join(frameworks), True))

    # ── 仓库路径 —— 插件不知道有几个仓库、在哪 ──────────────────────────
    if not (backend.get("path") or "").strip():
        gaps.append(_gap(
            "backend.path", u"后端项目路径？",
            u"插件不知道有哪些仓库、在哪 —— 路径只能问。",
            u"", True))

    # ── 路径填了但**本机没有这个目录** ─────────────────────────────────
    #
    # **这是「被测项目不在本机」的信号** —— 以前只判「路径是不是空」，
    # 填了个别的机器上的路径照样放行，准备阶段打印「没有缺口，可以直接
    # 进入执行阶段」，然后运行期一跑就炸：编译失败、起服务失败、单测 0 条。
    # 现在它是一个**阻塞级缺口**：要么把仓库放到该路径，要么本轮就只能做
    # 不依赖本地代码的部分（接口层验证），构建/端到端如实记「未执行」。
    for section, label in (("backend", u"后端"), ("frontend", u"前端")):
        target = _target_path(targets, section)
        path = (target.get("path") or "").strip()
        if not path or os.path.isdir(path):
            continue
        # **前端这次本来就不测**（零改动且无用户可见输出）→ 不算阻塞。
        if section == "frontend" and not frontend_relevant:
            continue
        gaps.append(_gap(
            "%s.repoUnavailable" % section,
            u"%s仓库路径**在本机不存在**：%s" % (label, path),
            u"路径填了，但这台机器上没有这个目录 —— 被测项目不在本机。\n"
            u"    **后果**：构建、起服务、跑单测、端到端都做不了（会被记成"
            u"「未执行：被测项目不在本机」，**不会**假装跑过）。\n"
            u"    **两条路**：① 把仓库放到这个路径；② 改成在有仓库的机器上跑，"
            u"或由宿主/用户在远端执行后把结果贴回来。",
            u"", True, None, True))

    for section, changed, label in (("backend", backend_changed, u"后端"),
                                    ("frontend", frontend_relevant, u"前端")):
        target = _target_path(targets, section)
        explored_part = explored.get(section) or {}

        # **前端零改动且无用户可见输出 → 这一段不问**；
        # **后端话术等页面输出仍要验证**（那时前端照样要起、照样要点）。
        if section == "frontend" and not frontend_relevant:
            if (target.get("path") or "").strip():
                gaps.append(_gap(
                    "frontend.path",
                    u"前端仓库这次零改动且**没有用户可见输出** —— 要把前端的配置删掉吗？",
                    u"填了前端路径但本次前端没改动、也没认出会展示给用户的后端输出，"
                    u"前置检查会点名「前端路径不算数」。",
                    u"", False))
            continue

        if not (target.get("path") or "").strip():
            continue

        candidates = explored_part.get("launch") or []
        if not (target.get("launch") or "").strip():
            gaps.append(_gap(
                "%s.launch" % section,
                u"%s怎么启动？" % label,
                (u"探测到候选，确认一下对不对。"
                 if candidates else u"仓库里探不出来 —— 要问。"),
                u" / ".join([item.get("command") or u"" for item in candidates]),
                not candidates))

        if not (target.get("baseUrl") or "").strip():
            gaps.append(_gap(
                "%s.baseUrl" % section,
                u"%s访问地址（含端口 / context-path）？" % label,
                u"端口能从配置里探到，context-path 与网关前缀探不出。",
                explored_part.get("baseUrl") or u"", False))

        auth = target.get("auth")
        if not _auth_confirmed(auth):
            gaps.append(_gap(
                "%s.auth" % section,
                u"%s接口要不要权限控制？怎么拿 token？有没有签名校验？" % label,
                u"认证方式探不出来 —— 不认证 / JWT / session / API key / 网关鉴权 / 签名校验。"
                u"auth={} 或只写 enabled 不算确认；enabled=false 才算明确无需认证。",
                _clue_candidate(auth_clues) if section == "backend" else u"", True))
        elif section == "backend" and auth.get("enabled") is False \
                and auth_clues.get("hasSignature"):
            gaps.append(_gap(
                "backend.auth.conflict",
                u"代码里有签名/认证线索，但配置写 enabled=false —— 哪个才是真的？",
                u"静态线索不是结论，但不能把认证冲突当不存在；请用户确认鉴权链路。",
                _clue_candidate(auth_clues), True))
        elif section == "backend" and auth_clues.get("hasSignature") \
                and not _signature_confirmed(auth):
            gaps.append(_gap(
                "backend.auth.signature",
                u"确认请求体签名算法、timestamp/nonce 规则与密钥来源？",
                u"代码里出现请求体签名、SM3/HMAC 或密钥来源线索；"
                u"请在 auth.signature 写 algorithm/keySource（不要写密钥值）。",
                _clue_candidate(auth_clues), True))
        elif section == "backend" and auth_clues.get("hasTimestampNonce") \
                and not _replay_confirmed(auth, set(
                    item.get("kind") for item in auth_clues.get("items") or []
                    if isinstance(item, dict) and item.get("kind") in ("timestamp", "nonce"))):
            gaps.append(_gap(
                "backend.auth.replay",
                u"确认 timestamp/nonce 的生成、校验与有效期？",
                u"认出了防重放线索，但认证配置没有完整签名规则；不要靠逐条试错。",
                _clue_candidate(auth_clues), True))

    # **代理 target 也是候选，不是最终地址** —— 特别是 vite/webpack/nginx
    # 的动态 target、网关前缀与 context-path，必须让用户确认一次。
    if frontend_relevant and proxy_clues.get("items"):
        proxy = frontend.get("proxy")
        confirmed = isinstance(proxy, dict) and proxy.get("confirmed") is True
        if not confirmed:
            gaps.append(_gap(
                "frontend.proxy",
                u"确认前端代理 target 与路径前缀，和 backend.baseUrl 是否同源？",
                u"静态识别到代理配置线索；环境变量展开、网关与 context-path 仍无法确认。",
                _clue_candidate(proxy_clues),
                not any(item.get("target") for item in proxy_clues.get("items") or []
                        if isinstance(item, dict))))

    # ── 代码版本与环境 —— 探不出来 ─────────────────────────────────────
    code_ref = targets.get("codeRef") if isinstance(targets.get("codeRef"), dict) else {}
    if not (code_ref.get("branch") or "").strip():
        gaps.append(_gap(
            "codeRef.branch", u"测的是哪个分支 / commit？",
            u"连着共享环境时特别重要 —— 不然读者没法判断证据对不对得上代码。",
            u"", True))
    if not (targets.get("envName") or "").strip():
        gaps.append(_gap(
            "envName", u"测的是哪个环境？",
            u"环境名要写进报告。", u"", False))

    # ── 环境资源 —— 只有认出来才问 ─────────────────────────────────────
    resources = targets.get("envResources")
    if not isinstance(resources, list) or not resources:
        gaps.append(_gap(
            "envResources", u"这次要不要手工建的环境资源（新表 / 索引 / topic）？",
            u"没认出来就当没有；应用账号权限不够、只能走流水线建。",
            u"", False))

    # ── 影响分析里还没确认的页面（E2E 节点问题）───────────────────────
    if include_e2e:
        pending_pages = []
        for case in cases or []:
            if isinstance(case, dict) and not (case.get("menu") or "").strip():
                pending_pages.append(case.get("page") or case.get("id") or u"")
        if pending_pages:
            gaps.append(_gap(
                "impact.menu", u"这些页面挂在哪个菜单下？要点哪些按钮？",
                u"脚本只认得接口和路由，认不得菜单与按钮。",
                u"、".join(pending_pages[:10]), False))

    # ── 用例清单本身 ───────────────────────────────────────────────────
    # **前端零改动、且后端没有用户可见输出 → 这次没有端到端** ——
    # 别问「要跑哪几条用例」。
    if not frontend_relevant:
        return gaps

    # **后端有用户可见输出但没声明** —— 这是最容易漏的一步：
    # 人工确认后要写 ``browser.userVisibleOutput=true``，
    # 否则前置检查会点名「有后端改动未声明 userVisibleOutput」。
    if uv_signals and not declared_uv:
        gaps.append(_gap(
            "browser.userVisibleOutput",
            u"后端改动里有用户可见输出（话术/文案）—— 确认要在页面上验证吗？",
            u"静态认出了这些迹象（**线索不是结论**，请人工确认）：\n"
            + u"\n".join([u"    · %s:%s %s" % (item.get("file") or u"",
                                                 item.get("line") or u"",
                                                 item.get("detail") or u"")
                          for item in (uv.get("signals") or [])[:8]]),
            u"确认要测 → 在 test-targets.json 写 "
            u"\"browser\": {\"enabled\": true, \"userVisibleOutput\": true}",
            True))

    if not include_e2e:
        return gaps

    if not cases:
        gaps.append(_gap(
            "browser-cases", u"端到端要跑哪几条用例？",
            u"没有清单，端到端就是「打开页面随便点点」。", u"", False))
    else:
        gaps.append(_gap(
            "browser-cases.fields",
            u"每条用例的「要点的按钮 / 预期结果 / 依赖哪份数据」补齐",
            u"少一项事后没人知道你验证了什么。", u"", False))
        gaps.append(_gap(
            "browser-cases.assertion",
            u"每条用例的断言要落到**真实文本**（响应体/页面上的那句话）",
            u"只断言「区域渲染了」= 没验到分支差异 —— 话术类改动要看那句话本身。",
            u"", False))
        gaps.append(_gap(
            "browser-cases.focus",
            u"每条用例的 **focus（改动点位置）**：页面上能定位到改动那一处的文字",
            u"改动在视口外时，截图拍到的全是无关内容，改动完全被遮住；"
            u"脚本会先滚到 focus 那一处再截图。"
            u"**纯接口契约用例（dataIndependent）例外** —— 页面上没有改动点，"
            u"改写 focusNote 说明这条用例验的是什么。",
            u"", False))
        gaps.append(_gap(
            "test-data", u"用例依赖的数据：先查后造，写进数据前提清单",
            u"页面上一片空白，读者看不出这次改动影响了什么。", u"", False))

    return gaps


# ── 主流程 ─────────────────────────────────────────────────────────────


def _merge_human_fields(previous, fresh):
    """重算影响分析时，**把人工填过的字段合并回去**。

    真正的实现下沉到 ``board_core/review/impact.py::merge_human_fields``
    —— ``prepare_test.py`` 与 ``hooks/impact_analysis.py`` **共用同一份**，
    别各写一份（实测踩过：单独跑 ``impact_analysis.py`` 会完全没有合并，
    直接覆盖人工内容）。

    合并的是 ``menu`` / ``buttons`` / ``source=agent`` / ``displayRole`` /
    ``roleConfirmed`` / ``proxyGaps`` 的 ``confirmed`` 与 ``resolution``。
    """
    try:
        from board_core.review import impact
    except Exception:
        try:
            from ..board_core.review import impact
        except Exception:
            impact = None
    if impact is None:
        return fresh
    return impact.merge_human_fields(previous, fresh)


def _write_script_plan(feature_dir, cases, pages, frontend_repo, targets,
                       explored):
    """写脚本计划与草稿 → ``{"plan": 路径, "draft": 路径}``。

    **没有用例就不写** —— 没清单时生成的计划是空的，没意义。

    **草稿另起名字** —— 权威副本 ``browser-script.spec.ts`` 是
    「走过脚本模式」的判据，草稿占了那个位置就会让前置检查闭嘴，
    空壳脚本跑通了还是假绿。
    """
    if not cases:
        return {}
    frontend = _target_path(targets, "frontend")
    base_url = (frontend.get("baseUrl") or u"").strip()
    if not base_url:
        detected = (explored.get("frontend") or {}).get("baseUrl") or u""
        base_url = detected.strip()

    plan = browserplan.build_plan(feature_dir, cases, pages,
                                  frontend_repo=frontend_repo,
                                  base_url=base_url)
    plan_path = os.path.join(feature_dir, "review", PLAN_FILE)
    safewrite.atomic_write_json(plan_path, plan)

    draft_path = os.path.join(feature_dir, "review", DRAFT_FILE)
    safewrite.atomic_write_text(draft_path,
                                 browserplan.render_draft(plan, feature_dir))
    return {"plan": plan_path, "draft": draft_path}


def _existing(feature_dir, *parts):
    path = os.path.join(feature_dir, *parts)
    return os.path.isfile(path)


def _write_text(path, text):
    safewrite.atomic_write_text(path, text)
    return path


def _refresh_junit_discovery(scope, backend_repo="", frontend_repo=""):
    """只重算已有 scope 的 JUnit 发现事实，不覆盖人工范围与命令。"""
    changed = False
    for section, repo_root in (("backend", backend_repo),
                               ("frontend", frontend_repo)):
        part = scope.get(section) if isinstance(scope, dict) else None
        if not isinstance(part, dict) or not repo_root or not os.path.isdir(repo_root):
            continue
        modules = part.get("modules") if isinstance(part.get("modules"), list) else []
        target_modules = [item.get("name") or "" for item in modules
                          if isinstance(item, dict) and item.get("marker") == "pom.xml"]
        part["junitDiscovery"] = testscope.detect_junit4_discovery(
            repo_root, target_modules=target_modules or None)
        changed = True
    return changed


def _cached_compute_impact(feature_dir, backend_repo, frontend_repo):
    """影响分析结果按「两个仓库指纹 + scope/targets 内容」缓存。

    重跑准备且 diff 未变时直接复用上次结果，不再重新遍历仓库做
    调用链反查、页面定位、认证/代理线索扫描。缓存未命中则照常重算。

    **实现放在 ``board_core.review.impact``** —— 独立钩子
    ``hooks/impact_analysis.py`` 也要用同一份缓存：以前准备阶段算一遍、
    单独再跑一次钩子又算一遍，第二遍照样撞 60 秒前台时限被 kill。
    """
    try:
        from board_core.review import impact
    except Exception:
        try:
            from ..board_core.review import impact
        except Exception:
            impact = None
    if impact is None:
        return {}, None
    return impact.cached_compute_impact(
        feature_dir, backend_repo=backend_repo, frontend_repo=frontend_repo)


def _merge_gap_answers(feature_dir, payload):
    """把上一轮**人工补过**的缺口答案合并回来。

    缺口清单每次都是**无条件重写**的（它是「这轮还差什么」的快照），
    但人 / agent 在缺口上补的答案、结论、说明是劳动成果 —— 重算不该冲掉。

    按缺口 ``id`` 配对，保留这些字段：
    ``answer`` / ``resolution`` / ``confirmed`` / ``note`` / ``decidedBy``。

    **已确认过的缺口会移出 ``gaps``** —— 有些缺口答完也没法从
    ``test-targets.json`` 看出来（JUnit 4 能不能被发现、测试框架确认…），
    以前每轮都原样再问一遍，看着像从没解决过。移进 ``resolvedGaps``，
    后续节点读清单时不会误读成「这件事还没定」。
    """
    resolved = []
    path = os.path.join(feature_dir, "review", GAPS_NAME)
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            previous = json.load(handle)
    except (IOError, OSError, ValueError):
        return payload
    if not isinstance(previous, dict) or not isinstance(payload, dict):
        return payload
    old_gaps = previous.get("gaps")
    new_gaps = payload.get("gaps")
    if not isinstance(old_gaps, list) or not isinstance(new_gaps, list):
        return payload
    old_by_id = {}
    for gap in old_gaps:
        if isinstance(gap, dict) and gap.get("id"):
            old_by_id.setdefault(gap["id"], gap)
    for gap in new_gaps:
        if not isinstance(gap, dict):
            continue
        old = old_by_id.get(gap.get("id"))
        if not old:
            continue
        for field in ("answer", "resolution", "confirmed", "note", "decidedBy"):
            if not gap.get(field) and old.get(field):
                gap[field] = old[field]
        # ── 已答过的缺口不要再冒充「还差」 ──────────────────────────────
        #
        # 有一类缺口**答完也没法从 test-targets.json 看出来**
        # （JUnit 4 能不能被发现、测试框架确认、菜单路径确认…）——
        # 它们每轮重算都会原样再问一遍。用户答了，主 agent 也答了，
        # 清单里还是「还差」，于是每轮都像没解决过。
        #
        # 现在把「上一轮已确认」的那些**移出待办**、单独记进 resolvedGaps，
        # 后续节点读清单时不会误读成「这件事还没定」。
        if (old.get("confirmed") is True and gap.get("confirmed") is True
                and gap.get("answer")):
            gap["resolved"] = True
            gap["resolvedBy"] = old.get("decidedBy") or u"user-confirmed"
            gap["resolvedAt"] = old.get("resolvedAt") or time.strftime(
                "%Y-%m-%dT%H:%M:%S")
            resolved.append(gap)
    if resolved:
        keep = [item for item in new_gaps if not item.get("resolved")]
        payload["gaps"] = keep
        payload["resolvedGaps"] = resolved
    return payload


def prepare(feature_dir, args):
    """准备流程 → 一份结果字典（可测）。

    ``--stage scope`` 只做范围级准备（范围/影响/方案/缺口/env-probe/节点选择），
    不生成 E2E 用例与脚本骨架；``--stage e2e`` 委托给 ``prepare_e2e``；
    默认 ``all`` 保持旧总控/手动流程的完整行为。
    """
    refresh = bool(args.get("refresh"))
    prepared = []
    skipped = []
    stage = str(args.get("stage") or "all").strip().lower()
    if stage not in ("scope", "e2e", "all"):
        stage = "all"
    if stage == "e2e":
        try:
            import prepare_e2e as _prepare_e2e_module
        except Exception:
            from hooks import prepare_e2e as _prepare_e2e_module
        return _prepare_e2e_module.prepare_e2e(feature_dir, args)

    # ── 1. 仓库路径 ───────────────────────────────────────────────────
    targets = load_targets(feature_dir)

    # ── 1.1 用户上下文（主 agent 落盘的「用户说过」）──────────────────
    # **用户说过的算已确认** —— 用户在主 agent 里说了签名算法、密钥来源、
    # 前后端地址，主 agent 落进了 test-context.json，那就**不该再进缺口清单**
    # 再问一遍。这里把它合并进 targets，后面的缺口计算看到的是合并后的口径。
    user_context = load_user_context(feature_dir)
    applied = _merge_user_context(targets, user_context)
    if applied:
        save_targets(feature_dir, targets)
        prepared.append(u"test-targets.json（合并用户上下文：%s）"
                        % u"、".join(applied))
    elif user_context:
        skipped.append(u"test-context.json（已读，口径与 test-targets.json 一致）")

    backend = _target_path(targets, "backend")
    frontend = _target_path(targets, "frontend")
    if args.get("backend"):
        backend["path"] = args["backend"]
    if args.get("frontend"):
        frontend["path"] = args["frontend"]
    if args.get("repo") and not (backend.get("path") or "").strip():
        backend["path"] = args["repo"]

    backend_repo = (backend.get("path") or "").strip()
    frontend_repo = (frontend.get("path") or "").strip()

    # ── 2. 探索两个仓库（只读） ───────────────────────────────────────
    explored = {}
    if backend_repo:
        explored["backend"] = repoexplore.explore_repo(backend_repo, "backend")
    if frontend_repo:
        explored["frontend"] = repoexplore.explore_repo(frontend_repo, "frontend")

    # 探测结果**单独放** —— 不塞进人工填的字段里
    if explored:
        targets["detected"] = explored
        save_targets(feature_dir, targets)
        prepared.append(u"test-targets.json（写入 detected 段）")

    # ── 3. 测试范围 ───────────────────────────────────────────────────
    scope_path = os.path.join(feature_dir, "review", SCOPE_NAME)
    scope = {}
    if _existing(feature_dir, "review", SCOPE_NAME) and not refresh:
        skipped.append(u"%s（已有，不覆盖人工范围；只更新 junitDiscovery）" % SCOPE_NAME)
        payload = _read_json(scope_path)
        scope = payload if isinstance(payload, dict) else {}
        # **JUnit 发现是实时静态事实** —— 即使 scope 已存在也要主动重算，
        # 否则旧 scope 会一直缺 junitDiscovery，prepare 看起来成功却漏掉 provider 风险。
        if _refresh_junit_discovery(scope, backend_repo, frontend_repo):
            safewrite.atomic_write_json(scope_path, scope)
            prepared.append(u"%s（更新 junitDiscovery）" % SCOPE_NAME)
    else:
        # **用 compute_scope** —— 它自己算 git 改动文件；
        # build_scope 只收「已经算好的文件列表」，传空就等于「本次没改动」。
        scope, written = testscope.compute_scope(feature_dir,
                                                 backend_repo=backend_repo,
                                                 frontend_repo=frontend_repo)
        prepared.append(u"%s" % SCOPE_NAME if written else u"%s（没落盘）" % SCOPE_NAME)

    # ── 3.1 测试节点选择（显式 testNodes > depth 预设，盖进 scope）─────
    # **选择要盖进 scope 才能在 context 丢失时继续生效** —— 阶段子代理、
    # 重渲染、收工检查都可能在用户上下文被下一轮覆盖之后才跑。取值本身仍以
    # context 的显式值为准，scope 只是快照。同时继续写 scope.depth 兼容旧读方。
    selection = None
    if isinstance(scope, dict) and scope:
        selection = testselection.stamp(scope, feature_dir)
        safewrite.atomic_write_json(scope_path, scope)
        depth = scope.get("depth") if isinstance(scope.get("depth"), dict) else {}
        prepared.append(u"%s（测试节点=%s）" % (
            SCOPE_NAME, testselection.summary(selection)))
    else:
        selection = testselection.read(feature_dir)
        depth = selection.get("depth") or testdepth.describe(testdepth.DEFAULT_LEVEL)
    if selection.get("problem"):
        skipped.append(u"测试节点选择：%s" % selection["problem"])
    # 选择解析完成后幂等应用预跳过（未来可选节点）。没有 state 的夹具静默跳过。
    try:
        try:
            import apply_test_selection as _apply_selection_module
        except Exception:
            from hooks import apply_test_selection as _apply_selection_module
        applied_selection = _apply_selection_module.apply(
            feature_dir=feature_dir, selection=selection)
        if applied_selection.get("skippedNodes"):
            prepared.append(u"预跳过节点：%s" % u"、".join(applied_selection["skippedNodes"]))
        if not applied_selection.get("ok") and applied_selection.get("errors"):
            skipped.append(u"预跳过节点失败：%s" % u"；".join(applied_selection["errors"]))
    except Exception as exc:
        skipped.append(u"预跳过节点未应用：%s" % exc)

    # ── 4. 影响分析 ───────────────────────────────────────────────────
    impact_path = os.path.join(feature_dir, "review", IMPACT_NAME)
    previous_impact = {}
    if os.path.isfile(impact_path):
        payload = _read_json(impact_path)
        previous_impact = payload if isinstance(payload, dict) else {}
    if previous_impact and not refresh:
        skipped.append(u"%s（已有，不覆盖）" % IMPACT_NAME)
        impact_payload = previous_impact
    else:
        impact_payload, written = _cached_compute_impact(
            feature_dir, backend_repo, frontend_repo)
        # **重算也要保住人工填的字段** —— 影响分析里的 ``menu`` / ``buttons``
        # 是人（或 agent）确认过的结论，重算一遍冲掉它就是倒退。
        impact_payload = _merge_human_fields(previous_impact, impact_payload)
        # **合并完要重写回去** —— compute_impact 落的是合并前的版本
        if written:
            safewrite.atomic_write_json(impact_path, impact_payload)
        prepared.append(u"%s" % IMPACT_NAME if written else u"%s（没落盘）" % IMPACT_NAME)

    pages = []
    frontend_part = impact_payload.get("frontend") if isinstance(
        impact_payload, dict) else None
    if isinstance(frontend_part, dict):
        pages = frontend_part.get("affectedPages") or []

    # ── 4.1 早期认证/代理静态线索（只读，不覆盖人工字段）──────────────
    # 新算的影响分析已经带线索；旧产物没有时补扫一次，放进 detected 段。
    # 不重写人工影响分析，避免把 menu/buttons/source 等确认结果冲掉。
    scope_backend = scope.get("backend") if isinstance(scope, dict) else None
    scope_frontend = scope.get("frontend") if isinstance(scope, dict) else None
    backend_files = [item for item in ((scope_backend or {}).get("changedFiles") or [])
                     if isinstance(item, str)]
    frontend_files = [item for item in ((scope_frontend or {}).get("changedFiles") or [])
                      if isinstance(item, str)]
    impact_backend = impact_payload.get("backend") if isinstance(impact_payload, dict) else None
    impact_frontend = impact_payload.get("frontend") if isinstance(impact_payload, dict) else None
    auth_clues = impact_backend.get("authClues") if isinstance(impact_backend, dict) else None
    proxy_clues = impact_frontend.get("proxyClues") if isinstance(impact_frontend, dict) else None
    if not isinstance(auth_clues, dict):
        auth_clues = probe.detect_auth_clues(backend_repo, backend_files)
    if not isinstance(proxy_clues, dict):
        proxy_clues = probe.detect_proxy_clues(frontend_repo, frontend_files)
    detected = targets.get("detected") if isinstance(targets.get("detected"), dict) else {}
    detected["authClues"] = auth_clues
    detected["proxyClues"] = proxy_clues
    targets["detected"] = detected
    save_targets(feature_dir, targets)
    prepared.append(u"test-targets.json（更新认证/代理静态线索）")

    # ── 5. 环境资源探测（只读） ───────────────────────────────────────
    if _existing(feature_dir, "review", "evidence", "env-probe.json") and not refresh:
        skipped.append(u"evidence/env-probe.json（已有，不覆盖）")
    else:
        resources = targets.get("envResources")
        if isinstance(resources, list) and resources:
            envprobe.probe_resources(feature_dir, backend_repo)
            prepared.append(u"evidence/env-probe.json")
        else:
            skipped.append(u"evidence/env-probe.json（这次没有环境资源，不用探测）")

    cases = []
    plan_paths = {}
    frontend_part = scope.get("frontend") if isinstance(scope, dict) else None
    frontend_changed = bool(isinstance(frontend_part, dict)
                            and frontend_part.get("changedFiles"))
    backend_part = scope.get("backend") if isinstance(scope, dict) else None
    backend_files_for_uv = []
    if isinstance(backend_part, dict):
        backend_files_for_uv = [item for item in (backend_part.get("changedFiles") or [])
                                if isinstance(item, str)]
    uv_result = uservisible.detect(backend_repo, backend_files_for_uv)
    if stage != "scope":
        # ── 6. 端到端用例清单骨架 ─────────────────────────────────────────
        frontend_part = scope.get("frontend") if isinstance(scope, dict) else None
        frontend_changed = bool(isinstance(frontend_part, dict)
                                and frontend_part.get("changedFiles"))
        cases = []
        cases_path = os.path.join(feature_dir, "review", CASES_NAME)
        browser = targets.get("browser") if isinstance(targets.get("browser"), dict) else {}
        user_visible = browser.get("userVisibleOutput") is True

        # **后端改动里有没有用户可见输出（话术/文案）的迹象** ——
        # 这条判定**不看前端 git 改动**。前端一行没改、但后端改了话术，
        # 那些话术照样要显示在页面上、照样只能靠端到端验证。
        backend_part = scope.get("backend") if isinstance(scope, dict) else None
        backend_files = []
        if isinstance(backend_part, dict):
            backend_files = [item for item in (backend_part.get("changedFiles") or [])
                             if isinstance(item, str)]
        uv_result = uservisible.detect(backend_repo, backend_files)
        uv_signals = uv_result.get("visible") is True

        # **有端到端** = 前端改了 **或** 有人可见输出（声明过 / 静态认出的迹象）。
        has_e2e = (frontend_changed or user_visible or uv_signals)
        if os.path.isfile(cases_path):
            # **用例清单是人工产物** —— 里面的 menu / actions / expected / data
            # 是人写的，**任何情况下都不覆盖**（连 ``--refresh`` 也不）。
            skipped.append(u"%s（已有，不覆盖）" % CASES_NAME)
            payload = _read_json(cases_path)
            cases = ((payload or {}).get("cases") or []) if isinstance(payload, dict) else []
        elif not has_e2e:
            skipped.append(u"%s（前端零改动且没有用户可见输出，这次没有端到端）" % CASES_NAME)
        else:
            # **按 PRD 验收标准派生**（不是按受影响页面）—— 验收标准的真实
            # 来源是 PRD；按页面派生会漏掉同一页面上的多个分支。
            criteria = _acceptance_criteria(feature_dir)
            cases = _case_skeleton(pages, criteria)
            payload = {
                "note": u"自动生成的骨架 —— menu / actions / expected / data 要补；"
                        u"status 跑完再写。",
                "cases": cases,
            }
            if criteria:
                payload["note"] = (u"**按 PRD 的 %d 条验收标准派生**（不是按页面）—— "
                                   u"每条验收标准一条用例，断言要落到真实文本。"
                                   u"menu / actions / expected / data 要补；"
                                   u"status 跑完再写。" % len(criteria))
            _write_text(cases_path, json.dumps(payload, ensure_ascii=False,
                                                indent=2, sort_keys=True) + u"\n")
            prepared.append(u"%s（骨架%s）" % (CASES_NAME,
                                              u"，按 %d 条验收标准派生" % len(criteria)
                                              if criteria else u""))

        # ── 7. 端到端脚本计划与草稿 ───────────────────────────────────────
        plan_paths = {}
        if _existing(feature_dir, "review", PLAN_FILE) and not refresh:
            skipped.append(u"%s（已有，不覆盖）" % PLAN_FILE)
        elif _existing(feature_dir, "review", DRAFT_FILE) and not refresh:
            skipped.append(u"%s（已有，不覆盖）" % DRAFT_FILE)
        else:
            plan_paths = _write_script_plan(feature_dir, cases, pages,
                                            frontend_repo, targets, explored)
            if plan_paths:
                prepared.append(u"%s（脚本计划）" % PLAN_FILE)
                prepared.append(u"%s（脚本草稿）" % DRAFT_FILE)

    # ── 8. 测试方案骨架 ───────────────────────────────────────────────
    gaps = collect_gaps(targets, explored, scope, cases, uv_result,
                        auth_clues=auth_clues, proxy_clues=proxy_clues,
                        depth=depth, selection=selection,
                        include_e2e=(stage != "scope"),
                        feature_dir=feature_dir)
    # **方案是人工产物** —— 补完的判定标准不该被重算冲掉
    plan_path, created = plan_gen.write_plan(feature_dir, force=False,
                                             scope=scope)
    if created:
        prepared.append(u"%s（骨架）" % PLAN_NAME)
    else:
        skipped.append(u"%s（已有，不覆盖）" % PLAN_NAME)

    # ── 8. 缺口清单 ───────────────────────────────────────────────────
    gaps_payload = {
        "preparedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "feature": args.get("feature") or u"",
        "prepared": prepared,
        "skipped": skipped,
        "gaps": gaps,
        # **用户可见输出的判定结果单独落一份** —— 后面影响分析、前置检查
        # 都要用它，别各算一套（算出来不一样才是问题）。
        "userVisibleOutput": uv_result,
        "testNodes": testselection.stamp_shape(selection) if selection else {},
        "testNodesSummary": testselection.summary(selection) if selection else "",
        "authClues": auth_clues,
        "proxyClues": proxy_clues,
        "notes": [u"**准备阶段不跑任何测试** —— 跑测试是 hooks/run_tests.py 的事。",
                  u"探测出来的候选标 source=detected，确认后才算数。",
                  u"**后端话术/文案类改动也算用户可见输出** —— "
                  u"前端零改动不等于不用端到端。"],
    }
    gaps_path = os.path.join(feature_dir, "review", GAPS_NAME)
    # **人工补过的缺口说明要留下来** —— 缺口清单是无条件重写的，
    # 上一轮补的答案/结论会被冲掉（实测踩过：补完一轮，重跑又变回原样）。
    gaps_payload = _merge_gap_answers(feature_dir, gaps_payload)
    safewrite.atomic_write_json(gaps_path, gaps_payload)
    prepared.append(u"%s" % GAPS_NAME)

    return {"targets": targets, "explored": explored, "scope": scope,
            "impact": impact_payload, "cases": cases, "gaps": gaps,
            "depth": depth, "selection": selection, "stage": stage,
            "workflowFixed": testselection.workflow_scope_node_ids(feature_dir) is not None,
            "userVisibleOutput": uv_result,
            "authClues": auth_clues, "proxyClues": proxy_clues,
            "prepared": prepared, "skipped": skipped,
            "userContext": {"applied": applied,
                            "notes": (user_context.get("notes") or [])
                            if isinstance(user_context, dict) else []},
            "paths": {"gaps": gaps_path, "targets": _targets_path(feature_dir)}}


def _print_result(result):
    emit(sys.stdout, u"一次探索准备完成（**没跑任何测试**）：\n")

    selection = result.get("selection")
    if isinstance(selection, dict):
        emit(sys.stdout, u"  · 测试节点：%s\n" % testselection.summary(selection))
    # **节点选择先说** —— 它决定这轮要跑哪些 Test 节点与选项，
    # 放在最后一屏没人看，agent 会按默认组合一路跑下去。
    if isinstance(selection, dict):
        if selection.get("problem"):
            emit(sys.stdout, u"  · **Test 节点选择有问题**：%s\n" % selection["problem"])
        if selection.get("source") == "default" and not selection.get("custom") \
                and not result.get("workflowFixed"):
            emit(sys.stdout, u"  · **还没选要运行的 Test 节点**：prepare-gaps.json 里有 "
                             u"test-nodes 缺口，先按 ask-user-question 直接问用户要运行哪些节点，"
                             u"再把答案（testNodes）写进 review/test-context.json 并重跑本脚本。\n")
        elif result.get("workflowFixed"):
            emit(sys.stdout, u"  · **Test 节点按创建特性时选定的流程执行**"
                             u"（未进流程的节点这轮不做，也不再要求对应证据）。\n")
        extra = testselection.extra_evidence(selection)
        if extra:
            emit(sys.stdout, u"    本轮节点选项要求额外证据（缺一不可）：%s\n"
                 % u"、".join(item.get("label") or item.get("path") or u""
                              for item in extra))
    # 兼容旧数据：已经存在 depth 时仍显示实际口径，但不再要求用户选档位。
    depth = result.get("depth") or {}
    if isinstance(depth, dict) and depth.get("level") and isinstance(selection, dict) \
            and selection.get("raw") and selection.get("raw") != "testNodes":
        emit(sys.stdout, u"  · 旧测试档位（兼容）：%s（%s）\n"
             % (depth.get("label") or u"", depth.get("source") or u""))

    for item in result.get("prepared") or []:
        emit(sys.stdout, u"  · %s\n" % item)
    for item in result.get("skipped") or []:
        emit(sys.stdout, u"  · %s\n" % item)

    # **用户上下文已经给过的口径** —— 显式点名，主 agent 才不会又问一遍。
    user_context = result.get("userContext") or {}
    applied = user_context.get("applied") or []
    if applied:
        emit(sys.stdout, u"\n**用户上下文已确认的口径（不要再问）**：\n")
        for field in applied:
            emit(sys.stdout, u"  · %s\n" % field)
        notes = user_context.get("notes") or []
        for note in notes:
            if isinstance(note, str) and note.strip():
                emit(sys.stdout, u"  · 备注：%s\n" % note.strip())

    for section in ("backend", "frontend"):
        explored = (result.get("explored") or {}).get(section)
        if not explored:
            continue
        emit(sys.stdout, u"\n%s探索：\n" % section)
        emit(sys.stdout, u"%s\n"
             % repoexplore.summarize(explored).replace(u"\n", u"\n  "))

    for key, caption in (("authClues", u"认证/签名"), ("proxyClues", u"代理 target")):
        clues = result.get(key)
        if isinstance(clues, dict) and clues.get("items"):
            emit(sys.stdout, u"\n%s静态线索（候选，需用户确认）：\n" % caption)
            for item in clues["items"][:8]:
                emit(sys.stdout, u"  · %s:%s —— %s\n"
                         % (item.get("file") or u"", item.get("line") or u"",
                            item.get("detail") or u""))

    # **后端用户可见输出** —— 这一段要显眼：它决定「这次要不要端到端」，
    # 以前只看前端 git 改动，漏掉整类「后端改话术」的改动。
    uv_result = result.get("userVisibleOutput")
    if isinstance(uv_result, dict) and uv_result.get("visible"):
        emit(sys.stdout, u"\n**后端改动里有用户可见输出（话术/文案）的迹象**：\n")
        for item in (uv_result.get("signals") or [])[:8]:
            emit(sys.stdout, u"  · %s:%s —— %s\n"
                 % (item.get("file") or u"", item.get("line") or u"",
                    item.get("detail") or u""))
        emit(sys.stdout, u"  → **前端零改动 ≠ 不用端到端**；"
                         u"确认后写 test-targets.json 的 browser.userVisibleOutput。\n")

    scope = result.get("scope") or {}
    commands = []
    for name in ("backend", "frontend"):
        part = scope.get(name)
        if isinstance(part, dict):
            commands.extend(part.get("commands") or [])
    if commands:
        emit(sys.stdout, u"\n建议跑的命令（**只跑改动范围，不跑全量**）：\n")
        for command in commands:
            emit(sys.stdout, u"  · `%s`\n" % command)
    # **每个仓库的命令与缺口都要说** —— 只说「有命令的那几个仓库」，
    # 会让人以为没提到就是没事。
    for name, caption in (("backend", u"后端"), ("frontend", u"前端")):
        part = scope.get(name)
        if not isinstance(part, dict):
            continue
        part_commands = part.get("commands") or []
        if part_commands:
            continue
        gap = part.get("commandGap") or u""
        if gap:
            emit(sys.stdout, u"\n%s没有可执行的测试命令：\n  · %s\n" % (caption, gap))

    gaps = result.get("gaps") or []
    blocking = [item for item in gaps if item.get("blocking")]
    fatal = [item for item in gaps if item.get("fatal")]
    if gaps:
        emit(sys.stdout, u"\n**还差 %d 处要补**（一次问完就行，之后直接执行）：\n"
                 % len(gaps))
        for item in gaps:
            candidate = (item.get("candidate") or u"").strip()
            suffix = (u"（候选：%s）" % candidate) if candidate else u""
            emit(sys.stdout, u"  · %s%s\n" % (item.get("ask") or u"", suffix))
            if item.get("why"):
                emit(sys.stdout, u"      %s\n" % item["why"])
    else:
        emit(sys.stdout, u"\n没有缺口 —— 可以直接进入执行阶段。\n")

    # **有阻塞级缺口就不算「准备齐了」** —— 以前不管有没有阻塞都返回 0，
    # 主 agent 看一眼「没有缺口」就往下跑。阻塞项（路径不存在、认证没确认、
    # 节点选择无效）没解决就跑，等于把问题留到三小时后的收工门禁才炸。
    if blocking:
        emit(sys.stdout, u"\n**其中 %d 处是阻塞项** —— 这些没解决之前不要进入执行阶段：\n"
                 % len(blocking))
        for item in blocking:
            emit(sys.stdout, u"  · %s\n" % (item.get("ask") or u""))
        emit(sys.stdout, u"解决后重跑本脚本（缺口清单会重算）。\n")
    if fatal:
        emit(sys.stdout, u"\n**其中 %d 处是「这一轮跑不成」的硬阻塞**"
                      u"（环境不满足，问用户也解决不了）：\n" % len(fatal))
        for item in fatal:
            emit(sys.stdout, u"  · %s\n" % (item.get("ask") or u""))
        emit(sys.stdout, u"在这种前提下，构建/服务/端到端会如实记成「未执行」，"
                         u"**不会**被算成通过。\n")

    emit(sys.stdout, u"\n缺口清单已落盘：%s\n" % (result.get("paths") or {}).get("gaps"))


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[prepare_test] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[prepare_test] 认不出项目目录（PROJECT_DIR / "
                         "PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[prepare_test] feature 目录不存在：%s\n" % feature_dir)
        return 1

    result = prepare(feature_dir, args)
    _print_result(result)
    # **有「这一轮跑不成」的缺口 → 退出码非 0** —— 让「环境不满足」这件事
    # 在脚本层面就看得见，而不是靠读控制台长文。普通缺口（问用户就能补的）
    # 仍然返回 0：主 agent 问完用户重跑即可，返回非 0 会被误读成节点失败。
    gaps = result.get("gaps") or []
    if any(item.get("fatal") for item in gaps):
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **准备失败不该把流程卡死** —— 说清楚原因，放行。
        import traceback
        emit(sys.stderr, "[prepare_test] 准备出错（已跳过）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
