# -*- coding: utf-8 -*-
"""**运行时生效配置 + fork=false 端口覆盖**的真跑验收。

这不是单测 —— 它**真的起一个 Spring Boot 服务**，验证两件事：

1. **fork=false 下覆盖必须走 ``spring-boot.run.arguments``**
   （``jvmArguments`` 在 fork=false 时被 Spring Boot 直接忽略）；
2. **服务起来后落一份运行时生效配置产物**
   （``review/evidence/runtime-config.json``），造数与端口一律以它为准，
   **版本回归测试实例豁免**。

## 怎么用

需要一个能跑起来的 Spring Boot 项目（含 ``pom.xml`` 与
``src/main/resources/application.properties``）。默认指向
``D:\\workspace\\auto\\_smoke_sb\\backend``，可用环境变量
``AUTODEV_SMOKE_PROJECT`` 覆盖。

    py -3 scripts\\smoke_runtime_config.py
"""

import io
import json
import os
import shutil
import socket
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import datasource, runtimeconfig, services  # noqa: E402

PROJECT = os.environ.get(
    "AUTODEV_SMOKE_PROJECT", r"D:\workspace\auto\_smoke_sb\backend")
PORT = 18093
AB_PORT = 18094
WAIT_TIMEOUT = float(os.environ.get("AUTODEV_SMOKE_TIMEOUT", "300"))

FAILURES = []


def check(label, ok, detail=""):
    """``detail`` 只在**失败**时打印（通过时打印反而会误读）。"""
    status = u"通过" if ok else u"**失败**"
    suffix = (u" —— " + detail) if (detail and not ok) else u""
    print(u"[%s] %s%s" % (status, label, suffix))
    if not ok:
        FAILURES.append(label)
    return ok


