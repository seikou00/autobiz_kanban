#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**服务看门狗** —— 到点没人管，就把服务停掉。

## 为什么需要它

服务有两条正常的停止路径：Stop hook（每轮收工）与 agent 显式调用
``stop_services.py``。但还有一条**不正常**的路径：

- 用户中途打断，宿主没发 Stop；
- 会话直接结束，宿主不再跑任何 hook；
- agent 走别的路，压根没想起停。

这时服务就**永远活着** —— 占着端口，下一次跑别的项目起不来。

看门狗是**不依赖 hook 的那一层兜底**：它在服务起来时同步起一个，
到期没人管就把服务停掉。服务被正常停了（登记变成 ``stopped``），
它自己就退出 —— 不会留下一堆常驻进程。

## 它怎么判断「没人管」

- 登记里这条服务已经不是 ``running`` / ``unhealthy`` → **有人停了它** → 看门狗退出；
- 登记里写着活跃状态、但进程早没了 → 自愈后退出；
- **闲置**（距「最近一次有人用它」）超过 TTL（默认 60 分钟）→ **停掉服务**，
  登记写明原因。

## 闲置 ≠ 活了多久（这条是踩过坑之后定的）

早先算的是**绝对存活时长** —— 服务起来满 60 分钟就被收掉。
实测踩过：test 节点跑了 3 小时，服务在**第 60 分钟**被看门狗砍掉，
后面的接口测试与页面端到端全变成「连接被拒」，agent 接着重试 →
又是一轮假失败 + 更多时间。

现在算的是**闲置时长**：从 ``lastUsedAt`` 起算。跑测试命令、探活、
端到端步骤都会刷新它（``services.touch``）→ 一直在用就不会被收。

另外**测试阶段正在进行时不按 TTL 停**（人在用），除非闲置超过
**绝对上限**（默认 240 分钟）—— 那是「整个宿主挂了」时的最终兜底。

## 用法

由 ``board_core/review/services.py`` 自动起，一般不用手动跑::

    python hooks/_service_watchdog.py --feature F1 --name backend --ttl-minutes 60

只用标准库，**要求 Python 3.7+**（由 py3 拉起 ——
进程不继承调用方的 stdout 管道，宿主读输出不会被拖住）。
"""

import io
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import services  # noqa: E402


def emit(stream, text):
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def emit_log(log_path, text):
    """把提示写进日志文件 —— **UTF-8**。

    ## 为什么看门狗要自己写日志

    它在 Windows 上是**直接起 python.exe**（不套 cmd.exe）——
    套 cmd 的话，cmd 没有 console，它起的 python 会被系统**新分配一个
    console**，用户眼前就多出一个黑窗口（截图里那个）。
    没有 cmd 就没有 ``>> log`` 重定向可用 → 日志只能自己写。

    路径可能带中文 → 编码写死 UTF-8，读取端也按 UTF-8 优先解。
    """
    if not log_path:
        return
    try:
        handle = io.open(log_path, "a", encoding="utf-8")
        try:
            handle.write(text)
            handle.flush()
        finally:
            handle.close()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "name": "service",
              "ttl_minutes": services.DEFAULT_TTL_MINUTES,
              "hard_ttl_minutes": services.DEFAULT_HARD_TTL_MINUTES,
              "interval": 15.0, "log": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--name" and index + 1 < len(argv):
            parsed["name"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--ttl-minutes" and index + 1 < len(argv):
            try:
                parsed["ttl_minutes"] = float(argv[index + 1])
            except ValueError:
                pass
            index += 2
            continue
        if token == "--hard-ttl-minutes" and index + 1 < len(argv):
            try:
                parsed["hard_ttl_minutes"] = float(argv[index + 1])
            except ValueError:
                pass
            index += 2
            continue
        if token == "--interval" and index + 1 < len(argv):
            try:
                parsed["interval"] = float(argv[index + 1])
            except ValueError:
                pass
            index += 2
            continue
        if token == "--log" and index + 1 < len(argv):
            parsed["log"] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        return 0
    project_dir = args.get("project_dir") or os.environ.get("PROJECT_DIR") or ""
    if not project_dir:
        return 0
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        return 0

    name = args.get("name") or "service"
    ttl = args.get("ttl_minutes")
    hard_ttl = args.get("hard_ttl_minutes")
    interval = max(1.0, args.get("interval") or 15.0)

    while True:
        registry = services.load_registry(feature_dir)
        item = services.find_service(registry, name)
        if item is None:
            return 0
        if item.get("status") not in services.ACTIVE_SERVICE_STATUSES:
            # **有人停过了** —— 看门狗没必要留着。
            return 0
        # **按闲置判定** —— 一直在用的服务不会被误收（见文件头说明）。
        expired, why = services.ttl_should_stop(feature_dir, item, ttl, hard_ttl)
        if expired:
            message = u"服务「%s」%s —— 没人管，停掉。\n" % (name, why)
            emit(sys.stdout, message)
            emit_log(args.get("log"), message)
            services.stop(feature_dir, name,
                          "超过闲置上限，看门狗停掉（%s）" % why, force=True)
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **看门狗自己出错就退出** —— 宁可没有兜底，也别它自己把机器拖住。
        message = "[watchdog] 出错（已退出）：%s\n" % error
        emit(sys.stderr, message)
        # **日志路径要重新解析一次** —— ``args`` 是 ``main`` 里的局部变量，
        # 这里（模块级异常处理）拿不到。
        try:
            emit_log(parse_args(sys.argv[1:]).get("log"), message)
        except Exception:
            pass
        sys.exit(0)
