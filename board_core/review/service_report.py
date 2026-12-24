# -*- coding: utf-8 -*-
"""**服务托管情况** —— 单独写一份 Markdown，**不混进报告页**。

## 为什么单独一份

测试期间起的后端 / 前端是**过程记录**（起了哪些、谁停的、日志在哪），
不是交付结论本身。硬塞进 `review.html` 会把两件事搅在一起：
交付报告讲的是「这次交付怎么样」，服务记录讲的是「测试环境怎么起来的」。

所以这里单独出一份 `<FEATURE_DIR>/review/SERVICE_LOG.md`：

- **谁起的**（命令、工作目录）、**用的哪种起法**（`spawnMode` / `spawnNotes`）；
- **等没等到就绪**（`waitState`：就绪 / 超时未就绪 / 进程中途退出）；
- **谁停的** —— 这是最要紧的一列：
  - 插件主动停的（收工 / 测试阶段已完成 / 看门狗 / 手动）；
  - **外部终止**（进程自己没了：宿主清理 / 崩溃 / 被系统杀）—— 这才是真凶；
- 日志在哪（服务自己的输出）。

## 什么时候写

**每次服务状态变化后重写一遍**（起完 / 停完 / 清扫完）——
它是当前状态，不是流水账。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os

from . import safewrite

# 产物文件名（放在 feature 目录的 review/ 下，与服务日志、检视结果同目录）
SERVICE_LOG_NAME = "SERVICE_LOG.md"


def _text(value):
    """任何值转成文本（bytes 按 utf-8 解）。"""
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value
    return str(value)


def _read_registry(feature_dir):
    """读登记表（读不到就是空的）。"""
    path = os.path.join(feature_dir, "review", "processes.json")
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            payload = json.loads(handle.read() or "{}")
        finally:
            handle.close()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _services_of(payload):
    items = payload.get("services")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _stop_attribution(item):
    """**谁停的** —— 这一列最能说明问题。

    返回 ``(归类, 说明)``：归类是给表格用的短标签。

    **归类口径**：

    - ``外部终止`` —— 进程自己没了（宿主清理 / 崩溃 / 被系统杀 / 启动途中退出）；
    - ``插件停的`` —— 插件按规则收的（收工 / 测试阶段完成 / 看门狗 / 手动）；
    - ``还在跑`` —— 流程结束时尚未停止。
    """
    reason = _text(item.get("stopReason"))
    # **压根没起来**（status=failed）—— 进程自己退了，不是插件停的。
    # 这一条要放在 stopReason 之前：起不来时 stopReason 往往是空的。
    if item.get("status") == "failed":
        return "外部终止", reason or "服务没能起来（进程自己退出了）"
    if not reason:
        if item.get("status") == "running":
            return "还在跑", "本轮结束时尚未停止"
        return "未记录", "没有写停止原因"
    # **进程自己没了的那几种** —— 启动途中退出也算（不是插件停的）。
    for marker in ("外部终止", "进程自己退出", "自己没了"):
        if marker in reason:
            return "外部终止", reason
    for marker, label in (
            ("看门狗", "看门狗停的"),
            ("测试阶段", "插件停的"),
            ("收工", "插件停的"),
            ("手动", "插件停的"),
    ):
        if marker in reason:
            return label, reason
    return "插件停的", reason


def _row(values):
    """一行表格（竖线里的换行会破表，先压平）。"""
    cells = []
    for value in values:
        text = _text(value).replace("\n", " ").replace("|", "/").strip()
        cells.append(text or "—")
    return "| " + " | ".join(cells) + " |"


def _section(item, index):
    """一个服务的详细段落。"""
    lines = []
    lines.append("### %d. %s" % (index, _text(item.get("name")) or "未命名"))
    lines.append("")
    lines.append("- 状态：%s" % (_text(item.get("status")) or "未知"))
    lines.append("- PID：%s" % (_text(item.get("pid")) or "无"))
    if item.get("command"):
        lines.append("- 启动命令：`%s`" % _text(item.get("command")))
    if item.get("cwd"):
        lines.append("- 工作目录：`%s`" % _text(item.get("cwd")))
    if item.get("startedAt"):
        lines.append("- 启动时间：%s" % _text(item.get("startedAt")))
    # **最近一次有人用它** —— TTL 按**闲置**算，这行是判断「会不会被收掉」的依据。
    if item.get("lastUsedAt"):
        lines.append("- 最近一次有人用它：%s%s" % (
            _text(item.get("lastUsedAt")),
            ("（%s）" % _text(item.get("lastUsedNote")))
            if item.get("lastUsedNote") else ""))
    if item.get("stoppedAt"):
        lines.append("- 停止时间：%s" % _text(item.get("stoppedAt")))
    label, detail = _stop_attribution(item)
    lines.append("- **谁停的**：%s —— %s" % (label, detail))
    if item.get("spawnMode"):
        lines.append("- 用的起法：%s" % _text(item.get("spawnMode")))
    # **用户看得见窗口吗** —— 「没有可见 cmd 窗口」是「服务起了但用户什么都
    # 看不到」的关键事实，必须写清楚。
    if item.get("consoleVisible") is not None:
        lines.append("- 前台窗口：%s" % (
            "有可见的 cmd 窗口（用户能在窗口里看日志）"
            if item.get("consoleVisible")
            else "**没有可见的 cmd 窗口**（日志只在文件里）"))
    # **失败弹窗** —— 用户「感知到服务没起来」靠的就是它。
    if item.get("popupVisible"):
        lines.append("- 失败弹窗：已弹出「%s 启动失败」提示窗（写明了根因与该改什么）" % (
            _text(item.get("name")) or "服务"))
    elif item.get("popupNote"):
        lines.append("- 失败弹窗：%s" % _text(item.get("popupNote")))
    if item.get("overrides"):
        lines.append("- 本次覆盖：%s" % "、".join(
            _text(x) for x in item.get("overrides") or []))
    if item.get("overrideNotes"):
        lines.append("- 覆盖怎么传的：%s" % "；".join(
            _text(x) for x in item.get("overrideNotes") or []))
    if item.get("spawnNotes"):
        lines.append("- 起法试过什么：%s" % "；".join(
            _text(x) for x in item.get("spawnNotes") or []))
    if item.get("waitUrl"):
        lines.append("- 等的地址：%s" % _text(item.get("waitUrl")))
    if item.get("port"):
        lines.append("- 端口：%s" % _text(item.get("port")))
    if item.get("waitState"):
        lines.append("- 等待结果：%s（等了 %s 秒）" % (
            _text(item.get("waitState")), _text(item.get("waitedSeconds")) or "0"))
    if item.get("readyNote"):
        lines.append("- 等待说明：%s" % _text(item.get("readyNote")))
    if item.get("error"):
        lines.append("- 启动错误：%s" % _text(item.get("error")))
    if item.get("log"):
        lines.append("- 服务日志：`%s`" % _text(item.get("log")))
    if item.get("watchdogPid"):
        lines.append("- 看门狗 PID：%s（闲置 %s 分钟上限；绝对上限 %s 分钟）" % (
            _text(item.get("watchdogPid")),
            _text(item.get("watchdogTtlMinutes")) or "60",
            _text(item.get("watchdogHardTtlMinutes")) or "240"))
    if item.get("keepReason"):
        lines.append("- 保留原因：%s" % _text(item.get("keepReason")))
    return lines


def build_service_log(payload):
    """把登记表拼成 Markdown 正文（纯函数，好测）。"""
    items = _services_of(payload)
    lines = []
    lines.append("# 服务托管情况")
    lines.append("")
    lines.append("测试期间起的后端 / 前端由插件托管（`hooks/start_service.py` 起的，"
                 "`hooks/stop_services.py` 停的）。这份记录说明**起了什么、谁停的**——"
                 "它不混进交付报告，交付报告讲的是「这次交付怎么样」。")
    lines.append("")
    if not items:
        lines.append("本次流程**没有起过服务**。")
        lines.append("")
        return "\n".join(lines)

    lines.append("## 一览")
    lines.append("")
    lines.append(_row(["服务", "状态", "PID", "谁停的", "启动时间", "停止时间"]))
    lines.append(_row(["---", "---", "---", "---", "---", "---"]))
    for item in items:
        label, _detail = _stop_attribution(item)
        lines.append(_row([
            item.get("name"), item.get("status"), item.get("pid"), label,
            item.get("startedAt"), item.get("stoppedAt") or "（还在跑）"]))
    lines.append("")

    lines.append("## 怎么读「谁停的」")
    lines.append("")
    lines.append("- **插件停的**（收工 / 测试阶段已完成 / 看门狗 / 手动）—— "
                 "插件自己按规则收的，属正常。")
    lines.append("- **外部终止**（进程自己没了：宿主清理 / 崩溃 / 被系统杀）—— "
                 "**这一类才是真凶**，说明进程不是插件停的，得往宿主那边查。")
    lines.append("- **还在跑** —— 流程结束时服务还活着（测试阶段没完成时按设计保留，"
                 "由看门狗到点收）。")
    lines.append("")

    lines.append("## 每个服务的细节")
    lines.append("")
    for index, item in enumerate(items, 1):
        lines.extend(_section(item, index))
        lines.append("")
    return "\n".join(lines)


def write_service_log(feature_dir, payload=None):
    """把服务托管情况写成 ``<FEATURE_DIR>/review/SERVICE_LOG.md``。

    返回落盘路径（写不了返回空字符串）。
    """
    if not feature_dir:
        return ""
    target_dir = os.path.join(feature_dir, "review")
    try:
        if not os.path.isdir(target_dir):
            os.makedirs(target_dir)
    except Exception:
        return ""
    path = os.path.join(target_dir, SERVICE_LOG_NAME)
    try:
        with safewrite.file_lock(path + ".lock"):
            if payload is None:
                payload = _read_registry(feature_dir)
            safewrite.atomic_write_text(path, build_service_log(payload))
    except Exception:
        return ""
    return path
