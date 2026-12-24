# -*- coding: utf-8 -*-
"""**控制台编码矩阵** —— 弄清「乱码到底是谁造成的」，并守住修复。

## 为什么要这个脚本

控制台乱码有两个**看起来都像**的原因：

1. 控制台代码页不对（中文 Windows 是 936）；
2. 写进控制台的字节没解码（maven / 老 JDK 输出 GBK，Python 按 UTF-8 解释）。

实测矩阵（控制台代码页 × 写入内容）：

| 代码页 | 写入内容 | 结果 |
|---|---|---|
| 936 | 原始 GBK 字节（旧行为） | **乱码** |
| 936 | UTF-8 字节（新行为） | 中文正常 |
| 65001 | 原始 GBK 字节（旧行为） | **乱码** |
| 65001 | UTF-8 字节（新行为） | 中文正常 |

→ **病根是「原始字节没解码」**，跟代码页无关（Python 往控制台写走
``WriteConsoleW``，字节一律按 UTF-8 解释）。

这个脚本把这个结论**钉住** —— 以后谁再动编码链路，这里会立刻变红。

## 为什么在控制台**内部**读

跨进程读控制台要 ``AttachConsole``，在部分环境挂不上（实测返回 0）。
在控制台**内部**读自己的 ``CONOUT$`` 不需要附加动作 → 可靠。

做法：批处理起一个 Python，它
1. 按指定方式往 stdout（= 控制台）写；
2. 读**自己这个控制台**的屏幕缓冲区；
3. 把读到的内容写进文件；外面读那个文件。

只用标准库，**要求 Python 3.7+**（Windows only）。
"""

import io
import os
import shutil
import subprocess
import sys
import tempfile

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
for _entry in (ROOT, _HERE):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

MARKER = u"中文测试：服务已启动"

# **在控制台内部跑的脚本** —— 参数：结果文件 / 写入方式
INNER = u'''# -*- coding: utf-8 -*-
import ctypes, io, sys, time
from ctypes import wintypes

out_file = sys.argv[1]
how = sys.argv[2]

TEXTS = [u"中文测试：服务已启动", u"Deprecation: 警告", u"错误: 找不到符号"]

# ① 按指定方式往控制台写
for text in TEXTS:
    if how == "raw-gbk":
        # **旧行为**：子进程的原始 GBK 字节，原样写进控制台
        sys.stdout.buffer.write((text + u"\\n").encode("gb18030"))
    else:
        # **新行为**：解码后按 UTF-8 写
        sys.stdout.buffer.write((text + u"\\n").encode("utf-8"))
    sys.stdout.buffer.flush()
time.sleep(0.4)

# ② 读自己这个控制台的屏幕缓冲区
kernel32 = ctypes.windll.kernel32
handle = kernel32.CreateFileW("CONOUT$", 0x80000000, 0x3, None, 3, 0, None)
screen = u""
if handle != -1:
    class SMALL_RECT(ctypes.Structure):
        _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                    ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]

    class COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
        _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD),
                    ("wAttributes", wintypes.WORD), ("srWindow", SMALL_RECT),
                    ("dwMaximumWindowSize", COORD)]

    info = CONSOLE_SCREEN_BUFFER_INFO()
    kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info))
    width = info.dwSize.X
    top = max(0, info.dwCursorPosition.Y - 10)
    rows = min(info.dwSize.Y - top, 10)
    count = width * rows
    buffer = (ctypes.c_wchar * count)()
    read = wintypes.DWORD()
    kernel32.ReadConsoleOutputCharacterW(handle, buffer, ctypes.c_ulong(count),
                                         COORD(0, top), ctypes.byref(read))
    screen = u"".join(buffer[index] for index in range(read.value))
    kernel32.CloseHandle(handle)

io.open(out_file, "w", encoding="utf-8").write(screen)
'''

failures = []


def check(name, ok, detail=""):
    print(u"[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           (u" —— " + detail) if detail else u""))
    if not ok:
        failures.append(name)


def run_case(workdir, codepage, how):
    result = os.path.join(workdir, "out-%s-%s.txt" % (codepage, how))
    inner = os.path.join(workdir, "inner.py")
    batch = os.path.join(workdir, "b-%s-%s.cmd" % (codepage, how))
    with io.open(batch, "w", encoding="ascii") as handle:
        handle.write(u"@echo off\r\nchcp %s >nul\r\n"
                     u'"%s" "%s" "%s" %s\r\n'
                     % (codepage, sys.executable, inner, result, how))
    # **``start /wait``** —— 内层 cmd 拿到**新控制台**，stdout 才是那个控制台。
    # 直接 Popen 的话 stdout 继承父进程 → 写出去的东西不在控制台里
    # （实测：控制台一片空白，还以为没修好）。
    subprocess.call(["cmd.exe", "/c", "start", "/wait", "",
                     "cmd.exe", "/c", batch],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not os.path.isfile(result):
        return u""
    with io.open(result, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def main():
    if os.name != "nt":
        print(u"只支持 Windows")
        return 0
    workdir = tempfile.mkdtemp(prefix="autobiz-cpmatrix-")
    inner = os.path.join(workdir, "inner.py")
    with io.open(inner, "w", encoding="utf-8") as handle:
        handle.write(INNER)
    try:
        print(u"代码页   写入内容             读出中文   屏幕内容")
        print(u"-" * 78)
        results = {}
        for codepage in ("936", "65001"):
            for how in ("raw-gbk", "raw-utf8"):
                screen = run_case(workdir, codepage, how)
                results[(codepage, how)] = screen
                label = (u"原始GBK字节(旧行为)" if how == "raw-gbk"
                         else u"UTF-8字节(新行为)")
                print(u"%-8s %-20s %-9s %s"
                      % (codepage, label, u"是" if MARKER in screen else u"否",
                         screen.replace(u"\x00", u" ").strip()[:40]))
        print(u"")

        # ① 新行为在**两种代码页**下都要正常
        for codepage in ("936", "65001"):
            check(u"代码页 %s 下 UTF-8 字节正常显示" % codepage,
                  MARKER in results[(codepage, "raw-utf8")])
        # ② 旧行为（原始 GBK 字节）在两种代码页下**都乱码** ——
        #    这就是「病根是缺解码、不是代码页」的证据
        for codepage in ("936", "65001"):
            check(u"代码页 %s 下原始 GBK 字节乱码（印证病根）" % codepage,
                  MARKER not in results[(codepage, "raw-gbk")])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    print(u"")
    if failures:
        print(u"失败 %d 项：%s" % (len(failures), u"、".join(failures)))
        return 1
    print(u"全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
