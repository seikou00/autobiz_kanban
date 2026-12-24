# -*- coding: utf-8 -*-
"""**算这次改动影响到哪些页面** —— 落盘给人和 agent 照着做端到端。

**什么时候跑**：测试节点（dev.test）开始之前，端到端要动笔之前。

**为什么要有这个入口**：端到端测试最容易变成「随手点几个页面」——
因为**没人说得清该点哪里**。改了后端一个接口，前端哪个页面受影响、
该走哪个菜单，从代码里能确定的部分先算出来，落成一份候选清单：

```
<FEATURE_DIR>/review/impact-analysis.json
```

脚本给的是**候选**（``source`` 写 ``auto``）：菜单路径与按钮**要人 / agent
补全**，补完把 ``source`` 改成 ``agent``。定位不到的写进 ``notes``，
**不编页面**。

**用法**

```
python hooks/impact_analysis.py --feature <feature> [--project-dir <目录>] [--repo <仓库根>]
```

只用标准库，**要求 Python 3.7+**。
"""

import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import impact  # noqa: E402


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


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[impact_analysis] 没给 feature（--feature 或 FEATURE_ID）"
                         "—— 跳过影响分析\n")
        return 0
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[impact_analysis] 认不出项目目录（PROJECT_DIR / "
                         "PLUGIN_WORKSPACE）—— 跳过影响分析\n")
        return 0
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[impact_analysis] feature 目录不存在：%s"
                         "—— 跳过影响分析\n" % feature_dir)
        return 0

    # **走带缓存的那条路** —— 影响分析要对 Java 仓库做调用链反查，
    # 单次实测能超过 60 秒（宿主前台默认时限，会被 kill 成 exit 124）。
    # 准备阶段已经算过一次时，这次直接复用缓存；没算过就照常算，
    # 但**这次算完的会被下一次复用**。
    payload, path = impact.cached_compute_impact(
        feature_dir, backend_repo=args.get("repo") or "")

    backend = payload.get("backend") or {}
    frontend = payload.get("frontend") or {}
    apis = backend.get("changedApis") or []
    pages = frontend.get("affectedPages") or []

    emit(sys.stdout, "改动影响分析：\n")
    emit(sys.stdout, "  后端（%s）：抽到 %d 个接口\n"
                     % (backend.get("repoRoot") or "未指定仓库", len(apis)))
    for item in apis[:20]:
        emit(sys.stdout, "    · %s %s —— %s:%s\n"
                         % (item.get("method") or "", item.get("path") or "",
                            item.get("file") or "", item.get("line") or 0))
    if len(apis) > 20:
        emit(sys.stdout, "    …… 还有 %d 个\n" % (len(apis) - 20))
    emit(sys.stdout, "  前端（%s）：改了 %d 个文件，定位到 %d 个候选页面\n"
                     % (frontend.get("repoRoot") or "未指定仓库",
                        len(frontend.get("changedFiles") or []), len(pages)))
    for page in pages[:20]:
        emit(sys.stdout, "    · %s —— %s\n"
                         % (page.get("page") or "", page.get("note") or ""))
    if len(pages) > 20:
        emit(sys.stdout, "    …… 还有 %d 个\n" % (len(pages) - 20))
    for note in payload.get("notes") or []:
        emit(sys.stdout, "  · %s\n" % note)

    if path:
        emit(sys.stdout, "\n影响分析已落盘：%s\n" % path)
        emit(sys.stdout, "菜单与按钮脚本补不了 —— 补完把 source 改成 agent，"
                         "端到端才知道该进哪个菜单、点哪个按钮。\n")
    else:
        emit(sys.stdout, "\n影响分析没落盘（写文件失败）—— 上面这份就是。\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **算影响分析失败不该把流程卡死** —— 说清楚原因，放行。
        import traceback
        emit(sys.stderr, "[impact_analysis] 算影响分析出错（已跳过）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
