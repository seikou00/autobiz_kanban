# -*- coding: utf-8 -*-
"""**测试期间起服务的进程托管** —— 起了就得停，停了要有记录。

## 为什么要有这个模块

测试阶段要起后端与前端（``mvn spring-boot:run`` / ``npm run dev``）。
这些是**长驻进程**，而这一轮测试是**一次性验证**。两个后果：

1. **服务留在机器上** —— 占端口、占内存，下次跑别的项目起不来；
2. **最坏的情况**：agent 中途被打断、测试没跑完，服务却还活着 ——
   用户看到的是「明明停了，怎么还在跑」。

**只靠 agent 自己记得关是不可靠的**（模型会忘、会被打断、会走别的路）。
所以进程必须**由插件起、由插件记、由插件停**。

## 三步

1. ``start()`` —— 后台起服务，把 PID 落进 ``review/processes.json``；
   同名的服务还活着就**不重复起**（幂等）。
2. 登记（``review/processes.json``）—— 谁起的、什么命令、什么时候起的、还在不在。
3. ``stop()`` —— 按登记停掉（Windows 杀进程树，POSIX 杀进程组），
   并把状态改成 ``stopped``，写明停止原因。

**Stop hook 挂的是第 3 步** —— 每一轮收工（含用户中途打断）都会执行，
所以「起了的服务」和「这一轮结束」是绑在一起的。

## 为什么登记在磁盘上而不是内存

hook 是**独立进程**（宿主每次起一个），内存里的东西活不过一次调用。
登记必须落盘，且**每次 Stop 都能读到**。

## 平台差异

- **Windows**：用 ``taskkill /PID <pid> /T /F`` 杀整棵进程树
  （``mvn`` / ``npm`` 都是壳，真跑的 java / node 是子进程，只杀父进程会留孤儿）；
  启动时用 ``CREATE_NEW_PROCESS_GROUP``，避免 agent 的 Ctrl+C 误伤服务。
- **POSIX**：``setsid`` 起新会话（自己的进程组），停止时 ``killpg`` 整组杀。

只用标准库，**要求 Python 3.7+**。
"""

import contextlib
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import urllib.request

from . import beecrypt
from . import cmdutil
from . import launch_overrides
from . import netcheck
from . import popup
from . import procinfo
from . import repoexplore
from . import runtimeconfig
from . import service_report

# 登记表：放在 review/ 下（不放 evidence/ —— 它不是测试证据，是过程记录）
REGISTRY_NAME = "processes.json"

# 日志目录：服务的 stdout / stderr 落在这里，便于事后查为什么起不来
LOG_DIR_NAME = "logs"

# **Windows 上杀进程树** —— 只杀父进程会留下 java / node 孤儿
_TASKKILL = "taskkill"

# POSIX 上先礼后兵：先 SIGTERM，等一会儿再 SIGKILL
TERM_GRACE_SECONDS = 3.0

# **服务最多闲置多久（分钟）** —— 测试卡住时的兜底：
# 不让一个没人管的服务永远占着端口。下次 Stop 时发现超时就停掉。
#
# ## 口径是「闲置」不是「活了多久」
#
# 早先这里算的是**绝对存活时长** —— 服务起来满 60 分钟就被停掉。
# 实测踩过：test 节点跑了 3 小时，服务在**第 60 分钟**被看门狗砍掉，
# 后面的接口测试、页面端到端全变成「连接被拒」，agent 接着重试 →
# 又是一轮假失败 + 更多时间。
#
# 现在算的是**闲置时长**：从 ``lastUsedAt``（最近一次有人用它）起算。
# 每次跑测试命令、每次探活、每次端到端步骤都会刷新它 → 一直在用就不会被收。
DEFAULT_TTL_MINUTES = 60

# **绝对上限（分钟）** —— 就算测试阶段还在进行、也一直有人在用，
# 闲置超过这个数也停：这是「宿主/agent 整个挂了」时的最终兜底。
# 给到 4 小时：真实的大改动 + 冷启动 + 端到端，3 小时内是能跑完的。
DEFAULT_HARD_TTL_MINUTES = 240

# **默认等多久算服务就绪（秒）** —— 120 秒实测不够：
# 前端 vite / 后端 spring boot 冷启动常常要好几分钟（还要下载依赖）。
# 宁可多等一会儿，也不要在服务还没起来时就判「没起来」。
#
# **300 秒也不够** —— 实测「启动要 5 分钟」的 Java 服务在 **299.8 秒**
# 才监听端口（差 0.2 秒就超时）。真实项目还要连数据库、下载依赖、
# 预热连接池，几分钟起步很常见 → 默认给 **600 秒**。
DEFAULT_WAIT_TIMEOUT = 600.0

# **同一条命令最多试几次** —— 防「agent 拿到同一条失败信息后一直重试」。
#
# 判定口径是**「同一条命令（含同样的覆盖参数）」**：一样的命令再跑一遍，
# 结果不会变 —— 那就不是在解决问题，是在原地转圈。
# **换了命令 / 换了覆盖参数 = 有了新信息** → 允许再试。
#
# 与技能文档里的「服务起不来最多 2 次」对齐（docs 不是强制力，这里才是）。
MAX_START_ATTEMPTS = 2

# **登记表锁文件** —— 前后端并发启动时，读-改-写会互相覆盖。
LOCK_NAME = "processes.lock"

# **仍持有进程的服务状态** —— unhealthy 只是「不可用」，不是「已经退出」。
# 查重、端口预检、续命、停止与看门狗必须把它和 running 一样对待。
ACTIVE_SERVICE_STATUSES = ("running", "unhealthy")
# **停止失败不等于进程已经消失** —— 仍须允许显式 force stop 与 sweep 自愈，
# 但不能把 stop-failed 当成可复用服务塞进启动幂等 / 端口预检。
STOPPABLE_SERVICE_STATUSES = ACTIVE_SERVICE_STATUSES + ("stop-failed",)

# **抢不到锁等多久（秒）** —— 拿不到锁就照常做（宁可覆盖也不卡死），
# 但要在说明里写明「锁没抢到」。
LOCK_TIMEOUT_SECONDS = 30.0


# ── 「这条服务算不算在跑」的两条口径 ───────────────────────────────────
#
# **查重（幂等复用）与端口归属不是一回事** —— 口径分开写清楚，
# 免得改一处、坏一处。


def service_is_active(record):
    """登记里的这条服务**是不是还占着进程**（running / unhealthy）。

    端口预检看的是这个：**端口有人听，且登记里有同名服务** → 端口是我们
    自己占的（哪怕这条服务没就绪），放行。
    """
    return bool(record) and record.get("status") in ACTIVE_SERVICE_STATUSES


def service_is_usable(record):
    """登记里的这条服务**是不是「在跑而且就绪」** —— 启动幂等只看这个。

    **登记为 running 但 ``ready`` 不是 True 的服务不算已经在跑** ——
    那是「超时」（进程活着、地址访问不通）或「半死」（端口在听但不应答）
    的服务。复用它 = 每一轮 pipeline 都拿这条坏服务继续跑、每一轮都失败
    （实测：超时一次之后，这条服务会被一直复用，成为「一次超时永久卡死」）。
    """
    return service_is_active(record) and record.get("ready") is True


# ── 小工具 ─────────────────────────────────────────────────────────────

def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_json(path):
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            payload = json.loads(handle.read() or "{}")
        finally:
            handle.close()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_json(path, payload):
    """原子写 —— 登记表写坏了就等于没有登记。"""
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
            return False
    temporary = path + ".tmp"
    try:
        handle = io.open(temporary, "w", encoding="utf-8")
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        finally:
            handle.close()
        if hasattr(os, "replace"):
            os.replace(temporary, path)
        else:
            if os.path.exists(path):
                os.remove(path)
            os.rename(temporary, path)
        return True
    except Exception:
        try:
            if os.path.exists(temporary):
                os.remove(temporary)
        except Exception:
            pass
        return False


def _text(value):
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


# ── 登记表 ─────────────────────────────────────────────────────────────

def registry_path(feature_dir):
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", REGISTRY_NAME)


def load_registry(feature_dir):
    """读登记表 —— 读不到就是空的（没有登记 = 没有服务要停）。"""
    return _read_json(registry_path(feature_dir))


def save_registry(feature_dir, payload):
    path = registry_path(feature_dir)
    if not path:
        return False
    return _write_json(path, payload)


def services_of(payload):
    items = payload.get("services")
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


# ── 登记表互斥锁 ───────────────────────────────────────────────────────

def _lock_path(feature_dir):
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", LOCK_NAME)


def _try_lock(handle):
    """给文件句柄加**排他锁** —— Windows 用 msvcrt，POSIX 用 fcntl。"""
    try:
        if os.name == "nt":
            import msvcrt
            # 锁 1 个字节；文件至少要有 1 个字节才锁得住
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except Exception:
        return False


def _unlock(handle):
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass


@contextlib.contextmanager
def registry_lock(feature_dir, timeout=LOCK_TIMEOUT_SECONDS):
    """**登记表的跨进程互斥锁**。

    ## 为什么必须有

    登记表是「读-改-写」：先读出全部服务、把自己的那条拼进去、再整份写回。
    前后端**并发启动**时，两边各自读到的都是「旧表」，后写的把先写的
    整份盖掉 —— 于是**后端的记录凭空消失**（实测踩过）。

    进程退出时操作系统会自己释放锁，不会留下「永远锁着」的死锁。

    用法::

        with registry_lock(feature_dir) as acquired:
            payload = load_registry(feature_dir)
            ...
            save_registry(feature_dir, payload)

    ``acquired`` 为 ``False`` 表示没抢到锁（超时）—— 调用方据此在说明里
    写明「锁没抢到」，但**不中断流程**：宁可覆盖也不能把服务卡住。
    """
    path = _lock_path(feature_dir)
    if not path:
        yield False
        return
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
            pass
    handle = None
    try:
        handle = io.open(path, "a+b")
    except Exception:
        handle = None
    if handle is None:
        yield False
        return
    acquired = False
    try:
        deadline = time.time() + timeout
        while True:
            if _try_lock(handle):
                acquired = True
                break
            if time.time() >= deadline:
                break
            time.sleep(0.05)
        yield acquired
    finally:
        if acquired:
            _unlock(handle)
        try:
            handle.close()
        except Exception:
            pass


def update_registry(feature_dir, mutator, timeout=LOCK_TIMEOUT_SECONDS,
                    require_lock=False):
    """**锁内读-改-写** —— 登记表所有写操作都走这里。

    返回 ``(payload, 是否抢到锁)``。``mutator`` 直接改 ``payload``，
    返回 ``False`` 表示「不用写盘」。``require_lock=True`` 时拿不到锁就
    拒绝执行 mutator，避免并发启动覆盖登记。
    """
    with registry_lock(feature_dir, timeout) as acquired:
        if require_lock and not acquired:
            raise RuntimeError("服务登记表锁获取超时，拒绝启动或写入")
        payload = load_registry(feature_dir)
        if mutator is not None and mutator(payload) is not False:
            payload["updatedAt"] = _now()
            save_registry(feature_dir, payload)
        return payload, acquired


def find_service(payload, name):
    for item in services_of(payload):
        if item.get("name") == name:
            return item
    return None


# ── 进程还活着吗 ───────────────────────────────────────────────────────

def is_alive(pid):
    """这个 PID 还活着吗 —— Windows 走 kernel32，POSIX 走 signal 0。"""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return _alive_windows(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def _alive_windows(pid):
    """Windows：``OpenProcess`` + ``GetExitCodeProcess``（STILL_ACTIVE = 259）。"""
    try:
        import ctypes
        from ctypes import wintypes  # noqa: F401 - 确认 ctypes 可用
    except Exception:
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


# ── 启动 ───────────────────────────────────────────────────────────────

def _split_command(command, windows=False):
    """把一串命令拆成 argv —— **只用于 POSIX**。

    Windows 上不拆：``npm`` / ``mvn`` 是 ``.cmd`` 脚本，整串交给 shell。
    """
    text = _text(command).strip()
    if not text:
        return []
    try:
        return shlex.split(text)
    except Exception:
        return text.split()


def _log_path(feature_dir, name):
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", LOG_DIR_NAME,
                        "service-%s.log" % name)


def windows_creation_flags(breakaway=True, detached=True, new_console=False):
    """Windows 上起服务用的 ``creationflags``。

    - **CREATE_NEW_CONSOLE (0x10)**：**给服务一个自己的可见窗口** ——
      用户要「日志输出到 cmd 里 + 退出前倒计时」，就必须有真窗口。
      新 console 归子进程自己持有，父进程（start_service.py）退出
      **不会**把它销毁（区别于依附父 console）。
    - **DETACHED_PROCESS (0x8)**：服务**不依附父进程的 console**（无窗口档）。
    - **CREATE_NO_WINDOW (0x08000000)**：隐藏档 —— 不想要窗口时用。
    - **CREATE_NEW_PROCESS_GROUP (0x200)**：服务自成一个进程组，
      agent 的 Ctrl+C 不会把它一起带走（也方便整组停）。
    - **CREATE_BREAKAWAY_FROM_JOB (0x01000000)**：让服务脱离宿主给的
      kill-on-close job。宿主 Job 未开放 breakaway 时，带这个 flag 会以
      **WinError 5（拒绝访问）**失败；DETACHED_PROCESS 和独立窗口都绕不过 Job。
      这种情况下改由 WMI Provider 在调用方 Job 之外创建进程。
    """
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
    if new_console:
        flags |= getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
    elif detached:
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x8)
    else:
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    if breakaway:
        flags |= getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    return flags


# **起服务的几种起法，按优先级排** —— 前面的更"隔离"，后面的更保守。
# 每一种起完都要自检（壳还活着吗），不活就换下一种。
# **默认给可见窗口**（用户要看日志 + 倒计时）；隐藏档只作最后兜底。
WINDOWS_SPAWN_PLANS = (
    ("脱离宿主job + 独立窗口", True, False, True),
    ("独立窗口", False, False, True),
    ("不依附console(隐藏)", False, True, False),
)

WMI_OUTSIDE_JOB_PLAN = u"WMI 独立窗口（脱离宿主job）"

# **哪些起法给的是「用户看得见的 cmd 窗口」** —— WMI 也创建独立 console。
#
# 隐藏档是**静默降级**的老大难：服务起来了、日志也落盘了，但用户**什么都
# 看不见** —— 表现就是「插件没在前台起服务」。所以：
#
# - 起法用到了隐藏档 → 一定要**明说**（登记里 ``consoleVisible=false``，
#   对外消息第一行就点明「没有可见 cmd 窗口」）；
# - 调用方要求「必须有可见窗口」时（``require_console=True``）→
#   **隐藏档直接不试**，宁可起不来也不静默降级。
VISIBLE_PLAN_LABELS = ("脱离宿主job + 独立窗口", "独立窗口",
                      WMI_OUTSIDE_JOB_PLAN)


def plan_is_visible(label):
    """这个起法给不给用户一个看得见的 cmd 窗口。"""
    return _text(label).strip() in VISIBLE_PLAN_LABELS


