#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**服务控制台 runner** —— 把服务输出同时写到「窗口」和「日志」，退出前倒计时。

## 为什么要有这个 runner

用户要两件事：

1. **日志也要输出到 cmd 窗口里** —— 以前批处理把输出全部 ``>> 日志``，
   窗口一个字都没有，服务崩了用户对着黑窗口什么都看不到。
2. **退出之前有个 20 秒倒计时，倒计时完才能退出** —— 服务一崩窗口就闪退，
   报错根本来不及看。倒计时把窗口留住，让人读完日志再关。

cmd 自己没有 ``tee``，所以用这个 Python runner：把子进程的输出**逐行**
同时写进控制台（stdout）和日志文件（追加），服务结束后打印 20→1 倒计时。

## 命令为什么从文件读

启动命令可能带引号 / 中文 / 空格。把它整串写进 ``<log>.command`` 文件，
runner 读出来原样交给 shell —— **不经过批处理的引号解析**，不会被拆坏。

## 退出标记 ``<log>.exit``

服务一结束（还没开始倒计时）就把退出码写进 ``<log>.exit``。
托管层（services.py）靠它**立刻**知道「服务已经退了」，不用等 20 秒倒计时
走完才判 dead —— 窗口留着给人看，判断不被窗口拖延。

只用标准库，**要求 Python 3.7+**（控制台写字节，避免编码炸）。

## 中文为什么以前是乱码

子进程（maven / java / npm）写到 stdout 的是**原始字节**，编码不统一：
中文 Windows 上老 JDK / maven 按 **GBK** 写，JDK 18+ 与部分工具按 **UTF-8** 写。

以前 runner 把这些字节**原样**写进控制台。而 Python 往控制台写走的是
**Unicode API**（``WriteConsoleW``），**控制台代码页是 936 还是 65001 都不影响**
—— 字节一律按 **UTF-8** 解。于是 GBK 字节被按 UTF-8 解 → 满屏乱码
（``Deprecation: ���`` / ``错误: ÐÐ``）。

实测矩阵（控制台代码页 × 写入内容）：

| 代码页 | 写入内容 | 结果 |
|---|---|---|
| 936 | 原始 GBK 字节（旧行为） | **乱码** |
| 936 | UTF-8 字节（新行为） | 中文正常 |
| 65001 | 原始 GBK 字节（旧行为） | **乱码** |
| 65001 | UTF-8 字节（新行为） | 中文正常 |

→ **病根是「原始字节没解码」**，不是代码页。

