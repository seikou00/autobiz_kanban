# -*- coding: utf-8 -*-
"""**命令执行的小工具** —— 拆分命令、不经 shell 跑一条命令、留输出尾巴。

**为什么不经过 shell** —— 探测命令与测试命令都是拼出来的，
经 shell 就等于把里面的 ``;``、``&&``、重定向都放开了。
这里一律用 argv 直接执行，**命令里写什么就只跑什么**。

**命令可能挂死** —— 所以用读线程 + 截止时间兜住，
超时就把进程**连同它的子孙进程**杀掉，并如实记 ``timedOut``。

只用标准库，**要求 Python 3.7+**。
"""

import collections
import os
import subprocess
import threading
import time

from .safewrite import to_text

# 默认超时（秒）—— 探测命令不该跑成构建。
DEFAULT_TIMEOUT = 30
# 输出留尾巴的长度 —— 报告里只需要知道「查到了没有」。
TAIL_LIMIT = 800
# 完整输出的上限（字符）—— 全量输出要落盘，但不能无限占内存。
FULL_OUTPUT_LIMIT = 400000
# **stdout 环形缓冲的字节上限** —— 子进程输出可能没完没了（Maven debug、
# 跑飞的用例），全量攒在内存里会打满。只留最后一段，超出部分仅计数。
# ``FULL_OUTPUT_LIMIT`` 是字符数，UTF-8 最坏 4 字节/字符，留 2 倍余量。
OUTPUT_BUFFER_BYTES = 2 * 1024 * 1024
# **超时后温和终止的宽限期（秒）** —— 先给子进程自己收尾的机会，
# 再强杀整棵树（见 :func:`terminate_then_kill`）。
GRACE_PERIOD_SECONDS = 5
# **shell 操作符** —— 插件不经 shell 执行，命令里带这些会被当成字面参数。
# ``mvn test && echo ok`` → argv 里多一个 ``&&`` → 命令直接跑挂。
SHELL_OPERATORS = (("&&", u"``&&``（串行执行两条命令）"),
                    ("||", u"``||``（或）"),
                    ("|", u"``|``（管道）"),
                    (">", u"``>``（重定向）"),
                    ("<", u"``<``（重定向）"),
                    (";", u"``;``（分隔两条命令）"),
                    ("&", u"``&``（后台执行）"))


def decode_output(data):
    """命令输出解码 —— **UTF-8 优先，解不了再按 GB18030**。

    ## 为什么要有回退

    中文 Windows 上 **maven / javac / JVM 的输出是 GBK**（``chcp 936``），
    按 UTF-8 解会**静默解错**：有些 GBK 字节序列恰好是合法的 UTF-8，
    解出来是「找不**帋**符号」这种**看不出是乱码的错字** ——
    agent 会以为读懂了，其实读的是错的。

    所以顺序是：UTF-8 → GB18030（GBK 的超集）→ UTF-8 替换兜底。
    """
    if data is None:
        return u""
    if isinstance(data, str):
        return data
    try:
        return data.decode("utf-8")
    except Exception:
        pass
    try:
        return data.decode("gb18030")
    except Exception:
        return data.decode("utf-8", "replace")


def decode_log_bytes(data):
    """日志字节解码 —— **逐行** UTF-8 优先，解不动再按 GB18030。

    ## 为什么不能整段解

    服务日志常常是**混编码**的：runner 写进来的新内容是 UTF-8，
    同一文件里可能还留着旧内容（老版本写的是 GBK 原始字节）。

    整段解码会「一坏全坏」—— 只要有一段不是 UTF-8，整段都退回 GB18030，
    UTF-8 的那部分就变成了错字。**逐行解**能把两种编码各自解对。

    ## 为什么可以逐行解

    GBK 的后续字节（``0x40~0xFE``）与 UTF-8 的后续字节（``0x80~0xBF``）
    **都不可能是 ``\\n``**，所以一个字符不会被 ``splitlines`` 切成两半。
    """
    if data is None:
        return u""
    if isinstance(data, str):
        return data
    lines = []
    for raw in data.split(b"\n"):
        if not raw:
            lines.append(u"")
            continue
        try:
            lines.append(raw.decode("utf-8"))
            continue
        except Exception:
            pass
        try:
            lines.append(raw.decode("gb18030"))
        except Exception:
            lines.append(raw.decode("utf-8", "replace"))
    return u"\n".join(lines)


