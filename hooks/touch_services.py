#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**给在跑的服务续命** —— 刷新「最近一次有人用它」。

## 为什么需要它

服务托管的兜底看门狗按**闲置时长**判定「没人管」：
距「最近一次有人用它」超过闲置上限（默认 60 分钟）就把服务收掉。

- 跑测试命令、探活、起服务等待期间，插件脚本会**自动**续命；
- 但**浏览器端到端**是宿主 agent 在点（插件脚本不参与），
  一段长端到端中间没人调插件脚本 → 闲置计时一直涨 → 服务被中途收掉
  （实测：test 节点 3 小时，服务在第 60 分钟被看门狗砍掉，
  后面的接口测试与页面端到端全变成「连接被拒」）。

所以：**长时间端到端开始前、以及每跑完一段用例，调一次这个脚本**。

## 用法

```bash
python "<插件根目录>/hooks/touch_services.py" --feature "<特性名>" \
    [--name backend] [--note "端到端第 3 组用例"]
```

不给 ``--name`` = 所有还在跑的服务都续命。

只用标准库，**Python 3.7+**。
"""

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


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "name": "", "note": ""}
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
        if token == "--note" and index + 1 < len(argv):
            parsed["note"] = argv[index + 1].strip()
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
    feature = (args.get("feature") or os.environ.get("FEATURE_ID") or "").strip()
    if not feature:
        emit(sys.stderr, "[touch_services] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[touch_services] 认不出项目目录"
                        "（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[touch_services] feature 目录不存在：%s\n" % feature_dir)
        return 1
    touched = services.touch(feature_dir, args.get("name") or None,
                             args.get("note") or "")
    if touched:
        emit(sys.stdout, "已续命 %d 个服务：%s\n"
             % (len(touched), "、".join([str(item) for item in touched])))
    else:
        emit(sys.stdout, "没有在跑的服务需要续命。\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **续命失败不该把流程卡死** —— 服务还在，只是闲置计时没刷新。
        import traceback
        emit(sys.stderr, "[touch_services] 出错（已跳过）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
