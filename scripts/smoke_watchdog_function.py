# -*- coding: utf-8 -*-
"""**看门狗功能自检** —— 闲置到点它真的会停服务、并且写日志。

验的是「改了启动方式之后，看门狗**功能没坏**」：
- 到点真的停掉服务；
- 停掉的原因写进日志（看门狗自己写的那个文件）；
- 服务被正常停掉后，看门狗自己退出。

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

from board_core.review import services  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(u"[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                           (u" —— " + detail) if detail else u""))
    if not ok:
        failures.append(name)


def main():
    workdir = tempfile.mkdtemp(prefix="autobiz-wdfn-")
    feature_dir = os.path.join(workdir, ".autobizdevops", "features", "F1")
    os.makedirs(os.path.join(feature_dir, "review", "logs"))
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(300)"])
    try:
        # **时间戳是字符串**（``%Y-%m-%dT%H:%M:%S``）—— 登记表里就是这个格式，
        # 写数字的话 ``idle_minutes`` 读不出来 → 判定永远是「不闲置」。
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S",
                              time.localtime(time.time() - 600))
        services.save_registry(feature_dir, {"services": [{
            "name": "backend", "status": "running", "pid": sleeper.pid,
            "startedAt": stamp,
            # **lastUsedAt 往前推 10 分钟** → 闲置已超上限（ttl 给 1 分钟）
            "lastUsedAt": stamp,
        }]})
        pid, message = services.start_watchdog(feature_dir, "backend",
                                               ttl_minutes=1,
                                               interval_seconds=1.0)
        check(u"看门狗起来了", pid > 0, message)

        log_path = os.path.join(feature_dir, "review", "logs",
                                "service-backend.watchdog.log")
        # 等它停服务
        deadline = time.time() + 40
        stopped = False
        while time.time() < deadline:
            registry = services.load_registry(feature_dir)
            item = services.find_service(registry, "backend")
            if item and item.get("status") not in services.ACTIVE_SERVICE_STATUSES:
                stopped = True
                break
            time.sleep(0.5)
        check(u"看门狗把闲置服务停掉了", stopped)

        if os.path.isfile(log_path):
            with io.open(log_path, "rb") as handle:
                text = handle.read().decode("utf-8", "replace")
            check(u"看门狗日志里有中文说明",
                  u"没人管" in text, u"日志：%s" % text.strip()[:200])
        else:
            check(u"看门狗日志文件存在", False, u"路径：%s" % log_path)

        # 看门狗自己退出了吗
        time.sleep(2)
        check(u"看门狗自己退出了", not services.is_alive(pid))
    finally:
        try:
            sleeper.kill()
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)

    print(u"")
    if failures:
        print(u"失败 %d 项：%s" % (len(failures), u"、".join(failures)))
        return 1
    print(u"全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