def _current_process_in_job():
    """当前进程是否处于 Job；无法判断时返回 None。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.IsProcessInJob.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.POINTER(ctypes.c_int)]
        kernel32.IsProcessInJob.restype = ctypes.c_int
        result = ctypes.c_int()
        if not kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), None,
                                       ctypes.byref(result)):
            return None
        return bool(result.value)
    except Exception:
        return None


def _access_denied(error):
    """CreateProcess 的 WinError 5 —— 通常是宿主 Job 禁止 breakaway。"""
    return getattr(error, "winerror", None) == 5 or u"[WinError 5]" in _text(error)


def _decode_windows_output(data):
    if not data:
        return u""
    for encoding in ("utf-8", "mbcs"):
        try:
            return data.decode(encoding).strip()
        except Exception:
            continue
    return data.decode("utf-8", "replace").strip()


def _wmi_create_process(command_line, cwd, env, title=u"", visible=True):
    """让本机 WMI Provider 在调用方 Job 之外创建进程，返回 (pid, error)。"""
    if os.name != "nt":
        return 0, u"WMI 只在 Windows 上可用"
    process = None
    try:
        system_root = os.environ.get("SystemRoot") or r"C:\Windows"
        powershell = os.path.join(system_root, "System32", "WindowsPowerShell",
                                  "v1.0", "powershell.exe")
        if not os.path.isfile(powershell):
            return 0, u"找不到 Windows PowerShell：%s" % powershell
        variables = []
        for key, value in (env or {}).items():
            text = _text(value)
            if text and u"\x00" not in text:
                variables.append(u"%s=%s" % (key, text))
        payload = {"commandLine": command_line, "cwd": cwd or os.getcwd(),
                   "env": variables, "title": title, "visible": bool(visible)}
        script = r'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
$startup = (Get-WmiObject -List Win32_ProcessStartup).CreateInstance()
if ($request.visible) {
    $startup.CreateFlags = 1552
    $startup.ShowWindow = 1
    $startup.Title = $request.title
    $startup.WinstationDesktop = 'WinSta0\Default'
} else {
    $startup.CreateFlags = 1032
    $startup.ShowWindow = 0
}
$startup.EnvironmentVariables = [string[]]$request.env
$result = (Get-WmiObject -List Win32_Process).Create($request.commandLine, $request.cwd, $startup)
$result | Select-Object ProcessId, ReturnValue | ConvertTo-Json -Compress
'''
        import base64
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        child_env = dict(os.environ)
        flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) |
                 getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
        process = subprocess.Popen(
            [powershell, "-NoLogo", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=child_env, creationflags=flags,
            close_fds=True)
        request_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            out, err = process.communicate(input=request_bytes, timeout=30)
        except subprocess.TimeoutExpired:
            _kill_tree_windows(process.pid)
            process.communicate()
            return 0, u"WMI 创建进程超过 30 秒，已停止调用"
        output = _decode_windows_output(out)
        if process.returncode != 0 or not output:
            detail = _decode_windows_output(err) or output or u"无输出"
            return 0, u"WMI 调用失败：%s" % detail[-600:]
        try:
            result = json.loads(output)
        except Exception as error:
            return 0, u"WMI 返回无法解析：%s" % error
        code = int(result.get("ReturnValue") or 0)
        pid = int(result.get("ProcessId") or 0)
        if code != 0 or pid <= 0:
            return 0, u"WMI 创建进程失败（ReturnValue=%s，ProcessId=%s）" % (code, pid)
        return pid, u""
    except Exception as error:
        return 0, _text(error)


def _start_process_outside_job(command, cwd, log_path, title=None, token=None,
                               env_extra=None):
    """通过 WMI 创建带独立窗口与完整日志链路的服务进程。"""
    batch_path = _write_batch_file(command, log_path, title, token)
    if not batch_path:
        return 0, u"服务批处理文件写不出来"
    comspec = os.environ.get("COMSPEC") or os.path.join(
        os.environ.get("SystemRoot") or r"C:\Windows", "System32", "cmd.exe")
    command_line = subprocess.list2cmdline([comspec, "/c", batch_path])
    return _wmi_create_process(command_line, cwd,
                               _child_env(log_path, token, env_extra),
                               title=title or u"", visible=True)


def _watchdog_wmi_command(argv, log_path):
    """隐藏运行看门狗 —— **直接起 python，不套 cmd.exe**。

    ## 为什么不能套 cmd.exe

    以前是 ``cmd.exe /d /s /c "python ... >> log 2>&1"``：
    - ``cmd.exe`` 自己被 DETACHED（不依附任何 console）；
    - 它再起 ``python.exe`` 时，**父进程没有 console** →
      Windows 就给这个控制台程序**新分配一个 console** → **弹出黑窗口**。

    截图里那个 ``python.exe ... _service_watchdog.py`` 的窗口就是这么来的 ——
    用户看到「起服务怎么多了一个 python」，其实是看门狗自己抢了个窗口。

    直接起 python.exe（自己带 DETACHED_PROCESS）就**没有窗口**。

    ## 输出去哪

    没有 cmd 就没法用 ``>> log`` 重定向 → 改成看门狗**自己写日志**
    （``--log <路径>``，见 ``hooks/_service_watchdog.py``）。
    """
    argv = list(argv)
    if log_path:
        argv = argv + ["--log", log_path]
    env = dict(os.environ)
    return subprocess.list2cmdline(argv), env


# ── 起法缓存（项目级） ────────────────────────────────────────────────
#
# ## 为什么要有
#
# 几种起法里，**哪一种在这台机器上能用是固定的**（宿主给不给 breakaway、
# 能不能开独立 console —— 同一台机器同一种宿主，答案不变）。
#
# 实测踩过：登记里的 ``spawnNotes`` 写着
# 「脱离宿主job + 不依附console：起了但立刻退出」「不依附console：起了但立刻退出」
# —— 每一轮起服务都在**先试两种必然失败的起法**，每次都要 spawn + 自检
# + 杀进程，白白多花几秒，还把日志弄脏。
#
# 所以：**哪种起法成功过，就先试它**（项目级缓存，跨 feature 复用）。

SPAWN_PLAN_CACHE_NAME = "spawn-plans.json"


def _spawn_plan_cache_path(feature_dir):
    """起法缓存的路径（``<项目目录>/.autobizdevops/spawn-plans.json``）。

    **只在目录结构确实是插件那套时才给路径** —— 否则（临时目录、
    测试目录）会把缓存写到项目外面去，脏了人家的磁盘。
    """
    path = os.path.abspath(feature_dir or "")
    if not path:
        return ""
    features_dir = os.path.dirname(path)
    autobiz_dir = os.path.dirname(features_dir)
    if os.path.basename(autobiz_dir) != ".autobizdevops":
        return ""
    project_dir = os.path.dirname(autobiz_dir)
    if not project_dir:
        return ""
    return os.path.join(project_dir, ".autobizdevops", SPAWN_PLAN_CACHE_NAME)


def load_spawn_plans(feature_dir):
    """读起法缓存 → ``{起法名: {"okCount": n, "lastOkAt": ..., "lastFailAt": ...}}``。"""
    path = _spawn_plan_cache_path(feature_dir)
    if not path or not os.path.isfile(path):
        return {}
    payload = _read_json(path)
    plans = payload.get("plans") if isinstance(payload, dict) else None
    return plans if isinstance(plans, dict) else {}


def remember_spawn_plan(feature_dir, label, ok=True):
    """记一笔「这种起法行不行」（写盘失败不影响服务本身）。"""
    name = _text(label).strip()
    if not name:
        return False
    path = _spawn_plan_cache_path(feature_dir)
    if not path:
        return False

    def _mutator(payload):
        plans = payload.get("plans")
        if not isinstance(plans, dict):
            plans = {}
        item = plans.get(name)
        if not isinstance(item, dict):
            item = {"okCount": 0, "failCount": 0}
        if ok:
            item["okCount"] = int(item.get("okCount") or 0) + 1
            item["lastOkAt"] = _now()
        else:
            item["failCount"] = int(item.get("failCount") or 0) + 1
            item["lastFailAt"] = _now()
        plans[name] = item
        payload["plans"] = plans
        payload["updatedAt"] = _now()
        return True

    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
            return False
    try:
        payload = _read_json(path)
        if not isinstance(payload, dict):
            payload = {}
        _mutator(payload)
        return _write_json(path, payload)
    except Exception:
        return False


def preferred_spawn_plan(feature_dir):
    """这台机器上**上次成功过**的起法（没有就返回空串）。"""
    plans = load_spawn_plans(feature_dir)
    best = ""
    best_score = None
    for label, item in plans.items():
        if not isinstance(item, dict):
            continue
        ok_count = int(item.get("okCount") or 0)
        if ok_count <= 0:
            continue
        score = (ok_count, _text(item.get("lastOkAt") or ""))
        if best_score is None or score > best_score:
            best_score = score
            best = label
    return best


def _round_token():
    """这一轮的**唯一标识** —— 每轮的辅助文件各用各的。

    ## 为什么每轮要一套独立文件

    批处理是 **cmd 流式读取**的：cmd 读到一行执行一行，执行完才读下一行。
    于是「上一轮的 cmd 进程还活着」时，它会在**下一轮改写同一个批处理文件
    之后**继续往下读 —— 读到的是**新内容**，于是它把新一轮的退出标记写成
    ``9009``（``runner did not start`` 那条兜底分支），托管层 1 秒后读到
    这个标记 → 判「服务已退出」→ **明明能起来的服务被判失败**。

    实测（真实项目，中文 feature 目录）：
    第一轮 http.server 停掉后 20 秒内重启第二轮 → 第二轮被判 dead，
    退出码 9009，而真正的服务其实能起来。

    **每轮一套文件**（``.cmd`` / ``.command`` / ``.title`` / ``.err`` /
    ``.exit`` / ``.pid`` 都带 token）→ 上一轮的进程读写自己的文件，
    **碰不到这一轮**。
    """
    try:
        import uuid
        return uuid.uuid4().hex[:8]
    except Exception:
        return "%d" % int(time.time() * 1000)


def _token_suffix(token):
    """token → 文件名后缀；没有 token 就是空串（兼容旧调用方）。"""
    return ("." + token) if token else ""


def _batch_file_path(log_path, token=None):
    """批处理文件的路径（跟服务日志放一起）。"""
    if not log_path:
        return ""
    return os.path.splitext(log_path)[0] + _token_suffix(token) + ".cmd"


def _command_file_path(log_path, token=None):
    """启动命令整串存放的文件（runner 读它，避开批处理引号解析）。"""
    if not log_path:
        return ""
    return log_path + _token_suffix(token) + ".command"


def _exit_marker_path(log_path, token=None):
    """服务退出标记 —— runner 在服务结束时写，托管层靠它立刻判 dead。"""
    if not log_path:
        return ""
    return log_path + _token_suffix(token) + ".exit"


def _title_file_path(log_path, token=None):
    """窗口标题文件（UTF-8）—— runner 读它去设控制台标题。

    **为什么不直接写在批处理里**：cmd 按 OEM 代码页读批处理，UTF-8 的中文
    会把行尾换行吞掉（把下一行并进这一行）→ 整条启动命令废掉。
    """
    if not log_path:
        return ""
    return log_path + _token_suffix(token) + ".title"


def _err_file_path(log_path, token=None):
    """runner 自己的 stderr 落点（跟日志分开，避免 cmd 独占日志文件）。"""
    if not log_path:
        return ""
    return log_path + _token_suffix(token) + ".err"


# ── 批处理里的路径一律走环境变量 ───────────────────────────────────────
#
# ## 为什么路径不能写在批处理里
#
# 批处理文件是 cmd 按 **OEM 代码页**（中文 Windows = 936/GBK）读的**字节流**。
# 我们写文件时写的是 UTF-8（或别的编码）—— 两边对不上，中文就废了：
#
# - **UTF-8 写 + cmd 按 GBK 读** → 中文乱码；
# - 再加上「批处理必须纯 ASCII」的闸 → 中文被替换成 ``?``，
#   路径变成 ``D:\\kanban\\????-???????\\...`` → cmd 报
#   「文件名、目录名或卷标语法不正确」，退出码 9009，
#   **真正的服务一次都没被执行到**。
#
# 实测（真实项目，feature 目录名是中文）：
# ``D:\\kanban\\中台导航-智能经验库优化\\.autobizdevops\\features\\支行分析报告优化``
# → 批处理里全是 ``?`` → 服务起不来 → agent 反复重试 → 端到端用例「未执行」。
#
# ## 为什么环境变量能绕过
#
# **环境块是 Unicode 的**（CreateProcessW 传 Unicode 环境块），
# 不经过 cmd 的 OEM 解码链路。cmd 展开 ``%VAR%`` 之后拿到的是**正确的中文**，
# 再交给 python（argv 是 Unicode）→ 路径全程无损。
#
# 所以：**批处理文件本身保持纯 ASCII（一条路径都不写），
# 所有路径通过环境变量传。**
#
# 剩下的坑（都极罕见，路径里不能有）：
# - ``%``：cmd 展开后会再展开一次 → 路径含 ``%`` 会坏；
# - ``"``：Windows 路径本来就不允许出现。
# - ``&`` / ``|``：批处理里**都在引号内**，cmd 不当命令分隔符 → 安全。
ENV_LOG_FILE = "AUTOBIZ_SERVICE_LOG_FILE"
ENV_CMD_FILE = "AUTOBIZ_SERVICE_CMD_FILE"
ENV_TITLE_FILE = "AUTOBIZ_SERVICE_TITLE_FILE"
ENV_ERR_FILE = "AUTOBIZ_SERVICE_ERR_FILE"
ENV_CONSOLE = "AUTOBIZ_SERVICE_CONSOLE"
ENV_PYTHON = "AUTOBIZ_SERVICE_PYTHON"
ENV_EXIT_FILE = "AUTOBIZ_SERVICE_EXIT_FILE"
ENV_TOKEN = "AUTOBIZ_SERVICE_TOKEN"


def _env_str(text):
    """环境变量的值 —— 字节原样透传，其余按 str 给（subprocess 的 env 只收 str）。"""
    if text is None:
        return ""
    if isinstance(text, bytes):
        return text
    return text


def _batch_env(log_path, token=None):
    """批处理要用的路径 —— **全部走环境变量，不写进批处理文件**。

    见上面 ``ENV_*`` 那段注释：路径一旦进了批处理的字节流，中文就废了。
    """
    env = {}
    env[ENV_LOG_FILE] = _env_str(log_path)
    env[ENV_CMD_FILE] = _env_str(_command_file_path(log_path, token))
    env[ENV_TITLE_FILE] = _env_str(_title_file_path(log_path, token))
    env[ENV_ERR_FILE] = _env_str(_err_file_path(log_path, token))
    env[ENV_EXIT_FILE] = _env_str(_exit_marker_path(log_path, token))
    env[ENV_CONSOLE] = _env_str(_console_runner_path())
    env[ENV_PYTHON] = _env_str(sys.executable)
    env[ENV_TOKEN] = _env_str(token or "")
    return env


def _child_env(log_path, token=None, env_extra=None):
    """传给子进程的环境 —— 继承当前环境 + 批处理要用的路径 + **额外注入**。

    ``env_extra`` —— 起服务时额外注入的环境变量（**密钥走这条路**：
    明文不进命令行、不进登记表、不进日志）。
    """
    env = {}
    try:
        env.update(os.environ)
    except Exception:
        pass
    try:
        env.update(_batch_env(log_path, token))
    except Exception:
        pass
    if env_extra:
        try:
            for key, value in env_extra.items():
                env[str(key)] = _env_str(value)
        except Exception:
            pass
    return env or None


def _read_exit_marker(log_path, token=None):
    """读退出码；没有标记（服务还在跑）返回 None。"""
    path = _exit_marker_path(log_path, token)
    if not path or not os.path.isfile(path):
        return None
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return int((handle.read() or "").strip())
        finally:
            handle.close()
    except Exception:
        return None


def _clear_exit_marker(log_path, token=None):
    """清掉上一轮的痕迹（退出标记 + 服务 pid）。

    **连不带 token 的旧文件一起清** —— 老版本插件留下的固定名文件，
    不清会被当成「上一轮已经退出了」。
    """
    paths = [_exit_marker_path(log_path, token)]
    if token:
        paths.append(_exit_marker_path(log_path))
    for path in paths:
        if path and os.path.isfile(path):
            try:
                os.remove(path)
            except Exception:
                pass
    pid_paths = [_service_pid_path(log_path, token)]
    if token:
        pid_paths.append(_service_pid_path(log_path))
    for pid_path in pid_paths:
        if pid_path and os.path.isfile(pid_path):
            try:
                os.remove(pid_path)
            except Exception:
                pass


def _service_pid_path(log_path, token=None):
    """runner 落盘的服务子进程 pid —— 停服务时只杀它，留下 runner 走倒计时。"""
    if not log_path:
        return ""
    return log_path + _token_suffix(token) + ".pid"


def _read_service_pid(log_path, token=None):
    path = _service_pid_path(log_path, token)
    if not path or not os.path.isfile(path):
        # **老登记没有 token** → 退回旧固定名。
        if token:
            return _read_service_pid(log_path, None)
        return 0
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return int((handle.read() or "0").strip() or 0)
        finally:
            handle.close()
    except Exception:
        return 0


def _console_runner_path():
    """控制台 runner 脚本（``<插件根>/hooks/_service_console.py``）。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "hooks", "_service_console.py")


def _console_title(name):
    """服务控制台的窗口标题 —— **用户一眼看出这是哪个服务**。

    默认标题是 ``py.exe`` / ``cmd.exe``（程序名），用户在任务栏上根本认不出
    这是什么 —— 「服务起了但用户没感知到」就是这么来的。
    """
    text = _text(name).strip() or "service"
    # **去掉 cmd 的特殊字符** —— `%` 是变量符、`&` 是命令连接符
    for bad in ("%", "&", "|", "<", ">", "^", '"'):
        text = text.replace(bad, "_")
    return u"[autobiz] %s 服务日志" % text


def _ascii_only(text):
    """只留 ASCII —— **批处理文件里绝不能出现非 ASCII**。

    ## 为什么

    cmd 按**系统 OEM 代码页**读批处理（中文 Windows 是 936/GBK），
    而我们写文件时用的是 Python 的默认编码（可能是 UTF-8）。
    UTF-8 的中文是 3 字节，GBK 是 2 字节 —— **行尾的中文会把紧跟其后的
    ``\\r\\n`` 当成双字节的后半截吞掉**，于是**下一行被并进上一行**。

    实测踩过：批处理里写 ``title [autobiz] backend 服务日志``，
    cmd 把它和**下一行（启动 runner 那行）并成了一条命令** ——
    runner 根本没起来，服务秒退（退出码 9009），插件却只看到
    「服务已退出」。

    所以：**批处理一律只写 ASCII**；中文标题交给 runner 用 Unicode API 设。
    """
    if text is None:
        return ""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    out = []
    for char in text:
        code = ord(char)
        if code < 128:
            out.append(char)
        elif char in (u" ", u"\t"):
            out.append(" ")
        else:
            out.append("?")
    return u"".join(out)


def _find_service_window(title_text):
    """按标题找**用户看得见的**那个服务窗口。

    枚举可见的顶层窗口，谁的标题里有 ``title_text`` 就是它。

    为什么按标题找而不是按 pid：控制台窗口在 Windows Terminal 下归
    ``WindowsTerminal.exe`` 所有（不是我们的 cmd），按 pid 找不到；
    **但窗口/标签的标题是我们自己 ``title`` 命令设的** —— 认标题最稳。
    """
    if os.name != "nt" or not title_text:
        return 0
    try:
        import ctypes
        from ctypes import wintypes  # noqa: F401
    except Exception:
        return 0
    try:
        user32 = ctypes.windll.user32
    except Exception:
        return 0
    found = []

    def _callback(hwnd, _param):
        try:
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if title_text in buffer.value:
                found.append(hwnd)
                return False
        except Exception:
            pass
        return True

    try:
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(callback_type(_callback), 0)
    except Exception:
        return 0
    return found[0] if found else 0


def focus_service_window(title_text):
    """把服务窗口**带到前台** —— 用户得看得见它。

    「服务起了但用户没感知到」的常见形态：窗口确实开了，但**压在
    IDE / 终端后面**，用户根本没注意到。这里尽力置前（Windows 有
    前台锁，不保证 100% 成功，失败也不影响服务本身）。

    返回 ``(是否成功, 窗口标题)``。
    """
    if os.name != "nt":
        return False, u""
    hwnd = _find_service_window(title_text)
    if not hwnd:
        return False, u""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        # SW_RESTORE：窗口最小化时先还原
        user32.ShowWindow(hwnd, 9)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
    except Exception:
        return False, u""
    try:
        import ctypes
        from ctypes import wintypes  # noqa: F401
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        ctypes.windll.user32.GetWindowTextW(hwnd, buffer, length + 1)
        return True, buffer.value
    except Exception:
        return True, u""


