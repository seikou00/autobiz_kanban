# -*- coding: utf-8 -*-
"""**Hook 事件流水** —— 读 feature 目录里的 ``hooks.ndjson``。

**为什么报告要读它**：报告里「过程受控」这一指标以前只能写
「未提供 Hook 事件流水，不能据此断言运行时门禁均未被绕过」——
而这份流水**本来就在磁盘上**（看板状态每次推进都追加一条，
见 ``board_core/runtime.py::append_hook_event``）。

**只写事实**：读不到就返回空结构，指标落回「未提供」，
不拿「有文件」当「门禁都过了」—— 流水只覆盖 checkpoint 变更，
不是完整审计日志，口径要说准。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import time

from . import safewrite

# 流水文件名（与 ``board_core/runtime.py`` 写出的位置一致）
HOOK_LOG_NAME = "hooks.ndjson"


def hook_log_path(feature_dir):
    """feature 目录里的流水文件路径。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, HOOK_LOG_NAME)


def append_event(feature_dir, event, message="", **extra):
    """追加一条代码后验证/门禁事件；失败不阻塞主流程。"""
    if not feature_dir:
        return None
    payload = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "eventId": str(event or ""), "from": "", "to": "", "nodeId": "",
        "sessionId": str(extra.get("sessionId") or ""), "message": str(message or ""),
    }
    payload.update(extra)
    path = hook_log_path(feature_dir)
    try:
        safewrite.ensure_parent(path)
        with io.open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
            handle.flush()
        return path
    except Exception:
        return None


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def read_hook_events(feature_dir):
    """读 ``hooks.ndjson``，返回事件列表（**按时间顺序**）。

    返回 ``[{"ts", "eventId", "from", "to", "nodeId", "sessionId", "message"}]``；
    文件不存在或读失败返回空列表 —— **读不到就说读不到，不编**。
    """
    path = hook_log_path(feature_dir)
    if not path or not os.path.isfile(path):
        return []
    events = []
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            for raw in handle:
                line = raw.strip()
                if not line:
                    continue
                try:
                    payload = json.loads(line)
                except Exception:
                    # 一行坏 JSON 不该让整份流水作废 —— 跳过这一行。
                    continue
                if not isinstance(payload, dict):
                    continue
                events.append({
                    "ts": _text(payload.get("ts")),
                    "eventId": _text(payload.get("eventId")),
                    "from": _text(payload.get("from")),
                    "to": _text(payload.get("to")),
                    "nodeId": _text(payload.get("nodeId")),
                    "sessionId": _text(payload.get("sessionId")),
                    "message": _text(payload.get("message")),
                })
        finally:
            handle.close()
    except Exception:
        return events
    return events


def summarize(feature_dir):
    """流水摘要 —— 报告与门禁都消费这一份。

    返回::

        {
            "available": bool,        # 有没有读到流水
            "count": int,             # 事件总数
            "nodes": [节点 id],       # 出现过的节点（按出现顺序）
            "sessions": [session id], # 出现过的会话（去重，按出现顺序）
            "first": 时间, "last": 时间,
            "transitions": [(from, to)],  # 状态流转（按顺序）
        }
    """
    events = read_hook_events(feature_dir)
    summary = {
        "available": bool(events),
        "count": len(events),
        "nodes": [],
        "sessions": [],
        "first": "",
        "last": "",
        "transitions": [],
    }
    for event in events:
        node = event.get("nodeId") or ""
        if node and node not in summary["nodes"]:
            summary["nodes"].append(node)
        session = event.get("sessionId") or ""
        if session and session not in summary["sessions"]:
            summary["sessions"].append(session)
        if not summary["first"]:
            summary["first"] = event.get("ts") or ""
        summary["last"] = event.get("ts") or summary["last"]
        transition = (event.get("from") or "", event.get("to") or "")
        if transition not in summary["transitions"]:
            summary["transitions"].append(transition)
    return summary
