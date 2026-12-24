# -*- coding: utf-8 -*-
"""**进程信息** —— 这个进程树在监听哪些端口？

## 为什么要有这个模块

「改了 ``server.port`` 但应用还是起不来」有两种完全不同的原因：

1. **服务根本没起来**（崩溃 / 依赖缺失）；
2. **服务起来了，但没按你给的配置起** —— 监听的是配置文件里的端口。

第 2 种是**最容易被当成第 1 种**的：插件等 ``--wait-url`` 等不到 →
报「启动失败」→ agent 换个参数再试 → 还是那个端口 → **无限重试**。
要分开这两种情况，就得知道**进程实际监听了哪个端口**。

## 三步

1. ``process_tree_pids(pid)`` —— 找出这个 pid 的**所有子孙进程**
   （Windows 上 ``mvn`` / ``npm`` 只是壳，真跑的是 ``java`` / ``node``）；
2. ``listening_ports(pids)`` —— 这些 pid 在**监听**哪些端口
   （Windows 用 ``netstat -ano``，POSIX 用 ``ss`` / ``lsof``）；
3. ``service_ports(pid)`` —— 合起来：登记里的那个 pid 到底占了哪些端口。

**探不到就返回空列表** —— 不猜、不报错。诊断信息是「锦上添花」，
拿不到就不给，不能反过来把正常启动判成失败。

只用标准库，**要求 Python 3.7+**。
"""

import io
import os
import re
import subprocess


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


def _run(argv, timeout=20):
    """跑一条命令拿输出 —— 失败返回空串（诊断信息拿不到就算了）。"""
    try:
        process = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
    except Exception:
        return ""
    try:
        out, _err = process.communicate()
    except Exception:
        try:
            process.kill()
        except Exception:
            pass
        return ""
    if out is None:
        return ""
    if isinstance(out, bytes):
        try:
            return out.decode("utf-8", "replace")
        except Exception:
            return ""
    return _text(out)


# ── 进程树 ─────────────────────────────────────────────────────────────

def _windows_parent_map():
    """Windows：``{pid: ppid}`` —— 一次 CIM 查询拿全量。

    依次尝试 ``pwsh`` / ``powershell``；都不可用就返回空 dict
    （诊断信息缺失，不影响主流程）。
    """
    script = ("Get-CimInstance Win32_Process | "
              "Select-Object ProcessId,ParentProcessId | "
              "ConvertTo-Csv -NoTypeInformation")
    for shell in ("pwsh", "powershell"):
        text = _run([shell, "-NoProfile", "-Command", script])
        if not text:
            continue
        mapping = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.lower().startswith('"processid"'):
                continue
            pieces = [item.strip('"') for item in line.split(",")]
            if len(pieces) < 2:
                continue
            try:
                pid = int(pieces[0])
                ppid = int(pieces[1])
            except Exception:
                continue
            mapping[pid] = ppid
        if mapping:
            return mapping
    return {}


def _posix_parent_map():
    """POSIX：``ps -eo pid=,ppid=``。"""
    text = _run(["ps", "-eo", "pid=,ppid="])
    mapping = {}
    for line in text.splitlines():
        pieces = line.split()
        if len(pieces) < 2:
            continue
        try:
            mapping[int(pieces[0])] = int(pieces[1])
        except Exception:
            continue
    return mapping


def process_tree_pids(pid):
    """``pid`` 自己 + 它的**所有子孙** pid。

    拿不到就只返回 ``[pid]``（不报错 —— 诊断信息是可选的）。
    """
    try:
        pid = int(pid)
    except Exception:
        return []
    if pid <= 0:
        return []
    mapping = (_windows_parent_map() if os.name == "nt"
               else _posix_parent_map())
    if not mapping:
        return [pid]
    children = {}
    for child, parent in mapping.items():
        children.setdefault(parent, []).append(child)
    found = [pid]
    queue = [pid]
    while queue:
        current = queue.pop(0)
        for child in children.get(current, []):
            if child in found:
                continue
            found.append(child)
            queue.append(child)
    return found


# ── 监听端口 ───────────────────────────────────────────────────────────

