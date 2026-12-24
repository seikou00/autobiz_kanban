#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**服务还活着吗** —— 「端口在听」不等于「服务可用」。

## 为什么要有它

本次实测踩过：后端起来约 5 分钟后**彻底挂死** ——

- 端口仍 ``LISTENING``；
- ``netstat`` 上 ``127.0.0.1:8080`` 的 ``ESTABLISHED`` 堆到 21 条；
- 所有请求都超时（15s / 25s / 60s 都不通）；
- **服务日志一条新记录都没有**（连 404 探针都打不进去）。

根因是鉴权链上的**外部依赖调用没有短超时兜底**，Tomcat 线程被逐个占满。
这种状态用「端口有没有 HTTP 应答」判不出来 —— **第一次还应答、之后全超时**。

所以这个脚本分三态：

| 状态 | 含义 | 处置 |
|---|---|---|
| ``alive`` | 有 HTTP 应答（401 / 404 也算**活**） | 继续测 |
| ``hung`` | **连上了但不应答**（端口在听、线程池没了） | **先重启服务**，别在废服务上跑测试 |
| ``refused`` | 端口没人听 | 服务没起来 |

## 用法

```bash
python "<插件根目录>/hooks/check_service.py" --feature "<特性名>"
python "<插件根目录>/hooks/check_service.py" --feature "<特性名>" --name backend
python "<插件根目录>/hooks/check_service.py" --feature "<特性名>" --url "http://localhost:8080/api/health"
```

- 不给 ``--name`` 就查登记表里**所有还在跑**的服务；
- 不给 ``--url`` 就用登记表里的 ``waitUrl``；
- 退出码：**0 = 都活着**；**1 = 有服务不可用**（半死或没起来）。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys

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


def emit_json(payload):
    emit(sys.stdout, json.dumps(payload, ensure_ascii=False, indent=2) + u"\n")


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "name": "", "url": "",
              "attempts": 2, "timeout": 8.0}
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
        if token == "--url" and index + 1 < len(argv):
            parsed["url"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--attempts" and index + 1 < len(argv):
            try:
                parsed["attempts"] = max(1, int(argv[index + 1].strip()))
            except Exception:
                pass
            index += 2
            continue
        if token == "--timeout" and index + 1 < len(argv):
            try:
                parsed["timeout"] = float(argv[index + 1].strip())
            except Exception:
                pass
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[check_service] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[check_service] 认不出项目目录（PROJECT_DIR / "
                         "PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[check_service] feature 目录不存在：%s\n" % feature_dir)
        return 1

    # **显式给了 --url** → 就查它（不依赖登记表）。
    explicit_url = (args.get("url") or "").strip()
    targets = []
    if explicit_url:
        targets.append({"name": args.get("name") or u"(命令行给的地址)",
                        "url": explicit_url})
    else:
        registry = services.load_registry(feature_dir)
        wanted = (args.get("name") or "").strip()
        for item in services.services_of(registry):
            if wanted and item.get("name") != wanted:
                continue
            url = (item.get("waitUrl") or "").strip()
            if not url:
                continue
            # **已经停掉的、失败的不查** —— 查了也没意义。
            if item.get("stoppedAt") or item.get("status") in ("failed", "stopped"):
                continue
            targets.append({"name": item.get("name") or u"(未命名)",
                            "url": url,
                            "pid": item.get("pid") or 0})

    if not targets:
        emit_json({"ok": False,
                   "reason": u"没有可查的服务（登记表里没有在跑、且带 waitUrl 的服务）",
                   "results": []})
        return 1

    results = []
    healthy = True
    for target in targets:
        url = target.get("url")
        health = services.verify_service_stable(
            url, attempts=args.get("attempts") or 2, gap_seconds=1.0,
            timeout=args.get("timeout") or 8.0)
        state = health.get("state") or services.PROBE_ERROR
        ok = bool(health.get("ok"))
        if not ok:
            healthy = False
        results.append({
            "name": target.get("name"),
            "url": url,
            "state": state,
            "ok": ok,
            "detail": health.get("detail") or u"",
            "probes": health.get("probes") or [],
        })

    payload = {
        "ok": healthy,
        "checkedAt": services._now(),
        "results": results,
    }
    if not healthy:
        states = set(item.get("state") for item in results)
        if services.PROBE_HUNG in states:
            payload["advice"] = (
                u"**有服务「端口在听但不应答」** —— 这是半死状态"
                u"（常见根因：外部依赖调用没有短超时兜底，线程池被占满；"
                u"表现是请求全部超时、日志不再输出）。\n"
                u"**先重启服务再继续跑测试** —— 在废服务上跑只会得到一堆超时，"
                u"看起来像测试的问题，其实服务已经废了。")
        elif services.PROBE_REFUSED in states:
            payload["advice"] = (
                u"**有服务端口没人听** —— 服务没起来（或已经退出）。\n"
                u"先看服务日志确认启动失败原因，别直接跑测试 —— "
                u"连不上的服务上跑测试只会得到一片连接错误。")
        else:
            payload["advice"] = (
                u"**有服务探活出错** —— 看 detail 里的最后一条错误；"
                u"确认地址对不对、服务日志有没有异常。")
    emit_json(payload)
    return 0 if healthy else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, "[check_service] 检查出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