def _write_batch_file(command, log_path, title=None, token=None):
    """把启动命令写成 **批处理文件**（Windows）。

    **现在批处理调用控制台 runner**（``_service_console.py``）：
    runner 把服务输出**同时**写进窗口和日志（tee），服务退出后打印
    20 秒倒计时再关窗 —— 满足「日志输出到 cmd + 退出前倒计时」。
    命令整串写进 ``<log>.command``，runner 读它原样交给 shell，
    **不经过批处理引号解析**，带引号 / 中文 / 空格都不会被拆坏。

    ## 批处理里**一条路径都没有**

    路径（日志 / 命令文件 / 标题文件 / runner / 解释器）**全部走环境变量**
    —— 见 ``ENV_*`` 那段注释：中文路径进了批处理字节流就会被打成 ``?``，
    服务一次都起不来。

    批处理文件本身按 **ASCII** 写：任何非 ASCII 字节都写不出去，
    写不出去就说明哪里又混进了中文 —— 宁可退回「整串命令交给 shell」，
    也不能拿一个被毁的批处理去起服务。

    找不到 runner 时**不写批处理**（返回空）—— 让调用方退回「整串命令
    交给 shell」，那条路命令不进批处理，中文路径不会坏（代价是没有
    窗口 tee 与倒计时）。

    ``token`` —— 这一轮的标识：每轮的辅助文件各用各的（见 ``_round_token``）。
    """
    path = _batch_file_path(log_path, token)
    if not path:
        return ""
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
            return ""
    try:
        import codecs

        # 每次重启清掉上一次的退出标记，免得托管层误判「已经退了」。
        _clear_exit_marker(log_path, token)

        runner = _console_runner_path()
        if not (log_path and os.path.isfile(runner)):
            # **没有 runner 就不写批处理** —— 批处理里放命令 = 命令里的
            # 中文路径会被打成 ``?``（真实事故：中文 feature 目录 → 服务
            # 根本没被执行过）。宁可退回 shell 直传。
            return ""

        # **命令文件用 UTF-8** —— runner 也按 UTF-8 读（两边写死一致，
        # 不靠系统 locale 猜：命令里可能有中文路径）。
        cmdfile = _command_file_path(log_path, token)
        handle = codecs.open(cmdfile, "w", "utf-8")
        try:
            handle.write(command)
        finally:
            handle.close()

        # **中文标题单独放一个 UTF-8 文件** —— runner 读它去设窗口标题，
        # 不经过批处理的编码链路。
        titlefile = _title_file_path(log_path, token)
        if titlefile:
            try:
                handle = codecs.open(titlefile, "w", "utf-8")
                try:
                    handle.write(title or u"")
                finally:
                    handle.close()
            except Exception:
                titlefile = ""

        content = u"@echo off\r\n"
        # **代码页切 UTF-8（65001）** —— 让 cmd 自己的消息、以及任何**直接**
        # 往控制台句柄写 ANSI 字节的原生工具，跟 runner 的输出用同一套编码。
        #
        # **但病根不在这里**（实测矩阵，见下）：Python 往控制台写走的是
        # **Unicode API**（``WriteConsoleW``），控制台代码页是 936 还是 65001
        # **不影响 Python 写的字节怎么被解释** —— 字节一律按 UTF-8 解。
        #
        # 实测（936 / 65001 × 原始字节 / UTF-8 字节）：
        # - 原始 **GBK** 字节（maven / 老 JDK 的输出）→ **两种代码页都乱码**
        #   （这才是用户看到的 ``Deprecation: ���``）；
        # - **UTF-8** 字节 → **两种代码页都正常**。
        #
        # 也就是说：**病根是「原始字节没解码」**（runner 那边已改成
        # 解码后按 UTF-8 写），这一行是配套的保险 —— 顺带让
        # cmd 自己的中文提示也正常。
        content += u"chcp 65001 >nul 2>&1\r\n"
        # **窗口标题**：批处理里只写 ASCII（中文标题交给 runner 用
        # Unicode API 设 —— 见 _ascii_only 的说明：批处理里的中文会
        # 把行尾的换行吞掉，把下一行并进这一行）。
        # 这里先给一个纯 ASCII 的临时标题，runner 起来后立刻换成完整中文。
        content += u"title [autobiz] service starting...\r\n"
        # **所有路径走环境变量** —— 批处理字节流里一条路径都没有。
        # runner 自己的 stderr 走**单独的 .err** —— 不能直接 2>> 日志：
        # cmd 会独占占用日志文件，runner 就追加不开、tee 全丢。
        # ``--token`` 让 runner 用**这一轮专属**的退出标记 / pid 文件。
        content += (u'"%%%s%%" "%%%s%%" --cmdfile "%%%s%%" --log "%%%s%%" '
                    u'--titlefile "%%%s%%" --token "%%%s%%" 2>> "%%%s%%"\r\n'
                    % (ENV_PYTHON, ENV_CONSOLE, ENV_CMD_FILE, ENV_LOG_FILE,
                       ENV_TITLE_FILE, ENV_TOKEN, ENV_ERR_FILE))
        # **runner 没跑起来 / 中途崩了（没写退出标记）→ 窗口不许秒退**：
        # 留住 20 秒让人看到上面的报错（py 起不来、runner 异常等）。
        # 同时补一个退出标记，托管层才能立刻判 dead，不用干等超时。
        # runner 正常走完时标记已存在，直接收尾，不重复倒计时。
        # **标记是这一轮专属的文件** —— 上一轮的 cmd 进程还在跑时，
        # 它写的是它自己那份标记，**碰不到这一轮**。
        content += u'if exist "%%%s%%" goto svc_end\r\n' % ENV_EXIT_FILE
        content += (u"echo.\r\n"
                    u"echo [service] runner did not start or crashed "
                    u"(no exit marker).\r\n"
                    u"echo [service] window kept 20 seconds for reading the error above.\r\n"
                    u'> "%%%s%%" echo 9009\r\n'
                    u'if exist "%%%s%%" type "%%%s%%" >> "%%%s%%"\r\n'
                    u"ping -n 21 127.0.0.1 >nul\r\n"
                    u":svc_end\r\n"
                    % (ENV_EXIT_FILE, ENV_ERR_FILE, ENV_ERR_FILE, ENV_LOG_FILE))
        # **最后一道闸：批处理里绝不能有非 ASCII** —— 见 _ascii_only 的说明
        # （中文会把行尾换行吞掉，把下一行并进这一行 → runner 起不来）。
        content = _ascii_only(content)
        # **按 ASCII 写** —— 上面那道闸一旦失效，这里会直接写失败
        # （而不是默默写出一个被毁的批处理）。
        handle = codecs.open(path, "w", "ascii")
        try:
            handle.write(content)
        finally:
            handle.close()
        return path
    except Exception:
        return ""


def _log_tail(log_path, max_lines=10, max_chars=800):
    """读服务日志的末尾几行 —— **起不来时把原因直接带给 agent**。

    ## 为什么要把日志尾巴塞进失败消息

    以前报错只有一句「起了但立刻退出」，agent 拿不到任何原因，
    只能对外宣称「启动失败」—— 而真正的原因（端口被占、命令拼错、
    依赖没装）其实早就落在服务日志里了。把尾巴直接带回去，
    agent 当场就能看到 ``EADDRINUSE`` / ``不是内部或外部命令`` 这类硬信息，
    自己决定换端口还是杀残留进程，而不是一上来就放弃。

    日志是 runner 写出来的 —— **UTF-8**（runner 那边已统一解码后按 UTF-8 写）。
    老日志可能还是 GBK 原始字节 → 逐行 UTF-8 优先、GB18030 回退，
    **不能因为解码失败把尾巴丢了**。
    """
    if not log_path or not os.path.isfile(log_path):
        return u""
    try:
        handle = io.open(log_path, "rb")
        try:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            raw = handle.read()
        finally:
            handle.close()
    except Exception:
        return u""
    text = cmdutil.decode_log_bytes(raw)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    tail = u"\n".join(lines[-max_lines:])
    if len(tail) > max_chars:
        tail = tail[-max_chars:]
    return tail


def _log_tail_note(log_path):
    """失败消息里带日志尾巴的括号注 —— 没内容时也要说明「日志是空的」。"""
    tail = _log_tail(log_path)
    if tail:
        return u"（日志末尾：%s）" % tail
    return u"（服务日志是空的 —— 没等到任何输出，多半是命令没跑起来或输出重定向失败）"


def _classpath_too_long(log_path):
    """日志里是不是 Windows「命令行 / classpath 超长」（CreateProcess error=206）。

    ``mvn spring-boot:run`` 会**另起一个 java 进程**，把几百个依赖 jar 的
    绝对路径拼进 ``-cp``。Windows ``CreateProcess`` 的命令行上限约 32767
    字符，依赖一多就超 —— 报 ``CreateProcess error=206, 文件名或扩展名太长``。
    **这不是代码 / 配置 / 数据库的问题**，main 方法一次都没执行到。
    """
    tail = _log_tail(log_path, max_lines=60, max_chars=6000)
    if not tail:
        return False
    lowered = tail.lower()
    return ("error=206" in lowered
            or u"文件名或扩展名太长" in tail
            or "command line is too long" in lowered
            or "filename or extension is too long" in lowered)


# ── Spring Boot 大版本识别（决定 error 206 该怎么救） ──────────────────
#
# **为什么要认版本** —— Spring Boot **3.0 起移除了** ``spring-boot:run`` 的
# ``fork`` 属性（见 Spring Boot 3.0 迁移指南）：``-Dspring-boot.run.fork=false``
# 会被**直接忽略**，应用照样另起一个 java 进程、把几百个依赖 jar 的绝对路径
# 拼进 ``-cp`` → error 206 原样重现。
#
# 所以在 3.x 上重试 fork=false 是**纯浪费**：多起一轮、还是 206，还会让
# agent 以为「加个参数就行」而反复重试 —— 正确解法是**改用打包产物
# ``java -jar``**（fat jar 的命令行极短，根本不会撞上限）。
#
# 2.x 上 fork=false 是**有效**的（应用跑在 Maven 自己的 JVM 里，不拼长
# ``-cp``），所以那条路不能一刀切砍掉 —— **按版本分别对待**。


def _pom_files_upward(cwd, max_levels=4):
    """从 cwd 往上找 pom.xml。

    **要往上找** —— 多模块项目里模块自己的 pom 常常不含版本信息
    （版本由父 pom 的 ``<parent>`` 或 ``spring-boot-dependencies`` 管）。
    """
    if not cwd:
        return []
    current = os.path.abspath(cwd)
    if not os.path.isdir(current):
        return []
    found = []
    for _ in range(max_levels):
        candidate = os.path.join(current, "pom.xml")
        if os.path.isfile(candidate):
            found.append(candidate)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return found


def _read_pom_text(path):
    """读 pom 文本 —— 读不出来就当没有（不猜）。"""
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
    except Exception:
        return u""
    try:
        return handle.read() or u""
    except Exception:
        return u""
    finally:
        try:
            handle.close()
        except Exception:
            pass


def _version_beside(text, artifact_id):
    """artifactId **同一块**里的 ``<version>``（认不出返回空串）。

    **必须绑在同一块里** —— ``<pluginManagement>`` 里的 plugin 常常
    不写版本（版本由父 pom 管），跨块乱取会认到别人的版本号。
    """
    text = text or u""
    pattern = re.compile(
        r"<artifactId>\s*%s\s*</artifactId>" % re.escape(artifact_id))
    for match in pattern.finditer(text):
        tail = text[match.end():match.end() + 400]
        following = tail.find("<artifactId>")
        if following >= 0:
            tail = tail[:following]
        found = re.search(r"<version>\s*([^<]+?)\s*</version>", tail)
        if found:
            return found.group(1).strip()
    return u""


def _major_of(version):
    """``3.2.5`` → 3；``${revision}``（没解析的占位）→ 0。"""
    match = re.match(r"\s*(\d+)", version or u"")
    if not match:
        return 0
    try:
        return int(match.group(1))
    except Exception:
        return 0


def _spring_boot_major_version(cwd):
    """这个项目的 Spring Boot 是几大版本？认不出返回 **0**。

    **只认「明写的版本」** —— 认不出就返回 0（当作「不知道」），
    由调用方走保守路径：照旧试一次 fork=false，失败后再按「试过仍超长」
    引导 java -jar。**宁可多试一轮，也不能把 2.x 的有效重试砍掉。**
    """
    for pom in _pom_files_upward(cwd):
        text = _read_pom_text(pom)
        if not text:
            continue
        major = 0
        # **插件版本最准** —— fork 是插件的属性，不是框架的。
        for artifact in ("spring-boot-maven-plugin",
                         "spring-boot-starter-parent",
                         "spring-boot-dependencies"):
            major = _major_of(_version_beside(text, artifact))
            if major:
                break
        if not major:
            found = re.search(
                r"<spring-boot\.version>\s*([^<]+?)\s*<", text)
            if found:
                major = _major_of(found.group(1))
        if major:
            return major
    return 0


def _existing_jar(cwd):
    """``target/`` 下已经打好的 jar（排除 sources / javadoc / original）。

    返回**相对 cwd 的路径**（给 agent 直接抄命令用）。
    """
    if not cwd or not os.path.isdir(cwd):
        return u""
    roots = [os.path.join(cwd, "target")]
    try:
        for name in sorted(os.listdir(cwd)):
            candidate = os.path.join(cwd, name, "target")
            if os.path.isdir(candidate):
                roots.append(candidate)
    except Exception:
        pass
    best = u""
    best_time = 0
    for root in roots:
        try:
            names = os.listdir(root)
        except Exception:
            continue
        for name in names:
            if not name.endswith(".jar"):
                continue
            if name.endswith("-sources.jar") or name.endswith("-javadoc.jar"):
                continue
            if name.endswith(".original"):
                continue
            path = os.path.join(root, name)
            try:
                stamp = os.path.getmtime(path)
            except Exception:
                stamp = 0
            if stamp >= best_time:
                best_time = stamp
                best = path
    if not best:
        return u""
    try:
        return os.path.relpath(best, cwd)
    except Exception:
        return best


def _project_artifact_id(cwd):
    """项目自己的 artifactId（**不是 parent 的**）。"""
    for pom in _pom_files_upward(cwd):
        text = _read_pom_text(pom)
        if not text:
            continue
        stripped = re.sub(r"<parent>.*?</parent>", u"", text, flags=re.S)
        found = re.search(r"<artifactId>\s*([^<]+?)\s*</artifactId>", stripped)
        if found:
            return found.group(1).strip()
    return u""


def _project_version(cwd):
    """项目自己的版本号（**不是 parent 的**）—— jar 名的后半截。

    认不出就返回空串（不猜）—— 那时提示里只能说「打包后看 target/」。
    """
    for pom in _pom_files_upward(cwd):
        text = _read_pom_text(pom)
        if not text:
            continue
        stripped = re.sub(r"<parent>.*?</parent>", u"", text, flags=re.S)
        found = re.search(r"<version>\s*([^<]+?)\s*</version>", stripped)
        if found:
            version = found.group(1).strip()
            # **没解析的占位符不算版本号** —— ${revision} 拼出来的名字不是它。
            if version and "${" not in version:
                return version
    return u""


def _java_jar_command(cwd):
    """「改用打包产物」的一句**能直接抄**的命令。

    **已经有 jar 就给现成的路径**（不用重新打包）；
    没有就给出「先 package 再 java -jar」两步 —— jar 名用
    ``artifactId-版本号`` 拼出来（认不出版本号就说「打包后看 target/」，
    **不编一个不存在的文件名**）。
    """
    jar = _existing_jar(cwd)
    if jar:
        return u"java -jar \"%s\"" % jar
    artifact = _project_artifact_id(cwd)
    version = _project_version(cwd)
    if artifact and version:
        return (u"mvn -q -DskipTests package 然后 java -jar "
                u"target/%s-%s.jar" % (artifact, version))
    if artifact:
        return (u"mvn -q -DskipTests package 然后 java -jar "
                u"target/%s-<版本号>.jar（版本号以 pom.xml 为准）" % artifact)
    return (u"mvn -q -DskipTests package 然后 java -jar "
            u"target/ 下的可执行 jar（打包后看 target/ 里叫什么）")


def _classpath_hint(log_path, cwd=None, spring_major=0, fork_retried=False):
    """error 206 的自救提示 —— 告诉 agent 该换哪种起法，而不是干报失败。

    **Spring Boot 3.x 只给「改用打包产物」这一条路** —— 3.0 起
    ``spring-boot:run`` 的 ``fork`` 属性已被移除，
    ``-Dspring-boot.run.fork=false`` 会被直接忽略（Spring Boot 3.0 迁移
    指南）：再提它就是让 agent 去试一条死路。

    **``fork_retried``** —— 已经拿 fork=false 重试过、还是 206 →
    说明这个项目根本不认那个参数（多半就是 3.x）→ 同样只给 java -jar。
    """
    if not _classpath_too_long(log_path):
        return u""
    jar_command = _java_jar_command(cwd)
    if spring_major >= 3:
        return (u"（Windows 命令行/classpath 超长（error 206）：Spring Boot %d.x "
                u"已移除 spring-boot:run 的 fork 属性，"
                u"-Dspring-boot.run.fork=false 不再生效 —— 改用打包产物：%s）"
                % (spring_major, jar_command))
    if fork_retried:
        return (u"（Windows 命令行/classpath 超长（error 206）：已试过 "
                u"-Dspring-boot.run.fork=false 仍然超长（这个项目不认那个参数，"
                u"多半是 Spring Boot 3.x）—— 改用打包产物：%s）" % jar_command)
    return (u"（Windows 命令行/classpath 超长（error 206）：改用打包产物：%s，"
            u"或给 mvn spring-boot:run 加 -Dspring-boot.run.fork=false"
            u"（仅 Spring Boot 2.x 有效））" % jar_command)


# **日志里能认出来的根因** —— 只报认得出的，不猜。
#
# 顺序有讲究：**具体的放前面**（端口被占 / 命令找不到 …），
# 「应用启动失败」这种泛泛的说法放最后 —— 它只说明「没起来」，
# 不说明「为什么」；有 ``Caused by:`` 时以那一句为准。
_ROOT_CAUSE_MARKERS = (
    (u"address already in use", u"端口被占"),
    (u"port was already in use", u"端口被占"),
    (u"failed to bind", u"端口被占"),
    (u"is not recognized as an internal", u"命令找不到"),
    (u"command not found", u"命令找不到"),
    (u"unknown lifecycle phase", u"maven 目标写错"),
    (u"could not find or load main class", u"主类找不到"),
    (u"no such file or directory", u"路径不存在"),
    (u"error=206", u"命令行/classpath 超长"),
    (u"文件名或扩展名太长", u"命令行/classpath 超长"),
    (u"connection refused", u"连不上目标服务"),
    (u"access denied", u"权限不足"),
    (u"outofmemory", u"内存不够"),
)


def root_cause(log_path):
    """从服务日志里认出**根因**（一句话）—— 认不出就返回空串。"""
    tail = _log_tail(log_path, max_lines=80, max_chars=6000)
    if not tail:
        return u""
    low = tail.lower()
    for marker, label in _ROOT_CAUSE_MARKERS:
        if marker in low:
            return label
    # **「Caused by:」后面那一句通常就是真凶** —— 比「应用启动失败」有用。
    match = re.search(r"Caused by:\s*(.+)", tail)
    if match:
        text = match.group(1).strip()
        text = re.sub(r"\d+", u"#", text)
        return text[:80]
    if u"application failed to start" in low:
        return u"应用启动失败"
    return u""


def _port_mismatch_note(pid, expected_port, log_path):
    """**服务起来了但没监听期望端口** —— 多半是「配置覆盖没生效」。

    返回一句诊断，或空串（探不到就什么都不说）。

    ## 为什么要有这一步

    「改了 ``server.port`` 但访问不通」有两种完全不同的原因：

    1. 服务没起来（崩溃、依赖缺失）；
    2. **服务起来了，但没按你给的配置起** —— 监听的是配置文件里那个端口。

    第 2 种最容易被当成第 1 种：agent 换个参数再试 → 还是那个端口 →
    **无限重试**。这里直接把「它实际监听的是哪个端口」说出来，
    agent 一眼就能看出是覆盖没进到应用里。
    """
    if not expected_port:
        return u""
    actual = []
    try:
        actual = procinfo.service_ports(pid)
    except Exception:
        actual = []
    hints = []
    try:
        hints = procinfo.log_port_hints(log_path)
    except Exception:
        hints = []
    if actual and expected_port in actual:
        return u""
    others = [item for item in actual if item != expected_port]
    if not others:
        others = [item for item in hints if item != expected_port]
    if not others:
        return u""
    return (u"服务起来了，但它没在监听你给的端口 %s —— 它实际监听的是 %s。"
            u"多半是**配置覆盖没生效**：`-Dkey=value` 挂在 mvn 后面只是 "
            u"Maven 自己的 user property，fork 出去的应用拿不到，应用照旧按 "
            u"application.yml 启动。要让覆盖生效，用程序参数 "
            u"（--key=value）或 JVM 系统属性（-Dkey=value）传进应用进程。"
            % (expected_port, u"、".join(others)))


def _maven_argv(command):
    """Windows 命令串 → Maven 层 argv；不是 Maven 启动就返回空列表。

    只拆 **Maven 自己的参数**：``jvmArguments`` / ``arguments`` 的值即使
    含有 ``spring-boot.run.fork`` 也只是嵌套字符串，不能当成 Maven 属性。
    """
    try:
        argv = shlex.split(_text(command).strip(), posix=False)
    except Exception:
        return []
    argv = [token[1:-1] if len(token) >= 2 and token[0] == token[-1]
            and token[0] in ('"', "'") else token for token in argv]

    def _name(token):
        return _text(token).replace("\\", "/").rsplit("/", 1)[-1].lower()

    index = 0
    if argv and _name(argv[0]) in ("cmd", "cmd.exe"):
        for position, token in enumerate(argv[1:], 1):
            if token.lower() == "/c":
                index = position + 1
                break
    if index < len(argv) and _name(argv[index]) == "call":
        index += 1
    if index >= len(argv):
        return []
    executable = _name(argv[index])
    if executable not in ("mvn", "mvn.cmd", "mvnw", "mvnw.cmd"):
        return []
    arguments = argv[index + 1:]
    # ``--`` 之后是应用/目标参数，不再属于 Maven 层。
    if "--" in arguments:
        arguments = arguments[:arguments.index("--")]
    return arguments


def _is_maven_spring_boot_run(command):
    """Maven 的目标里是否**精确**有 ``spring-boot:run``。"""
    return "spring-boot:run" in _maven_argv(command)


