# -*- coding: utf-8 -*-
"""**总结门禁的防卡死计数** —— 「同一会话被拦两次就放行」。

## 为什么单独一个模块

收尾兜底 hook（``hooks/require_summary.py``）与证据门禁
（``hooks/require_evidence.py``）是**两道独立的闸**：

- 证据门禁看「证据产物齐不齐」→ 走 ``board_core/review/gate.py``；
- 总结门禁看「该交的总结交没交、入没入库」→ 看 ``board_core/summary.py``。

**两道闸都得有防卡死兜底** —— 证据门禁早就有（``gate.MAX_BLOCKS_PER_SESSION``），
总结门禁以前没有。结果是：agent 写不出合格的总结、或入库反复失败时，
Stop hook 会**一轮一轮地拦下去**，宿主不会自己收手 —— 表现成思考死循环。

## 口径与证据门禁一致

- 拦两次、第三次放行（``MAX_BLOCKS_PER_SESSION = 2``）；
- 没有会话标识时用固定兜底键 ``__default__`` —— 否则计数无处落，
  「拦两次就放行」永远不生效；
- 计数**按 feature 目录分文件**（``review/summary-gate-state.json``），
  与证据门禁的 ``review/gate-state.json`` 分开 —— 两种缺口互不抵扣。

**放行不等于通过** —— 缺口照旧留在报告里（那一节没有内容），
门禁只是不再无限拦人。

只用标准库，**要求 Python 3.7+**。
"""

import os

# **同一会话被拦几次之后放行** —— 与 ``gate.MAX_BLOCKS_PER_SESSION`` 同口径。
MAX_BLOCKS_PER_SESSION = 2

# **没有 session id 时用的兜底键** —— 跟证据门禁一样，
# 必须有个稳定落点，否则「拦两次就放行」永远不生效。
DEFAULT_SESSION_KEY = "__default__"

STATE_NAME = "summary-gate-state.json"


def state_path(feature_dir):
    """计数状态文件路径 —— ``<FEATURE_DIR>/review/summary-gate-state.json``。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", STATE_NAME)


def _key(session_id):
    text = (session_id or "").strip()
    if not text:
        return DEFAULT_SESSION_KEY
    return text


def _read(path):
    """读状态 —— 读不到就是空（坏文件不该把流程卡死）。"""
    if not path or not os.path.isfile(path):
        return {}
    try:
        import io
        import json
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            payload = json.loads(handle.read() or "{}")
        finally:
            handle.close()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _write(path, payload):
    """原子写 —— 计数状态不该写坏。"""
    if not path:
        return False
    from . import gate
    return gate._write_json(path, payload)  # noqa: SLF001 - 同包复用它的原子写


def session_blocks(feature_dir, session_id):
    """这个会话已经被拦过几次。"""
    state = _read(state_path(feature_dir))
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        return 0
    record = sessions.get(_key(session_id))
    if not isinstance(record, dict):
        return 0
    try:
        return int(record.get("blocks") or 0)
    except Exception:
        return 0


def record_block(feature_dir, session_id):
    """记一次拦截，返回累计被拦次数。"""
    path = state_path(feature_dir)
    state = _read(path)
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}
        state["sessions"] = sessions
    key = _key(session_id)
    record = sessions.get(key)
    if not isinstance(record, dict):
        record = {"blocks": 0}
        sessions[key] = record
    try:
        record["blocks"] = int(record.get("blocks") or 0) + 1
    except Exception:
        record["blocks"] = 1
    _write(path, state)
    try:
        return int(record.get("blocks") or 0)
    except Exception:
        return 0


def should_block(feature_dir, session_id):
    """这次该不该拦。

    返回 ``(True, 0)`` —— 该拦，拦之前的次数；
    返回 ``(False, N)`` —— 放行，N 是已经拦过几次。
    """
    blocks = session_blocks(feature_dir, session_id)
    if blocks >= MAX_BLOCKS_PER_SESSION:
        return False, blocks
    return True, blocks


# ── 测试前置的硬拦截（独立计数） ───────────────────────────────────────
#
# **与总结缺口、证据缺口分开计数** —— 三种缺口的性质不同，
# 互不抵扣：总结没写、证据没拿、前置没做，是三件不同的事。
#
# **为什么单独一套**：测试前置是「硬拦」——
# 缺了用例清单 / 影响分析 / 造数，测试等于白跑，
# 不能等到"总结也写完了"才一起放行。
#
# **但仍保留死循环兜底** —— 前置缺失时 agent 可能**补不出来**
# （比如宿主没有浏览器回放工具）。没有兜底就会一轮一轮被拦下去，
# 表现成思考死循环。所以拦两次后放行，**缺口照样写进报告**。

PREFLIGHT_KEY_PREFIX = "preflight:"


def _preflight_key(session_id):
    text = (session_id or "").strip()
    if not text:
        text = DEFAULT_SESSION_KEY
    return PREFLIGHT_KEY_PREFIX + text


def preflight_blocks(feature_dir, session_id):
    """前置缺失这条闸，已经被拦过几次。"""
    state = _read(state_path(feature_dir))
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        return 0
    record = sessions.get(_preflight_key(session_id))
    if not isinstance(record, dict):
        return 0
    try:
        return int(record.get("blocks") or 0)
    except Exception:
        return 0


def record_preflight_block(feature_dir, session_id):
    """记一次前置拦截，返回累计次数。"""
    path = state_path(feature_dir)
    state = _read(path)
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}
        state["sessions"] = sessions
    key = _preflight_key(session_id)
    record = sessions.get(key)
    if not isinstance(record, dict):
        record = {"blocks": 0}
        sessions[key] = record
    try:
        record["blocks"] = int(record.get("blocks") or 0) + 1
    except Exception:
        record["blocks"] = 1
    _write(path, state)
    try:
        return int(record.get("blocks") or 0)
    except Exception:
        return 0


def should_block_preflight(feature_dir, session_id):
    """前置缺失这次该不该拦（第一次就拦；拦满两次后放行）。

    返回 ``(True, 0)`` / ``(False, N)``，口径与 ``should_block`` 一致。
    """
    blocks = preflight_blocks(feature_dir, session_id)
    if blocks >= MAX_BLOCKS_PER_SESSION:
        return False, blocks
    return True, blocks
