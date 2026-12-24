#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**验证证据门禁** —— 缺证据就别收工（Stop / PostSkillUse hook）。

## 它做什么

1. 找到本次 feature 目录与代码仓库；
2. 问门禁（``board_core/review/gate.py``）还缺哪几类验证证据；
3. 按模式处理：

   - ``off``     —— 放行；
   - ``observe`` —— **只记录**「这次本来会被拦」，放行（上线期看误报）；
   - ``enforce`` —— 缺证据就拦住这一轮，并把**该跑什么命令、落哪个文件**
     一次讲清楚（宿主 agent 照着做就能补齐）。

## 放行的三条退路（门禁不逼人编证据）

1. 证据产物齐（``<FEATURE_DIR>/review/evidence/``）；
2. ``not-applicable.json`` 声明本项目不适用；
3. ``review/delivery.json`` 里该类写了状态（哪怕是「未执行」+ 原因）。

**同一会话被拦两次后放行** —— 不让 agent 无限重试。

## 用法

```
python hooks/require_evidence.py [--feature "<特性名>"] [--project-dir <目录>]
```

只用标准库，**要求 Python 3.7+**。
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

from board_core.review import gate  # noqa: E402 - 需要在 sys.path 调整之后
from board_core.review import node_scope  # noqa: E402 - 同上
from board_core.review import process  # noqa: E402


def emit(stream, text):
    """往 stdout / stderr 写文本。"""
    try:
        stream.write(text)
        return
    except UnicodeEncodeError:
        pass
    except Exception:
        return
    try:
        stream.write(text.encode("utf-8"))
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--feature", "-f") and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def read_stdin_payload():
    """读宿主给的 stdin 载荷（JSON）—— **有就用，没有也不影响**。

    宿主的规范载荷里有 ``feature_id`` / ``session_id`` /
    ``workspace_path``（见宿主 ``src/main/hooks/runner.ts``），
    但它不是强制的 —— 读不到就退回环境变量。
    """
    try:
        if sys.stdin is None:
            return {}
        raw = sys.stdin.read()
    except Exception:
        return {}
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def resolve_project_dir(args, payload):
    """项目目录（插件状态所在的地方）。"""
    raw = (args.get("project_dir")
           or payload.get("workspace_path")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PROJECT_CODE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def resolve_feature(args, payload):
    raw = (args.get("feature")
           or payload.get("feature_id")
           or os.environ.get("FEATURE_ID") or "")
    return raw.strip()


def find_repo_root(feature_dir):
    """代码仓库根 —— 从各节总结里的 ``repoRoot`` 取（与 run_review 同一口径）。"""
    return gate.find_repo_root(feature_dir)


def main(argv):
    args = parse_args(argv)
    payload = read_stdin_payload()

    feature = resolve_feature(args, payload)
    if not feature:
        # 没 feature 就没有 feature 目录 —— 没东西可查，放行。
        emit(sys.stderr, "[require_evidence] 没给 feature，本次不检查证据。\n")
        return 0

    project_dir = resolve_project_dir(args, payload)
    if not project_dir:
        emit(sys.stderr, "[require_evidence] 认不出项目目录，本次不检查证据。\n")
        return 0

    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[require_evidence] feature 目录不存在，本次不检查证据。\n")
        return 0

    repo_root = find_repo_root(feature_dir)
    session_id = (payload.get("session_id")
                  or os.environ.get("SESSION_ID")
                  or os.environ.get("session_id") or "")

    # **按节点分组查** —— 同一 feature 上可以同时跑多个会话
    # （``test.runtime`` 与 ``test.e2e`` 并行）。以前门禁按「这个仓库该有哪几类
    # 证据」一刀切，于是 ``test.runtime`` 的 skill 一收工就被要求补 E2E /
    # 浏览器端到端证据 —— **逼它去动另一个节点的产物**（实测踩过）。
    node_id = node_scope.resolve_session_node(
        feature_dir, session_id, [payload.get("skill_name") or ""])

    decision = gate.decide(feature_dir, repo_root or "", session_id, node_id=node_id)
    action = decision.get("action")
    detail = decision.get("detail") or {}
    process.append_event(feature_dir, "evidence_gate.%s" % action,
                         decision.get("reason") or "", sessionId=session_id,
                         nodeId=node_id,
                         missing=[item.get("key") for item in (detail.get("missing") or [])])

    if action == "observe":
        missing = "、".join(item["label"] for item in (detail.get("missing") or []))
        emit(sys.stderr,
             "[require_evidence] 观察模式：本次缺 %s（不拦）。\n"
             % (missing or "无"))
        return 0

    if action == "allow":
        reason = decision.get("reason") or ""
        if reason and "已经被拦" in reason:
            emit(sys.stderr,
                 "[require_evidence] %s\n" % reason)
        return 0

    # enforce 且有缺口 —— 拦住这一轮。
    reason = gate.build_reason(detail, session_id)
    if node_id:
        label = node_scope.node_label(node_id) or node_id
        reason = (
            u"%s（%s）这一轮还缺本节点的验证证据。\n"
            u"**只查本节点该有的证据** —— 别的节点的证据（端到端、验收判定等）"
            u"由它们自己收口时查，本节点不要去补。\n%s"
            % (label, node_id, reason)
        )
    emit(sys.stdout,
         json.dumps(
             {
                 "decision": "block",
                 "reason": reason,
                 "additionalContext": (
                     "验证证据落在 `<FEATURE_DIR>/review/evidence/` —— "
                     "插件会自动收编进报告（0.4 验证覆盖一览、7.1 覆盖率）。\n"
                     "补完证据后跑一次 "
                     "`python \"<插件根目录>/hooks/refresh_report.py\" --feature %s` "
                     "重出报告，**不用重跑检视**。\n"
                     "只写事实：跑不了就声明「未执行」或「本项目不适用」，"
                     "不要编证据。" % feature),
             },
             ensure_ascii=True,
         ))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **门禁自己出错也放行** —— 绝不因为门禁崩了把用户的流程卡死。
        import traceback

        emit(sys.stderr, "[require_evidence] hook 出错（已放行）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        sys.exit(0)
