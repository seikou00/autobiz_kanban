#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**服务启动弹窗** —— 一个独立的小窗口，让用户看见「正在启动」。

## 它显示什么

- 标题：**正在启动 `<服务名>`**（就绪后变成「已启动」/「启动失败」）；
- 状态大字：正在启动 / 等待就绪 / 已就绪 / 启动失败；
- **实际启动命令**（覆盖翻译之后的那一串）；
- **本次覆盖**（哪些变量被改了、改成了什么）；
- **日志实时滚动**（每 0.8 秒扫一次日志文件，显示末尾若干行）；
- 等待地址、已等待秒数。

## 它怎么知道插件那边发生了什么

插件只往**状态文件**里写 ``state`` + ``detail``，弹窗自己轮询：

- ``starting`` —— 进程刚拉起来；
- ``waiting`` —— 还在等地址访问通（带已等待秒数）；
- ``ready`` —— 就绪；
- ``failed`` —— 启动失败（带根因）；
- ``stopped`` —— 服务被停了。

**弹窗崩了、tkinter 没装、用户把它关了 —— 都不影响服务本身。**
它只是「让用户有感知」的一层，不是启动链路的一环。

只用标准库（tkinter 属于标准库）；tkinter 缺失时静默退出。
"""

import io
import json
import os
import sys
import time

# **刷新间隔（秒）** —— 状态 + 日志尾巴一起刷。
POLL_SECONDS = 0.8

# **日志窗口显示多少行** —— 太多看不清，太少看不到关键信息。
LOG_LINES = 12

# **终态之后自动关闭的秒数** —— 让用户看一眼结果，然后自动收走，
# 不留一堆窗口在桌面上。
AUTO_CLOSE_SECONDS = 20

# **失败弹窗停留更久（秒）** —— 失败信息要留时间给人读完（根因 + 该改什么），
# 比「正在启动」那种一眼就过的情况更值得多停一会儿。
FAILED_CLOSE_SECONDS = 120

# **状态文件多久没人更新就自己关掉（秒）** —— **孤儿自愈**。
#
# 宿主（hook / agent）被打断、崩了、机器休眠时，插件那边就没人再更新状态
# 了，弹窗就会永远杵在桌面上写「正在启动」—— 那是骗人，还挡路。
#
# 判定：**状态文件的时间戳超过这个秒数没动** → 认定宿主已经没人管 →
# 弹窗自己关掉。给足余量（正常等待每 15 秒就会刷一次状态）。
STALE_SECONDS = 120

# 状态 → (大字, 颜色)
STATE_STYLE = {
    "starting": ("正在启动...", "#b8860b"),
    "waiting": ("等待就绪中...", "#b8860b"),
    "ready": ("已启动", "#2e7d32"),
    "failed": ("启动失败", "#c62828"),
    "stopped": ("已停止", "#616161"),
}


def _read_json(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, "r", encoding="utf-8")
        try:
            raw = handle.read()
        finally:
            handle.close()
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _decode_log_bytes(raw):
    """日志字节解码 —— **逐行** UTF-8 优先，解不动再按 GB18030。

    日志是 runner 写出来的（UTF-8）；老日志可能是 GBK 原始字节。
    逐行解，混编码时也能各自解对。
    """
    if not raw:
        return u""
    lines = []
    for piece in raw.split(b"\n"):
        if not piece:
            lines.append(u"")
            continue
        for encoding in ("utf-8", "gb18030"):
            try:
                lines.append(piece.decode(encoding))
                break
            except Exception:
                continue
        else:
            lines.append(piece.decode("utf-8", "replace"))
    return u"\n".join(lines)


def _log_tail(path, max_lines=LOG_LINES):
    """读日志末尾几行 —— 解不动就替换，**不能整段丢掉**。"""
    if not path or not os.path.isfile(path):
        return []
    try:
        handle = io.open(path, "rb")
        try:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            raw = handle.read()
        finally:
            handle.close()
    except Exception:
        return []
    text = _decode_log_bytes(raw)
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return lines[-max_lines:]


def is_stale(payload, now=None, stale_seconds=STALE_SECONDS):
    """状态文件是不是「太久没人更新」了 → 宿主可能已经没人管。

    ## 为什么要这个判定

    宿主（hook / agent）被打断、崩掉、机器休眠时，插件那边就没人再更新
    状态了 —— 弹窗会永远杵在桌面上写着「正在启动」。那是骗人，还挡路。

    判定口径：**状态文件的时间戳超过 ``stale_seconds`` 没动**。
    正常等待每 15 秒就会刷一次状态，120 秒的余量绰绰有余。

    **已经进终态的不算陈旧** —— 终态本来就要停一会儿才自动关。
    """
    if not isinstance(payload, dict):
        return False
    if payload.get("state") in ("ready", "failed", "stopped"):
        return False
    updated = payload.get("updatedAt")
    if not isinstance(updated, (int, float)):
        return False
    current = time.time() if now is None else now
    return (current - updated) > stale_seconds


def _parse_args(argv):
    parsed = {"config": "", "state": "", "log": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--config" and index + 1 < len(argv):
            parsed["config"] = argv[index + 1]
            index += 2
            continue
        if token == "--state" and index + 1 < len(argv):
            parsed["state"] = argv[index + 1]
            index += 2
            continue
        if token == "--log" and index + 1 < len(argv):
            parsed["log"] = argv[index + 1]
            index += 2
            continue
        index += 1
    return parsed


def main(argv):
    args = _parse_args(argv)
    config = _read_json(args.get("config"))
    if not config:
        # **配置还没写好** —— 等一下再读，别空手而归。
        for _ in range(20):
            time.sleep(0.2)
            config = _read_json(args.get("config"))
            if config:
                break
    if not config:
        return 0

    try:
        import tkinter
        from tkinter import scrolledtext
    except Exception:
        # **没装 tkinter** —— 静默退出，服务照常跑。
        return 0

    name = config.get("name") or "service"
    command = config.get("command") or ""
    overrides = config.get("overrides") or []
    wait_url = config.get("waitUrl") or ""
    failed = bool(config.get("failed"))
    reason = config.get("reason") or ""
    hint = config.get("hint") or ""

    root = tkinter.Tk()
    root.title("[autobiz] %s 启动失败" % name if failed
               else "[autobiz] 正在启动 %s" % name)
    root.geometry("820x520")
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    outer = tkinter.Frame(root, padx=12, pady=10)
    outer.pack(fill="both", expand=True)

    state_label = tkinter.Label(outer, text="正在启动...",
                                 font=("Microsoft YaHei UI", 16, "bold"),
                                 fg="#b8860b", anchor="w")
    state_label.pack(fill="x")

    detail_label = tkinter.Label(outer, text="", anchor="w", justify="left",
                                 wraplength=780, fg="#444444")
    detail_label.pack(fill="x", pady=(4, 8))

    # **失败原因与「该改什么」** —— 用户要的是这个，不是日志。
    if failed:
        state_label.configure(text="启动失败", fg="#c62828")
        reason_label = tkinter.Label(
            outer, text="原因：" + reason, anchor="w", justify="left",
            wraplength=780, fg="#c62828", font=("Microsoft YaHei UI", 10, "bold"))
        reason_label.pack(fill="x")
        if hint:
            hint_label = tkinter.Label(
                outer, text="该改什么：" + hint, anchor="w", justify="left",
                wraplength=780, fg="#1a5fb4")
            hint_label.pack(fill="x", pady=(4, 0))

    cmd_label = tkinter.Label(outer, text="", anchor="w", justify="left",
                               wraplength=780, font=("Consolas", 9))
    cmd_label.pack(fill="x", pady=(6, 0))

    if overrides:
        override_label = tkinter.Label(
            outer, text="本次覆盖：" + "、".join(overrides),
            anchor="w", justify="left", wraplength=780, fg="#1a5fb4")
        override_label.pack(fill="x", pady=(4, 0))

    log_box = scrolledtext.ScrolledText(outer, height=LOG_LINES + 2, wrap="word",
                                        font=("Consolas", 9))
    log_box.pack(fill="both", expand=True, pady=(8, 0))
    log_box.configure(state="disabled")

    def _set_log(lines):
        log_box.configure(state="normal")
        log_box.delete("1.0", "end")
        log_box.insert("1.0", "\n".join(lines) if lines else "（日志暂时还没有输出）")
        log_box.see("end")
        log_box.configure(state="disabled")

    state = {"terminalAt": time.time() if failed else None,
             "last": None, "stale": False}

    def _poll():
        payload = _read_json(args.get("state"))
        current = payload.get("state") or ("failed" if failed else "starting")
        detail = payload.get("detail") or ""
        if current != state["last"]:
            state["last"] = current
            if current in ("ready", "failed", "stopped"):
                state["terminalAt"] = time.time()
        # **孤儿自愈** —— 状态文件太久没人更新 = 宿主已经没人管了。
        # 不关掉的话，弹窗会永远写着「正在启动」杵在桌面上。
        if is_stale(payload):
            state["stale"] = True
            root.destroy()
            return
        title_text, color = STATE_STYLE.get(current, STATE_STYLE["starting"])
        if current == "ready":
            root.title("[autobiz] %s 已启动" % name)
        elif current == "failed":
            root.title("[autobiz] %s 启动失败" % name)
        elif current == "stopped":
            root.title("[autobiz] %s 已停止" % name)
        if not failed:
            # **成功路径的弹窗已经被砍掉了** —— 这里只是兜底，正常不会走到。
            state_label.configure(text=title_text, fg=color)
            detail_label.configure(
                text=detail + ("　（等待地址：%s）" % wait_url if wait_url else ""))
        else:
            # **失败弹窗**：原因已经写死在配置里，别被状态文件覆盖掉。
            detail_label.configure(
                text="服务「%s」没能起来。" % name
                     + ("　（等待地址：%s）" % wait_url if wait_url else ""))
        _set_log(_log_tail(args.get("log")))
        if state["terminalAt"] is not None:
            limit = FAILED_CLOSE_SECONDS if failed else AUTO_CLOSE_SECONDS
            if time.time() - state["terminalAt"] >= limit:
                root.destroy()
                return
        root.after(int(POLL_SECONDS * 1000), _poll)

    cmd_label.configure(text="实际启动命令：" + (command or "（未知）"))
    _poll()
    try:
        root.mainloop()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
