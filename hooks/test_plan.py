# -*- coding: utf-8 -*-
"""**生成测试方案骨架** —— 把「跑之前该定下的事」落成 ``review/test-plan.md``。

**什么时候跑**：测试节点（dev.test）开始之前 —— 跑测试前先把方案写下来。

**它填什么**：有事实答案的部分（测什么、回归范围、阻塞项）**自动填**；
要判断的部分（判定标准、明确不测）**留空并标出来**，不替人编。

**默认不覆盖** —— 人写过的方案比脚本生成的强；要重来加 ``--force``。

## 用法

```bash
python hooks/test_plan.py --feature <feature> [--project-dir <目录>] [--force]
```

只用标准库，**要求 Python 3.7+**。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import plan_gen  # noqa: E402


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "force": False}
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
        if token == "--force":
            parsed["force"] = True
            index += 1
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
        emit(sys.stderr, "[test_plan] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[test_plan] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[test_plan] feature 目录不存在：%s\n" % feature_dir)
        return 1

    path, created = plan_gen.write_plan(feature_dir, force=args.get("force"))
    if not path:
        emit(sys.stderr, "[test_plan] 方案没落盘（写文件失败）\n")
        return 1
    if created:
        emit(sys.stdout, u"测试方案骨架已生成：%s\n" % path)
        emit(sys.stdout, u"\n补完标着 〔待补：…〕 的地方再跑测试 —— "
                         u"那几处是**要人判断的**（判定标准、明确不测什么）。\n")
    else:
        emit(sys.stdout, u"测试方案已经有了，没覆盖：%s\n" % path)
        emit(sys.stdout, u"要重来加 --force。\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit(sys.stderr, "[test_plan] 生成出错（已跳过）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
