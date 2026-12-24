# -*- coding: utf-8 -*-
"""**生成测试方案骨架** —— 把「跑之前该定下的事」先落成一份文件。

**为什么要有它**：测试方案（``review/test-plan.md``）是**跑之前**定下的
「测什么 / 怎么算通过 / 哪些明确不测 / 回归范围 / 阻塞项」。以前整篇都靠模型手写，
结果常常漏掉「哪些改动没测到」「哪条资源没建好」这类**本来就有事实答案**的内容。

这里把**有事实答案的部分**自动填好：

- 「测什么」—— 按 ``review/test-scope.json``（改了哪些模块、对应哪些测试文件、
  哪些改动没有对应测试）；
- 「回归范围」—— 按范围文件里的公共代码提示；
- 「阻塞项」—— 按 ``review/evidence/env-probe.json`` 的探测结果（哪条资源没就绪）。

**需要判断的部分留空并标出来**（``〔待补：…〕``）—— 「判定标准」「明确不测」
这些是人的判断，脚本不替人编。

**不覆盖已有的方案** —— 人写过的方案比脚本生成的强（默认不覆盖，
``--force`` 才重来）。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os

from .safewrite import to_text

# 待补标记 —— 人（或 agent）看到就该把它填掉。
TODO = u"〔待补：%s〕"

# 方案文件的落点。
PLAN_RELATIVE = os.path.join("review", "test-plan.md")


def plan_path(feature_dir):
    return os.path.join(feature_dir, PLAN_RELATIVE)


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


def _module_lines(scope, key, caption):
    """一个仓库的「测什么」—— 按模块列。"""
    part = scope.get(key)
    if not isinstance(part, dict):
        return []
    lines = []
    modules = part.get("modules") or []
    if not modules:
        lines.append(u"- %s：没有识别到改动模块" % caption)
        return lines
    for module in modules:
        name = module.get("name") or u"(仓库根)"
        changed = module.get("changedFiles") or []
        lines.append(u"- %s：%s（改了 %d 个文件）"
                     % (caption, name, len(changed)))
        tests = module.get("tests") or []
        if tests:
            lines.append(u"  - 对应测试：%s" % u"、".join(tests[:20]))
            if len(tests) > 20:
                lines.append(u"  - …… 还有 %d 个测试文件" % (len(tests) - 20))
        else:
            lines.append(u"  - **没有对应测试文件**")
        commands = module.get("commands") or []
        if commands:
            lines.append(u"  - 建议命令：`%s`" % u"`、`".join(commands))
    untested = part.get("untested") or []
    if untested:
        lines.append(u"- **这些改动没有对应测试文件**（%d 处）—— "
                     u"要么补测试，要么在总结里写明「这部分没测到」：" % len(untested))
        for item in untested[:20]:
            lines.append(u"  - %s" % item)
        if len(untested) > 20:
            lines.append(u"  - …… 还有 %d 处" % (len(untested) - 20))
    return lines


def _regression_lines(scope):
    """「回归范围」—— 按范围文件里的公共代码提示。"""
    lines = []
    for key, caption in (("backend", u"后端"), ("frontend", u"前端")):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        for hint in part.get("regressionHints") or []:
            if not isinstance(hint, dict):
                continue
            lines.append(u"- %s · %s —— %s"
                         % (caption, hint.get("module") or u"",
                            hint.get("reason") or u""))
            lines.append(u"  - %s" % (hint.get("suggestion") or u""))
    if not lines:
        lines.append(u"- 改动不在公共代码上（util / entity / common…），"
                     u"按改动模块跑即可。")
    lines.append(u"- %s" % (TODO % u"确认要回归哪些模块，并写明理由"))
    return lines


def _blocking_lines(feature_dir):
    """「阻塞项」—— 按探测产物（哪条资源没就绪）。"""
    from . import testscope as review_testscope
    lines = []
    try:
        conditions = review_testscope.read_conditions(feature_dir)
    except Exception:
        conditions = {}
    pending = review_testscope.env_resources_pending(conditions)
    unchecked = review_testscope.env_resources_unchecked(conditions)
    for item in pending:
        name = item.get("name") or u""
        state = item.get("state")
        if state == "unchecked":
            lines.append(u"- %s —— **还没探测过**（清单里没有可执行的探测定义）" % name)
        else:
            lines.append(u"- %s —— 未就绪（%s）"
                         % (name, item.get("detail") or item.get("howToCreate") or u""))
            lines.append(u"  - 受影响的用例记「未执行」+ 原因，**不 mock**")
    if not pending:
        lines.append(u"- 没有未就绪的环境资源。")
    if unchecked:
        lines.append(u"- 其中 %d 项还没探测过（探测结果在 "
                     u"review/evidence/env-probe.json）。" % len(unchecked))
    lines.append(u"- %s" % (TODO % u"写清还有哪些阻塞项、谁来解"))
    return lines


def _criteria_lines(scope):
    """「判定标准」—— 模板 + 待补（脚本不替人定标准）。"""
    lines = [
        u"- 每个目标端点 ≥1 happy path + ≥1 error path，响应做 schema 校验",
        u"- 写接口要有「响应 ↔ 落库」对账断言",
        u"- 全部通过才算通过；有一条失败即整体不通过",
    ]
    changed = []
    for key in ("backend", "frontend"):
        part = scope.get(key)
        if isinstance(part, dict):
            changed.extend(part.get("changedFiles") or [])
    if changed:
        lines.append(u"- 本次改动共 %d 个文件 —— %s"
                     % (len(changed), TODO % u"补充这些改动各自的通过标准"))
    else:
        lines.append(u"- %s" % (TODO % u"写清通过标准"))
    return lines


def _not_testing_lines(scope):
    """「明确不测」—— 只列事实，不替人编理由。"""
    lines = []
    for key, caption in (("backend", u"后端"), ("frontend", u"前端")):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        modules = part.get("modules") or []
        if modules:
            names = u"、".join(item.get("name") or u"" for item in modules)
            lines.append(u"- %s 之外的模块（本次只改到 %s）—— %s"
                         % (caption, names, TODO % u"写明不测的理由"))
    if not lines:
        lines.append(u"- %s" % (TODO % u"写明这次明确不测什么、为什么"))
    return lines


def build_plan(feature_dir, scope=None):
    """生成测试方案文本（**五块**）。"""
    if scope is None:
        scope = _read_json(os.path.join(feature_dir, "review", "test-scope.json")) or {}
    targets = _read_json(os.path.join(feature_dir, "review", "test-targets.json")) or {}

    lines = []
    lines.append(u"# 本次测试方案")
    lines.append(u"")
    lines.append(u"> 骨架由 `hooks/test_plan.py` 自动生成（依据 `review/test-scope.json`、"
                 u"`review/evidence/env-probe.json`）。")
    lines.append(u"> 标着 %s 的地方是**要人/agent 判断的** —— 补完再跑测试。"
                 % (TODO % u"…"))
    lines.append(u"")

    code_ref = targets.get("codeRef") or {}
    env_name = targets.get("envName") or ""
    if isinstance(code_ref, dict) and (code_ref.get("branch") or code_ref.get("commit")):
        lines.append(u"- 被测代码：%s%s"
                     % (code_ref.get("branch") or u"",
                        (u" @ %s" % code_ref["commit"]) if code_ref.get("commit") else u""))
    if env_name:
        lines.append(u"- 环境：%s" % env_name)
    node_selection = scope.get("testNodes") if isinstance(scope, dict) else None
    printed_nodes = False
    if isinstance(node_selection, dict) and isinstance(node_selection.get("decisions"), dict):
        try:
            from . import testselection
            if node_selection.get("source") == "default" and not node_selection.get("custom"):
                lines.append(u"- 测试节点选择：待用户确认（按 prepare-gaps.json 的 "
                             u"test-nodes 缺口直接选节点，不再选 light/standard/deep 档位）")
                printed_nodes = True
                raise StopIteration
            lines.append(u"- 测试节点选择：%s" % testselection.summary(node_selection))
            for node_id in testselection.NODE_ORDER:
                entry = (node_selection.get("decisions") or {}).get(node_id) or {}
                if entry.get("state") == testselection.SKIPPED and entry.get("reason"):
                    lines.append(u"  - %s 跳过原因：%s" % (node_id, entry.get("reason")))
            required_evidence = node_selection.get("requiredEvidence") or []
            if required_evidence:
                lines.append(u"  - 节点要求的硬证据：%s" % u"、".join(
                    str(item.get("label") or item.get("path") or "")
                    for item in required_evidence if isinstance(item, dict)))
            printed_nodes = True
        except StopIteration:
            printed_nodes = True
        except Exception:
            pass
    # **节点选择写在方案抬头** —— 方案是执行时看的第一份文件；旧 feature 没有
    # testNodes 快照时才回退显示历史 depth 档位（仅兼容，不再让用户选择）。
    depth = scope.get("depth") if isinstance(scope, dict) else None
    if not printed_nodes and isinstance(depth, dict) and depth.get("level"):
        lines.append(u"- 测试节点选择（旧档位兼容）：%s（%s）—— %s"
                     % (depth.get("label") or u"", depth.get("level") or u"",
                        depth.get("summary") or u""))
        extra = [item.get("label") or item.get("path") or u""
                 for item in (depth.get("extraEvidence") or [])
                 if isinstance(item, dict)]
        extra = [item for item in extra if item]
        if extra:
            lines.append(u"  - 本档额外硬要求（缺一不可）：%s" % u"、".join(extra))
        allowed = [item for item in (depth.get("skippableLabels")
                                     or depth.get("skippableClasses") or []) if item]
        if allowed:
            lines.append(u"  - 允许不做（须写原因）：%s" % u"、".join(allowed))
    lines.append(u"")

    lines.append(u"## 测什么")
    lines.append(u"")
    measured = _module_lines(scope, "backend", u"后端")
    measured += _module_lines(scope, "frontend", u"前端")
    if not measured:
        measured = [u"- %s" % (TODO % u"写清这次测什么（没有测试范围文件可依据）")]
    lines.extend(measured)
    lines.append(u"")

    lines.append(u"## 判定标准")
    lines.append(u"")
    lines.extend(_criteria_lines(scope))
    lines.append(u"")

    lines.append(u"## 明确不测（及原因）")
    lines.append(u"")
    lines.extend(_not_testing_lines(scope))
    lines.append(u"")

    lines.append(u"## 回归范围")
    lines.append(u"")
    lines.extend(_regression_lines(scope))
    lines.append(u"")

    lines.append(u"## 阻塞项")
    lines.append(u"")
    lines.extend(_blocking_lines(feature_dir))
    lines.append(u"")

    return u"\n".join(lines)


def write_plan(feature_dir, force=False, scope=None):
    """落盘 ``review/test-plan.md`` → ``(path, created)``。

    **默认不覆盖** —— 人写过的方案比脚本生成的强。
    """
    path = plan_path(feature_dir)
    if os.path.isfile(path) and not force:
        return path, False
    text = build_plan(feature_dir, scope)
    from . import safewrite
    try:
        safewrite.atomic_write_text(path, text)
    except Exception:
        return None, False
    return path, True