def _has_maven_fork_option(command):
    """Maven 层是否已显式给过 ``spring-boot.run.fork`` 属性。"""
    arguments = _maven_argv(command)
    key = "spring-boot.run.fork"
    for index, token in enumerate(arguments):
        if token == "-D%s" % key or token.startswith("-D%s=" % key):
            return True
        if token == "--define" and index + 1 < len(arguments):
            defined = arguments[index + 1]
            if defined == key or defined.startswith(key + "="):
                return True
        if token.startswith("--define="):
            defined = token[len("--define="):]
            if defined == key or defined.startswith(key + "="):
                return True
    return False


def _insert_maven_option(command, option):
    """把 Maven 层选项插在 ``--`` 之前；引号 token 内的 ``--`` 不算分隔符。"""
    for match in re.finditer(r'"[^"]*"|\'[^\']*\'|\S+', command):
        if match.group(0) == "--":
            return command[:match.start()] + option + u" " + command[match.start():]
    return command + u" " + option


def _sync_fork_retry_overrides(command, pairs):
    """fork=false 时把覆盖同步成应用参数，避免 jvmArguments 被忽略。

    ``spring-boot.run.jvmArguments`` 只在插件 fork 新 JVM 时使用；error 206
    的自动重试恰恰关闭 fork。若只留该属性，应用会静默用回 YAML 端口。
    应用参数 ``--server.port=...`` 优先级最高，能保证重试仍按覆盖启动。

    **连同命令里原有的 jvmArguments 一起救** —— fork=false 下那一整段
    都被 Spring Boot 忽略（profile 也会丢 → 应用改用默认 profile →
    连的是另一个库）。能转成应用参数的都转，转不了的如实报出来。

    返回 ``(命令, 说明列表)``。
    """
    pairs = launch_overrides.parse_pairs(pairs)
    if not pairs:
        return command, []
    rescued, dropped = launch_overrides.jvm_arguments_to_app_arguments(command)
    pattern = re.compile(
        r"(-Dspring-boot\.run\.arguments=)(\"[^\"]*\"|'[^']*'|\S*)")
    match = pattern.search(command)
    if match:
        raw = match.group(2)
        quoted = raw[:1] in ('"', "'")
        inner = raw[1:-1] if quoted else raw
        pieces = [item for item in inner.split() if item]
    else:
        quoted = True
        pieces = []

    def _key_of(piece):
        body = piece[2:] if piece.startswith("--") else piece
        return body.split("=", 1)[0]

    # **救回来的先放** —— 用户自己写的应用参数优先级更高，同 key 时
    # 由下面统一替换，后写的赢。
    for piece in rescued:
        key = _key_of(piece)
        if not any(_key_of(item) == key for item in pieces):
            pieces.append(piece)
    for key, value in pairs:
        argument = "--%s=%s" % (key, value)
        for index, piece in enumerate(pieces):
            if _key_of(piece) == key:
                pieces[index] = argument
                break
        else:
            pieces.append(argument)
    joined = " ".join(pieces)
    if match:
        new_raw = ('"%s"' % joined) if quoted else joined
        new_command = command[:match.start(2)] + new_raw + command[match.end(2):]
    else:
        # **新建时自己加引号**（值里有空格，命令要是一个整体）。
        new_command = _insert_maven_option(
            command, '-Dspring-boot.run.arguments="%s"' % joined)
    notes = []
    if rescued:
        notes.append(u"命令里原有的 jvmArguments 在 fork=false 下会被忽略，"
                     u"已转成应用参数保住：%s" % u" ".join(rescued))
    if dropped:
        notes.append(u"这些 JVM 参数在 fork=false 下**没有对应通道**、已失效：%s"
                     % u" ".join(dropped))
    return new_command, notes


def _windows_fork_retry_command(command, spring_major=0, overrides=None):
    """spring-boot:run 的 error 206 自动重试命令 —— 关掉 fork 就不拼长命令行。

    ``-Dspring-boot.run.fork=false`` 让应用**跑在 Maven 自己的 JVM 里**
    （runWithMavenJvm），不再 CreateProcess 一个新 java，长 ``-cp`` 根本
    不会出现。**该参数只在 spring-boot 2.x 有效** —— 3.0 起 ``fork``
    属性已被移除（Spring Boot 3.0 迁移指南），加了也**被直接忽略**，
    重试必然还是 206。

    所以 ``spring_major >= 3`` 时**返回空串**（不重试）—— 让调用方直接
    引导用打包产物 ``java -jar``。``spring_major == 0``（认不出版本）时
    **照旧重试**：2.x 上这条重试是有效的，宁可多试一轮也不能砍掉。

    只对 ``spring-boot:run`` 生效；已经显式给过 fork 参数的不重复加。

    返回 ``(重试命令, 说明列表)``；不重试时返回 ``(空串, [])``。
    """
    if os.name != "nt" or not command:
        return u"", []
    if not _is_maven_spring_boot_run(command):
        return u"", []
    if _has_maven_fork_option(command):
        return u"", []
    if spring_major >= 3:
        return u"", []
    option = u"-Dspring-boot.run.fork=false"
    retry_command = _insert_maven_option(command, option)
    # **覆盖必须跟着重试改语义**：fork=false 不再创建应用 JVM，
    # jvmArguments 不会传入应用；同步成 arguments 才能继续使用覆盖端口。
    return _sync_fork_retry_overrides(retry_command, overrides)


def _start_process(command, cwd, log_path, windows, breakaway=True,
                   detached=True, new_console=False, title=None, token=None,
                   env_extra=None):
    """后台起进程 —— 返回 ``(pid, error)``。

    **Windows 上整串命令交给批处理**（``cmd.exe /c "xxx.cmd"``）：
    ``npm`` / ``mvn`` 在 Windows 上是 ``.cmd`` 脚本，不经 shell 起不来；
    而且**命令里有引号时**（``python -c "..."``），把整串当成一个 argv
    元素传给 ``cmd.exe`` 会被 cmd 的引号规则拆坏（实测：进程 2 秒就退）。
    整串放进批处理就没有这个问题。

    **POSIX 上用 shlex 拆开**（不经 shell）—— 自己起的进程组更干净，
    停止时 ``killpg`` 整组杀。

    ``token`` —— 这一轮的标识：批处理 / 命令文件 / 退出标记都按轮次分开，
    上一轮残留的进程读写自己的文件，**碰不到这一轮**（见 ``_round_token``）。
    """
    if not command:
        return 0, "命令为空"
    # **cwd 必须在真正起进程前确认**。显式给了非法目录却省略 cwd，
    # subprocess 会继承宿主工作目录，等于在错误工程里启动。
    if cwd is not None:
        cwd = _text(cwd).strip()
        if not cwd or not os.path.isdir(cwd):
            return 0, u"cwd 不存在或不是目录：%s" % (cwd or u"（空值）")
        cwd = os.path.abspath(cwd)
    stdout = None
    stderr = None
    null_out = None
    null_err = None
    kwargs = {}
    if cwd is not None:
        kwargs["cwd"] = cwd
    try:
        if windows:
            # **Windows：命令写进批处理，日志由批处理自己重定向** ——
            # DETACHED_PROCESS 会让 Python 传的标准句柄失效（实测日志 0 字节）。
            #
            # **而且父进程绝对不能提前打开日志文件**（实测踩过）：
            # 子进程会**继承父进程所有可继承句柄** ——
            # 父进程手里攥着日志文件句柄 + DETACHED_PROCESS 起进程，
            # 子进程会**起来就死**（二分的结论：不打开日志文件就活）。
            # 所以 Windows 这一路**一个日志句柄都不开**。
            batch_path = _write_batch_file(command, log_path, title, token)
            if batch_path:
                # **必须是 `cmd.exe /c "bat"` 这种写法**（实测）：
                # 传 argv 列表（`["cmd.exe", "/c", bat]`）会被 cmd 的引号
                # 规则打死 —— 报「不是内部或外部命令」，进程 1 秒就退。
                argv = 'cmd.exe /c "%s"' % batch_path
                kwargs["shell"] = True
                # **DETACHED 档一律不传标准句柄** ——
                # 实测（矩阵）：DETACHED_PROCESS + 传下来的 stdout 句柄
                # 会让进程**起来一两秒就自己死**（这正是「服务起了起着
                # 就没了」的真凶）；不传句柄则进程稳活、日志照常落盘
                # （日志由批处理里的 `>> 日志` 负责，与句柄无关）。
                #
                # 不传句柄也不会让宿主卡住：DETACHED_PROCESS 的子进程
                # **不继承父进程的任何句柄**，拿不到宿主的 stdout 管道。
                #
                # 不脱离 console 的那一档（会继承父进程句柄）才把 stdout
                # 指向 devnull —— 免得服务持有宿主的 stdout 管道。
                if not detached and not new_console:
                    try:
                        null_out = io.open(os.devnull, "ab")
                        null_err = io.open(os.devnull, "ab")
                    except Exception:
                        null_out = None
                        null_err = None
                    if null_out is not None:
                        kwargs["stdout"] = null_out
                        kwargs["stderr"] = null_err
            else:
                # 批处理写不出来 → 退回「整串命令交给 shell」的老路。
                # **同样不传日志句柄**（DETACHED + 句柄 = 进程会自己死）——
                # 这一档日志可能收不到，但**进程活着更重要**。
                kwargs["shell"] = True
                argv = command
                if not detached and not new_console:
                    try:
                        null_out = io.open(os.devnull, "ab")
                        null_err = io.open(os.devnull, "ab")
                    except Exception:
                        null_out = None
                        null_err = None
                    if null_out is not None:
                        kwargs["stdout"] = null_out
                        kwargs["stderr"] = null_err
            # **close_fds=True** → CreateProcess 的 bInheritHandles=FALSE
            # → **服务不继承调用方的任何句柄**（含宿主的 stdout 管道），
            # 宿主读 hook 输出时不会被服务拖住。
            kwargs["close_fds"] = True
            # **路径走环境变量传** —— 批处理字节流里不能有中文路径
            # （会被打成 ``?`` → cmd 报「文件名、目录名或卷标语法不正确」
            # → 服务一次都没被执行过）。见 ENV_* 那段注释。
            kwargs["env"] = _child_env(log_path, token, env_extra)
            kwargs["creationflags"] = windows_creation_flags(
                breakaway, detached, new_console)
            process = subprocess.Popen(argv, **kwargs)
            return process.pid, ""
        else:
            # **setsid**：新会话 → 自己就是进程组长，停止时 killpg 整组杀。
            kwargs["preexec_fn"] = os.setsid
            # **close_fds=True**：服务不继承调用方的管道（POSIX 上允许与重定向并存）。
            kwargs["close_fds"] = True
            # **POSIX 这一路才由父进程持有日志句柄** —— close_fds=True
            # 时只把用到的句柄传下去，多余的不会跟着走。
            if env_extra:
                # **额外注入的环境变量**（密钥走这条路）—— 不进命令行。
                kwargs["env"] = _child_env(log_path, token, env_extra)
            if log_path:
                directory = os.path.dirname(log_path)
                if directory and not os.path.isdir(directory):
                    try:
                        os.makedirs(directory)
                    except Exception:
                        pass
                try:
                    stdout = io.open(log_path, "ab")
                    stderr = io.open(log_path, "ab")
                except Exception:
                    stdout = None
                    stderr = None
            if stdout is not None:
                kwargs["stdout"] = stdout
                kwargs["stderr"] = stderr
            argv = _split_command(command, False)
        process = subprocess.Popen(argv, **kwargs)
        return process.pid, ""
    except Exception as error:
        return 0, _text(error)
    finally:
        for handle in (stdout, stderr, null_out, null_err):
            try:
                if handle is not None:
                    handle.close()
            except Exception:
                pass


def spawn_service_process(command, cwd, log_path, windows, require_console=False,
                          title=None, token=None, preferred=None,
                          env_extra=None):
    """起服务进程并自检，返回 ``(pid, 用了哪种起法, 试过什么)``。

    宿主 Job 禁止 breakaway 时，普通独立窗口仍留在 Job 内，exec 结束后会被
    回收。这种环境改用 WMI Provider 在 Job 外创建服务；WMI 失败就明确报错，
    不能回退到会被回收的进程并登记成 running。不在 Job 内时才依次尝试常规
    Windows 起法，每一种起完都确认壳还活着。

    ## ``require_console=True`` 时

    **只用能给出可见 cmd 窗口的起法** —— 隐藏档直接跳过。
    用户要求「在前台看到服务启动 + 日志」时，起不来就明说，
    不能悄悄退到「用户什么都看不见」的隐藏档。
    """
    if not windows:
        pid, error = _start_process(command, cwd, log_path, False,
                                    env_extra=env_extra)
        return pid, "常规", [error] if error else []

    tried = []
    job_bound = _current_process_in_job() is True
    wmi_attempted = False

    def _inspect(label, pid):
        time.sleep(1.2)
        if _read_exit_marker(log_path, token) is not None:
            return False, u"%s：服务已退出%s" % (label, _log_tail_note(log_path)), True
        if not is_alive(pid):
            try:
                kill(pid, None)
            except Exception:
                pass
            return False, u"%s：起了但立刻退出%s" % (
                label, _log_tail_note(log_path)), False
        time.sleep(1.8)
        if _read_exit_marker(log_path, token) is not None:
            return False, u"%s：服务已退出%s" % (label, _log_tail_note(log_path)), True
        if is_alive(pid):
            return True, u"", False
        try:
            kill(pid, None)
        except Exception:
            pass
        return False, u"%s：起来了但 3 秒内自己退了%s" % (
            label, _log_tail_note(log_path)), False

    def _try_wmi():
        nonlocal wmi_attempted
        if wmi_attempted:
            return None
        wmi_attempted = True
        pid, error = _start_process_outside_job(
            command, cwd, log_path, title=title, token=token,
            env_extra=env_extra)
        if not pid:
            tried.append(u"%s：起不来（%s）" % (WMI_OUTSIDE_JOB_PLAN, error))
            return None
        ok, note, fatal = _inspect(WMI_OUTSIDE_JOB_PLAN, pid)
        if ok:
            return pid, WMI_OUTSIDE_JOB_PLAN
        tried.append(note)
        return u"fatal" if fatal else None

    if preferred == WMI_OUTSIDE_JOB_PLAN:
        result = _try_wmi()
        if isinstance(result, tuple):
            return result[0], result[1], tried
        if result == u"fatal":
            return 0, u"", tried

    plans = list(WINDOWS_SPAWN_PLANS)
    if preferred:
        plans.sort(key=lambda item: 0 if item[0] == preferred else 1)
    for label, breakaway, detached, new_console in plans:
        if require_console and not plan_is_visible(label):
            tried.append(u"%s：跳过（要求有可见 cmd 窗口）" % label)
            continue
        if job_bound and not breakaway:
            tried.append(u"%s：跳过（进程仍在宿主 Job 内，退出后会被回收）" % label)
            continue
        pid, error = _start_process(command, cwd, log_path, True,
                                    breakaway=breakaway, detached=detached,
                                    new_console=new_console, title=title,
                                    token=token, env_extra=env_extra)
        if not pid:
            tried.append(u"%s：起不来（%s）" % (label, error))
            if job_bound or _access_denied(error):
                result = _try_wmi()
                if isinstance(result, tuple):
                    return result[0], result[1], tried
                if result == u"fatal":
                    return 0, u"", tried
                if job_bound or _access_denied(error):
                    return 0, u"", tried
            continue
        ok, note, fatal = _inspect(label, pid)
        if ok:
            return pid, label, tried
        tried.append(note)
        if fatal:
            return 0, u"", tried
    return 0, u"", tried


def _http_ok(url, timeout=2.0):
    """URL 能访问吗 —— **只要有 HTTP 响应就算通**（不看状态码）。

    ## 为什么 404 / 401 / 403 也算「就绪」

    ``urlopen`` 对 4xx / 5xx 会抛 ``HTTPError`` —— 以前被当成「访问不通」。
    但很多后端**根路径就是 404**（只有 /api/xxx 的路由），挂了认证的
    根路径是 401/403 —— 服务其实**早就起来了、端口在听**。
    当成「没通」的结果是：白等满整个超时（实测 600 秒），然后留下一条
    「进程还活着但访问不通」—— agent 看着像失败，其实服务好好的。
    **能给出任何 HTTP 状态码 = 三次握手都过了 = 服务在监听**，这就是
    等待要判断的全部。地址对不对是另一回事（timeout 分支会提示核对）。
    """
    try:
        handle = urllib.request.urlopen(url, timeout=timeout)
        try:
            handle.read(1)
        finally:
            handle.close()
        return True
    except Exception as error:
        # **HTTPError 自带 ``code``** —— 有状态码就是服务应答了，算通。
        return bool(getattr(error, "code", 0))


# **探活结果的三种状态** —— 「端口在听」与「服务可用」是两回事。
PROBE_ALIVE = "alive"      # 有 HTTP 应答（任何状态码）
PROBE_HUNG = "hung"        # **连上了但不应答** —— 线程池耗尽的典型症状
PROBE_REFUSED = "refused"  # 端口没人听
PROBE_ERROR = "error"      # 其它错误


def probe_service(url, timeout=5.0):
    """探一次服务的**真实可用性** → ``{"state", "status", "elapsedMs", "detail"}``。

    ## 为什么要有这一层

    **端口在听 ≠ 服务可用。** 本次实测：后端起来约 5 分钟后彻底挂死 ——
    端口仍 ``LISTENING``、连接堆到 21 条 ``ESTABLISHED``、所有请求超时、
    **日志一条新记录都没有**。根因是鉴权链上的外部依赖调用**没有短超时
    兜底**，Tomcat 线程被逐个占满。

    这种状态用「端口有没有 HTTP 应答」判不出来 —— 第一次还应答、之后全超时。
    所以要区分三态：

    - ``alive`` —— 有 HTTP 应答（401 / 404 也算**活**）；
    - ``hung`` —— **TCP 连上了但没有 HTTP 应答**（连接进了 backlog，
      没有线程来处理）—— **这就是「LISTENING 但不应答」**；
    - ``refused`` —— 端口没人听（服务真没起来）。

    只用标准库。
    """
    import socket
    import time as _time

    started = _time.time()
    result = {"state": PROBE_ERROR, "status": 0, "elapsedMs": 0,
              "detail": ""}
    try:
        handle = urllib.request.urlopen(url, timeout=timeout)
        try:
            handle.read(1)
        finally:
            handle.close()
        result["state"] = PROBE_ALIVE
        result["status"] = 200
        result["detail"] = u"有 HTTP 应答"
    except Exception as error:
        code = getattr(error, "code", 0)
        if code:
            # **有状态码 = 服务应答了**（401 / 404 都算活）。
            result["state"] = PROBE_ALIVE
            result["status"] = code
            result["detail"] = u"HTTP %d" % code
        else:
            reason = getattr(error, "reason", None)
            text = str(reason or error or u"")
            is_timeout = isinstance(reason, socket.timeout) \
                or isinstance(error, socket.timeout) \
                or "timed out" in text.lower() \
                or "timeout" in text.lower()
            is_refused = isinstance(reason, ConnectionRefusedError) \
                or "refused" in text.lower() \
                or "connection refused" in text.lower()
            if is_timeout:
                # **连上了但不应答** —— 端口在听、线程池没了。
                result["state"] = PROBE_HUNG
                result["detail"] = (u"连接建立但 %.0f 秒内没有 HTTP 应答"
                                     u"（端口在听、服务不应答）" % timeout)
            elif is_refused:
                result["state"] = PROBE_REFUSED
                result["detail"] = u"连接被拒绝（端口没人听）"
            else:
                result["state"] = PROBE_ERROR
                result["detail"] = text[:120] or u"未知错误"
    result["elapsedMs"] = int((_time.time() - started) * 1000)
    return result


