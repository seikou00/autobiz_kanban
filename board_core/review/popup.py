# -*- coding: utf-8 -*-
"""**启动服务的弹窗** —— 让用户看见「正在启动」，而不是对着空气等。

## 为什么要有弹窗

原先只有两种反馈：

- agent 终端里的几行字 —— 用户多半看不到（终端在 IDE 后面）；
- 一个 cmd 窗口 —— 在 Windows Terminal 下**就是个标签页**，不切过去根本
  不知道刚才起了个服务。

用户要的是**「弹窗」**：点一下就跑出一个小窗口，明明白白写着
「正在启动哪个服务 / 实际跑的命令 / 覆盖了哪些参数 / 日志实时滚 / 起好了没」。

## 弹窗怎么跟插件同步

两个文件（都在服务日志旁边）：

- ``<log>.popup.json`` —— **配置**（服务名、命令、覆盖、等待地址）；
- ``<log>.popup.state.json`` —— **状态**（starting / waiting / ready /
  failed / stopped + 一句话说明）。

弹窗是一个**独立进程**（``hooks/_service_popup.py``，tkinter），
每隔 0.8 秒读一次状态文件、扫一次日志尾巴刷新界面。
插件这边只管写状态文件 —— **不跟弹窗通信**，所以弹窗崩了、没装
tkinter、或者被用户关掉，都**不影响服务本身**。

## 状态文件为什么用「临时文件 + 改名」写

弹窗正在读这个文件 —— 直接覆盖写的话，弹窗可能读到**半截 JSON**，
解析失败就把界面卡住。先写 ``.tmp`` 再改名（原子替换），
弹窗读到的永远是完整的一份。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import subprocess
import sys
import time


# 状态取值 —— 弹窗按这些词决定标题颜色与倒计时。
STATE_STARTING = "starting"
STATE_WAITING = "waiting"
STATE_READY = "ready"
STATE_FAILED = "failed"
STATE_STOPPED = "stopped"

# 终态（弹窗在终态停留一会儿后自动关掉）
TERMINAL_STATES = (STATE_READY, STATE_FAILED, STATE_STOPPED)


def config_path(log_path):
    """弹窗配置文件的路径。"""
    if not log_path:
        return ""
    return log_path + ".popup.json"


def state_path(log_path):
    """弹窗状态文件的路径。"""
    if not log_path:
        return ""
    return log_path + ".popup.state.json"


def _write_json_atomic(path, payload):
    """原子写 JSON —— 先写临时文件再改名，读者永远拿到完整内容。"""
    if not path:
        return False
    tmp = path + ".tmp"
    try:
        # **目录可能还不存在**（日志目录是起服务时才建的）—— 先建出来。
        directory = os.path.dirname(path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        handle = io.open(tmp, "w", encoding="utf-8")
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        finally:
            handle.close()
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def write_config(log_path, payload):
    """写弹窗配置。"""
    return _write_json_atomic(config_path(log_path), payload)


def write_state(log_path, state, detail=""):
    """写弹窗状态（插件 → 弹窗的唯一通道）。

    **带一个时间戳** —— 弹窗靠它判断「插件那边是不是已经没人管了」：
    状态文件长时间没人更新，就说明宿主（hook / agent）异常退出了，
    弹窗自己关掉，不留在桌上当僵尸。
    """
    return _write_json_atomic(state_path(log_path), {
        "state": state,
        "detail": detail,
        "updatedAt": time.time(),
    })


def read_state(path):
    """读状态文件；读不到 / 坏了都返回空 dict（弹窗不能因此崩）。"""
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


def popup_script_path():
    """弹窗脚本路径（``<插件根>/hooks/_service_popup.py``）。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "hooks", "_service_popup.py")


def _python_exe():
    """跑弹窗要用的解释器 —— 插件只支持 Python 3，就是当前解释器。"""
    return sys.executable, []


def launch(log_path, name, command, overrides=None, wait_url="",
           console_title="", reason="", hint=""):
    """把弹窗拉起来 —— **只在失败时用**。

    返回 ``(pid, 说明)``；pid 为 0 表示没弹成（**不影响服务本身**）。

    ## 成功路径不弹

    成功时 cmd 窗口已经在给用户实时日志了 —— 再加一个常驻弹窗纯属
    多一个窗口、多一个进程要管，还让人以为「服务需要人盯着」。
    **弹窗只在失败时出现**：那时 cmd 窗口多半压在后面没人看，
    而用户真正需要的是「**为什么没起来 + 该改什么**」。

    ## 配置先写、后起进程

    弹窗起来后**第一件事就是读配置** —— 配置没写好它会空等 4 秒再退。
    所以顺序是：写配置 → 起进程。

    ## 弹窗进程怎么起才不拖累宿主

    - **不新建 console**（不加 ``CREATE_NEW_CONSOLE``）—— 弹窗是 GUI，
      顺带再开一个控制台纯属多一个窗口；
    - **Windows 上 DETACHED_PROCESS** —— 弹窗进程不依附调用方的 console，
      宿主终端关掉时它照样活着；**且不传标准句柄**（DETACHED 下传下去的
      标准句柄无效，实测会让子进程起来就死）；
    - **py3 下 ``close_fds=True``** —— 子进程**不继承**调用方的 stdout
      管道，宿主读 hook 输出时不会被拖住。
    """
    script = popup_script_path()
    if not os.path.isfile(script):
        return 0, "弹窗脚本不存在：%s" % script
    exe, prefix = _python_exe()
    if not exe:
        return 0, "没找到 py3，弹窗没起（不影响服务）"

    # **先写配置** —— 弹窗起来就要读它。
    write_config(log_path, {
        "name": name,
        "command": command,
        "overrides": list(overrides or []),
        "waitUrl": wait_url or "",
        "consoleTitle": console_title or "",
        "log": log_path,
        "failed": bool(reason),
        "reason": reason or "",
        "hint": hint or "",
    })
    # **状态文件也要写** —— 弹窗靠它做「孤儿自愈」（宿主没了就自己关），
    # 也靠它确认已经是终态（失败弹窗停留更久，不按孤儿处理）。
    write_state(log_path, STATE_FAILED if reason else STATE_STARTING,
                reason or u"正在启动服务「%s」…" % name)

    argv = [exe] + list(prefix) + [
        script,
        "--config", config_path(log_path),
        "--state", state_path(log_path),
        "--log", log_path,
    ]
    kwargs = {}
    if os.name == "nt":
        # **DETACHED_PROCESS**：弹窗进程**不依附**调用方的 console ——
        # 宿主终端关掉时它照样活着（GUI 进程不需要 console）。
        # **不传标准句柄**：DETACHED 下传下去的标准句柄是无效的，
        # 实测会让子进程起来就死（也正是「服务起了起着就没了」的老坑）。
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0x8)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
    # **close_fds=True**：子进程**不继承**调用方的 stdout 管道，
    # 宿主读 hook 输出时不会被拖住。
    kwargs["close_fds"] = True
    try:
        process = subprocess.Popen(argv, **kwargs)
        return process.pid, "弹窗已起（pid %s）" % process.pid
    except Exception as error:
        return 0, "弹窗没起来：%s" % error
