#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**记下「这个会话负责哪个看板节点」** —— PreSkillUse / PostSkillUse hook。

## 为什么需要它

同一个 feature 上可以同时跑多个会话（``test.runtime`` 与 ``test.e2e`` 并行）。
但**流程状态（checkpoint）是 feature 全局的一份**，谁都能读到。

于是出现过这样的越界（实测）：``test.runtime`` 会话收工时，Stop 门禁读到的是
e2e 会话刚推进的全局 checkpoint，于是按「e2e 的要求」审它，逼它去改 e2e
**正在写**的 ``review/evidence/browser-test.json``。

要按节点分工，门禁必须先知道**「我是谁」**。宿主给每个会话一个稳定的
``session_id``，skill 名又与节点一一对应（``board_config.json`` 的
``workflow.nodes[].skill``），这里就把 ``session_id → node_id`` 记下来。

## 记在哪

``<FEATURE_DIR>/.runtime/session-nodes.json``（见
``board_core/review/node_scope.py``）。

## 记不上不算失败

归属信息只是「更准的判断依据」—— 记不上时门禁退让放行，
**不能因为写不进去就把用户的流程卡死**。

## 输出约定

只往 stderr 写日志；stdout 一律为空（放行）。

只用标准库，要求 Python 3.7+。
"""

import io
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core.review import node_scope  # noqa: E402 - 需要在 sys.path 调整之后

STRING_TYPES = (str,)


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def read_payload():
    try:
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def pick(payload, payload_keys, env_keys):
    for key in payload_keys:
        value = payload.get(key)
        if isinstance(value, STRING_TYPES) and value.strip():
            return value.strip()
    for key in env_keys:
        value = os.environ.get(key)
        if isinstance(value, STRING_TYPES) and value.strip():
            return value.strip()
    return None


def resolve_project_dir(payload):
    """项目目录（插件状态所在的地方）。

    宿主给的 ``project_dir`` 有时是绝对路径、有时只是目录名 —— 两种都认；
    认不出来就返回 None（本次不记）。
    """
    raw = pick(payload, ["project_dir"], ["PROJECT_DIR", "PROJECT_CODE"])
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = pick(payload, ["plugin_workspace"], ["PLUGIN_WORKSPACE"])
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def main():
    payload = read_payload()

    session_id = pick(payload, ["session_id"], ["SESSION_ID", "session_id"])
    if not session_id:
        emit(sys.stderr, "[bind_session_node] 没有 session_id，本次不记归属。\n")
        return 0

    skill = pick(payload, ["skill_name"], [])
    node_id = node_scope.node_for_skill(skill)
    if not node_id:
        # **不是看板节点的 skill**（比如通用技能）—— 不记，别把会话绑到
        # 一个猜出来的节点上。
        emit(sys.stderr,
             "[bind_session_node] skill %s 不是看板节点的 skill，本次不记归属。\n"
             % (skill or "(空)"))
        return 0

    feature = pick(payload, ["feature_id"], ["FEATURE_ID"])
    project_dir = resolve_project_dir(payload)
    if not feature or not project_dir:
        emit(sys.stderr, "[bind_session_node] 认不出 feature 目录，本次不记归属。\n")
        return 0

    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if node_scope.bind_session_node(feature_dir, session_id, node_id):
        emit(sys.stderr,
             "[bind_session_node] 会话 %s → 节点 %s（skill=%s）。\n"
             % (session_id, node_id, skill))
    else:
        emit(sys.stderr,
             "[bind_session_node] 会话 %s → 节点 %s 记不上（不影响流程）。\n"
             % (session_id, node_id))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as error:
        # **门禁自己出错也放行** —— 绝不因为归属记不上把用户的流程卡死。
        emit(sys.stderr, "[bind_session_node] hook 出错（已放行）：%s\n" % error)
        sys.exit(0)
