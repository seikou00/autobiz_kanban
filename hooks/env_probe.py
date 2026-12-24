# -*- coding: utf-8 -*-
"""**环境资源只读探测** —— 跑一遍「资源建好没有」，落 ``review/evidence/env-probe.json``。

**什么时候跑**：测试节点（dev.test）开始之前 —— 跑测试前先确认环境资源就绪，
别拿没建好的表测出一堆假绿。

**为什么要有这个入口**：以前这一步靠 agent 手工查、手工写产物 ——
抄错一行状态，报告就把「没建好」说成「已就绪」。这里把探测**确定性地跑一遍**：
读 ``review/test-targets.json`` 里每条资源的 ``probe`` 定义 → 执行只读检查 →
落盘 ``review/evidence/env-probe.json``。

**没写 ``probe`` 定义的资源不会被猜成已就绪** —— 脚本会点名它没法自动探测，
状态仍是「未探测」（仍按未就绪算）。要给这类资源一个确定结论，就在清单里补
``probe`` 定义，或手工写 ``env-probe.json`` 并写明探测方式。

## 用法

```bash
python hooks/env_probe.py --feature <feature> [--project-dir <目录>] [--repo <仓库根>]
```

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import envprobe  # noqa: E402
from board_core.review import testscope  # noqa: E402


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": ""}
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
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1].strip()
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


def resolve_repo_root(args, feature_dir):
    """代码仓库根 —— ``--repo`` 优先，其次后端那一份。"""
    if args.get("repo"):
        return os.path.normpath(args["repo"])
    targets = testscope.read_targets(feature_dir)
    backend = targets.get("backend") or {}
    root = backend.get("path")
    if isinstance(root, testscope.STRING_TYPES) and root.strip():
        return os.path.normpath(root.strip())
    return None


def _record_probe(feature_dir, resource_count, skipped_count, duration=0.0):
    """把「环境资源探测」这一步记进耗时账本（记不上也不影响流程）。"""
    try:
        from board_core.review import timeline
        timeline.record(feature_dir, u"环境资源探测", phase="env",
                        status=timeline.STATUS_OK,
                        duration_seconds=duration,
                        detail=u"探测 %d 项资源（%d 项探不了）"
                               % (resource_count, skipped_count))
        timeline.render_markdown(feature_dir)
    except Exception:
        pass


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[env_probe] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[env_probe] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[env_probe] feature 目录不存在：%s\n" % feature_dir)
        return 1

    repo_root = resolve_repo_root(args, feature_dir) or ""

    # **清单里一条资源都没有** —— 不是错误，是这次不涉及这类资源。
    targets = testscope._read_targets_payload(feature_dir)
    resources = targets.get("envResources")
    if not isinstance(resources, list) or not resources:
        emit(sys.stdout, "这次改动不涉及要手工创建的环境资源 —— 不用探测。\n")
        return 0

    started = time.time()
    payload, path = envprobe.probe_resources(feature_dir, repo_root)
    skipped = envprobe.unprobeable_resources(feature_dir)

    # **记进耗时账本** —— 探测也是一步（有时环境资源多，探测本身就要几分钟）。
    _record_probe(feature_dir, len(payload.get("resources") or []),
                  len(skipped), time.time() - started)

    emit(sys.stdout, u"环境资源探测（只读）：\n")
    emit(sys.stdout, envprobe.summarize(payload, skipped) + u"\n")

    ready = [item for item in (payload.get("resources") or [])
             if item.get("ready") is True]
    pending = [item for item in (payload.get("resources") or [])
               if item.get("ready") is not True]

    if pending:
        emit(sys.stdout, u"\n**%d 项未就绪** —— 先跑流水线建好再测；"
                         u"等不了就把受影响的用例记「未执行」+ 原因"
                         u"（review/evidence/skipped-tests.json），**不 mock**。\n"
                 % len(pending))
    if skipped:
        emit(sys.stdout, u"\n**%d 项没法自动探测** —— 清单里补 probe 定义，"
                         u"或手工查完写进 review/evidence/env-probe.json"
                         u"（写明探测方式）。没探测过一律按未就绪算。\n" % len(skipped))

    if path:
        emit(sys.stdout, u"\n探测结果已落盘：%s\n" % path)
    else:
        emit(sys.stdout, u"\n探测结果没落盘（写文件失败）—— 上面这份就是。\n")

    if ready and not pending:
        emit(sys.stdout, u"环境资源全部就绪，可以开跑。\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **探测失败不该把流程卡死** —— 说清楚原因，放行（未探测 = 未就绪）。
        import traceback
        emit(sys.stderr, "[env_probe] 探测出错（已跳过）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
