#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**记一步到耗时账本** —— 插件脚本管不到的步骤，用这个补上。

**为什么要它**：``review/TIMELINE.md`` 以前只有插件脚本记的几步
（起服务 / 编译 / 跑测试 / 浏览器端到端）。但 test 节点那 3 小时里，
**大头往往在插件管不到的地方**：

- 等用户手动登录（可能好几分钟）；
- 造数（查库 → 造 → 确认）；
- 浏览器里「探索交互」（摸清点了哪里会怎样）；
- 写用例清单、写测试代码；
- 等环境资源建好（等流水线）。

这些不记，账本就只覆盖了一半时间 —— 「时间花在哪一眼可见」是假的，
也就没法据此优化。

**两种记法**：

```bash
# ① 已知耗时：直接给秒数
python "<插件根目录>/hooks/record_step.py" --feature "<特性名>" \
  --step "等用户手动登录" --phase wait --seconds 180 --detail "用户在宿主浏览器里登录完成"

# ② 掐表：先 --start，干完再 --end（耗时自动算）
python "<插件根目录>/hooks/record_step.py" --feature "<特性名>" \
  --step "造数：t_staff_export 基础数据" --phase data --start
# ……干活……
python "<插件根目录>/hooks/record_step.py" --feature "<特性名>" \
  --step "造数：t_staff_export 基础数据" --phase data --end --status ok
```

**`--start` / `--end` 的配对规则**：

- 配对键是**「步骤名 + 阶段」** —— 同一段文字在不同阶段是两件事；
- **可以同时掐多段** —— 计时标记存在 ``review/step-timer.json`` 里，
  **各自独立**，不会因为中途又掐了一段就把前一段的标记冲掉
  （以前只存一个，第二次 ``--start`` 就把第一个冲掉了）；
- ``--end`` 只删**自己那一个**标记，别的一律留着；
- 阶段写错时会**按步骤名兜底**（并说明配到了哪一个），
  实在配不上才记 0 秒 + 「没找到 --start 标记」—— **不编造耗时**。

**阶段（``--phase``）**：``wait``（等人工）/ ``data``（造数）/ ``e2e``（浏览器）/
``service``（服务）/ ``code``（写测试代码）/ 其它自由填。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import safewrite  # noqa: E402
from board_core.review import timeline  # noqa: E402

# 掐表用的状态文件（放在 review/ 下，每轮各用各的）。
#
# **存的是「多个计时器」的字典**，不是一个 —— 以前只存一个，
# 第二个 ``--start`` 会把第一个的标记冲掉；``--end`` 再按名字找不到，
# 只能记 0 秒 + 「没找到 --start 标记」。本次实测就丢了「浏览器探索」
# 那 25 分钟（全程最耗时的一段）。
TIMER_NAME = "step-timer.json"
STATUS_ALIASES = {
    "ok": timeline.STATUS_OK,
    "成功": timeline.STATUS_OK,
    "failed": timeline.STATUS_FAILED,
    "失败": timeline.STATUS_FAILED,
    "timeout": timeline.STATUS_TIMEOUT,
    "超时": timeline.STATUS_TIMEOUT,
    "skipped": timeline.STATUS_SKIPPED,
    "跳过": timeline.STATUS_SKIPPED,
}


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def emit_json(payload):
    """输出 JSON（宿主 agent 好解析）。"""
    emit(sys.stdout, json.dumps(payload, ensure_ascii=False) + u"\n")


# ── 掐表状态 ───────────────────────────────────────────────────────────
#
# **多个计时器并存** —— 以前只存一个标记，第二次 ``--start`` 就把第一个
# 冲掉了；``--end`` 再按名字找不到 → 记 0 秒 + 「没找到 --start 标记」。
# 本次实测丢了「浏览器探索」那 25 分钟（全程最耗时的一段）。


def _timer_key(step, phase):
    """计时器的键 —— **步骤名 + 阶段**。

    同一段文字在不同阶段是**两件事**（「造数」与「端到端」），
    只按步骤名匹配会配错。
    """
    return u"%s\u0000%s" % (step or u"", phase or u"other")