def verify_service_stable(url, attempts=3, gap_seconds=2.0, timeout=5.0):
    """**「服务起来了」不等于「服务可用」** —— 连着探几次才算数。

    返回 ``{"ok", "state", "detail", "probes", "hungCount"}``。

    **只有每次探活都有 HTTP 应答才算 ``ok``。**

    - 出现 ``hung``（连上了但不应答）→ 不可用；
    - 出现 ``refused``（端口没人听）→ **服务已经没了**，也不可用；
    - 全是 ``alive`` → 可用。

    判不可用的状态再测下去全是超时，等于在废服务上跑一整轮。
    """
    probes = []
    hung = 0
    refused = 0
    errored = 0
    alive = 0
    for index in range(max(1, int(attempts or 1))):
        if index:
            try:
                import time as _time
                _time.sleep(gap_seconds)
            except Exception:
                pass
        one = probe_service(url, timeout=timeout)
        probes.append(one)
        state_of_probe = one.get("state")
        if state_of_probe == PROBE_HUNG:
            hung += 1
        elif state_of_probe == PROBE_REFUSED:
            refused += 1
        elif state_of_probe == PROBE_ERROR:
            errored += 1
        else:
            alive += 1

    # **按严重程度取最差的那个** —— 一次 hung 就足以判不可用。
    if hung:
        state = PROBE_HUNG
    elif refused:
        state = PROBE_REFUSED
    elif errored:
        state = PROBE_ERROR
    else:
        state = PROBE_ALIVE

    ok = (state == PROBE_ALIVE)
    detail = ""
    if state == PROBE_HUNG:
        detail = (u"探活 %d 次里有 %d 次「连上了但不应答」—— "
                  u"**端口在监听、服务已经是半死状态**"
                  u"（常见根因：外部依赖调用没有短超时兜底，"
                  u"Tomcat 线程被占满；表现是请求全部超时、日志不再输出）"
                  % (len(probes), hung))
    elif state == PROBE_REFUSED:
        detail = (u"探活 %d 次全部连接被拒绝 —— 端口没人听，"
                  u"**服务没起来或已经退出**" % len(probes))
    elif state == PROBE_ERROR:
        detail = (u"探活 %d 次里有 %d 次出错 —— 服务没应答"
                  u"（最后一条：%s）"
                  % (len(probes), errored,
                     (probes[-1] or {}).get("detail") or u""))
    else:
        detail = u"探活 %d 次都有应答" % len(probes)
    return {"ok": ok, "state": state, "detail": detail,
            "probes": probes, "hungCount": hung}


def wait_for_url(url, timeout_seconds=DEFAULT_WAIT_TIMEOUT, interval=1.0,
                 pid=None, log_path=None, on_tick=None, tick_seconds=15.0,
                 exit_path=None):
    """等 URL 起来 —— 返回 ``(状态, 等待秒数)``。

    状态只有三种，**没有「还在等」这种含糊态**：

    - ``"ready"`` —— 访问通了；
    - ``"timeout"`` —— **进程还活着**，但等了 ``timeout_seconds`` 还没访问通
      （服务活着，多半是端口/地址写错了）；
    - ``"dead"`` —— **进程自己退出了**，立刻返回，不再傻等完整个超时。

    ``pid`` 给了才会监控进程存活；不给就只当普通超时处理。

    ``exit_path`` 给了会看**这一轮的退出标记**：控制台 runner 在
    服务退出后还要倒计时 20 秒才关窗，壳这期间仍活着 —— 不能等壳死才判
    dead，看到标记就立刻返回 dead。

    **退出标记按轮次分开**（见 ``_round_token``）—— 上一轮残留的 cmd
    写的标记不会被当成本轮的「已经退出了」。

    ``on_tick`` 给了会**每 ``tick_seconds`` 秒回调一次**（传已等待秒数）——
    调用方用它把「还在等 + 日志现在长什么样」报给用户看。
    **服务冷启动常常要好几分钟，中间一点反馈都没有，用户会以为卡死了。**
    """
    if not url:
        return "ready", 0.0
    started = time.time()
    last_tick = started
    while True:
        if _http_ok(url):
            return "ready", time.time() - started
        if exit_path and os.path.isfile(exit_path):
            return "dead", time.time() - started
        if log_path and _read_exit_marker(log_path) is not None:
            return "dead", time.time() - started
        if pid is not None:
            try:
                alive = is_alive(pid)
            except Exception:
                alive = True
            if not alive:
                # **进程没了就别等了** —— 早先会白等满 120 秒，
                # 然后留下一条「running」的假登记。
                return "dead", time.time() - started
        if time.time() - started >= timeout_seconds:
            return "timeout", time.time() - started
        if on_tick is not None and (time.time() - last_tick) >= tick_seconds:
            last_tick = time.time()
            try:
                on_tick(time.time() - started)
            except Exception:
                pass
        time.sleep(interval)


def _wait_for_url_compat(url, timeout_seconds, kwargs):
    """调 ``wait_for_url`` —— **兼容不认识新参数的旧替身**。

    ``exit_path``（这一轮专属的退出标记）是后加的参数；老调用方 / 测试
    替身替换掉的 ``wait_for_url`` 可能没有这个形参 → 直接传会 TypeError。

    传了才失败才回退（去掉 ``exit_path`` 再试一次）；**去掉之后还是
    TypeError 就原样抛出**，不掩盖真正的错误。
    """
    try:
        return wait_for_url(url, timeout_seconds, **kwargs)
    except TypeError:
        trimmed = dict(kwargs)
        trimmed.pop("exit_path", None)
        if trimmed == kwargs:
            raise
        return wait_for_url(url, timeout_seconds, **trimmed)


def split_feature_dir(feature_dir):
    """``<项目目录>/.autobizdevops/features/<feature>`` → ``(项目目录, feature)``。"""
    path = os.path.abspath(feature_dir or "")
    feature = os.path.basename(path)
    features_dir = os.path.dirname(path)
    autobiz_dir = os.path.dirname(features_dir)
    project_dir = os.path.dirname(autobiz_dir)
    return project_dir, feature


