# -*- coding: utf-8 -*-
"""**耗时账本** —— 这一轮的时间到底花在哪。

## 为什么要有它

实测踩过：test 节点跑了 **3 个小时**还没跑完，而且**看不出时间花在哪**：

- 起服务等就绪（冷启动几分钟）× 前后端两个；
- 编译 30 分钟 + 测试 30 分钟 × 每条命令（还是串行的）；
- 浏览器端到端（宿主 agent 在点，插件脚本不参与）。

没有账本的时候，「3 小时」只能靠复盘推理 —— 改不动，也说不清。
**看不见的时间是没法优化的**。

所以这里把每一步记下来：

- ``review/timeline.json`` —— 机器读的原始记录（每步一条）；
- ``review/TIMELINE.md`` —— 人读的耗时构成（按耗时排序 + 合计）。

## 记什么

每条记录::

    {"step": "跑测试 · mvn -q -pl ruoyi-admin -am test",
     "phase": "test",            # 阶段：service / compile / test / e2e ...
     "status": "ok",             # ok / failed / timeout / skipped
     "durationSeconds": 812.4,
     "startedAt": "2026-11-23T11:04:03",
     "endedAt": "2026-11-23T11:17:35",
     "detail": "退出码 0"}

## 谁来记

插件脚本在关键节点调 ``record()``：

- ``hooks/run_tests.py`` —— 编译、每条测试命令（含耗时）；
- ``hooks/start_service.py`` —— 起服务与等待就绪的耗时；
- ``hooks/touch_services.py`` —— 端到端期间的续命（也算一步）；
- ``hooks/record_e2e.py`` —— 浏览器端到端（``--start`` / ``--end`` 两个时间戳）。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import time

from . import safewrite

# 账本文件（跟证据目录分开 —— 它是过程记录，不是测试证据）。
TIMELINE_NAME = "timeline.json"
# 人读的那份。
REPORT_NAME = "TIMELINE.md"

# 状态的取值（固定这几个，报告里要按同一套口径写）。
STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"
STATUS_SKIPPED = "skipped"
STATUS_RUNNING = "running"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def timeline_path(feature_dir):
    """账本路径（``<feature>/review/timeline.json``）。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", TIMELINE_NAME)


def report_path(feature_dir):
    """人读那份的路径（``<feature>/review/TIMELINE.md``）。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", REPORT_NAME)


def _read_entries(feature_dir):
    path = timeline_path(feature_dir)
    if not path or not os.path.isfile(path):
        return []
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            payload = json.loads(handle.read() or "[]")
        finally:
            handle.close()
    except Exception:
        return []
    if isinstance(payload, dict):
        payload = payload.get("entries") or []
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)]


def entries(feature_dir):
    """这一轮记过的每一步。"""
    return _read_entries(feature_dir)


def record(feature_dir, step, phase="", status=STATUS_OK, duration_seconds=None,
           detail="", extra=None):
    """记一步 → 返回这条记录（写盘失败返回 ``None``，不影响主流程）。

    ``duration_seconds`` 给 ``None`` 时用「现在开始、结束是现在」算 0；
    想记「还在跑」就传 ``status="running"``，之后再补一条完成的。
    """
    if not feature_dir or not step:
        return None
    now = _now()
    item = {
        "step": safewrite.to_text(step),
        "phase": safewrite.to_text(phase),
        "status": safewrite.to_text(status or STATUS_OK),
        "startedAt": now,
        "endedAt": now,
        "durationSeconds": round(float(duration_seconds or 0.0), 1),
        "detail": safewrite.to_text(detail),
    }
    if isinstance(extra, dict):
        item.update(extra)
    path = timeline_path(feature_dir)
    try:
        with safewrite.file_lock(path + ".lock"):
            items = _read_entries(feature_dir)
            items.append(item)
            safewrite.atomic_write_json(path, items)
    except Exception:
        return None
    return item


def total_seconds(items):
    """合计耗时（秒）。"""
    total = 0.0
    for item in items or []:
        try:
            total += float(item.get("durationSeconds") or 0.0)
        except Exception:
            continue
    return round(total, 1)


def _human_seconds(seconds):
    """秒 → 「1 小时 03 分 20 秒」这种看得懂的写法。"""
    try:
        total = int(round(float(seconds)))
    except Exception:
        return u"0 秒"
    if total < 60:
        return u"%d 秒" % total
    minutes, rest = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return u"%d 小时 %02d 分 %02d 秒" % (hours, minutes, rest)
    return u"%d 分 %02d 秒" % (minutes, rest)


def render_markdown(feature_dir):
    """把账本渲染成 ``review/TIMELINE.md`` → 返回文本（写盘失败返回空串）。"""
    items = _read_entries(feature_dir)
    lines = [u"# 本轮耗时账本", u""]
    if not items:
        lines.append(u"（还没有记录 —— 插件脚本跑起来就会自动记）")
        text = u"\n".join(lines) + u"\n"
    else:
        ordered = sorted(items,
                         key=lambda item: -float(item.get("durationSeconds") or 0.0))
        lines.append(u"合计耗时：**%s**（共 %d 步）"
                     % (_human_seconds(total_seconds(items)), len(items)))
        lines.append(u"")
        lines.append(u"| 耗时 | 步骤 | 阶段 | 结果 | 结束时间 | 说明 |")
        lines.append(u"|---|---|---|---|---|---|")
        for item in ordered:
            lines.append(u"| %s | %s | %s | %s | %s | %s |" % (
                _human_seconds(item.get("durationSeconds") or 0),
                safewrite.to_text(item.get("step")),
                safewrite.to_text(item.get("phase")),
                safewrite.to_text(item.get("status")),
                safewrite.to_text(item.get("endedAt")),
                safewrite.to_text(item.get("detail"))))
        lines.append(u"")
        lines.append(u"（按耗时从长到短排 —— 时间花在哪一眼可见）")
        text = u"\n".join(lines) + u"\n"
    path = report_path(feature_dir)
    if not path:
        return text
    try:
        safewrite.atomic_write_text(path, text)
    except Exception:
        return text
    return text


def summary_line(feature_dir):
    """一句话的耗时摘要（给终端消息用）。"""
    items = _read_entries(feature_dir)
    if not items:
        return u""
    return u"本轮耗时合计 %s（%d 步）—— 明细见 review/%s" % (
        _human_seconds(total_seconds(items)), len(items), REPORT_NAME)