现在改成：**逐行解码 → 统一按 UTF-8 写**。
- 解码顺序：UTF-8 → GB18030（GBK 超集）→ UTF-8 替换兜底；
- 控制台与日志文件都是 UTF-8，读取端也按 UTF-8 优先解。
"""

import io
import os
import subprocess
import sys
import time

COUNTDOWN_SECONDS = 20
try:
    # 测试里把它调短，免得每个用例都干等 20 秒；真实环境不设就是 20。
    COUNTDOWN_SECONDS = max(1, int(os.environ.get("AUTOBIZ_SERVICE_COUNTDOWN", "20")))
except Exception:
    COUNTDOWN_SECONDS = 20


def _console_write(data):
    """往控制台写字节 —— 没有控制台（隐藏档）就静默跳过。"""
    try:
        stream = getattr(sys.stdout, "buffer", None) or sys.stdout
        stream.write(data)
        stream.flush()
    except Exception:
        pass


def _say(text):
    """写自己的提示 —— **一律 UTF-8**。

    控制台代码页在批处理里已经切成 65001（UTF-8），
    这里再写 GBK 就会自己把自己写乱。
    """
    _console_write(text.encode("utf-8", "replace"))


def _decode(data):
    """子进程输出解码 —— **UTF-8 优先，解不动再按 GB18030**。

    ## 为什么不能「原样透传」

    子进程的输出编码不统一：老 JDK / maven 在中文 Windows 上按 **GBK** 写，
    JDK 18+ / 部分工具按 **UTF-8** 写。透传时控制台按自己的代码页解释 ——
    两边对不上，中文就是乱码（``Deprecation: ���`` / ``错误: ÐÐ``）。

    ## 顺序为什么是 UTF-8 在前

    GBK 的一对字节里第二个字节常常落在 ``0x40~0x7F`` —— 在 UTF-8 里
    **不是合法的后续字节**，所以 GBK 行按 UTF-8 解**会失败**，自然落到
    GB18030。只有两个字节都 ≥ ``0x80`` 的少数组合才会既合法又是 UTF-8，
    这种情况下按 UTF-8 解得到的也是能看的字，**不会炸**。

    ## 为什么可以逐行解

    GBK 的后续字节（``0x40~0xFE``）与 UTF-8 的后续字节（``0x80~0xBF``）
    **都不可能是 ``\\n``**，所以一个字符不会被 ``readline`` 切成两半。
    """
    if not data:
        return u""
    for encoding in ("utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except Exception:
            continue
    return data.decode("utf-8", "replace")


def _read_command(cmdfile):
    """读启动命令 —— **按 UTF-8 读**。

    父进程（``services.py``）就是按 UTF-8 写的，两边写死一致：
    命令里可能有中文路径，靠系统 locale 猜编码会两边错开
    （中文 Windows 上 locale 是 cp936，而写的时候是 UTF-8）。
    """
    handle = io.open(cmdfile, "r", encoding="utf-8", errors="replace")
    try:
        return handle.read().strip()
    finally:
        handle.close()


def _set_console_title(text):
    """设控制台窗口标题（Unicode）。

    **为什么不写在批处理里**：cmd 按 OEM 代码页读批处理，UTF-8 的中文会把
    行尾的换行吞掉，把**下一行（启动命令那行）并进 ``title``** ——
    实测 runner 根本没起来（退出码 9009），服务秒退。
    标题走 UTF-8 文件 + Windows Unicode API，绕开整条编码链路。

    设不上就算了 —— 标题只是给人看的，不影响服务。
    """
    if not text:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleTitleW(ctypes.c_wchar_p(text))
            return True
        except Exception:
            return False
    # POSIX：用 ANSI 转义序列设标题
    try:
        sys.stdout.write("\033]0;%s\007" % text)
        sys.stdout.flush()
        return True
    except Exception:
        return False


def main(argv):
    cmdfile = ""
    log_path = ""
    titlefile = ""
    token = ""
    index = 0
    while index < len(argv):
        token_value = argv[index]
        if token_value == "--cmdfile" and index + 1 < len(argv):
            cmdfile = argv[index + 1]
            index += 2
            continue
        if token_value == "--log" and index + 1 < len(argv):
            log_path = argv[index + 1]
            index += 2
            continue
        if token_value == "--titlefile" and index + 1 < len(argv):
            titlefile = argv[index + 1]
            index += 2
            continue
        if token_value == "--token" and index + 1 < len(argv):
            token = argv[index + 1]
            index += 2
            continue
        index += 1
    if not cmdfile or not os.path.isfile(cmdfile):
        _say("[service-console] 缺少命令文件\r\n")
        return 1
    command = _read_command(cmdfile)
    if not command:
        _say("[service-console] 命令为空\r\n")
        return 1

    # **这一轮专属的退出标记 / pid 文件** —— 每轮各写各的。
    # 上一轮的 cmd / runner 还活着时，写的是它自己那份，
    # **碰不到这一轮**（共用固定名时，它会把新一轮的标记写成 9009，
    #  托管层读到就误判「服务已退出」—— 能起来的服务被判失败）。
    suffix = ("." + token) if token else ""
    exit_path = (log_path + suffix + ".exit") if log_path else ""
    pid_path = (log_path + suffix + ".pid") if log_path else ""

    # **窗口标题** —— 让用户在任务栏上一眼认出「这是哪个服务」。
    if titlefile and os.path.isfile(titlefile):
        try:
            handle = io.open(titlefile, "r", encoding="utf-8", errors="replace")
            try:
                _set_console_title(handle.read().strip())
            finally:
                handle.close()
        except Exception:
            pass

    log = None
    if log_path:
        try:
            log = io.open(log_path, "ab", 0)
        except Exception:
            log = None

    _say("[service-console] 启动：%s\r\n" % command)
    try:
        process = subprocess.Popen(
            command, shell=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except Exception as error:
        _say("[service-console] 起不来：%s\r\n" % error)
        if log is not None:
            log.close()
        return 1

    # **服务子进程 pid 落盘** —— 托管层停服务时只杀服务子树，
    # 留下本 runner 把 20 秒倒计时走完再关窗（否则 taskkill /T 连窗口一起杀，
    # 倒计时就被拦腰砍断，用户看着像「没实现」）。
    if pid_path:
        try:
            pidfile = io.open(pid_path, "w", encoding="utf-8")
            try:
                pidfile.write(u"%s\n" % process.pid)
            finally:
                pidfile.close()
        except Exception:
            pass

    # **逐行 tee** —— 解码后同时写进控制台（stdout）和日志文件。
    #
    # 控制台与日志**都是 UTF-8**：
    # - 控制台：批处理里已经 ``chcp 65001``，写 UTF-8 字节才显示得对；
    # - 日志：读取端（``services._log_tail`` / 弹窗 / procinfo）
    #   统一按 UTF-8 优先解，两边对得上。
    try:
        while True:
            line = process.stdout.readline()
            if not line:
                break
            text = _decode(line)
            payload = text.encode("utf-8", "replace")
            _console_write(payload)
            if log is not None:
                try:
                    log.write(payload)
                except Exception:
                    pass
    finally:
        try:
            process.stdout.close()
        except Exception:
            pass
    code = process.wait()
    if log is not None:
        try:
            log.close()
        except Exception:
            pass

    # **退出标记** —— 托管层靠它立刻判 dead，不等倒计时。
    if exit_path:
        try:
            marker = io.open(exit_path, "w", encoding="utf-8")
            try:
                marker.write(u"%s\n" % code)
            finally:
                marker.close()
        except Exception:
            pass

    _say("\r\n[service-console] 服务已退出（exit %s）。窗口保留 %d 秒供查看日志。\r\n"
         % (code, COUNTDOWN_SECONDS))
    for remaining in range(COUNTDOWN_SECONDS, 0, -1):
        _say("\r[service-console] %2d 秒后关闭... " % remaining)
        time.sleep(1)
    _say("\r\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))