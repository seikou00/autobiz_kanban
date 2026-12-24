# -*- coding: utf-8 -*-
"""**看门狗窗口检查** —— 独立脚本，**不依赖被测代码的新特性**。

## 为什么不能只看返回的 pid

旧版起看门狗是 ``cmd.exe /c "python ... >> log"``：
返回的 pid 是 **cmd.exe** 的，而窗口属于它起的 **python.exe** 子进程
（cmd 被 DETACHED，没有 console → 系统给 python 新分配一个 console）。
所以要按**命令行里含 ``_service_watchdog``** 去找窗口。

新旧两版都能跑这个脚本 → 用来做 版本回归对照。

只用标准库，**要求 Python 3.7+**（Windows only）。
"""

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import services  # noqa: E402


def _watchdog_processes():
    """命令行里含 ``_service_watchdog`` 的进程：``[(pid, 可执行名, 有无控制台)]``。

    **不用 wmic** —— 新版 Windows 已经不带 wmic 了（实测
    ``FileNotFoundError``）→ 走 PowerShell 的 CIM 查询。

    「有无控制台」用 ``AttachConsole`` 试：成功 = 这个进程**有** console
    （用户能看见窗口）；失败 = 没有 console（看不到）。
    """
    script = (
        "Get-CimInstance Win32_Process | "
        "Where-Object { $_.CommandLine -like '*_service_watchdog*' -and "
        "$_.Name -notlike 'powershell*' } | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.Name)\" }")
    try:
        output = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stderr=subprocess.DEVNULL, timeout=60)
    except Exception as error:
        print(u"[watch] 查进程失败：%s" % error)
        return []

    rows = []
    for line in output.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_text, _, name = line.partition("|")
        if not pid_text.strip().isdigit():
            continue
        pid = int(pid_text.strip())
        rows.append((pid, name.strip(), _has_console(pid)))
    return rows


def _has_console(pid):
    """这个进程有没有控制台（= 用户能不能看见它的窗口）。"""
    kernel32 = ctypes.windll.kernel32
    kernel32.FreeConsole()
    attached = kernel32.AttachConsole(int(pid))
    if attached:
        kernel32.FreeConsole()
    return bool(attached)


def windows_owned_by_watchdog():
    """所有「命令行里含 _service_watchdog」的进程的可见窗口标题。"""
    processes = _watchdog_processes()
    pids = set(item[0] for item in processes)
    if not pids:
        return [], pids

    # 枚举窗口，找属于这些 pid 的
    user32 = ctypes.windll.user32
    titles = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _callback(hwnd, _lparam):
        pid_value = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_value))
        if pid_value.value in pids:
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buffer = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buffer, length + 1)
                titles.append((pid_value.value, buffer.value))
        return True

    user32.EnumWindows(_callback, 0)
    return titles, pids


def main():
    workdir = tempfile.mkdtemp(prefix="autobiz-wd-")
    feature_dir = os.path.join(workdir, ".autobizdevops", "features", "F1")
    os.makedirs(os.path.join(feature_dir, "review", "logs"))
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"])
    services.save_registry(feature_dir, {"services": [{
        "name": "backend", "status": "running", "pid": sleeper.pid,
        "startedAt": time.time(), "lastUsedAt": time.time()}]})
    try:
        pid, message = services.start_watchdog(feature_dir, "backend",
                                              ttl_minutes=60,
                                              interval_seconds=1.0)
        print(u"start_watchdog → pid %s，%s" % (pid, message))
        time.sleep(4)
        processes = _watchdog_processes()
        print(u"看门狗相关进程：")
        for item in processes:
            print(u"    pid %-8s %-16s 有控制台=%s" % item)
        titles, pids = windows_owned_by_watchdog()
        print(u"这些进程的可见窗口：%s" % (titles or u"（无）"))
        with_console = [item for item in processes if item[2]]
        if with_console:
            print(u"[FAIL] 看门狗进程分配了控制台（用户会看到多一个窗口）：%s"
                  % with_console)
            return 1
        print(u"[PASS] 看门狗没有分配控制台（不会多出窗口）")
        return 0
    finally:
        try:
            if pid:
                services.kill(pid, None)
        except Exception:
            pass
        try:
            sleeper.kill()
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
