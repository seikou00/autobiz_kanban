#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stop hook：节点总结门禁的**开关层** —— 按配置决定拦不拦，判定委派给 ``require_summary.py``。

## 为什么要多这一层

``require_summary.py`` 是上游状态栈的收工兜底：每个节点完成都要交一节总结
（``<FEATURE_DIR>/summaries/<node id>.json``），缺了就把这一轮拦住。
它本身**没有开关** —— 直接挂到 Stop 上，等于「上线即全量强制」：
写文档阶段第一次收工就会被拦，而且没人教过 agent 要写总结。

本脚本只做三件事：

1. 读开关（``board_core/board_config.json`` 的 ``workflow.summaryGate.mode``，
   环境变量 ``SUMMARY_GATE_MODE`` 优先）；
2. 按开关决定**拦 / 只记 / 不管**；
3. 拦的时候把 ``require_summary.py`` 的决策 JSON 原样透传（只透传，不改口径）。

## 三种模式

| mode | 行为 |
|---|---|
| ``enforce`` | 缺总结就拦住这一轮，并给出该写什么、写到哪里（默认） |
| ``observe`` | 照常检查，缺口写 stderr，**不拦** —— 上线期看误报用 |
| ``off`` | 不检查，直接放行 |

## 另有一条硬规则：整个 Test 阶段都不启用 → 整个总结链路跳过

创建特性时一个 Test 节点都没勾（``custom-v1`` 模板），这一轮就**没有**
Test 阶段 —— 也就没有"测试收口"这件事要总结。此时不要求任何节点总结、
不入库、不生成报告产物（口径见 ``board_core/review/teststage``）。

这条规则**优先于 mode**：配置成 ``enforce`` 也不检查 —— 没东西可检查时
硬拦只会把用户的流程卡死。

## 输入输出

- stdin：宿主的 hook 载荷（与 ``require_summary.py`` 同一份，本脚本原样转交）；
- 拦：stdout 输出 ``{"decision":"block","reason":...}``，退出码 0；
- 放行：stdout 为空，日志走 stderr；
- 本脚本自己出错**一律放行** —— 门禁不该因为自身异常把用户的流程卡死。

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

GATE_MODES = ("enforce", "observe", "off")
DEFAULT_MODE = "enforce"
ENV_OVERRIDE = "SUMMARY_GATE_MODE"
CONFIG_PATH = os.path.join(PLUGIN_ROOT, "board_core", "board_config.json")
TAG = "[stop_summary_gate]"


