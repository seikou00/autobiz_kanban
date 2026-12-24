# -*- coding: utf-8 -*-
"""**五个 Test 节点逐个的执行情况** —— 报告页上要一眼看出谁跑了、谁跳了。

## 为什么要有这个模块

Test 阶段拆成 5 个看板节点（``test.prepare`` → ``test.e2e`` → ``test.review``
→ ``test.runtime`` → ``dev.test``）之后，报告页上**只有两处**提到它们：

- 0.4「验证覆盖一览」里的「Test 节点选择」一行 —— 说的是**口径**
  （这一轮选了哪些节点、跳过的写了什么原因）；
- 11.4「各阶段总结」里的节点总结 —— 只有**真的跑了并交了总结**的节点才有。

于是有一件事读者在报告上**答不出来**：

> 「定向测试」这一行写着「启用」，可这个节点到底跑了没有？

「选了启用」和「实际跑了」是两件事。选了启用但没跑（没交总结、没产出证据），
报告上**一个字都没有** —— 读者分不清「跑了并通过」和「压根没跑」。

## 这个模块给出什么

``node_rows(feature_dir, sections)`` —— 五个节点各一行，三段信息：

1. **本轮口径**（要不要做）：来自 ``testselection``（用户的选择 + 看板运行时跳过）；
2. **实际执行**（做没做、做了有没有结论）：**这个节点有没有交总结**
   （``summaries/<节点 id>.json`` 或流程记录里对应的小节）；
3. **证据**：该节点在 ``board_config.json`` 里声明的**必需产物**有没有落盘。

**只说磁盘上有的事实** —— 没交总结就说没交，不替 agent 编结论。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os

from . import node_scope
from . import testselection

_STRING_TYPES = (str,)

#: 执行情况的三档结论。
EXECUTED = "executed"          # 跑了并交了总结
PARTIAL = "partial"            # 跑了（有产物）但没交总结
NOT_RUN = "not_run"            # 口径说要做，实际什么都没留下
SKIPPED = "skipped"            # 这一轮明确不做

_EXECUTION_LABELS = {
    EXECUTED: u"已执行并有结论",
    PARTIAL: u"已执行但没交节点总结",
    NOT_RUN: u"未执行",
    SKIPPED: u"已跳过",
}


def _read_json(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.load(handle)
    except Exception:
        return {}
    finally:
        handle.close()
    return payload if isinstance(payload, dict) else {}


def _file_exists(feature_dir, relative):
    if not feature_dir or not relative:
        return False
    path = os.path.join(feature_dir, *str(relative).replace("\\", "/").split("/"))
    return os.path.isfile(path)


def _summary_file(feature_dir, node_id):
    """节点自己的总结文件（``summaries/<节点 id>.json``）—— 读不到返回空。"""
    if not feature_dir:
        return {}
    path = os.path.join(feature_dir, "summaries", "%s.json" % node_id)
    return _read_json(path)


def _section_of(sections, node_id):
    """节点自己的总结（流程记录的小节或 ``summaries/<节点 id>.json``）。"""
    for section in sections or []:
        if not isinstance(section, dict):
            continue
        if str(section.get("key") or "") == node_id:
            return section
    return {}


def _has_summary_file(feature_dir, node_id):
    return os.path.isfile(os.path.join(feature_dir, "summaries", "%s.json" % node_id))


def node_label(node_id):
    """节点显示名 —— 事实源是 ``board_config.json``（读不到退回注册表）。"""
    label = node_scope.node_label(node_id)
    if label and label != node_id:
        return label
    for item in testselection.NODE_REGISTRY:
        if item.get("id") == node_id:
            return item.get("label") or node_id
    return node_id or ""


def _policy_label(policy):
    return u"必做" if policy == "required" else u"可选"


def _execution_of(node_id, feature_dir, sections):
    """这个节点**实际**执行到哪一步。"""
    section = _section_of(sections, node_id)
    # **结论那句话从哪来** —— 流程记录里的小节优先；没有就读节点自己的总结文件。
    headline = str(section.get("headline") or "")
    if not headline:
        headline = str(_summary_file(feature_dir, node_id).get("headline") or "")
    has_section = bool(section) or _has_summary_file(feature_dir, node_id)
    # **必需产物**才是「这个节点跑了」的证据（全部产物里混着报告页自己）。
    required = [item["path"] for item in node_scope.node_artifact_specs(node_id)
                if item.get("required")]
    present = [path for path in required if _file_exists(feature_dir, path)]
    missing = [path for path in required if path not in present]
    if has_section:
        state = EXECUTED
    elif present:
        state = PARTIAL
    else:
        state = NOT_RUN
    return {
        "state": state,
        "label": _EXECUTION_LABELS[state],
        "headline": headline,
        "presentEvidence": present,
        "missingEvidence": missing,
    }


def node_rows(feature_dir, sections=None):
    """五个 Test 节点逐个的执行情况。

    返回的每行：

    - ``id`` / ``label`` —— 节点 id 与显示名；
    - ``decision`` —— 本轮口径（「启用」/「跳过」）；
    - ``skipReason`` —— 跳过原因（跳过时才有）；
    - ``policy`` —— 「必做」/「可选」；
    - ``execution`` —— 实际执行情况（状态、标签、结论一句话、缺哪些产物）。

    **没有选择快照时按默认预设算** —— ``testselection.read`` 读不到快照
    就返回默认档（五个节点都启用，端到端按项目有没有 UI 自动判定）。
    **不写「未记录」** —— 那会让读者以为没人决定过，而门禁其实是按默认口径走的。
    """
    feature_dir = feature_dir or ""
    try:
        selection = testselection.read(feature_dir) if feature_dir else None
    except Exception:
        selection = None

    rows = []
    for item in testselection.NODE_REGISTRY:
        node_id = item.get("id")
        if not node_id:
            continue
        state = ""
        reason = ""
        if isinstance(selection, dict):
            state = testselection.node_state(selection, node_id)
            reason = testselection.node_skip_reason(selection, node_id)
        # **运行时跳过优先** —— 那是人刚刚按下的按钮，比选择快照新。
        try:
            runtime_reason = testselection.node_skip_reason_of(feature_dir, node_id)
        except Exception:
            runtime_reason = ""
        if runtime_reason:
            reason = runtime_reason
            state = testselection.SKIPPED

        decision = u"跳过" if state == testselection.SKIPPED else u"启用"

        execution = _execution_of(node_id, feature_dir, sections)
        if decision == u"跳过":
            # **口径说不做 → 实际就是没做**，不管磁盘上残留了什么。
            execution = {
                "state": SKIPPED,
                "label": _EXECUTION_LABELS[SKIPPED],
                "headline": "",
                "presentEvidence": [],
                "missingEvidence": [],
            }
        rows.append({
            "id": node_id,
            "label": node_label(node_id),
            "decision": decision,
            "skipReason": reason,
            "policy": _policy_label(item.get("policy")),
            "execution": execution,
        })
    return rows


def summary_line(rows):
    """一句话摘要 —— 「5 个节点：3 个执行、1 个跳过、1 个未执行」。"""
    if not rows:
        return u""
    counts = {}
    for row in rows:
        key = (row.get("execution") or {}).get("state") or NOT_RUN
        counts[key] = counts.get(key, 0) + 1
    parts = []
    for state in (EXECUTED, PARTIAL, NOT_RUN, SKIPPED):
        if counts.get(state):
            parts.append(u"%s %d" % (_EXECUTION_LABELS[state], counts[state]))
    return u"；".join(parts)
