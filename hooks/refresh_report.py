#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**重出报告** —— 补完证据之后刷新报告，**不重扫代码**。

## 为什么要有它

补完 ``review/delivery.json`` 或 ``review/evidence/`` 之后，报告页
**不会自己长出来** —— 它是生成那一刻的快照。原来的办法是重跑
``hooks/run_review.py``，但那会**重新扫一遍代码**、覆盖 ``review/review.json``、
换掉 runId —— 证据与代码的对应关系就断了。

这个脚本只做渲染：

- 读 feature 目录里现有的 ``flow.json`` / ``review/review.json``；
- 重新算一遍交付报告模型（**会重新收编证据**）；
- 重写 ``review.html`` / ``CODE_REVIEW.md`` / ``AI_DELIVERY_REPORT.md`` / ``.json``。

**不动** ``review/review.json``（检视原始结果保持原样，runId 不变）。

## 用法

```
python hooks/refresh_report.py --feature <feature> [--project-dir <目录>]
```

只用标准库，**要求 Python 3.7+**。
"""

import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core.review import report as review_report  # noqa: E402 - 需要先改 sys.path


def emit(stream, text):
    try:
        stream.write(text)
        return
    except UnicodeEncodeError:
        pass
    except Exception:
        return
    try:
        stream.write(text.encode("utf-8"))
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": ""}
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
        index += 1
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PROJECT_CODE") or "")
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
        emit(sys.stderr, "[refresh_report] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[refresh_report] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[refresh_report] feature 目录不存在：%s\n" % feature_dir)
        return 1

    # **与 run_review.py 互斥** —— 两者都写同一批产物（review.html 等）。
    # 拿不到锁说明另一个进程正在改这份报告，等一下再来，别交叉写出半张页面。
    # 锁拿不到就报错退出，**不降级成无锁写** —— 无锁写出来的页面可能与
    # 状态文件对不上，比报错更糟。
    try:
        with review_report.report_lock(feature_dir):
            written = review_report.refresh_artifacts(feature_dir)
    except ValueError as error:
        emit(sys.stderr, "[refresh_report] %s\n" % error)
        return 1

    if not written:
        emit(sys.stdout, "没有可刷新的产物（这次还没跑过检视？）—— "
                         "先跑一次 `hooks/run_review.py`。\n")
        return 0
    emit(sys.stdout, "报告已重出（未重扫代码）：\n")
    for path in written:
        emit(sys.stdout, "  %s\n" % path)
    emit(sys.stdout, "\n补完证据后不需要再跑 run_review.py —— "
                     "runId 与 review/review.json 都没动。\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback

        emit(sys.stderr, "[refresh_report] 脚本出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        sys.exit(1)