def _watchdog_script():
    """看门狗脚本的路径（``<插件根>/hooks/_service_watchdog.py``）。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(root, "hooks", "_service_watchdog.py")


def start_watchdog(feature_dir, name, ttl_minutes=DEFAULT_TTL_MINUTES,
                   interval_seconds=15.0,
                   hard_ttl_minutes=DEFAULT_HARD_TTL_MINUTES):
    """起一个看门狗 —— **不依赖 hook 的那一层兜底**。

    到点没人管（用户打断、hook 没跑、会话结束），看门狗自己把服务停掉。
    服务被正常停了，它自己就退出。

    ``ttl_minutes`` 是**闲置**上限（距最近一次有人用它），
    ``hard_ttl_minutes`` 是**绝对**上限（测试阶段正在跑时也照这个兜底）。

    返回 ``(pid, 说明)``；起不来不影响服务本身（只是少了兜底）。
    """
    project_dir, feature = split_feature_dir(feature_dir)
    if not project_dir or not feature:
        return 0, "认不出项目目录 / feature，看门狗没起"
    expected = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(expected):
        # **目录结构不是插件那套**（比如测试用的临时目录）→ 不起看门狗，
        # 免得留一堆短命进程。
        return 0, "feature 目录结构不对，看门狗没起"
    script = _watchdog_script()
    if not os.path.isfile(script):
        return 0, "看门狗脚本不存在：%s" % script
    # **用当前解释器** —— 插件只支持 Python 3，看门狗跟插件同源。
    exe, prefix = sys.executable, []

    argv = [exe] + list(prefix) + [
        script, "--feature", feature, "--name", name,
        "--ttl-minutes", str(ttl_minutes),
        "--hard-ttl-minutes", str(hard_ttl_minutes),
        "--interval", str(interval_seconds),
        "--project-dir", project_dir]
    log_path = _log_path(feature_dir, "%s.watchdog" % name)
    directory = os.path.dirname(log_path)
    if directory and not os.path.isdir(directory):
        try:
            os.makedirs(directory)
        except Exception:
            return 0, "看门狗日志目录建不出来，看门狗没起"
    if os.name == "nt":
        command_line, env = _watchdog_wmi_command(argv, log_path)
        pid, error = _wmi_create_process(
            command_line, project_dir, env, visible=False)
        if pid:
            return pid, "看门狗已起（pid %s，%d 分钟上限）" % (pid, int(ttl_minutes))
        if _current_process_in_job() is True:
            return 0, "看门狗没起来（WMI：%s；不能退回宿主 Job 内）" % error
    # **非 WMI 档：直接起 python.exe（不套 cmd）** ——
    # 套 cmd 的话 cmd 没有 console，它起的 python 会被系统新分配一个
    # console → 用户眼前多一个黑窗口（见 _watchdog_wmi_command 的说明）。
    #
    # **标准句柄一律丢给 DEVNULL**：DETACHED_PROCESS 下传下去的标准句柄
    # 实测会失效（日志 0 字节）；看门狗自己的提示与出错信息都由它
    # **写进日志文件**（UTF-8，见 ``--log``），不依赖 stdout/stderr。
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = windows_creation_flags(True)
    else:
        kwargs["preexec_fn"] = os.setsid
    last_error = error if os.name == "nt" else None
    flag_options = ((windows_creation_flags(True),
                     windows_creation_flags(False))
                    if os.name == "nt" else (None,))
    for flags in flag_options:
        if flags is not None:
            kwargs["creationflags"] = flags
        try:
            process = subprocess.Popen(argv + ["--log", log_path], **kwargs)
            return process.pid, "看门狗已起（pid %s，%d 分钟上限）" % (
                process.pid, int(ttl_minutes))
        except Exception as spawn_error:
            last_error = spawn_error
            continue
    return 0, "看门狗没起来：%s" % _text(last_error)


# ── 启动前端口预检 ─────────────────────────────────────────────────────

def _port_of(url):
    """URL 里的端口 → **纯数字字符串**；认不出来返回空串。"""
    _host, port = netcheck.split_url(url)
    if not port:
        return ""
    return str(port)


def _port_address(url):
    """URL 里的 ``host:port``；认不出来返回空串。"""
    host, port = netcheck.split_url(url)
    if not host or not port:
        return ""
    return u"%s:%s" % (host, port)


def precheck_port(feature_dir, name, wait_url, payload=None):
    """**启动前的端口预检** —— 端口已经被别人占着，就别再起一个。

    返回 ``""``（放行）或一条**失败说明**（挡下来了）。

    ## 为什么要有这一步

    以前端口被占的表现是「起进程 → 进程立刻退出 → 日志里 EADDRINUSE」，
    绕一圈才暴露。更糟的是：**用户自己在终端起的服务**能让
    ``--wait-url`` 直接报「就绪」—— 插件以为是自己起的，
    结果 Stop 时不会停它（不在登记里）。

    ## 口径

    - 端口**没人听** → 放行（照常起）；
    - **探不了**（地址认不出 / 探测出错）→ 放行 —— 预检只是
      「提前说清楚」，不能因为探不了就挡住正常启动；
    - 端口**有人听**，且登记里有**同名活跃服务**（running / unhealthy）→ 放行
      （幂等命中，交给原有的「已经在跑」路径）；
    - 端口**有人听**，但登记里没有同名服务 → **挡下来**，并说清
      「这个服务不是用插件脚本起的，插件停不了它」。
    """
    if not wait_url:
        return ""
    try:
        state = netcheck.probe(wait_url)
    except Exception as error:
        return (u"端口预检失败（%s）—— 无法确认 %s 是否被占用，先修复探测再启动。"
                % (error, _port_address(wait_url) or _text(wait_url)))
    if state != "in-use":
        return ""
    data = payload if isinstance(payload, dict) else load_registry(feature_dir)
    existing = find_service(data, name)
    if service_is_active(existing):
        # **同名服务在跑** —— 幂等命中，让原有的「已经在跑」路径接手。
        # （口径与启动幂等不同：这里问的是「端口是不是我们自己占的」，
        # 哪怕这条服务没就绪，端口也是我们自己的 —— 不能说成「不是插件起的」。）
        return ""
    address = _port_address(wait_url) or _text(wait_url)
    try:
        detail = netcheck.describe(wait_url)
    except Exception:
        detail = u""
    return (u"端口 %s 已经被占用%s，但 %s 里没有登记 —— "
            u"这个服务不是用 hooks/start_service.py 起的，插件停不了它"
            u"（Stop 只停登记过的）。"
            u"请先确认那是谁起的：是你自己起的就改用它、或先把它停掉；"
            u"要接管就用插件脚本重新起。"
            % (address,
               (u"（探测：%s）" % detail) if detail else u"",
               registry_path(feature_dir) or u"登记表"))


# ── 防重复重试 ─────────────────────────────────────────────────────────

def attempt_fingerprint(command):
    """启动命令的指纹 —— **同一条命令 = 同样的结果**。

    用来判断「agent 是不是在拿同一条命令反复重试」：
    指纹一样 → 上一轮的失败原因大概率一样 → 再试一遍也是白试。
    """
    text = _text(command).strip()
    try:
        import hashlib
        return hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
    except Exception:
        return text[:64]


def retry_refusal(existing, fingerprint, limit=MAX_START_ATTEMPTS):
    """这条命令已经试够次数了吗 —— 是就返回**拒绝理由**，不是就返回空串。

    口径：**同一条命令**（含同样的覆盖参数）连续失败 ``limit`` 次
    （默认 2）→ 第 3 次直接拒绝，并把上一次的失败原因带上。

    **换命令 / 换覆盖参数 → 指纹变了 → 不受影响** —— 那是有新信息的重试，
    必须允许。

    ## 「进程活着但访问不通」**一次就够**（不等两次）

    这种情况的根因几乎不是「再等一会儿就好了」，而是**地址/端口写错了**
    （实测：覆盖要 18091、``--wait-url`` 等的是别的端口 → 白等满
    600 秒；改对端口后同样的命令一次就起来）。再用同样的参数重试一遍
    = 再白等 600 秒 —— 所以这里**第一次超时后就拒绝**，并直接说清
    「多半是端口写错了，换 ``--wait-url`` 或换端口再来」。
    """
    if not existing or not fingerprint:
        return ""
    attempts = existing.get("attempts")
    if not isinstance(attempts, list):
        return ""
    same = [item for item in attempts
            if isinstance(item, dict)
            and item.get("fingerprint") == fingerprint]
    if not same:
        return ""
    last = same[-1]
    # **访问不通 → 一次就拒** —— 同参重试不会变好，只会让这一轮又白等一轮。
    if last.get("state") == "timeout":
        return (u"同一条启动命令上一次是「进程起来了，但等待的地址一直访问不通」"
                u"（%s）—— 再用同样的参数起一遍，结果不会变，"
                u"所以这次没有启动。%s请核对 --wait-url 的地址/端口"
                u"（对照 review/test-targets.json 里的 baseUrl），"
                u"或换端口、改覆盖参数后再来；确实没法起就如实记「未执行 + 原因」。"
                % (_text(last.get("reason") or "").strip(),
                   (u"（根因：%s）" % _text(last.get("rootCause")).strip())
                   if _text(last.get("rootCause") or "").strip() else u""))
    if len(same) < limit:
        return ""
    reason = _text(last.get("reason") or "").strip()
    root = _text(last.get("rootCause") or "").strip()
    parts = [u"同一条启动命令已经试了 %d 次都失败" % len(same)]
    if root:
        parts.append(u"（上一次的原因：%s）" % root)
    if reason:
        parts.append(u"（%s）" % reason)
    parts.append(u"—— 再跑一遍结果不会变，所以这次没有启动。")
    parts.append(u"请按上面的诊断换一种起法 / 换覆盖参数 / 先把根因修掉；")
    parts.append(u"确实没法起就如实记「未执行 + 原因」收工，别再重试。")
    return u"".join(parts)


def _spawn(command, cwd, log_path, require_console, title=None, token=None,
           preferred=None, env_extra=None):
    """起进程 —— **保持 4 个位置参数的调用形式**（老调用方与测试桩用）。"""
    if require_console:
        return spawn_service_process(command, cwd, log_path,
                                     os.name == "nt", require_console=True,
                                     title=title, token=token,
                                     preferred=preferred, env_extra=env_extra)
    return spawn_service_process(command, cwd, log_path, os.name == "nt",
                                 title=title, token=token,
                                 preferred=preferred, env_extra=env_extra)


def _split_secret_pairs(pairs):
    """覆盖里带 ``BEE_ENC_COMMON_`` 前缀的值 → **解密后单独拿出来**。

    返回 ``(普通覆盖, 加密覆盖[(key, 明文)], 错误说明)``。

    ## 为什么加密值要走环境变量而不是命令行

    配置里的密码在 ``application-dev.yml`` 里是加密的，而**本机 JDK1.8 缺
    SMCrypt 国密实现** → 应用自己解不开（``No such algorithm:
    SM4/ECB/NoPadding``）→ 服务起不来。插件能解，就替应用解。

    但解出来的明文**不能进命令行**（进程列表可见）、**不能进登记表**
    （落盘）—— 所以它以**环境变量**的形式进子进程
    （Spring Boot 的松散绑定认 ``SPRING_DATASOURCE_PASSWORD`` 这种写法）。
    """
    from . import beecrypt

    plain = []
    secrets = []
    for key, value in pairs:
        if beecrypt.is_encrypted(value):
            try:
                secrets.append((key, beecrypt.decrypt_value(value)))
            except beecrypt.DecryptError as error:
                return plain, secrets, (
                    u"覆盖 %s 的加密值解不开：%s"
                    % (key, error.describe()))
        else:
            plain.append((key, value))
    return plain, secrets, ""


def _recorded_overrides(pairs, secret_keys=()):
    """登记表里的覆盖列表 —— **密钥只留掩码**。

    明文不进 ``review/processes.json``（落盘 = 泄漏）。
    """
    from . import beecrypt

    out = []
    for key, value in pairs:
        if key in secret_keys:
            out.append(u"%s=%s" % (key, beecrypt.mask(value)))
        else:
            out.append(u"%s=%s" % (key, value))
    return out


def _stop_stale_service(record):
    """把「在跑但没就绪」的旧服务停掉 —— **端口空出来才能重启**。

    只停插件自己登记过的进程；停不掉就返回 ``False``，
    由后面的端口预检去挡（那时给出的提示更准）。
    """
    if not isinstance(record, dict):
        return False
    try:
        pid = int(record.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    if not pid:
        return False
    try:
        stopped = kill(pid, record.get("pgid"))
    except Exception:
        stopped = False
    deadline = time.time() + 10.0
    while time.time() < deadline and is_alive(pid):
        time.sleep(0.2)
    return bool(stopped) and not is_alive(pid)


def start(feature_dir, name, command, cwd=None, wait_url=None,
          wait_timeout=DEFAULT_WAIT_TIMEOUT,
          ttl_minutes=DEFAULT_TTL_MINUTES,
          hard_ttl_minutes=DEFAULT_HARD_TTL_MINUTES,
          overrides=None, require_console=False, on_progress=None,
          show_popup=False, env_extra=None):
    """起一个服务并登记。

    返回 ``(记录, 说明)``：

    - ``记录`` —— 登记表里那条（含 pid、命令、状态）；
    - ``说明`` —— 人话，给 agent 看（已存在 / 起好了 / 没起来 / 起来了但没就绪）。

    **幂等**：同名服务还活着就不重复起 —— 端口是有限的，
    起第二个必失败。

    ## ``overrides`` —— 启动时的配置覆盖

    ``[("server.port", "18091"), ...]``。**由插件翻译成对应启动方式的正确
    形态**（见 ``launch_overrides``）—— 因为 ``-Dkey=value`` 直接挂在
    ``mvn spring-boot:run`` 后面只是 **Maven 的 user property**，
    fork 出去的应用根本拿不到，覆盖**不生效**，应用照旧按 application.yml
    启动 → 端口对不上 → 看起来像「启动失败」。

    ## ``require_console`` —— 必须有用户看得见的 cmd 窗口

    起不到可见窗口就**起不来**（明说），不静默退到隐藏档。

    ## ``show_popup`` —— **起不来时**弹一个说明窗口

    **成功路径不弹** —— cmd 窗口已经在给用户实时日志，再加一个常驻弹窗
    纯属多一个窗口、多一个进程要管。

    **失败才弹**：那时 cmd 窗口多半压在后面没人看，而用户真正需要的是
    「**为什么没起来 + 该改什么**」。

    **默认关** —— 由 ``hooks/start_service.py`` 显式打开（免得单测和脚本
    调用时凭空弹窗）。

    **弹窗只是感知层** —— 它起不来、崩了、被用户关了，都不影响服务。

    ## ``on_progress`` —— 等待期间回报进度

    回调 ``on_progress(已等待秒数)``，**每 15 秒一次**。
    服务冷启动常常要好几分钟 —— 中间一点反馈都没有，用户会以为卡死了。

    ## 三个阶段（**等待期间不持锁**）

    1. **锁内**：查重 + 起进程 + 立刻写登记
       （起完就登记，别人不会把这条冲掉）；
    2. **锁外**：等 URL 就绪（可能要好几分钟，**不能占着锁**）；
    3. **锁内**：回写就绪状态 / 起看门狗。

    这样前后端并发启动时，后写的**不会覆盖先写的**。
    """
    name = _text(name).strip() or "service"
    command = _text(command).strip()
    # **显式 cwd 立即校验**：不存在 / 不是目录时不起进程、不探端口、不写登记。
    # ``None`` 保留旧 API 的“未指定”语义；空串是显式非法值，不能当成 None。
    if cwd is not None:
        cwd = _text(cwd).strip()
        if not cwd or not os.path.isdir(cwd):
            message = u"服务「%s」没有启动：cwd 不存在或不是目录：%s" % (
                name, cwd or u"（空值）")
            record = {
                "name": name, "pid": 0, "command": command, "cwd": cwd,
                "log": "", "startedAt": _now(), "status": "failed",
                "stoppedAt": _now(), "stopReason": u"cwd 无效",
                "error": message, "spawnMode": "", "spawnNotes": [],
                "consoleVisible": False, "overrides": [], "overrideNotes": [],
                "attemptFingerprint": "", "attempts": [], "port": _port_of(wait_url),
            }
            return record, message
        cwd = os.path.abspath(cwd)
    # **覆盖翻译** —— 「改一个变量」必须改到**应用**身上。
    # `-Dkey=value` 直接挂在 `mvn spring-boot:run` 后面只是 **Maven 的
    # user property**，fork 出去的应用拿不到 → 覆盖不生效 → 应用照旧按
    # application.yml 启动 → 端口对不上 → 看着像「启动失败」。
    override_notes = []
    pairs = launch_overrides.parse_pairs(overrides)
    if pairs and launch_overrides.port_of_pairs(pairs):
        # **建议在 spawn 前确定**：自定义容器的 --set 可能根本没进应用。
        # unknown 只提示、不拦截；具体建议同时写进登记与返回消息。
        capability = repoexplore.detect_port_capability(command, cwd or "")
        warning = repoexplore.port_override_warning(capability)
        if warning:
            override_notes.append(warning)
    # **加密的覆盖值 → 解密后走环境变量**（不进命令行、不进登记表）。
    all_pairs = list(pairs)
    pairs, secret_pairs, secret_error = _split_secret_pairs(pairs)
    secret_keys = set(key for key, _value in secret_pairs)
    child_env = dict(env_extra or {})
    if secret_error:
        record = {
            "name": name, "pid": 0, "command": command, "cwd": cwd or "",
            "log": "", "startedAt": _now(), "status": "failed",
            "stoppedAt": _now(), "stopReason": u"加密覆盖值解不开",
            "error": secret_error, "spawnMode": "", "spawnNotes": [],
            "consoleVisible": False,
            "overrides": _recorded_overrides(all_pairs, secret_keys),
            "overrideNotes": [secret_error],
            "attemptFingerprint": "", "attempts": [],
            "port": _port_of(wait_url),
        }
        return record, u"服务「%s」没有启动：%s" % (name, secret_error)
    for key, value in secret_pairs:
        env_name = launch_overrides.env_name(key)
        child_env[env_name] = value
        override_notes.append(
            u"覆盖 %s 是加密值 → **已解密并以环境变量 %s 注入**"
            u"（明文不进命令行、不进登记表；%s）"
            % (key, env_name, beecrypt.mask(value)))
    recorded_overrides = _recorded_overrides(all_pairs, secret_keys)
    if pairs and launch_overrides.port_of_pairs(pairs):
        warning = repoexplore.port_override_warning(capability)
        if warning:
            message = u"服务「%s」没有启动：%s" % (name, warning)
            record = {
                "name": name, "pid": 0, "command": command, "cwd": cwd or "",
                "log": "", "startedAt": _now(), "status": "failed",
                "stoppedAt": _now(), "stopReason": u"端口覆盖机制未确认",
                "error": message, "spawnMode": "", "spawnNotes": [],
                "consoleVisible": False,
                "overrides": recorded_overrides,
                "overrideNotes": override_notes + [warning],
                "attemptFingerprint": "", "attempts": [],
                "port": _port_of(wait_url),
            }
            return record, message
    if pairs:
        command, apply_notes = launch_overrides.apply(command, pairs)
        override_notes = override_notes + apply_notes
    # **本次尝试的指纹** —— 同一条命令（同覆盖）再跑一遍，结果不会变。
    fingerprint = attempt_fingerprint(command)
    # **当前这次尝试用的命令** —— error 206 自动重试时会换成非 fork 起法。
    attempt = {"command": command, "retried": False}
    # **这个项目的 Spring Boot 是几大版本** —— 决定 206 该怎么救：
    # 2.x 能用 fork=false 重试；3.x 那个参数已被移除，只能改用 java -jar。
    # **认不出（0）就照旧试**（2.x 的重试是有效的，宁可多试一轮）。
    spring_major = _spring_boot_major_version(cwd)
    # **fork=false 到底有没有用** —— 试过一轮还是 206，就说明这个项目
    # 不认那个参数（多半是 3.x），后面的提示就只给 java -jar 这一条路。
    fork_retried = False
    # **登记里要记的端口** —— 从 wait-url 认出来；认不出就是空串。
    port_text = _port_of(wait_url)
    # **覆盖里指定的端口** —— 用来判断「覆盖到底生效没有」。
    override_port = launch_overrides.port_of_pairs(pairs)
    # **服务窗口的标题** —— 用户在任务栏上要能认出「这是哪个服务」。
    console_title = _console_title(name)
    # **期望端口** —— 覆盖里指定的端口优先（那才是用户要的），
    # 没有覆盖就用 --wait-url 里的端口。
    expected_port = override_port or port_text
    # **覆盖要的端口和要等的地址对不上 → 直接说清楚，别白等一轮超时**。
    if override_port and port_text and override_port != port_text:
        message = (u"覆盖要的是端口 %s，但 --wait-url 等的是 %s —— 对不上。"
                   u"服务起来后插件会一直等 %s，等到超时也访问不通，"
                   u"看起来就像「启动失败」。请把 --wait-url 改成 "
                   u"http://localhost:%s/ 或把覆盖的端口改掉。"
                   % (override_port, port_text, port_text, override_port))
        record = {
            "name": name, "pid": 0, "command": command, "cwd": cwd or "",
            "log": "", "startedAt": _now(), "status": "failed",
            "stoppedAt": _now(), "stopReason": u"覆盖端口与等待地址不一致",
            "error": message, "spawnMode": "", "spawnNotes": [],
            "consoleVisible": False,
            "overrides": recorded_overrides,
            "overrideNotes": override_notes,
            "attemptFingerprint": fingerprint, "attempts": [],
            "port": port_text,
        }
        return record, u"服务「%s」没有启动：%s" % (name, message)

    def _clear_stale_runtime_config():
        """**起不来 → 把上一轮留下的运行时产物删掉**。

        旧产物描述的是一个**已经不在跑**的服务（端口、库都可能变了），
        留着会让下游拿过期事实继续跑 —— 打到没在听的端口、连到另一个库。
        删掉之后下游会回退读仓库配置，并明确知道「运行时没确认过」。
        """
        stale = os.path.join(feature_dir, runtimeconfig.EVIDENCE_FILE)
        try:
            if os.path.isfile(stale):
                os.remove(stale)
                return True
        except Exception:
            pass
        return False

    # ── 阶段一：锁内查重 + 起进程 + 立刻登记 ──────────────────────
    holder = {"record": None}

    def _start_and_register(payload):
        existing = find_service(payload, name)
        if service_is_usable(existing) and is_alive(existing.get("pid")):
            holder["record"] = existing
            holder["existing"] = True
            return False  # 不用写盘
        if service_is_active(existing) and is_alive(existing.get("pid")):
            # **在跑但没就绪** —— 超时（进程活着、地址访问不通）或半死
            # （端口在听但不应答）。这条服务留着没用：复用它 = 每一轮
            # pipeline 都拿它继续跑、每一轮都失败（一次超时 → 永久卡死）。
            # **允许重启** —— 先把旧进程停掉，让端口空出来。
            holder["stale"] = existing
            _stop_stale_service(existing)
        # **同一条命令已经试够次数 → 拒绝再试** —— 防「agent 拿到同一条
        # 失败信息后一直重试」的死循环。换命令 / 换覆盖参数 = 有新信息，
        # 指纹就不同，不受这个限制。
        refusal_source = existing
        if holder.get("stale"):
            # **「超时」那次不算「试够了」** —— 我们正要重启这条服务，
            # 同一套参数再等一轮是唯一能把它救活的办法（换参数当然也行，
            # 但那是调用方的事，不该由插件替它决定）。
            refusal_source = dict(existing)
            refusal_source["attempts"] = [
                item for item in (existing.get("attempts") or [])
                if not (isinstance(item, dict) and item.get("state") == "timeout")]
        refusal = retry_refusal(refusal_source, fingerprint)
        if refusal:
            holder["record"] = existing or {}
            holder["refused"] = refusal
            return False
        # **端口预检** —— 起进程**之前**先看端口有没有人听：
        # 有人听而且登记里没有同名服务 → 这个服务不是插件起的，
        # 插件停不了它（Stop 只停登记过的）→ 别起第二个，直接说清楚。
        blocked = precheck_port(feature_dir, name, wait_url, payload)
        if blocked:
            log_path = _log_path(feature_dir, name)
            blocked_record = {
                "name": name,
                "pid": 0,
                "command": attempt["command"],
                "cwd": cwd or "",
                "log": os.path.relpath(log_path, feature_dir) if log_path else "",
                "startedAt": _now(),
                "status": "failed",
                "stoppedAt": _now(),
                "stopReason": u"启动前端口预检没通过（端口已被占用）",
                "error": blocked,
                "spawnMode": "",
                "spawnNotes": [],
                "consoleVisible": False,
                "overrides": recorded_overrides,
                "overrideNotes": override_notes,
                "attemptFingerprint": fingerprint,
                "attempts": list((existing or {}).get("attempts") or []),
                "port": port_text,
                "waitUrl": wait_url or "",
            }
            holder["record"] = blocked_record
            holder["blocked"] = blocked
            items = [item for item in services_of(payload)
                     if item.get("name") != name]
            items.append(blocked_record)
            payload["services"] = items
            return True
        log_path = _log_path(feature_dir, name)
        # **成功路径不弹窗** —— cmd 窗口已经在给用户实时日志了，再加一个
        # 常驻弹窗纯属多一个窗口、多一个进程要管。
        # **失败时才弹** —— 那时 cmd 窗口多半压在后面没人看，而用户真正
        # 需要的是「为什么没起来 + 该改什么」。
        # **这一轮的标识** —— 批处理 / 命令文件 / 退出标记 / pid 文件
        # 全按轮次分开，上一轮残留的进程碰不到这一轮（见 _round_token）。
        token = _round_token()
        # **这台机器上哪种起法成功过 → 先试它**（项目级缓存）。
        preferred_plan = preferred_spawn_plan(feature_dir)
        pid, spawn_mode, spawn_notes = _spawn(
            attempt["command"], cwd, log_path, require_console, console_title,
            token=token, preferred=preferred_plan, env_extra=child_env)
        # **记一笔哪种起法行** —— 下次直接用它，省掉一轮轮试错。
        if spawn_mode and (spawn_mode in [item[0] for item in WINDOWS_SPAWN_PLANS]
                           or spawn_mode == WMI_OUTSIDE_JOB_PLAN):
            remember_spawn_plan(feature_dir, spawn_mode, ok=bool(pid))
        if attempt["retried"]:
            spawn_notes = list(spawn_notes) + [
                u"Windows classpath 超长（error 206），已自动加 "
                u"-Dspring-boot.run.fork=false 重试"]
        elif spring_major >= 3 and _is_maven_spring_boot_run(attempt["command"]):
            # **3.x 不做 fork=false 重试** —— 该属性在 Spring Boot 3.0 已被
            # 移除（参数被忽略），重试必然还是 206。**把原因写进登记表** ——
            # agent 看到「为什么没自动重试」才不会反复试同一条死路。
            # **只说「为什么」，不给解法** —— 解法由失败消息里的 hint 给
            # （那里带具体可抄的命令），两处都写会变成同一段话出现两次。
            spawn_notes = list(spawn_notes) + [
                u"Windows classpath 超长（error 206）：Spring Boot %d.x 已移除 "
                u"spring-boot:run 的 fork 属性，-Dspring-boot.run.fork=false "
                u"无效 → 未自动重试" % spring_major]
        error = "" if pid else ("；".join(spawn_notes) or "起不来")
        record = {
            "name": name,
            "pid": pid,
            "pipelineRunId": os.environ.get("AUTOBIZ_EXECUTION_OWNER") or "",
            "command": attempt["command"],
            "cwd": cwd or "",
            "log": os.path.relpath(log_path, feature_dir) if log_path else "",
            # **这一轮的 token** —— 停服务时按它找这一轮的 pid 文件
            # （每轮的辅助文件各用各的，见 _round_token）。
            "token": token,
            "startedAt": _now(),
            # **最近一次有人用它** —— TTL 按**闲置**算，不按存活时长算
            # （测试节点跑 3 小时、服务在第 60 分钟被收掉的坑就是这么来的）。
            "lastUsedAt": _now(),
            "status": "running" if pid else "failed",
            "stoppedAt": "",
            "stopReason": "",
            "error": error,
            # **用了哪种起法 + 试过什么** —— 排查「服务没起来」时先看这两行。
            "spawnMode": spawn_mode,
            "spawnNotes": spawn_notes,
            # **用户有没有看得见的 cmd 窗口** —— 隐藏档是静默降级的老大难，
            # 必须显式记下来（报告与对外消息都要用）。
            "consoleVisible": plan_is_visible(spawn_mode),
            # **窗口标题** —— 一创建就写上（不必等探活走完）。
            # 少了它，登记里会出现 ``windowTitle: None``，看的人会以为
            # 「标题机制坏了」，其实只是没走完探活流程。
            "windowTitle": console_title,
            "windowFocused": False,
            # **这次要的覆盖**（原始的 key=value）与**翻译成了什么** ——
            # 「改了没生效」时先看这两项。
            "overrides": recorded_overrides,
            "overrideNotes": override_notes,
            # **本次尝试的指纹 + 历史尝试** —— 防重复重试。
            "attemptFingerprint": fingerprint,
            "attempts": list((existing or {}).get("attempts") or []),
            # **这次等的端口** —— 认不出地址就是空串。
            "port": port_text,
            # **弹窗** —— 弹窗进程 id 与状态（用户看得见「正在启动」）。
            "popupPid": holder.get("popupPid") or 0,
            "popupVisible": bool(holder.get("popupPid")),
            "popupNote": holder.get("popupNote") or "",
        }
        if not pid:
            # **记一次失败尝试** —— 同一条命令失败够次数就不再重试。
            record["attempts"] = list(record.get("attempts") or []) + [{
                "at": _now(),
                "fingerprint": fingerprint,
                "state": "spawn-failed",
                "reason": _text(spawn_notes[0] if spawn_notes
                                else u"起不来")[:200],
                "rootCause": root_cause(log_path),
            }]
        holder["record"] = record
        items = [item for item in services_of(payload) if item.get("name") != name]
        items.append(record)
        payload["services"] = items
        return True

    _payload, lock_acquired = update_registry(
        feature_dir, _start_and_register, require_lock=True)
    record = holder["record"] or {}
    if holder.get("existing"):
        record = dict(record)
        if not record.get("port"):
            record["port"] = port_text
        return record, (u"服务「%s」已经在跑（pid %s），没重复起。%s"
                        % (name, record.get("pid"),
                           (u"当前状态为 unhealthy（进程仍在但服务不可用）；"
                            u"确认不再需要后可先 stop_services.py --name %s --force。"
                            % name) if record.get("status") == "unhealthy" else u""))
    if holder.get("refused"):
        # **同一条命令试够次数 → 不再起** —— 明确告诉 agent「别再重试」。
        record = dict(record)
        record["status"] = "failed"
        return record, u"服务「%s」没有再启动：%s" % (name, holder["refused"])
    if holder.get("blocked"):
        # **端口预检没通过 —— 压根没起进程**，把原因原样带给 agent。
        _clear_stale_runtime_config()
        service_report.write_service_log(feature_dir, load_registry(feature_dir))
        return record, u"服务「%s」没起来：%s" % (name, holder["blocked"])

    pid = record.get("pid") or 0
    error = record.get("error") or ""
    full_log_path = _log_path(feature_dir, name)

    def _retry_long_classpath():
        """Windows error 206 → 换非 fork 起法**再试一次**（只试一次，不循环）。

        **Spring Boot 3.x 直接不重试** —— ``-Dspring-boot.run.fork=false``
        在 3.0 已被移除（属性不存在 → 参数被忽略），重试必然还是 206：
        白白多起一轮服务，还让 agent 以为「加个参数就能解决」。
        这种情况直接把「改用 java -jar」写进失败提示里（见
        ``_classpath_hint``）—— 那才是 3.x 的真解法。
        """
        nonlocal fork_retried
        if attempt["retried"]:
            return False
        if not _classpath_too_long(full_log_path):
            return False
        # **命令里本来就有 fork 参数** → 用户已经试过这条路还超长，
        # 说明这个项目不认它（多半是 3.x）→ 后面只给 java -jar。
        if _has_maven_fork_option(attempt["command"]):
            fork_retried = True
            return False
        retry_command, retry_notes = _windows_fork_retry_command(
            attempt["command"], spring_major, pairs)
        if not retry_command:
            # **3.x → 不重试**（fork=false 在 3.0 已被移除，加了也被忽略）。
            return False
        for item in retry_notes:
            override_notes.append(item)
        if pairs:
            override_notes.append(
                u"error 206 fork=false 重试：覆盖已同步到 "
                u"spring-boot.run.arguments（应用参数，优先级高于 YAML）：%s"
                % u"、".join("%s=%s" % pair for pair in pairs))
        attempt["retried"] = True
        attempt["command"] = retry_command
        fork_retried = True
        return True

    def _hint():
        """206 的自救提示 —— 版本与「fork=false 有没有用」都算进去。"""
        return _classpath_hint(full_log_path, cwd, spring_major, fork_retried)

    # **起法自检就失败**（mvn 几秒内报 206 退出）也要能重试，
    # 不能只覆盖「等 URL 期间才发现死了」那条路。
    if not pid and _retry_long_classpath():
        _payload, lock_acquired = update_registry(
            feature_dir, _start_and_register, require_lock=True)
        record = holder["record"] or record
        pid = record.get("pid") or 0
        error = record.get("error") or ""
    if not pid:
        # **压根没起来也要留记录** —— 「起不来」本身就是最该被看见的事
        # （试过哪几种起法、每次为什么不行，都在里面）。
        _clear_stale_runtime_config()
        service_report.write_service_log(feature_dir, load_registry(feature_dir))
        extra = []
        if override_notes:
            extra.extend(override_notes)
        if require_console:
            extra.append(u"（要求有可见 cmd 窗口，隐藏档已跳过）")
        extra_text = (u"　" + u"　".join(extra)) if extra else u""
        # **起不来 → 弹窗说清「为什么 + 该改什么」** —— 成功路径不弹。
        if show_popup:
            popup_pid, popup_note = _popup_fail(
                full_log_path, name, attempt["command"], pairs,
                wait_url or "", console_title,
                reason=error or u"未知原因",
                hint=_hint().strip(u"（）")
                     or u"看 review/logs/service-%s.log 的日志末尾" % name)
            record["popupPid"] = popup_pid
            record["popupVisible"] = bool(popup_pid)
            record["popupNote"] = popup_note
        return record, "服务「%s」没起来：%s%s%s" % (
            name, error or "未知原因", _hint(),
            extra_text)

    # ── 阶段二：锁外等就绪（并盯着进程活不活） ─────────────────────
    wait_state = ""
    waited = 0.0
    # **把窗口带到前台** —— 窗口开着但压在 IDE / 终端后面时，用户根本
    # 不知道「服务已经起了」。这里尽力置前（Windows 有前台锁，
    # 失败也不影响服务本身 —— 拿不到就明说，不假装成功）。
    window_focused = False
    window_title = console_title
    if pid and plan_is_visible(record.get("spawnMode")):
        window_focused, found_title = focus_service_window(console_title)
        if found_title:
            window_title = found_title
    if wait_url:
        # **只在真要进度回报时才传 on_tick** —— 老调用方（测试桩）替换的
        # wait_for_url 可能没有这个参数，别把它们弄挂。
        wait_kwargs = {"pid": pid, "log_path": full_log_path}
        # **这一轮专属的退出标记** —— 上一轮残留的 cmd 写的标记
        # 不会被当成本轮「服务已退出」（见 _round_token）。
        wait_kwargs["exit_path"] = _exit_marker_path(
            full_log_path, record.get("token"))
        # **等待期间也刷心跳** —— 服务正在被人「等着」，不是没人管。
        # 只在本来就要回报进度时顺带刷（老调用方 / 测试替身可能不认
        # ``on_tick`` 这个参数，不能无条件塞给它）。
        original_tick = on_progress

        def _tick(seconds, _orig=original_tick):
            try:
                touch(feature_dir, name, u"起服务等待中（第 %.0f 秒）" % seconds)
            except Exception:
                pass
            if _orig is not None:
                try:
                    _orig(seconds)
                except Exception:
                    pass

        if on_progress is not None:
            wait_kwargs["on_tick"] = _tick
        wait_state, waited = _wait_for_url_compat(
            wait_url, wait_timeout, wait_kwargs)
        if wait_state == "dead" and _retry_long_classpath():
            # **旧壳还在走 20 秒倒计时** —— 先杀整棵树，别留两个窗口。
            try:
                kill(pid, None)
            except Exception:
                pass
            _payload, lock_acquired = update_registry(
                feature_dir, _start_and_register)
            record = holder["record"] or record
            pid = record.get("pid") or 0
            if pid:
                # **重试后 pid 变了** —— 等待参数要跟着换新 pid，
                # 否则会盯着已经死掉的旧壳等。
                wait_kwargs["pid"] = pid
                # **重试是新一轮** —— 退出标记也换新的。
                wait_kwargs["exit_path"] = _exit_marker_path(
                    full_log_path, record.get("token"))
                wait_state, waited = _wait_for_url_compat(
                    wait_url, wait_timeout, wait_kwargs)
            else:
                wait_state, waited = "dead", 0.0

    # ── 阶段二之补：就绪 ≠ 可用 ─────────────────────────────────────
    #
    # **`--wait-url` 只证明「端口有 HTTP 应答」** —— 那不等于服务可用。
    # 本次实测：后端起来约 5 分钟后彻底挂死（端口仍 LISTENING、
    # 连接堆到 21 条 ESTABLISHED、所有请求超时、日志不再输出）。
    # 判「ready」就往下走，等于在废服务上跑一整轮。
    #
    # 所以**判完 ready 再探几次**：只要出现「连上了但不应答」，
    # 就明确说「服务是半死的」，别让 agent 以为是自己的测试问题。
    health_state = ""
    health_detail = ""
    if wait_state == "ready" and wait_url:
        try:
            health = verify_service_stable(wait_url, attempts=3,
                                           gap_seconds=2.0, timeout=8.0)
        except Exception:
            health = None
        if health:
            health_state = health.get("state") or ""
            health_detail = health.get("detail") or ""
            if not health.get("ok"):
                # **半死** —— 就绪判定降级，别当成 ready 往下走。
                wait_state = "unstable"
                record["healthState"] = health_state
                record["healthDetail"] = health_detail
                record["healthProbes"] = health.get("probes") or []

    # **症状口径** —— 「端口在监听但请求全部超时」与「端口没人听」是两种病，
    # 对外文案不能一律说成超时，否则 agent 会去查错方向。
    if health_state == PROBE_REFUSED:
        symptom_text = u"端口没人听（服务可能已退出或崩溃）"
    elif health_state == PROBE_ERROR:
        symptom_text = u"探活出错，服务没应答"
    else:
        symptom_text = u"端口在监听、请求全部超时"

    # ── 阶段三：锁内回写状态 + 起看门狗 ──────────────────────────
    watchdog_pid = 0
    watchdog_message = ""
    # **崩溃/超时的原因就在日志里** —— 回写与对外消息都带上日志尾巴，
    # agent 不用再多跑一趟就知道该换端口还是杀残留进程。

    def _write_back(payload):
        target = find_service(payload, name)
        if target is None:
            target = dict(record)
            items = services_of(payload)
            items.append(target)
            payload["services"] = items
        target["waitUrl"] = wait_url or target.get("waitUrl", "")
        target["waitState"] = wait_state
        target["waitedSeconds"] = round(waited, 1)
        # **窗口**：标题写清是什么服务、有没有成功置前。
        target["windowTitle"] = window_title
        target["windowFocused"] = window_focused
        # **端口跟着登记一起走** —— 认不出地址就是空串，别写旧值糊弄。
        target["port"] = port_text or target.get("port", "")
        if health_state:
            target["healthState"] = health_state
            target["healthDetail"] = health_detail
        if wait_state == "ready":
            target["ready"] = True
            target["readyNote"] = ""
            # **成功一次 → 清掉历史失败尝试** —— 下次再起是新的一轮。
            target["attempts"] = []
        elif wait_state == "unstable":
            # **「起来了」但「不可用」** —— 端口在听、请求全部超时，
            # **或者起来之后又退了**（端口没人听）。
            # **不能当成 ready** —— 在这种服务上跑测试全是超时，
            # 看起来像测试的问题，其实服务已经废了。
            target["ready"] = False
            target["status"] = "unhealthy"
            if health_state == PROBE_REFUSED:
                headline = (u"**服务起来后又没人应答了** —— %s\n"
                            u"  端口没人听（服务可能已退出/崩了）。\n"
                            u"  **别在这种服务上继续跑测试** —— 先看日志确认"
                            u"退出原因再重启。日志：%s")
            else:
                headline = (u"**服务起来了但不可用** —— %s\n"
                            u"  端口在监听，请求却全部超时；常见根因是鉴权/外部依赖"
                            u"调用没有短超时兜底，线程池被占满。\n"
                            u"  **别在这种服务上继续跑测试** —— 先重启（换端口或修依赖"
                            u"超时），确认能应答再继续。日志：%s")
            target["readyNote"] = headline % (
                health_detail or u"探活发现服务不应答",
                target.get("log") or u"")
            target["attempts"] = list(target.get("attempts") or []) + [{
                "at": _now(),
                "fingerprint": fingerprint,
                "state": "unstable",
                "reason": health_detail or u"服务起来了但不工作",
                "rootCause": root_cause(full_log_path),
            }]
        elif wait_state == "dead":
            # **进程自己退出了** —— 绝不能再留一条「running」的假登记。
            target["ready"] = False
            target["status"] = "failed"
            target["stoppedAt"] = _now()
            target["stopReason"] = u"启动失败：进程自己退出了（没等多久就死了）"
            target["readyNote"] = (u"进程起来了，但只活了 %.0f 秒就自己退出了 —— %s%s"
                                   % (waited, _log_tail_note(full_log_path),
                                      _hint()))
            # **记一次失败尝试** —— 同一条命令再试就是白试，要拦住。
            target["attempts"] = list(target.get("attempts") or []) + [{
                "at": _now(),
                "fingerprint": fingerprint,
                "state": "dead",
                "reason": u"进程起来后只活了 %.0f 秒就退出" % waited,
                "rootCause": root_cause(full_log_path),
            }]
        else:
            # **没等地址（没给 --wait-url）** —— 不写「访问不通」，
            # 那句话在没有等待的时候是假的。
            if wait_state:
                target["ready"] = False
                # **超时 → 标成 unhealthy** —— 进程还活着、但地址访问不通。
                # 以前这里不动 ``status``（还是 running），于是下一轮
                # ``services.start`` 的幂等分支会直接复用这条坏服务，
                # **每一轮 pipeline 都在同一条坏服务上失败**（一次超时 → 永久卡死）。
                target["status"] = "unhealthy"
                target["readyNote"] = ("进程还活着，但等了 %.0f 秒 %s 还是访问不通 —— "
                                        "多半是端口/地址写错了（看日志 %s）。%s" % (
                                            waited, wait_url, target.get("log"),
                                            _port_mismatch_note(
                                                pid, expected_port,
                                                full_log_path)))
                # **超时也是一次失败尝试** —— 同样的命令再等一遍也是白等。
                target["attempts"] = list(target.get("attempts") or []) + [{
                    "at": _now(),
                    "fingerprint": fingerprint,
                    "state": "timeout",
                    "reason": u"等了 %.0f 秒 %s 还是访问不通" % (waited, wait_url),
                    "rootCause": root_cause(full_log_path),
                }]
            else:
                # **没给 --wait-url，但进程活着** —— 记「已启动（未验证就绪）」。
                #
                # **不能写成 ready=False** —— 那样下游门禁
                # （``probe._runtime_service_problem``）会把**正在跑的服务**
                # 判成「service-not-ready」并拦下探针，白白阻断测试。
                # 这里如实记「进程在跑，但没验过就绪」——
                # 真实可用性由探针自己探，不靠这一格。
                target["ready"] = True
                target["readyNote"] = (
                    u"进程起来了（pid %s），但没给 --wait-url —— "
                    u"**没验证过就绪**（没探过地址）。"
                    u"要确认可用性，给 start_service.py 带上 --wait-url 再起一次。"
                    % pid)
        if watchdog_pid:
            target["watchdogPid"] = watchdog_pid
            target["watchdogTtlMinutes"] = ttl_minutes
            target["watchdogHardTtlMinutes"] = hard_ttl_minutes
        return True

    if wait_state != "dead":
        # **起看门狗** —— hook 没跑到的那些情况（用户打断、会话结束），
        # 由它到点把服务停掉。服务被正常停了，它自己会退出。
        watchdog_pid, watchdog_message = start_watchdog(
            feature_dir, name, ttl_minutes,
            hard_ttl_minutes=hard_ttl_minutes)

    update_registry(feature_dir, _write_back)

    def _write_runtime_config():
        """把「**服务实际用的那份配置**」落成产物 —— 下游一律以它为准。

        **什么时候写**：

        - 服务**真的起来了**（``wait_state == "ready"``）—— 没起来就没有
          「生效配置」可言，写了也是猜的；
        - **后端 Java 服务**（按启动方式判，不靠名字）—— 前端 dev server
          的端口写进去，下游会拿它当后端端口比对，报一堆假冲突；
        - **不是版本回归测试实例** ——版本回归测试本来就要起两个实例、两个端口，那是设计
          使然，不是「配置没对上」。

        **起失败时反而要把旧产物删掉** —— 上一轮留下的产物描述的是一个
        **已经不在跑**的服务（端口、库都可能变了），留着会让下游拿过期事实
        继续跑（打到没在听的端口 / 连到另一个库）。

        写失败**不许影响服务本身** —— 服务已经起来了，产物只是给下游看的
        事实；写不出来就说明一句，别把「服务就绪」变成「启动失败」。
        """
        if runtimeconfig.is_ab_service(name):
            return u""
        if not runtimeconfig.is_backend_service(attempt["command"]):
            return u""
        if wait_state != "ready":
            # **过期产物比没有产物更糟** —— 删掉，让下游回退到仓库配置
            # 并明确知道「运行时没确认过」。
            stale = os.path.join(feature_dir, runtimeconfig.EVIDENCE_FILE)
            try:
                if os.path.isfile(stale):
                    os.remove(stale)
            except Exception:
                pass
            return u""
        try:
            payload = runtimeconfig.build_payload(
                repo_root=cwd or u"",
                command=attempt["command"],
                # **加密覆盖也算运行时事实** —— 它们是以环境变量注入的，
                # 优先级同样高于配置文件。**明文不会进产物**
                # （产物只留 host / port / database）。
                overrides=list(pairs) + list(secret_pairs),
                port=port_text or override_port,
                service=name)
            path = runtimeconfig.write_runtime_config(feature_dir, payload)
        except Exception as error:
            return u"（运行时生效配置没写成：%s）" % error
        return u"运行时生效配置已记到 %s（profile %s，端口 %s —— 造数与端口以它为准）" % (
            path,
            u"、".join(runtimeconfig.profile_of(payload)) or u"未声明",
            runtimeconfig.port_of(payload) or u"未声明")

    runtime_note = _write_runtime_config()
    if runtime_note:
        override_notes.append(runtime_note)
    # **服务托管情况另写一份 Markdown**（不混进报告页）——
    # 起了哪些服务、用的哪种起法、等没等到就绪，都记在那里。
    service_report.write_service_log(feature_dir, load_registry(feature_dir))
    record = dict(record)
    record.update({
        "waitUrl": wait_url or "",
        "waitState": wait_state,
        "waitedSeconds": round(waited, 1),
        # **没给 --wait-url 时也算「已启动」** —— 进程活着就是起来了，
        # 只是没验过就绪。写成 False 会让下游把在跑的服务判成「未就绪」。
        "ready": (wait_state == "ready") or (not wait_state and bool(pid)),
        "port": port_text or record.get("port", ""),
        "watchdogPid": watchdog_pid,
        "watchdogNote": watchdog_message,
    })
    if wait_state == "ready":
        record["readyNote"] = ""
    elif wait_state == "unstable":
        record["status"] = "unhealthy"
        record["readyNote"] = (
            u"**服务起来了但不可用** —— %s\n"
            u"  %s；在这种服务上跑测试只会得到一堆超时/连接错误，"
            u"看起来像测试的问题，其实服务已经半死。\n"
            u"  先重启服务（或修掉外部依赖的缺超时问题），确认能应答再继续。%s"
            % (health_detail or u"探活发现「连上了但不应答」",
               symptom_text, _log_tail_note(full_log_path)))
    elif wait_state == "dead":
        record["status"] = "failed"
        record["readyNote"] = (u"进程起来了，但只活了 %.0f 秒就自己退出了 —— %s%s"
                               % (waited, _log_tail_note(full_log_path),
                                  _hint()))
    else:
        # **没等地址** → 不写「访问不通」（没等待的时候那句话是假的）。
        if wait_state:
            # **超时 → 标成 unhealthy**（与登记表里的口径一致）——
            # 进程还活着但地址访问不通，不该再被当成「running 的好服务」。
            record["status"] = "unhealthy"
            record["readyNote"] = ("进程还活着，但等了 %.0f 秒 %s 还是访问不通 —— "
                                   "多半是端口/地址写错了（看日志 %s）。%s" % (
                                       waited, wait_url, record.get("log"),
                                       _port_mismatch_note(pid, expected_port,
                                                           full_log_path)))

    note = "" if lock_acquired else "（登记表锁没抢到，可能和并发启动互相覆盖）"
    # **失败才弹窗** —— 成功路径安静（cmd 窗口已经在给实时日志）。
    #
    # **没给 --wait-url 时，进程活着就算「已启动」，不判失败** ——
    # 那种情况下根本没进等待分支，``wait_state`` 是空串，
    # 旧逻辑会把「空串」当成「失败」→ 服务明明在跑，却弹出「启动失败」。
    # 判定依据应该是「进程还在不在」，不是「有没有等到就绪」。
    if show_popup and wait_state != "ready" and not (
            not wait_state and wait_url == ""):
        if wait_state == "dead":
            reason = (u"进程起来后只活了 %.0f 秒就自己退出了。%s"
                      % (waited, _log_tail_note(full_log_path)))
            hint = (u"看 review/logs/service-%s.log 的日志末尾找崩溃原因；"
                    u"别用同一条命令再试一遍（换个端口 / 换覆盖参数）"
                    % name)
        elif wait_state == "unstable":
            reason = (u"服务起来了但**不应答** —— %s。" % (health_detail or u""))
            hint = (u"%s。\n"
                    u"先重启服务再继续；别在废服务上跑测试。\n"
                    u"看 review/logs/service-%s.log 的日志末尾"
                    % (symptom_text, name))
        elif wait_state:
            reason = (u"等了 %.0f 秒，%s 还是访问不通。%s"
                      % (waited, wait_url, _port_mismatch_note(
                          pid, expected_port, full_log_path)))
            hint = (u"多半是端口写错了 —— 核对 review/test-targets.json 里的 baseUrl；"
                    u"服务还活着，别急着重起")
        else:
            reason = u"服务没能起来。"
            hint = u"看 review/logs/service-%s.log 的日志末尾" % name
        popup_pid, popup_note = _popup_fail(
            full_log_path, name, attempt["command"], pairs,
            wait_url or "", console_title, reason=reason, hint=hint)
        record["popupPid"] = popup_pid
        record["popupVisible"] = bool(popup_pid)
        record["popupNote"] = popup_note
    # **窗口与覆盖都要说清楚** —— 用户要看得见窗口，agent 要知道覆盖怎么传的。
    extras = []
    if record.get("popupVisible"):
        extras.append(u"已弹出「%s 启动失败」提示窗（写明了根因与该改什么）"
                      % name)
    if not record.get("consoleVisible"):
        extras.append(u"⚠ 没有可见的 cmd 窗口（起法：%s）—— 日志只在文件里，"
                      u"用户看不到前台输出" % (record.get("spawnMode") or u"未知"))
    elif window_title:
        extras.append(u"服务窗口标题「%s」%s" % (
            window_title,
            u"（已带到前台）" if window_focused
            else u"（**没能自动置前** —— 可能被系统前台锁挡住了；"
                 u"**服务在跑**，日志在 %s，窗口在任务栏里）"
                 % os.path.join("review", "logs", "service-%s.log" % name)))
    for item in override_notes:
        extras.append(item)
    extra_text = (u"　" + u"　".join(extras)) if extras else u""
    if wait_state == "ready":
        return record, u"服务「%s」已就绪（pid %s，%s 可访问）。%s%s" % (
            name, pid, wait_url, note, extra_text)
    if wait_state == "unstable":
        return record, (u"服务「%s」**起来了但不可用**（pid %s）—— %s%s%s"
                        u"　**别在这种服务上继续跑测试**：%s，"
                        u"跑出来只会是一堆超时/连接错误。"
                        u"先重启服务（或修掉外部依赖缺超时的问题）再继续。"
                        % (name, pid, health_detail or u"探活发现不应答",
                           _log_tail_note(full_log_path), extra_text,
                           symptom_text))
    if wait_state == "dead":
        return record, (u"服务「%s」启动失败：进程起来后只活了 %.0f 秒就自己退出 —— %s%s%s%s"
                        % (name, waited, _log_tail_note(full_log_path),
                           _hint(), note, extra_text))
    if wait_url:
        return record, (u"服务「%s」进程起来了（pid %s），但 %s 等了 %.0f 秒还没访问通 —— %s%s%s%s"
                        % (name, pid, wait_url, waited,
                           _log_tail_note(full_log_path), note, extra_text,
                           _port_mismatch_note(pid, expected_port,
                                               full_log_path)))
    return record, "服务「%s」已启动（pid %s），日志在 %s。%s%s" % (
        name, pid, record.get("log"), note, extra_text)


# ── 停止 ───────────────────────────────────────────────────────────────

def _kill_tree_windows(pid):
    """Windows：``taskkill /T /F`` 杀整棵进程树。"""
    try:
        process = subprocess.Popen(
            [_TASKKILL, "/PID", str(int(pid)), "/T", "/F"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _out, _err = process.communicate()
        return process.returncode == 0
    except Exception:
        return False


def _kill_group_posix(pid, pgid):
    """POSIX：先 SIGTERM 整组，等一会儿再 SIGKILL。"""
    target = pgid or pid
    try:
        os.killpg(int(target), signal.SIGTERM)
    except Exception:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except Exception:
            return False
    deadline = time.time() + TERM_GRACE_SECONDS
    while time.time() < deadline:
        if not is_alive(pid):
            return True
        time.sleep(0.2)
    try:
        os.killpg(int(target), signal.SIGKILL)
    except Exception:
        try:
            os.kill(int(pid), signal.SIGKILL)
        except Exception:
            pass
    return True


def kill(pid, pgid=None):
    """停一个进程（连它的子进程）。返回是否成功。"""
    try:
        pid = int(pid)
    except Exception:
        return False
    if not is_alive(pid):
        return True
    if os.name == "nt":
        ok = _kill_tree_windows(pid)
        if not ok:
            # taskkill 失败再试一次直接杀（父进程已经退出、只剩孤儿的情况）
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
        return ok
    return _kill_group_posix(pid, pgid)


def age_minutes(item, now=None):
    """这个服务已经活了多久（分钟）—— 读不出来就返回 ``None``。"""
    started = item.get("startedAt") or ""
    if not started:
        return None
    try:
        stamp = time.mktime(time.strptime(started, "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return None
    base = now if now is not None else time.time()
    return (base - stamp) / 60.0


def idle_minutes(item, now=None):
    """**闲置多久没人管**（分钟）—— TTL 的真正口径。

    从 ``lastUsedAt``（最近一次有人用它）起算；没有这个字段就退回
    ``startedAt``（= 从起来算起）。

    **为什么不用绝对存活时长**：测试节点可能跑好几小时，服务整场都在被用
    —— 按「活了多久」算，它会在中途被当成「没人管」而被收掉（实测踩过）。
    """
    base = now if now is not None else time.time()
    for key in ("lastUsedAt", "startedAt"):
        stamp_text = item.get(key) or ""
        if not stamp_text:
            continue
        try:
            stamp = time.mktime(time.strptime(stamp_text, "%Y-%m-%dT%H:%M:%S"))
        except Exception:
            continue
        return (base - stamp) / 60.0
    return None


def touch(feature_dir, name=None, note=""):
    """**心跳** —— 刷新活跃服务（running / unhealthy）的「最近一次使用时间」。

    谁在用服务，谁就调它：跑测试命令、探活、端到端步骤、起服务等待期间。
    刷新了 ``lastUsedAt`` → 闲置时长归零 → 看门狗不会把它当成「没人管」。

    ``name`` 为空 = 全部活跃服务都刷。返回被刷过的服务名列表。
    """
    holder = {"touched": []}

    def _mutator(payload):
        for item in services_of(payload):
            if name and item.get("name") != name:
                continue
            if item.get("status") not in ACTIVE_SERVICE_STATUSES:
                continue
            item["lastUsedAt"] = _now()
            if note:
                item["lastUsedNote"] = _text(note)[:120]
            holder["touched"].append(item.get("name"))
        return bool(holder["touched"])

    update_registry(feature_dir, _mutator)
    return holder["touched"]


def _test_stage_nodes(board):
    """看板里属于 Test 阶段的节点（兼容旧的单节点 dev.test）。"""
    try:
        from . import testselection
        known = set(testselection.node_ids()) | {"dev.test"}
    except Exception:
        known = {"dev.test"}
    nodes = board.get("nodes") if isinstance(board, dict) else None
    result = []
    for index, node in enumerate(nodes or []):
        if not isinstance(node, dict):
            continue
        if node.get("id") in known:
            result.append((index, node))
    return result


def test_stage_done(project_dir, feature):
    """本次流程的**测试阶段跑完了吗** —— 跑完了才该收服务。

    口径：Test 现在由 5 个节点组成（test.prepare / test.runtime / test.e2e /
    test.review / dev.test）。只有走到终点 ``test_done``（或之后的 CI/CD / 归档）才算完成；
    任何一个 Test 子节点进行中都不算 —— 否则 TTL 会在中间节点提前收掉服务。
    """
    return test_stage_state(project_dir, feature) == STAGE_COMPLETED


# **测试阶段的三种状态** —— TTL 判定要用。
STAGE_COMPLETED = "completed"      # 测试节点已完成 → 该收服务了
STAGE_IN_PROGRESS = "in_progress"  # 测试正在跑 → 别按 TTL 收（人在用）
STAGE_NOT_STARTED = "not_started"  # 还没到测试节点
STAGE_UNKNOWN = "unknown"          # 读不到状态（没有 state.json 等）


def test_stage_state(project_dir, feature):
    """测试阶段现在是什么状态 → ``completed`` / ``in_progress`` /
    ``not_started`` / ``unknown``。

    Test 阶段由多个子节点组成：**任意子节点进行中**（包括某个中间节点的
    done checkpoint，下一步还没开始的间隙）都返回 ``in_progress``，只有
    走到 ``dev.test`` 的终点 ``test_done`` 及之后才返回 ``completed``。
    """
    if not project_dir or not feature:
        return STAGE_UNKNOWN
    try:
        from board_core import summary as summary_contract
    except Exception:
        return STAGE_UNKNOWN
    try:
        board = summary_contract.load_board()
        if not board:
            return STAGE_UNKNOWN
        state = _read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))
        features = state.get("features")
        if not isinstance(features, dict):
            return STAGE_UNKNOWN
        record = features.get(feature)
        if not isinstance(record, dict):
            return STAGE_UNKNOWN
        checkpoint = record.get("checkpoint") or ""
        if not checkpoint:
            return STAGE_UNKNOWN
        # **整个 Test 阶段都不启用 → 视为「没有待跑的测试阶段」** ——
        # 这一轮压根没有 Test 节点，服务没有"要留着继续测"的理由
        # （口径见 ``board_core/review/teststage``）。
        try:
            from . import teststage
            feature_dir = os.path.join(
                project_dir, ".autobizdevops", "features", feature)
            if teststage.test_stage_absent(feature_dir):
                return STAGE_COMPLETED
        except Exception:
            pass
        test_nodes = _test_stage_nodes(board)
        if not test_nodes:
            return STAGE_UNKNOWN
        all_nodes = board.get("nodes") or []
        current_index = -1
        for index, node in enumerate(all_nodes):
            if not isinstance(node, dict):
                continue
            checkpoints = node.get("checkpoints") or []
            if checkpoint in checkpoints:
                current_index = index
                break
        if current_index < 0:
            return STAGE_UNKNOWN
        first_test = min(index for index, _ in test_nodes)
        last_test = max(index for index, _ in test_nodes)
        if current_index < first_test:
            return STAGE_NOT_STARTED
        if current_index > last_test:
            return STAGE_COMPLETED
        # 位于 Test 组内：只有 dev.test 的终点 checkpoint 才算完成。
        current_node = all_nodes[current_index]
        node_id = current_node.get("id") if isinstance(current_node, dict) else ""
        if checkpoint == "test_done":
            return STAGE_COMPLETED
        if node_id == "dev.test":
            checkpoints = current_node.get("checkpoints") or []
            if checkpoints and checkpoint == checkpoints[-1]:
                return STAGE_COMPLETED
        return STAGE_IN_PROGRESS
    except Exception:
        return STAGE_UNKNOWN


def ttl_should_stop(feature_dir, item, ttl_minutes=DEFAULT_TTL_MINUTES,
                    hard_ttl_minutes=DEFAULT_HARD_TTL_MINUTES):
    """**该不该按 TTL 把这个服务收掉** → ``(该停, 原因)``。

    判定顺序：

    1. 闲置（``idle_minutes``）没超 ``ttl_minutes`` → 不停；
    2. 测试阶段**正在进行** → 不停（人在用）—— 除非闲置超过
       ``hard_ttl_minutes``（绝对上限：整个宿主挂了时的最终兜底）；
    3. 其他情况（测试已完成 / 没到测试节点 / 状态读不到）→ 停。

    **状态读不到时按 TTL 停** —— 兜底不能因为读不到状态就失效。
    """
    age = age_minutes(item)
    if hard_ttl_minutes and age is not None and age > hard_ttl_minutes:
        return True, u"已运行 %.0f 分钟，超过绝对上限 %d 分钟" % (age, hard_ttl_minutes)
    idle = idle_minutes(item)
    if idle is None or not ttl_minutes:
        return False, u""
    if idle <= ttl_minutes:
        return False, u""
    project_dir, feature = split_feature_dir(feature_dir)
    stage = test_stage_state(project_dir, feature)
    if stage == STAGE_IN_PROGRESS:
        return False, u""
    if stage == STAGE_COMPLETED:
        return True, u"已闲置 %.0f 分钟（超过 %d 分钟），测试阶段已完成" % (
            idle, ttl_minutes)
    return True, u"已闲置 %.0f 分钟（超过 %d 分钟），没人管" % (idle, ttl_minutes)


def _kill_service(feature_dir, item, pid):
    """停服务 —— Windows 上**保住 runner 的 20 秒倒计时窗口**。

    登记里的 pid 是 cmd 壳。直接 ``taskkill /T`` 会把 runner 一起杀，
    窗口闪退、倒计时被拦腰砍断（用户看着就是「倒计时没实现」）。改为：

    - 服务**已经退了**（有退出标记）→ 什么都不杀，让 runner 自己走完倒计时关窗；
    - 服务**还在跑** → 只杀服务子树（runner 落盘的 ``<log>.pid``），
      runner 见到子进程退出后照样打印退出码 + 倒计时再关窗；
    - 没有 runner（老批处理兜底）→ 才杀整棵壳树。
    """
    if os.name != "nt":
        return kill(pid, item.get("pgid"))
    log = item.get("log") or ""
    full = os.path.join(feature_dir, log) if log else ""
    # **按这一轮的 token 找文件** —— 每轮的 pid / 退出标记各用各的
    # （老登记没有 token → 自动退回旧固定名）。
    token = item.get("token") or None
    if full and _read_exit_marker(full, token) is not None:
        return True
    child = _read_service_pid(full, token) if full else 0
    if child and is_alive(child):
        return kill(child, None)
    return kill(pid, item.get("pgid"))


def _popup_fail(log_path, name, command, pairs, wait_url, console_title,
                reason, hint=""):
    """**起不来时弹一个窗** —— 说清「为什么」和「该改什么」。

    **成功路径不弹** —— cmd 窗口已经在给用户实时日志了，再加一个常驻
    弹窗纯属多一个窗口、多一个进程要管。

    失败时才弹的理由：那时 cmd 窗口多半压在后面没人看，而用户真正需要的
    是「**为什么没起来 + 该改什么**」，不是一堆原始日志。

    返回 ``(pid, 说明)``；弹不出来也不影响什么（同样的信息在终端消息里
    也有）。
    """
    try:
        return popup.launch(
            log_path, name, command,
            overrides=["%s=%s" % (key, value) for key, value in pairs],
            wait_url=wait_url or "", console_title=console_title,
            reason=reason, hint=hint)
    except Exception:
        return 0, ""


def stop(feature_dir, name=None, reason="manual", force=False,
         stage_done=False, ttl_minutes=DEFAULT_TTL_MINUTES,
         hard_ttl_minutes=DEFAULT_HARD_TTL_MINUTES, finish_checked=None):
    """按登记停服务（running / unhealthy / stop-failed 都可停）。

    ``name`` 为空 = 全停。返回 ``(停了几条, 说明)``。

    ## 什么时候停（``force=False`` 时）

    - **测试阶段已完成**（``stage_done=True``）**且收工检查已过**
      （``finish_checked=True``）→ 停：这一轮的验证做完了，
      服务没有存在的必要了；
    - **测试阶段还没完成** → **保留**：服务要活过这一轮
      （用户可能正在手动登录、agent 可能下一轮还要接着测）。
      这条是踩过坑之后定的 —— 早先「每轮收工就停」会把服务在
      「起服务」那一轮结束时就停掉，用户下一轮准备测试时发现服务没了；
    - **收工检查还没过** → **保留**：收工检查（``preflight_check.py --finish``）
      要实时发请求复核服务是否还活着；先停服务，收工检查必然失败，
      两边互锁（实测被 Stop hook 拦了两次）。``finish_checked=None``
      表示调用方没查（保持旧行为，不额外拦）；
    - **闲置超过 ``ttl_minutes`` 分钟** → 停：测试卡住时的兜底，
      不让服务永远占着端口。**闲置** = 距「最近一次有人用它」多久，
      不是「活了多久」—— 一直在用的服务不会被中途收掉
      （测试节点跑 3 小时、服务在第 60 分钟被收掉的坑就是这么来的）。
      **测试阶段正在进行时不按 TTL 停**，除非闲置超过绝对上限。

    ``force=True`` → 无条件停（显式意图优先：用户或 agent 说停就停）。

    整个读-改-写在**登记表锁内**完成 —— 和并发启动的服务不会互相覆盖。
    """
    holder = {"stopped": 0, "kept": [], "details": [], "keptReason": ""}

    def _stop_mutator(payload):
        items = services_of(payload)
        for item in items:
            current = item.get("name")
            if name and current != name:
                continue
            if item.get("status") not in STOPPABLE_SERVICE_STATUSES:
                continue
            pid = item.get("pid")
            if not is_alive(pid):
                item["status"] = "stopped"
                item["stoppedAt"] = _now()
                item["stopReason"] = reason + "（进程已经不在了）"
                continue

            if not force:
                expired, why = ttl_should_stop(feature_dir, item,
                                              ttl_minutes, hard_ttl_minutes)
                if expired:
                    reason_here = reason + "（%s）" % why
                elif not stage_done:
                    # **测试还没跑完 → 保留** —— 下一轮还要用。
                    item["lastKeptAt"] = _now()
                    item["keepReason"] = "测试阶段未完成，先留着"
                    holder["keptReason"] = "测试阶段未完成"
                    holder["kept"].append("%s（pid %s）" % (current, pid))
                    continue
                elif finish_checked is False:
                    # **收工检查还没过 → 保留** —— 收工检查要实时发请求，
                    # 服务一停两边互锁（实测被 Stop hook 拦了两次）。
                    item["lastKeptAt"] = _now()
                    item["keepReason"] = "收工检查还没过，先留着"
                    holder["keptReason"] = "收工检查还没过"
                    holder["kept"].append("%s（pid %s）" % (current, pid))
                    continue
                else:
                    reason_here = reason + "（测试阶段已完成）"
            else:
                reason_here = reason

            ok = _kill_service(feature_dir, item, pid)
            if ok:
                holder["stopped"] += 1
                item["status"] = "stopped"
                item["stoppedAt"] = _now()
                item["stopReason"] = reason_here
                holder["details"].append("%s（pid %s）已停" % (current, pid))
                # **顺带把看门狗也停掉** —— 服务没了，它没必要继续守着。
                #
                # **但不能杀自己** —— 看门狗正是通过 stop() 收服务的，
                # 登记表里那条 ``watchdogPid`` 就是它自己。在这里把它杀了
                # = 进程当场死掉，**后面的登记回写根本没机会执行** →
                # 登记还写着 running（实际服务已经没了），报告里还会被
                # 误判成「外部终止：进程自己没了」（真凶是看门狗）。
                # （实测踩过：看门狗日志写着「已停」，登记却没更新。）
                watchdog_pid = item.get("watchdogPid")
                if (watchdog_pid and int(watchdog_pid or 0) != os.getpid()
                        and is_alive(watchdog_pid)):
                    kill(watchdog_pid, None)
                item["watchdogStoppedAt"] = _now()
            else:
                item["status"] = "stop-failed"
                item["stoppedAt"] = _now()
                item["stopReason"] = reason_here + "（没停掉：pid %s）" % pid
                holder["details"].append("%s（pid %s）没停掉" % (current, pid))
        return True

    payload, lock_acquired = update_registry(feature_dir, _stop_mutator)
    # **停止原因写清楚之后，服务托管记录才准** —— 重写一份。
    service_report.write_service_log(feature_dir, payload)
    items = services_of(payload)
    if not items:
        return 0, "没有登记过服务 —— 无需停止。"

    stopped = holder["stopped"]
    kept = holder["kept"]
    details = holder["details"]

    parts = []
    if details:
        parts.append("；".join(details))
    if kept:
        parts.append("保留 %d 个（%s）：%s"
                     % (len(kept), holder.get("keptReason") or "按阶段判定保留",
                        "、".join(kept)))
    text = "；".join(parts) if parts else "没有需要停的服务。"
    if not lock_acquired:
        text += "（登记表锁没抢到，可能和并发操作互相覆盖）"
    return stopped, text


def sweep(feature_dir):
    """**清扫残留** —— 登记里仍标为 running/unhealthy/stop-failed、但进程早没了的，
    改成 stopped。

    这不是「兜底」，是**状态自愈**：登记可能因为上一次被硬杀而失真
    （进程没了，登记还写着 running）。留着这种假 running 会让
    下一次的启动判断做出错误决定。

    整个读-改-写在**登记表锁内**完成。
    """
    changed = {"value": False}

    def _sweep_mutator(payload):
        for item in services_of(payload):
            if item.get("status") in STOPPABLE_SERVICE_STATUSES \
                    and not is_alive(item.get("pid")):
                item["status"] = "stopped"
                item["stoppedAt"] = _now()
                # **说清是「外部终止」** —— 这条记录能分辨两种消失：
                # 插件自己停的（stopReason 写着收工 / 测试阶段 / 看门狗）
                # vs **进程自己没了**（宿主清理、崩溃、被系统杀）——
                # 后者才是真凶，值得单独盯。
                item["stopReason"] = ("外部终止：进程自己没了（宿主清理 / 崩溃 / 被系统杀）"
                                      "—— 不是插件停的")
                changed["value"] = True
        return changed["value"]

    update_registry(feature_dir, _sweep_mutator)
    # **清扫出的「外部终止」也要进记录** —— 那正是真凶的线索。
    service_report.write_service_log(feature_dir, load_registry(feature_dir))
    return changed["value"]
