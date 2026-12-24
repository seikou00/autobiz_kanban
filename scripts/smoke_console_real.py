# -*- coding: utf-8 -*-
"""**真控制台回读验证** —— 真的开一个 cmd 窗口跑服务，再把窗口里的字读回来。

## 为什么非做不可

之前那版对照是**用管道接的 stdout** —— 管道里没有「代码页」这回事，
所以新旧读出来一样，看不出差别。

真正的乱码发生在**真控制台**上：
窗口有自己的代码页（中文 Windows 是 936/GBK），
子进程写的 UTF-8 字节被按 GBK 解释 → 满屏乱码。

所以这里必须：
1. 用**真 cmd 窗口**（``CREATE_NEW_CONSOLE``）跑 ``services.start()`` 的
   完整链路（批处理 → chcp → runner → 子进程）；
2. 用 Win32 ``ReadConsoleOutputCharacter`` **把窗口里的字读回来**；
3. 断言读回来的是**能看的中文**，不是乱码。

只用标准库 + ctypes，**要求 Python 3.7+**（Windows only）。
"""

import io
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import services  # noqa: E402

FAKE = u"""# -*- coding: utf-8 -*-
import sys, time
mode = sys.argv[1] if len(sys.argv) > 1 else "utf8"
for t in [u"中文测试：服务已启动", u"Deprecation: 警告", u"错误: 找不到符号"]:
    data = (t + u"\\n").encode("utf-8" if mode == "utf8" else "gb18030")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
time.sleep(60)
"""

MARKER = u"中文测试：服务已启动"


def read_console_text(hwnd, attach_pid):
    """把控制台窗口里的字读回来（屏幕缓冲区）。

    **必须先 ``AttachConsole(attach_pid)``** —— ``CONOUT$`` 指的是
    **本进程当前附着的那个控制台**；不附着就读的是我们自己的控制台
    （本脚本跑在宿主终端里 → 读到一片空白）。
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    kernel32.FreeConsole()
    if not kernel32.AttachConsole(int(attach_pid)):
        return u""

    h_buffer = kernel32.CreateFileW(
        "CONOUT$", 0x80000000, 0x3, None, 3, 0, None)
    if h_buffer == -1:
        kernel32.FreeConsole()
        return u""

    class SMALL_RECT(ctypes.Structure):
        _fields_ = [("Left", ctypes.c_short), ("Top", ctypes.c_short),
                    ("Right", ctypes.c_short), ("Bottom", ctypes.c_short)]

    class COORD(ctypes.Structure):
        _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

    class CHAR_INFO(ctypes.Structure):
        _fields_ = [("Char", wintypes.WCHAR), ("Attributes", wintypes.WORD)]

    class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
        _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD),
                    ("wAttributes", wintypes.WORD),
                    ("srWindow", SMALL_RECT),
                    ("dwMaximumWindowSize", COORD)]

    info = CONSOLE_SCREEN_BUFFER_INFO()
    kernel32.GetConsoleScreenBufferInfo(h_buffer, ctypes.byref(info))
    width = info.dwSize.X
    height = info.dwSize.Y
    # 只读有内容的那几行（从光标往上 30 行）
    top = max(0, info.dwCursorPosition.Y - 30)
    rows = min(height - top, 30)
    count = width * rows
    # **缓冲区必须是 WCHAR 数组** —— ReadConsoleOutputCharacterW 写的是
    # 纯字符（每个 2 字节），不是 CONSOLE_CELL_INFO（每个 4 字节）。
    # 用错结构体 → 读回来的是错位的字节（看着像乱码，其实是读法错了）。
    buffer = (ctypes.c_wchar * count)()
    read = wintypes.DWORD()
    kernel32.ReadConsoleOutputCharacterW(
        h_buffer, buffer, ctypes.c_ulong(count),
        COORD(0, top), ctypes.byref(read))
    chars = []
    for index in range(read.value):
        chars.append(buffer[index])
    kernel32.CloseHandle(h_buffer)
    kernel32.FreeConsole()
    return u"".join(chars)


def find_window_by_title(needle):
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _callback(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            if needle in buffer.value:
                found.append((hwnd, buffer.value))
        return True

    user32.EnumWindows(_callback, 0)
    return found


def main():
    if os.name != "nt":
        print(u"只支持 Windows")
        return 0
    workdir = tempfile.mkdtemp(prefix="autobiz-console-")
    feature_dir = os.path.join(workdir, ".autobizdevops", "features", "F1")
    os.makedirs(os.path.join(feature_dir, "review", "logs"))
    mode = os.environ.get("AUTOBIZ_TEST_MODE", "utf8")
    fake = os.path.join(workdir, "fake.py")
    with io.open(fake, "w", encoding="utf-8") as handle:
        handle.write(FAKE)

    title = services._console_title("backend")
    print(u"窗口标题应为：%s" % title)
    pid = 0
    try:
        # **完整链路**：批处理 → cmd → chcp → runner → 子进程
        record, message = services.start(
            feature_dir, "backend",
            u'"%s" "%s" %s' % (sys.executable, fake, mode),
            cwd=workdir, wait_url=None, wait_timeout=5,
            require_console=False)
        print(u"start(): %s" % message[:200])
        pid = record.get("pid") or 0

        # 等窗口出来 + 等中文打上去
        deadline = time.time() + 40
        window = None
        screen = u""
        while time.time() < deadline:
            found = find_window_by_title("autobiz")
            if found:
                window = found[0][0]
                try:
                    screen = read_console_text(window, pid)
                except Exception as error:
                    print(u"[read] 读控制台失败：%s" % error)
                if MARKER in screen:
                    break
            time.sleep(1.0)

        print(u"")
        print(u"=== 控制台窗口里的内容（截取）===")
        print(screen.replace(u"\x00", u" ")[:600])
        print(u"")
        ok = MARKER in screen
        print(u"[%s] 真控制台里读到中文「%s」" % ("PASS" if ok else "FAIL", MARKER))
        if not ok:
            # 顺便看看有没有典型乱码
            for junk in (u"锟", u"ï¿½", u"�", u"Ð", u"???"):
                if junk in screen:
                    print(u"     发现疑似乱码片段：%r" % junk)
        return 0 if ok else 1
    finally:
        try:
            if pid:
                services.kill(pid, None)
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