def port_listening(port, timeout=1.0):
    """这个端口有没有人在听。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex(("127.0.0.1", int(port))) == 0
    finally:
        sock.close()


def wait_port(port, seconds=60.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if port_listening(port):
            return True
        time.sleep(1.0)
    return False


def make_feature_dir():
    feature_dir = tempfile.mkdtemp(prefix="autodev-runtime-")
    os.makedirs(os.path.join(feature_dir, "review"), exist_ok=True)
    return feature_dir


def main():
    if not os.path.isfile(os.path.join(PROJECT, "pom.xml")):
        print(u"没有可用的 Spring Boot 项目：%s" % PROJECT)
        print(u"用环境变量 AUTODEV_SMOKE_PROJECT 指一个，或先按脚本头部说明造一个。")
        return 2

    feature_dir = make_feature_dir()
    print(u"feature 目录：%s" % feature_dir)
    print(u"项目目录：%s" % PROJECT)
    try:
        # ── 1. 命令里已有 fork=false：覆盖必须走应用参数 ──────────
        command = u"mvn -B spring-boot:run -Dspring-boot.run.fork=false"
        record, message = services.start(
            feature_dir, "backend", command, cwd=PROJECT,
            wait_url=u"http://localhost:%d/" % PORT,
            wait_timeout=WAIT_TIMEOUT,
            overrides=[("server.port", str(PORT))])
        print(u"启动说明：%s" % message)
        final_command = record.get("command") or u""
        print(u"最终命令：%s" % final_command)
        check(u"覆盖走的是 spring-boot.run.arguments",
              u"spring-boot.run.arguments" in final_command,
              u"命令里没有 spring-boot.run.arguments")
        check(u"没有把端口塞进 jvmArguments（fork=false 下会被忽略）",
              u"jvmArguments" not in final_command,
              u"命令里仍有 jvmArguments：%s" % final_command)
        check(u"服务就绪", bool(record.get("ready")),
              u"waitState=%s" % (record.get("waitState") or u"（空）"))
        check(u"应用真的监听了覆盖端口 %d" % PORT,
              port_listening(PORT),
              u"端口没人听 —— 覆盖没生效")

        # ── 2. 运行时生效配置产物 ────────────────────────────────
        product_path = os.path.join(feature_dir, "review", "evidence",
                                    "runtime-config.json")
        check(u"运行时配置产物已生成",
              os.path.isfile(product_path), product_path)
        payload = runtimeconfig.read_runtime_config(feature_dir)
        print(u"产物内容：%s" % json.dumps(
            payload, ensure_ascii=False, indent=2))
        check(u"产物里的端口是 %d" % PORT,
              runtimeconfig.port_of(payload) == str(PORT),
              u"实际记的是 %r" % runtimeconfig.port_of(payload))
        sources = runtimeconfig.datasources_of(payload)
        check(u"产物里有生效数据源", bool(sources),
              u"datasources 为空")
        check(u"数据源是配置文件里那个库（smoke_db）",
              any(u"smoke_db" in (item.get("database") or u"")
                  for item in sources),
              u"datasources=%s" % json.dumps(sources, ensure_ascii=False))
        check(u"产物里没有明文口令",
              u"smoke_pwd" not in json.dumps(payload, ensure_ascii=False),
              u"产物里出现了密码")

        # ── 3. 造数目标对着「运行时生效配置」比对 ────────────────
        targets = {
            "backend": {"path": PROJECT},
            "dataSources": [{"id": "wrong_db", "kind": "mysql",
                             "host": "10.0.0.9", "port": 3306,
                             "database": "other_db"}],
        }
        problems = datasource.check_data_sources(feature_dir, targets)
        messages = u"；".join(item.get("message") or u"" for item in problems)
        check(u"造数目标与运行时数据源对不上时报错",
              any(item.get("level") == u"error" for item in problems),
              messages[:200] or u"没有报出问题")
        check(u"报错说的是「运行时生效配置」而不是「仓库配置文件」",
              u"运行时生效配置" in messages, messages[:200])

        # 对得上的目标 → 不该报错
        good = {
            "backend": {"path": PROJECT},
            "dataSources": [{"id": "ok_db", "kind": "mysql",
                             "host": "127.0.0.1", "port": 3306,
                             "database": "smoke_db"}],
        }
        good_problems = datasource.check_data_sources(feature_dir, good)
        check(u"造数目标与运行时数据源对得上时不报错",
              not any(item.get("level") == u"error"
                      for item in good_problems),
              u"；".join(item.get("message") or u""
                        for item in good_problems)[:200])

        # ── 4. 版本回归测试实例豁免：不写运行时配置 ───────────────────────
        services.stop(feature_dir, "backend", force=True)
        time.sleep(2)
        if os.path.isfile(product_path):
            os.remove(product_path)
        record, message = services.start(
            feature_dir, "backend-ab-old", command, cwd=PROJECT,
            wait_url=u"http://localhost:%d/" % AB_PORT,
            wait_timeout=WAIT_TIMEOUT,
            overrides=[("server.port", str(AB_PORT))])
        check(u"版本回归测试实例服务起来了", bool(record.get("ready")),
              u"waitState=%s" % (record.get("waitState") or u"（空）"))
        check(u"版本回归测试实例不写运行时配置产物",
              not os.path.isfile(product_path),
              u"产物不该存在：%s" % product_path)
        services.stop(feature_dir, "backend-ab-old", force=True)
        time.sleep(2)

        # ── 5. 起失败 → 旧产物必须删掉（过期事实比没事实更糟） ────
        record, message = services.start(
            feature_dir, "backend", command, cwd=PROJECT,
            wait_url=u"http://localhost:%d/" % PORT,
            wait_timeout=WAIT_TIMEOUT,
            overrides=[("server.port", str(PORT))])
        check(u"再次起服务后产物重新生成",
              os.path.isfile(product_path), product_path)
        services.stop(feature_dir, "backend", force=True)
        time.sleep(2)
        # **起一个必失败的**（jar 不存在 → 进程秒退）
        record, message = services.start(
            feature_dir, "backend",
            u"java -jar %s" % os.path.join(PROJECT, "no-such.jar"),
            cwd=PROJECT, wait_url=u"http://localhost:%d/" % PORT,
            wait_timeout=60)
        check(u"起失败后旧产物被删掉（不再拿过期端口/库继续跑）",
              not os.path.isfile(product_path),
              u"产物还在：%s" % product_path)
        services.stop(feature_dir, "backend", force=True)
        time.sleep(2)
    finally:
        try:
            services.stop(feature_dir, force=True)
        except Exception:
            pass
        shutil.rmtree(feature_dir, ignore_errors=True)

    print(u"")
    if FAILURES:
        print(u"失败 %d 项：%s" % (len(FAILURES), u"、".join(FAILURES)))
        return 1
    print(u"全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
