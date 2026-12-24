# -*- coding: utf-8 -*-
"""**证据自检** —— 把「证据这块有没有毛病」一次性点出来。

**什么时候跑**：测试节点（dev.test）跑完、刷新最终版报告**之前** ——
先看看还差什么，别等报告出来才发现证据是空的。

**它查四类**（都是确定性的，不用模型）：

1. **浏览器产物** —— 每条用例有没有写「要完成的页面」、截图在不在、能不能解码、
   顶层计数跟用例条数对不对得上、登录是不是用户手动做的（有没记 ``manualSteps``）；
2. **未执行用例** —— 每条有没有写「哪条没跑、为什么」；``blockedBy`` 指回的资源
   **是不是真的没就绪**（拿豁免糊不过去）；
3. **证据齐不齐** —— 这个仓库该有的几类证据（编译 / 单测 / E2E）拿到没有；
4. **总结数字对账** —— 节点总结里写的「X 通过 / Y 失败」跟收编到的产物对不对得上。

**只报事实，不改证据** —— 缺什么、错什么说清楚，改不改是人的决定。

## 用法

```bash
python hooks/evidence_check.py --feature <feature> [--project-dir <目录>] [--repo <仓库根>]
```

只用标准库，**要求 Python 3.7+**。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import evcheck  # noqa: E402
from board_core.review import node_scope  # noqa: E402
from board_core.review import postverify_actions  # noqa: E402
from board_core.review import testscope  # noqa: E402

#: **输出超过这个字符数就只回摘要** —— 宿主会截断过长的输出，
#: 截断后 agent 什么也没看到（实测踩过：342 条问题刷屏、输出超 80KB 被截断）。
MAX_OUTPUT_CHARS = 20000


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": "", "node": ""}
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
        if token == "--node" and index + 1 < len(argv):
            parsed["node"] = argv[index + 1].strip()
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


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[evidence_check] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[evidence_check] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[evidence_check] feature 目录不存在：%s\n" % feature_dir)
        return 1

    repo_root = resolve_repo_root(args, feature_dir) or ""
    extended_failed = False
    extended_error = u""
    if repo_root and os.path.isdir(repo_root):
        try:
            postverify_actions.run_extended_checks(feature_dir, repo_root, stage="test",
                                                  write_coverage=True)
        except Exception as error:
            extended_failed = True
            extended_error = u"%s" % error
            emit(sys.stderr, "[evidence_check] 代码后验证内部异常：%s\n" % error)
    # **节点口径** —— 没显式传 ``--node`` 就按当前 checkpoint 推：
    # 命令行脚本拿不到 session_id，但 feature 的 state.json 里有 checkpoint。
    # 推不出来就按旧的全量口径走（宁可多查，别把门禁削弱）。
    node_id = args.get("node") or ""
    if not node_id:
        try:
            node_id = node_scope.current_node(feature_dir)
        except Exception:
            node_id = ""
    result = evcheck.check_all(feature_dir, repo_root, node_id)
    if node_id:
        emit(sys.stdout, u"（本次按节点口径自检：%s）\n" % node_id)

    if extended_failed:
        result.setdefault("problems", []).append({
            "area": "代码后验证", "level": evcheck.ERROR,
            "message": u"代码后验证内部异常：%s" % (extended_error or u"原因未写"),
        })
    # **先落盘，再输出** —— 输出过长要改成只回摘要，摘要里要写明清单在哪。
    path = evcheck.write_report(feature_dir, result)
    if not path:
        emit(sys.stderr, "[evidence_check] 自检结果落盘失败：review/selfcheck.json\n")
        return 1
    text = evcheck.summarize(result)
    if len(text) > MAX_OUTPUT_CHARS:
        # **太长就只回摘要** —— 输出会被宿主截断，截断后 agent 什么也没看到
        # （实测踩过：342 条问题刷屏、输出超 80KB 被截断）。
        text = evcheck.summarize(result, max_chars=MAX_OUTPUT_CHARS)
        text += u"\n\n（输出过长，只回摘要；完整 %d 条见 %s）" % (
            len(result.get("problems") or []) + len(result.get("notes") or []),
            path)
    emit(sys.stdout, text + u"\n")
    emit(sys.stdout, u"\n自检结果已落盘：%s\n" % path)

    problems = result.get("problems") or []
    errors = [item for item in problems if item.get("level") == evcheck.ERROR]
    if errors:
        emit(sys.stdout, u"**%d 处要改** —— 改完再刷新报告，别把缺的证据写成有。\n"
                 % len(errors))
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **自检跑不起来必须失败** —— 不能把内部异常当成通过。
        import traceback
        emit(sys.stderr, "[evidence_check] 自检出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)