def shell_operators(command):
    """命令里有哪些 shell 操作符（插件不经 shell，这些会让命令跑挂）。

    **只认引号外面的** —— ``"a && b"`` 只是一个参数，不是操作符。
    """
    text = to_text(command)
    found = []
    quote = None
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote:
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            index += 1
            continue
        for token, caption in SHELL_OPERATORS:
            if text.startswith(token, index):
                if caption not in found:
                    found.append(caption)
                index += len(token)
                break
        else:
            index += 1
    return found


def tail(text, limit=TAIL_LIMIT):
    """输出留尾巴 —— 太长就只留最后一段（前面用省略号标出来）。"""
    text = to_text(text).strip()
    if len(text) <= limit:
        return text
    return u"……（前略）" + text[-limit:]


def split_command(command):
    """把命令字符串拆成 argv —— **不经过 shell**。

    Windows 下 ``shlex`` 的 POSIX 模式会把 ``C:\\path\\to.exe`` 里的反斜杠
    当转义符吃掉，所以 Windows 走 ``posix=False`` 再自己剥引号。
    """
    import shlex
    text = to_text(command).strip()
    if not text:
        return []
    if os.name == "nt":
        try:
            parts = shlex.split(text, posix=False)
        except Exception:
            parts = text.split()
        cleaned = []
        for part in parts:
            if len(part) >= 2 and part[0] == '"' and part[-1] == '"':
                part = part[1:-1]
            cleaned.append(part)
        return cleaned
    try:
        return shlex.split(text)
    except Exception:
        return text.split()


def resolve_executable(name):
    """Windows 上把 ``mvn`` 解析成 ``mvn.cmd``（**CreateProcess 不认 PATHEXT**）。

    ## 为什么必须做

    Windows 只能直接启动带扩展名的可执行文件 —— ``mvn`` 只是个**批处理**，
    真正能跑的是 ``mvn.cmd``。不解析的话，插件生成的默认测试命令
    （``mvn -q -pl x -am test``）在 Windows 上**一条都起不来**，
    报的是「系统找不到指定的文件」—— 看起来像环境问题，其实是插件的问题。
    """
    if not name:
        return name
    if os.name != "nt":
        return name
    if os.path.splitext(name)[1]:
        return name
    directories = []
    directory = os.path.dirname(name)
    if directory:
        directories = [directory]
    else:
        directories = [item for item
                       in os.environ.get("PATH", "").split(os.pathsep) if item]
    extensions = [item for item
                  in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
                  if item]
    for folder in directories:
        for extension in extensions:
            candidate = os.path.join(folder, name + extension)
            if os.path.isfile(candidate):
                return candidate
    return name


