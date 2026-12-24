# -*- coding: utf-8 -*-
"""**算本次该测什么** —— 从代码改动推出测试范围，落盘给人和 agent 照着跑。

**什么时候跑**：测试节点（dev.test）开始之前。编码跑完检视时也会顺带算一次
（只有后端，因为那时还没问用户前/后端路径）。

**为什么要有这个入口**：测试范围如果临场决定，同一个改动两次跑出的测试面
可能完全不一样，报告里也就没法对账。范围**确定性地算出来**，落成一份文件：

```
<FEATURE_DIR>/review/test-scope.json
```

里面写清：改了哪些文件、落在哪些模块、对应哪些测试文件（**只认仓库里
真实存在的**）、改动里哪些**没有对应测试**、建议跑什么命令。

**前后端两个仓库**：路径从 ``<FEATURE_DIR>/review/test-targets.json`` 读
（技能交互时问用户得到的）。读不到就不编 —— 只算后端。

## 用法

```
python hooks/test_scope.py --feature <feature> [--project-dir <目录>] [--repo <仓库根>]
```

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import scan  # noqa: E402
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


def _read_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return None
    try:
        return json.load(handle)
    except Exception:
        return None
    finally:
        handle.close()


def find_repo_root(args, feature_dir):
    """代码仓库根。

    优先 ``--repo``；否则从各节总结里的 ``repoRoot`` 取（agent 写总结时给了就有）；
    再否则看 ``test-targets.json`` 里后端那一份。
    """
    if args.get("repo"):
        return os.path.normpath(args["repo"])
    summaries_dir = os.path.join(feature_dir, "summaries")
    if os.path.isdir(summaries_dir):
        for name in sorted(os.listdir(summaries_dir)):
            if not name.endswith(".json"):
                continue
            payload = _read_json(os.path.join(summaries_dir, name))
            if not isinstance(payload, dict):
                continue
            body = payload.get("section") if isinstance(payload.get("section"), dict) else payload
            if isinstance(body, dict):
                root = body.get("repoRoot")
                if isinstance(root, testscope.STRING_TYPES) and root.strip():
                    return os.path.normpath(root.strip())
    targets = testscope.read_targets(feature_dir)
    backend = targets.get("backend") or {}
    root = backend.get("path")
    if isinstance(root, testscope.STRING_TYPES) and root.strip():
        return os.path.normpath(root.strip())
    return None


def changed_files(repo_root):
    """仓库里本次改动的文件（相对路径，正斜杠）。"""
    if not repo_root or not os.path.isdir(repo_root):
        return []
    try:
        collected = scan.collect_files(repo_root)
    except Exception:
        return []
    files = []
    for item in collected or []:
        path = item.get("path")
        status = item.get("status")
        if not path:
            continue
        if status == "deleted":
            continue  # 删掉的文件没有内容可测
        files.append(path)
    return files


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit(sys.stderr, "[test_scope] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit(sys.stderr, "[test_scope] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit(sys.stderr, "[test_scope] feature 目录不存在：%s\n" % feature_dir)
        return 1

    targets = testscope.read_targets(feature_dir)
    backend_repo = ""
    backend = targets.get("backend") or {}
    if isinstance(backend.get("path"), testscope.STRING_TYPES):
        backend_repo = backend["path"].strip()
    frontend_repo = ""
    frontend = targets.get("frontend") or {}
    if isinstance(frontend.get("path"), testscope.STRING_TYPES):
        frontend_repo = frontend["path"].strip()

    if not backend_repo:
        backend_repo = find_repo_root(args, feature_dir) or ""
    if not frontend_repo and not args.get("repo"):
        # 用户只问了一个仓库时，那一个就是后端。
        pass

    scope, path = testscope.compute_scope(feature_dir,
                                      backend_repo=backend_repo,
                                      frontend_repo=frontend_repo)

    emit(sys.stdout, "本次测试范围（按代码改动算的）：\n")
    for key, caption in (("backend", "后端"), ("frontend", "前端")):
        part = scope.get(key)
        if not part:
            if key == "frontend" and not frontend_repo:
                emit(sys.stdout, "  %s：没有指定仓库路径 —— 跳过"
                                 "（要测前端的话，先问用户路径并写进 "
                                 "review/test-targets.json）\n" % caption)
            continue
        emit(sys.stdout, "  %s（%s）：\n" % (caption, part.get("repoRoot") or ""))
        for module in part.get("modules") or []:
            emit(sys.stdout, "    · %s —— 改了 %d 个文件\n"
                             % (module.get("name") or "(仓库根)",
                                len(module.get("changedFiles") or [])))
            for test_file in module.get("tests") or []:
                emit(sys.stdout, "        对应测试：%s\n" % test_file)
            for command in module.get("commands") or []:
                emit(sys.stdout, "        建议命令：`%s`\n" % command)
        untested = part.get("untested") or []
        if untested:
            emit(sys.stdout, "    **这些改动没有对应测试文件**（%d 处）：\n" % len(untested))
            for item in untested[:20]:
                emit(sys.stdout, "        %s\n" % item)
            if len(untested) > 20:
                emit(sys.stdout, "        …… 还有 %d 处\n" % (len(untested) - 20))
        # **要不要扩大回归范围** —— 静态看不全依赖图，所以是提示（由人判断）。
        for hint in part.get("regressionHints") or []:
            if not isinstance(hint, dict):
                continue
            emit(sys.stdout, "    **%s 建议扩大回归** —— %s\n"
                             % (hint.get("module") or "",
                                hint.get("reason") or ""))
            emit(sys.stdout, "        %s\n" % (hint.get("suggestion") or ""))

    # **环境资源就绪情况** —— 跑测试前先只读探测，别拿没建好的表测。
    try:
        conditions = testscope.read_conditions(feature_dir)
        pending = testscope.env_resources_pending(conditions)
        unchecked = testscope.env_resources_unchecked(conditions)
    except Exception:
        conditions = {}
        pending = []
        unchecked = []
    resources = conditions.get("envResources") or []
    if resources:
        if pending:
            emit(sys.stdout, "\n  **环境资源 %d 项未就绪**（跑测试前先只读探测）：\n"
                             % len(pending))
            for item in pending:
                emit(sys.stdout, "    · %s —— %s\n"
                                 % (item.get("name") or "",
                                    item.get("howToCreate")
                                    or item.get("check") or ""))
                if item.get("state") == "unchecked":
                    emit(sys.stdout, "        **还没探测过** —— 探测结果落进 "
                                     "review/evidence/env-probe.json\n")
            emit(sys.stdout, "    没建好就把受影响用例记「未执行」+ 原因"
                             "（review/evidence/skipped-tests.json），**不 mock**。\n")
        else:
            emit(sys.stdout, "\n  环境资源 %d 项已就绪（探测时间 %s）\n"
                             % (len(resources),
                                conditions.get("envProbeCheckedAt") or "未记录"))
    if unchecked and pending:
        emit(sys.stdout, "  （其中 %d 项还没探测过 —— 没探测就当没就绪，不猜）\n"
                         % len(unchecked))

    if path:
        emit(sys.stdout, "\n范围已落盘：%s\n" % path)
        emit(sys.stdout, "报告里会写清「测了什么、哪些改动没测到」—— "
                         "跑完把证据产物落进 review/evidence/ 就行。\n")
        emit(sys.stdout, "跑之前把「测什么 / 判定标准 / 明确不测 / 回归范围 / 阻塞项」"
                         "写进 review/test-plan.md。\n")
    else:
        emit(sys.stdout, "\n范围没落盘（写文件失败）—— 上面这份就是。\n")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **算范围失败不该把流程卡死** —— 说清楚原因，放行。
        import traceback
        emit(sys.stderr, "[test_scope] 算测试范围出错（已跳过）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(0)
