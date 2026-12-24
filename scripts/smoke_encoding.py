# -*- coding: utf-8 -*-
"""**编码链路的真跑验证** —— 不是「单测全绿」，是**真的起一个会输出中文的服务**。

## 验什么

1. **控制台不乱码**：起一个子进程，分别用 UTF-8 与 GBK 输出中文，
   经过 runner 之后**控制台与日志文件里都是能看的中文**。
2. **日志读回来不乱码**：``services._log_tail`` 读同一份日志，中文正确。
3. **看门狗不多开窗口**：起看门狗 → 检查它**没有**分配可见 console。

只用标准库，**要求 Python 3.7+**。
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

from board_core.review import cmdutil  # noqa: E402
from board_core.review import services  # noqa: E402

RUNNER = os.path.join(ROOT, "hooks", "_service_console.py")
WATCHDOG = os.path.join(ROOT, "hooks", "_service_watchdog.py")

# 一个会输出中文的「假服务」—— 两种编码都来一份。
FAKE_SERVICE = u"""
# -*- coding: utf-8 -*-
import sys, time
mode = sys.argv[1]
texts = [u"中文测试：服务已启动", u"Deprecation: 警告", u"错误: 找不到符号"]
for text in texts:
    if mode == "utf8":
        sys.stdout.buffer.write((text + u"\\n").encode("utf-8"))
    else:
        sys.stdout.buffer.write((text + u"\\n").encode("gb18030"))
    sys.stdout.buffer.flush()
time.sleep(30)
"""

failures = []


def check(name, ok, detail=""):
    print(u"[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           (u" —— " + detail) if detail else u""))
    if not ok:
        failures.append(name)


def run_runner(mode, workdir):
    """起 runner → 让它跑假服务 → 收日志。"""
    cmdfile = os.path.join(workdir, "cmd-%s.txt" % mode)
    with io.open(cmdfile, "w", encoding="utf-8") as handle:
        handle.write(u'"%s" "%s" %s' % (sys.executable,
                                        os.path.join(workdir, "fake.py"), mode))
    log_path = os.path.join(workdir, "service-%s.log" % mode)
    if os.path.exists(log_path):
        os.remove(log_path)
    env = dict(os.environ)
    env["AUTOBIZ_SERVICE_COUNTDOWN"] = "1"
    process = subprocess.Popen(
        [sys.executable, RUNNER, "--cmdfile", cmdfile, "--log", log_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
        cwd=workdir)
    # 等日志里出现内容
    deadline = time.time() + 20
    while time.time() < deadline:
        if os.path.isfile(log_path) and os.path.getsize(log_path) > 0:
            break
        time.sleep(0.3)
    time.sleep(1.0)
    process.kill()
    try:
        out, _err = process.communicate(timeout=10)
    except Exception:
        out = b""
    return log_path, out


def main():
    workdir = tempfile.mkdtemp(prefix="autobiz-enc-")
    try:
        fake = os.path.join(workdir, "fake.py")
        with io.open(fake, "w", encoding="utf-8") as handle:
            handle.write(FAKE_SERVICE)

        for mode in ("utf8", "gbk"):
            log_path, console_out = run_runner(mode, workdir)

            # ① 日志文件里必须有中文，且不能是乱码
            with io.open(log_path, "rb") as handle:
                raw = handle.read()
            text = cmdutil.decode_log_bytes(raw)
            ok_utf8 = u"中文测试：服务已启动" in text
            ok_gbk = u"Deprecation: 警告" in text
            check(u"[%s] 日志文件里的中文正确" % mode,
                  ok_utf8 and ok_gbk,
                  u"内容前 80 字：%s" % text[:80].replace(u"\n", u" / "))

            # ② 控制台输出也是中文（runner 写的是 UTF-8 字节）
            console_text = cmdutil.decode_log_bytes(console_out)
            check(u"[%s] 控制台输出里的中文正确" % mode,
                  u"中文测试：服务已启动" in console_text,
                  u"控制台前 80 字：%s" % console_text[:80].replace(u"\n", u" / "))

            # ③ services._log_tail 读回来也要正确
            tail = services._log_tail(log_path, max_lines=20, max_chars=4000)
            check(u"[%s] services._log_tail 读回来是中文" % mode,
                  u"中文测试：服务已启动" in tail,
                  u"尾巴：%s" % tail[:80].replace(u"\n", u" / "))

        # ④ 看门狗：**不能多分配一个可见窗口**
        feature_dir = os.path.join(workdir, ".autobizdevops", "features", "F1")
        os.makedirs(os.path.join(feature_dir, "review", "logs"))
        watchdog_log = os.path.join(feature_dir, "review", "logs",
                                    "service-backend.watchdog.log")
        # **先登记一条「在跑」的服务** —— 看门狗只盯着登记里的服务，
        # 没有登记它看一眼就退出了（那正是它的设计）。
        sleeper = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"])
        services.save_registry(feature_dir, {"services": [{
            "name": "backend",
            "status": "running",
            "pid": sleeper.pid,
            "startedAt": time.time(),
            "lastUsedAt": time.time(),
        }]})
        pid, message = services.start_watchdog(feature_dir, "backend",
                                               ttl_minutes=60,
                                               interval_seconds=1.0)
        check(u"看门狗起来了", pid > 0, message)
        if pid:
            time.sleep(3.0)
            alive = services.is_alive(pid)
            check(u"看门狗进程还活着", alive, u"pid %s" % pid)
            # **有没有窗口** —— 用窗口枚举看它是不是有可见 console
            has_window = _has_console_window(pid)
            check(u"看门狗没有分配可见控制台窗口", not has_window,
                  u"pid %s 有窗口=%s" % (pid, has_window))
            services.kill(pid, None)
        try:
            sleeper.kill()
        except Exception:
            pass
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    print(u"")
    if failures:
        print(u"失败 %d 项：%s" % (len(failures), u"、".join(failures)))
        return 1
    print(u"全部通过")
    return 0


def _has_console_window(pid):
    """这个进程有没有**可见的控制台窗口**（EnumWindows + 标题里的 pid）。"""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _callback(hwnd, _lparam):
            pid_value = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_value))
            if pid_value.value == int(pid):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buffer, length + 1)
                    found.append(buffer.value)
            return True

        user32.EnumWindows(_callback, 0)
        return bool(found)
    except Exception as error:
        print(u"[watch] 窗口枚举失败：%s" % error)
        return False


if __name__ == "__main__":
    sys.exit(main())