def _windows_descendant_pids(root_pid):
    """用 Toolhelp 快照取出当前进程的后代 PID，父进程退出后仍可清理。"""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = [wintypes.HANDLE,
                                           ctypes.POINTER(PROCESSENTRY32)]
        kernel.Process32FirstW.restype = wintypes.BOOL
        kernel.Process32NextW.argtypes = [wintypes.HANDLE,
                                          ctypes.POINTER(PROCESSENTRY32)]
        kernel.Process32NextW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel.CreateToolhelp32Snapshot(0x00000002, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            return []
        rows = []
        try:
            entry = PROCESSENTRY32()
            entry.dwSize = ctypes.sizeof(entry)
            ok = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                rows.append((int(entry.th32ProcessID),
                             int(entry.th32ParentProcessID)))
                entry = PROCESSENTRY32()
                entry.dwSize = ctypes.sizeof(entry)
                ok = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel.CloseHandle(snapshot)
        children = {}
        for pid, parent in rows:
            children.setdefault(parent, []).append(pid)
        descendants = set()
        pending = [root_pid]
        while pending:
            parent = pending.pop()
            for pid in children.get(parent, []):
                if pid not in descendants:
                    descendants.add(pid)
                    pending.append(pid)
        return sorted(descendants)
    except Exception:
        return []


def _kill_windows_pid(pid):
    try:
        return subprocess.call(["taskkill", "/F", "/PID", str(pid)],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL,
                               timeout=5) == 0
    except Exception:
        return False


def kill_tree(process):
    """把进程**连同子孙进程**杀掉。

    ## 为什么不能只杀直接子进程

    ``mvn test`` 会 fork 出 java 测试进程 —— 只 ``kill()`` 掉 mvn，
    **java 会活下来**：继续占 CPU、继续往 ``target/surefire-reports/``
    写报告（污染计数）、继续占端口。实测过：父进程被杀后孙进程
    在 12 秒后仍正常写出文件。

    - Windows：``taskkill /T /F``（``/T`` = 连子树一起杀）；
    - POSIX：进程组（``setsid`` 起，``killpg`` 杀）。
    """
    pid = getattr(process, "pid", None)
    if not pid:
        return False
    if os.name == "nt":
        descendants = _windows_descendant_pids(pid)
        try:
            # **taskkill 本身也要有界** —— 卡在终止上的进程树清理会让超时收尾无限等。
            subprocess.call(["taskkill", "/F", "/T", "/PID", str(pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=10)
        except Exception:
            pass
        for child_pid in descendants:
            _kill_windows_pid(child_pid)
        return True
    else:
        try:
            import signal
            os.killpg(os.getpgid(pid), signal.SIGKILL)
            return True
        except Exception:
            pass
    try:
        process.kill()
        return True
    except Exception:
        return False


def terminate_then_kill(process, grace=GRACE_PERIOD_SECONDS):
    """超时收尾：POSIX 先温和终止，Windows 直接强杀整棵树。

    Windows 的 ``taskkill /PID`` 对无窗口子进程不可靠，父进程不退出时
    孙进程仍会在宽限期内继续写报告或占端口，因此 Windows 不做父进程单杀。
    """
    pid = getattr(process, "pid", None)
    if not pid:
        kill_tree(process)
        return "forced"
    if os.name == "nt":
        kill_tree(process)
        return "forced"
    try:
        import signal
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:
        pass
    deadline = time.time() + max(0, grace)
    while time.time() < deadline:
        if process.poll() is not None:
            return "graceful"
        time.sleep(0.2)
    kill_tree(process)
    return "forced"


def run_argv(argv, cwd="", timeout=DEFAULT_TIMEOUT, full=False, env=None,
             stdin=None, on_line=None):
    """跑一条命令 → ``{"exitCode", "output", "timedOut"}``。

    ``exitCode`` 是 ``None`` 表示**压根没跑起来**（命令找不到之类）——
    与「跑了但退出码非 0」是两回事，别混。

    ``full=True`` 时**不截断输出**（上限 ``FULL_OUTPUT_LIMIT``）——
    完整输出要落盘给人看，截断了就等于没留。

    ``env`` 只往子进程环境里**加**变量（不覆盖调用方已有的环境）——
    用途是**把密钥放进环境变量而不是命令行**（命令行会进进程列表）。

    ``stdin`` 可传字符串或字节；写操作独立走线程，避免管道写满导致死锁。

    ``on_line`` 可传一个回调 ``f(str)`` —— **每读到一行就实时调一次**。
    等待类命令（起服务等就绪）全程可能几分钟，不实时透传的话调用方
    在这段时间里**一个字都看不到**，像是卡死了。回调抛异常不影响命令本身。
    """
    result = {"exitCode": None, "output": u"", "timedOut": False}
    argv = [to_text(item) for item in (argv or []) if to_text(item).strip()]
    if not argv:
        result["output"] = u"没有可执行的命令"
        return result
    argv[0] = resolve_executable(argv[0])
    kwargs = {"cwd": cwd or None,
              "stdout": subprocess.PIPE,
              "stderr": subprocess.STDOUT}
    if stdin is not None:
        if isinstance(stdin, str):
            stdin = stdin.encode("utf-8")
        elif not isinstance(stdin, bytes):
            result["output"] = u"stdin 必须是字符串或字节"
            return result
        kwargs["stdin"] = subprocess.PIPE
    if env:
        # **只加不改** —— 调用方的环境是基底。
        merged = dict(os.environ)
        for key, value in env.items():
            merged[str(key)] = to_text(value)
        kwargs["env"] = merged
    if os.name != "nt":
        # **自成一个进程组** —— 超时时能连子孙一起杀。
        try:
            kwargs["preexec_fn"] = os.setsid
        except Exception:
            pass
    try:
        process = subprocess.Popen(argv, **kwargs)
    except Exception as error:
        result["output"] = u"命令起不来：%s" % error
        return result

    lease_feature = os.environ.get("AUTOBIZ_EXECUTION_FEATURE_DIR") or ""
    if lease_feature:
        try:
            from .execution_lease import register_child
            register_child(lease_feature, process.pid)
        except Exception:
            pass

    collected = collections.deque()
    buffered = {"bytes": 0, "total": 0}

    def _reader():
        try:
            for line in iter(process.stdout.readline, b""):
                buffered["total"] += len(line)
                collected.append(line)
                buffered["bytes"] += len(line)
                while (len(collected) > 1
                       and buffered["bytes"] > OUTPUT_BUFFER_BYTES):
                    buffered["bytes"] -= len(collected.popleft())
                if buffered["bytes"] > OUTPUT_BUFFER_BYTES and collected:
                    # 单行就超过上限 —— 只留该行尾巴，别整行吞掉。
                    kept = collected.popleft()[-OUTPUT_BUFFER_BYTES:]
                    collected.appendleft(kept)
                    buffered["bytes"] = len(kept)
                if on_line is not None:
                    try:
                        on_line(decode_output(line))
                    except Exception:
                        pass
        except Exception:
            pass

    reader = threading.Thread(target=_reader)
    reader.daemon = True
    reader.start()

    def _writer():
        try:
            process.stdin.write(stdin)
            process.stdin.close()
        except Exception:
            pass

    if stdin is not None:
        writer = threading.Thread(target=_writer)
        writer.daemon = True
        writer.start()
    deadline = time.time() + (timeout or DEFAULT_TIMEOUT)
    while time.time() < deadline:
        if process.poll() is not None:
            break
        time.sleep(0.05)
    if process.poll() is None:
        result["timedOut"] = True
        # **先温和终止、再强杀** —— 别让 surefire 的 fork 报「父进程没了」
        # 的假错误（见 :func:`terminate_then_kill`）。
        result["terminated"] = terminate_then_kill(process)
        result["killed"] = True
        try:
            # **等待也要有界** —— 孙进程占着管道时无参 ``wait()`` 会永久阻塞。
            process.wait(timeout=5)
        except Exception:
            pass
    if stdin is not None:
        writer.join(0.2)
    reader.join(1.0)
    for stream in (process.stdout, process.stdin):
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass
    raw = b"".join(collected)
    text = decode_output(raw)
    if full:
        dropped_bytes = buffered["total"] - len(raw)
        omitted_chars = max(0, len(text) - FULL_OUTPUT_LIMIT)
        if dropped_bytes or omitted_chars:
            tail_text = text[-FULL_OUTPUT_LIMIT:] if omitted_chars else text
            prefix = u"……（前略"
            if dropped_bytes:
                prefix += u" %d 字节" % dropped_bytes
            if omitted_chars:
                prefix += ((u"及" if dropped_bytes else u" ") +
                           u"%d 字" % omitted_chars)
            text = prefix + u"）\n" + tail_text
    result["output"] = text if full else tail(text)
    result["outputBytes"] = buffered["total"]
    result["exitCode"] = process.returncode
    if lease_feature:
        try:
            from .execution_lease import unregister_child
            unregister_child(lease_feature, process.pid)
        except Exception:
            pass
    return result