_NETSTAT_LINE = re.compile(
    r"^\s*TCP\s+(?P<local>[^\s]+)\s+(?P<remote>[^\s]+)\s+"
    r"(?P<state>[A-Z]+)\s+(?P<pid>\d+)\s*$", re.IGNORECASE)


def _windows_listening(pids):
    """Windows：``netstat -ano`` 里属于这些 pid 的 LISTENING 行。"""
    text = _run(["netstat", "-ano"])
    wanted = set(int(item) for item in pids)
    ports = []
    for line in text.splitlines():
        match = _NETSTAT_LINE.match(line)
        if not match:
            continue
        if match.group("state").upper() != "LISTENING":
            continue
        try:
            owner = int(match.group("pid"))
        except Exception:
            continue
        if owner not in wanted:
            continue
        local = match.group("local")
        if ":" not in local:
            continue
        port = local.rsplit(":", 1)[-1]
        if port.isdigit() and port not in ports:
            ports.append(port)
    return ports


def _posix_listening(pids):
    """POSIX：``ss -ltnp``（拿不到就试 ``lsof``）。"""
    wanted = set(int(item) for item in pids)
    ports = []
    text = _run(["ss", "-ltnp"])
    if text:
        for line in text.splitlines()[1:]:
            if "pid=" not in line:
                continue
            owners = re.findall(r"pid=(\d+)", line)
            if not owners:
                continue
            if not any(int(owner) in wanted for owner in owners):
                continue
            pieces = line.split()
            if len(pieces) < 4:
                continue
            local = pieces[3]
            if ":" not in local:
                continue
            port = local.rsplit(":", 1)[-1]
            if port.isdigit() and port not in ports:
                ports.append(port)
        if ports:
            return ports
    text = _run(["lsof", "-Pan", "-p", str(pids[0]), "-iTCP", "-sTCP:LISTEN"])
    for line in text.splitlines()[1:]:
        pieces = line.split()
        if len(pieces) < 9:
            continue
        local = pieces[8]
        if ":" not in local:
            continue
        port = local.rsplit(":", 1)[-1]
        if port.isdigit() and port not in ports:
            ports.append(port)
    return ports


def listening_ports(pids):
    """这些 pid 在监听哪些端口（字符串列表，认不出就是空列表）。"""
    if not pids:
        return []
    try:
        pids = [int(item) for item in pids]
    except Exception:
        return []
    if os.name == "nt":
        return _windows_listening(pids)
    return _posix_listening(pids)


def service_ports(pid):
    """登记里那个 pid（可能是壳）连同子孙，实际在监听哪些端口。"""
    tree = process_tree_pids(pid)
    return listening_ports(tree)


# ── 日志里的端口线索 ───────────────────────────────────────────────────

_LOG_PORT_PATTERNS = (
    re.compile(r"port\(s\)\s*:\s*(\d{2,5})", re.IGNORECASE),
    re.compile(r"started on port\s*[:=]?\s*(\d{2,5})", re.IGNORECASE),
    re.compile(r"listening on port\s*[:=]?\s*(\d{2,5})", re.IGNORECASE),
    re.compile(r"on port\(s\)\s*(\d{2,5})", re.IGNORECASE),
)


def log_port_hints(log_path):
    """从服务日志里扫「它说自己在哪个端口」—— **线索，不是结论**。

    只认常见启动横幅（``Tomcat started on port(s): 8080`` /
    ``Listening on port 8080`` …）。扫不到就返回空列表。
    """
    if not log_path or not os.path.isfile(log_path):
        return []
    try:
        handle = io.open(log_path, "rb")
        try:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 32768))
            raw = handle.read()
        finally:
            handle.close()
    except Exception:
        return []
    # **逐行 UTF-8 优先 / GB18030 回退** —— 日志是 UTF-8（老日志可能是 GBK）。
    from . import cmdutil
    text = cmdutil.decode_log_bytes(raw)
    ports = []
    for pattern in _LOG_PORT_PATTERNS:
        for match in pattern.finditer(text):
            port = match.group(1)
            if port not in ports:
                ports.append(port)
    return ports