def _load_timers(path):
    """读计时器 → ``{键: {...}}``（读不到就是空）。"""
    try:
        handle = io.open(path, "r", encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.loads(handle.read() or "{}")
    except Exception:
        return {}
    finally:
        try:
            handle.close()
        except Exception:
            pass
    if not isinstance(payload, dict):
        return {}
    # **兼容旧格式** —— 以前存的是单个 ``{"step", "phase", "startedEpoch"}``。
    if payload.get("startedEpoch"):
        key = _timer_key(payload.get("step"), payload.get("phase"))
        return {key: dict(payload)}
    timers = payload.get("timers")
    if isinstance(timers, dict):
        return dict((key, value) for key, value in timers.items()
                    if isinstance(value, dict))
    return {}


def _save_timers(path, timers):
    """写计时器。"""
    safewrite.atomic_write_json(path, {"timers": timers})


def _start_timer(path, feature, step, phase):
    with safewrite.file_lock(path + ".lock"):
        timers = _load_timers(path)
        key = _timer_key(step, phase)
        timers[key] = {"feature": feature, "step": step, "phase": phase,
                       "startedEpoch": time.time()}
        _save_timers(path, timers)
        return len(timers)


def _consume_timer(path, step, phase):
    """在同一把锁内读取并删除 start 标记，避免并发记账丢失更新。"""
    with safewrite.file_lock(path + ".lock"):
        timers = _load_timers(path)
        key = _timer_key(step, phase)
        started = timers.get(key)
        warnings = []
        if not started:
            matches = [(item.get("startedEpoch"), item)
                       for item in timers.values()
                       if item.get("step") == step and item.get("startedEpoch")]
            if matches:
                matches.sort(key=lambda pair: pair[0])
                started = matches[-1][1]
                warnings.append(u"按步骤名配到了 --start 标记（阶段对不上："
                                u"记的是 %s）" % (started.get("phase") or u"other"))
            elif len(timers) == 1:
                only = list(timers.values())[0]
                if only.get("startedEpoch"):
                    started = only
                    warnings.append(u"只有一个 --start 标记，按它计的"
                                    u"（记的是「%s」）" % (only.get("step") or u""))
        if started and started.get("startedEpoch"):
            timers.pop(_timer_key(started.get("step"), started.get("phase")), None)
            _save_timers(path, timers)
        return started, warnings


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "step": u"", "phase": u"other",
              "status": u"ok", "detail": u"", "seconds": None,
              "start": False, "end": False}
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
        if token == "--step" and index + 1 < len(argv):
            parsed["step"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--phase" and index + 1 < len(argv):
            parsed["phase"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--status" and index + 1 < len(argv):
            parsed["status"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--detail" and index + 1 < len(argv):
            parsed["detail"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--seconds" and index + 1 < len(argv):
            try:
                parsed["seconds"] = float(argv[index + 1].strip())
            except Exception:
                parsed["seconds"] = None
            index += 2
            continue
        if token == "--start":
            parsed["start"] = True
            index += 1
            continue
        if token == "--end":
            parsed["end"] = True
            index += 1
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


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit_json({"ok": False, "reason": u"没给 feature（--feature 或 FEATURE_ID）"})
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit_json({"ok": False,
                   "reason": u"认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）"})
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit_json({"ok": False, "reason": u"feature 目录不存在：%s" % feature_dir})
        return 1

    step = args.get("step") or u"未命名步骤"
    phase = args.get("phase") or u"other"
    state_path = os.path.join(feature_dir, "review", TIMER_NAME)

    if args["start"]:
        try:
            pending = _start_timer(state_path, feature, step, phase)
        except Exception as error:
            emit_json({"ok": False, "reason": u"写计时文件失败：%s" % error})
            return 1
        emit_json({"ok": True, "action": "start", "step": step, "phase": phase,
                   "pendingTimers": pending})
        return 0

    status = STATUS_ALIASES.get(args.get("status"), args.get("status"))
    if status not in (timeline.STATUS_OK, timeline.STATUS_FAILED,
                      timeline.STATUS_TIMEOUT, timeline.STATUS_SKIPPED):
        status = timeline.STATUS_OK

    seconds = args.get("seconds")
    detail = args.get("detail") or u""
    extra = {}
    warnings = []
    if seconds is None and args.get("end"):
        try:
            started, timer_warnings = _consume_timer(state_path, step, phase)
        except Exception as error:
            emit_json({"ok": False, "reason": u"读取计时文件失败：%s" % error})
            return 1
        warnings.extend(timer_warnings)
        if started and started.get("startedEpoch"):
            ended = time.time()
            seconds = max(0.0, ended - float(started["startedEpoch"]))
            extra = {"startedAt": time.strftime("%Y-%m-%dT%H:%M:%S",
                                                 time.localtime(float(started["startedEpoch"]))),
                     "endedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        else:
            seconds = 0.0
            status = timeline.STATUS_SKIPPED
            warnings.append(u"没找到 --start 标记，记 0 秒，不编造耗时")
    if seconds is None:
        seconds = 0.0
        warnings.append(u"没给 --seconds，也没用 --start/--end —— 记 0 秒")

    item = timeline.record(feature_dir, step, phase=phase,
                           status=status, duration_seconds=seconds,
                           detail=detail, extra=extra)
    if item is None:
        emit_json({"ok": False, "reason": u"写 timeline.json 失败"})
        return 1
    timeline.render_markdown(feature_dir)
    emit_json({"ok": True, "record": item,
               "durationSeconds": (item or {}).get("durationSeconds"),
               "summary": timeline.summary_line(feature_dir),
               "warnings": warnings})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit_json({"ok": False, "reason": u"记步骤出错：%s" % error})
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