def emit(stream, text):
    """往 stdout / stderr 写文本；编码问题不让 hook 崩掉。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def read_stdin_text():
    """把宿主的载荷整段读下来（读完还要回填给 ``require_summary``）。"""
    try:
        return sys.stdin.read() or ""
    except Exception:
        return ""


def _gate_config():
    """``workflow.summaryGate`` 配置块（读不到就当空）。"""
    try:
        with io.open(CONFIG_PATH, "r", encoding="utf-8-sig") as handle:
            raw = json.load(handle)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    workflow = raw.get("workflow")
    if not isinstance(workflow, dict):
        return {}
    gate = workflow.get("summaryGate")
    return gate if isinstance(gate, dict) else {}


def resolve_mode():
    """开关值 + 来源（来源只用于日志，便于排查"是谁把门禁关了"）。"""
    env_mode = (os.environ.get(ENV_OVERRIDE) or "").strip().lower()
    if env_mode in GATE_MODES:
        return env_mode, "环境变量 %s" % ENV_OVERRIDE

    gate = _gate_config()
    raw_mode = gate.get("mode")
    if isinstance(raw_mode, str) and raw_mode.strip().lower() in GATE_MODES:
        return raw_mode.strip().lower(), "board_config.workflow.summaryGate.mode"
    if isinstance(raw_mode, str) and raw_mode.strip():
        return DEFAULT_MODE, (
            "board_config 里 mode=%r 不是 %s 之一，按默认 %s 处理"
            % (raw_mode, "/".join(GATE_MODES), DEFAULT_MODE)
        )
    return DEFAULT_MODE, "默认（board_config 未配置 summaryGate.mode）"


def _parse_decision(text):
    """把 ``require_summary`` 的输出解析成决策字典（解析不了就当放行）。"""
    stripped = (text or "").strip()
    if not stripped:
        return {}
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _first_line(text, limit=400):
    """拦截理由的第一句 —— 观察模式下只把它记进日志。"""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def _pick(payload, payload_keys, env_keys):
    """依次从载荷与环境变量里取第一个非空值。"""
    for key in payload_keys:
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in env_keys:
        value = os.environ.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _feature_dir(payload):
    """宿主载荷 → 这次的 feature 产物目录（认不出返回空串）。"""
    try:
        from board_core.review import teststage
    except Exception:
        return ""
    feature = _pick(payload, ["feature_id"], ["FEATURE_ID"])
    if not feature:
        return ""
    project_dir = _pick(payload, ["project_dir"], ["PROJECT_DIR", "PROJECT_CODE"])
    if not project_dir:
        return ""
    if not os.path.isabs(project_dir):
        workspace = _pick(payload, ["plugin_workspace"], ["PLUGIN_WORKSPACE"])
        if not workspace:
            return ""
        project_dir = os.path.join(workspace, project_dir)
    return teststage.resolve_feature_dir(os.path.normpath(project_dir), feature)


def _test_stage_absent(payload):
    """本轮流程里一个 Test 节点都没有 → 整个总结链路跳过。

    **认不出来就当"没有缺席"** —— 判断失败时宁可照常检查（老口径），
    也不能因为一次读不到就把门禁整体关掉。
    """
    feature_dir = _feature_dir(payload)
    if not feature_dir:
        return False
    try:
        from board_core.review import teststage
        return teststage.test_stage_absent(feature_dir)
    except Exception:
        return False


def main():
    mode, source = resolve_mode()

    if mode == "off":
        emit(sys.stderr, "%s 门禁已关闭（%s），本次不检查节点总结。\n" % (TAG, source))
        return 0

    payload_text = read_stdin_text()
    payload = _parse_decision(payload_text)

    # **整个 Test 阶段都不启用** → 总结链路整体跳过（优先于 mode）。
    if _test_stage_absent(payload):
        emit(sys.stderr,
             "%s 本轮未启用 Test 阶段（创建特性时一个 Test 节点都没勾）—— "
             "总结链路整体跳过：任何节点总结都不要求（含主干节点），"
             "不入库、不生成报告产物。\n" % TAG)
        return 0

    # ``require_summary`` 自己从 stdin 读载荷 —— 回填给它，别让两份读法打架。
    sys.stdin = io.StringIO(payload_text)

    buffer = io.StringIO()
    real_stdout = sys.stdout
    sys.stdout = buffer
    try:
        import require_summary  # noqa: E402 - 延迟导入：模块缺席时也不该崩
        require_summary.main()
    except Exception as error:
        sys.stdout = real_stdout
        emit(sys.stderr, "%s 检查脚本出错（已放行）：%s\n" % (TAG, error))
        return 0
    finally:
        sys.stdout = real_stdout

    output = buffer.getvalue()
    decision = _parse_decision(output)
    if decision.get("decision") != "block":
        return 0

    reason = decision.get("reason") or ""
    if mode == "observe":
        emit(sys.stderr,
             "%s 观察模式（%s）：这一轮本来会被拦下 —— %s\n"
             "（观察模式下不拦；要真的拦住把 mode 改成 enforce）\n"
             % (TAG, source, _first_line(reason)))
        return 0

    # enforce —— 原样透传，不改上游的判定口径与文案。
    emit(sys.stderr, "%s 强制模式（%s）：缺节点总结，拦住这一轮。\n" % (TAG, source))
    sys.stdout.write(output)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as error:  # 兜底：hook 自己出错也不能卡住用户的流程
        emit(sys.stderr, "%s 意外错误（已放行）：%s\n" % (TAG, error))
        sys.exit(0)
