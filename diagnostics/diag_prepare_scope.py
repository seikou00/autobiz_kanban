#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""**分段计时** —— 定位 ``prepare_test.py --stage scope`` 把 60 秒预算吃在哪。

## 干什么用

宿主 execute 工具的默认超时是 60 秒，``prepare_test.py --stage scope`` 在
Java 大仓上跑不完就被杀掉（exit 124、无输出）。本脚本把那一段拆成若干
可单独计时的步骤，逐个跑一遍并报耗时，**不改任何插件代码**。

每个步骤都跑在**独立子进程**里并带超时 —— 某一步真的卡死（git hang）
只会让那一步记 ``TIMEOUT``，不会拖垮整轮诊断。

## 怎么用（在那台有 focusone 仓的机器上）

```powershell
python -X utf8 diagnostics\diag_prepare_scope.py `
  --plugin-root "C:\Users\80319179\.cmbcoworkagent\plugins\AutobizDevOps_Plugin_Kanban_fullstack" `
  --repo "D:\back3\LF39.18_WGFlow\focusone"
```

可选：

- ``--feature`` / ``--project-dir`` —— 给了就额外跑一遍**真实**的
  ``prepare_test.py --stage scope`` 端到端计时（超时 ``--full-timeout``，
  默认 900 秒），给出真实总时长。
- ``--keep-cache`` —— 不清临时目录里的旧缓存（默认会清，测冷启动）。
- ``--only <step>[,<step>...]`` —— 只跑指定步骤。

## 读结果

看最后那张表：``elapsed`` 超过 20 秒的步骤就是嫌疑人；
``BUDGET`` 列写 ``OVER`` 的意思是单步就已经吃掉 60 秒预算的一半以上。

各步骤对应关系：

===========================  ==========================================
步骤                          对应 prepare_test.py 里的哪一段
===========================  ==========================================
``repo_size``                 仓库体量基准（一次全仓 walk 要多久）
``git_status_untracked``      ``scan.collect_files`` 用的 git status
``git_status_tracked``        同上但不带 ``-uall``（对比用）
``git_diff_numstat``          ``scan._file_line_counts`` 用的 numstat
``repoexplore``               步骤 2：仓库探索（全仓 walk）
``scope_all_files``           步骤 3：``testscope._all_files``
``scope_changed_files``       步骤 3：``testscope._changed_files``
``callgraph_index``           影响分析：``callgraph.build_index``
``impact_find_apis``          影响分析：``impact.find_changed_apis``
``impact_callgraph``          影响分析：``find_apis_via_callgraph``
``impact_type_reference``     影响分析：``find_apis_via_type_reference``
``auth_clues``                ``probe.detect_auth_clues``
``workspace_fingerprint``     PostToolUse 的 digest guard 成本
``full_prepare_scope``        真实端到端（需 --feature/--project-dir）
===========================  ==========================================

只用标准库，**要求 Python 3.7+**。
"""

import argparse
import glob
import json
import os
import subprocess
import sys
import tempfile
import time

DEFAULT_TIMEOUT = 300

#: 步骤名 → 子进程超时（秒）
STEP_TIMEOUTS = {
    "repo_size": 600,
    "git_status_untracked": 300,
    "git_status_tracked": 300,
    "git_diff_numstat": 300,
    "repoexplore": 600,
    "scope_all_files": 600,
    "scope_changed_files": 300,
    "callgraph_index": 900,
    "impact_find_apis": 600,
    "impact_callgraph": 900,
    "impact_type_reference": 600,
    "auth_clues": 300,
    "workspace_fingerprint": 300,
    "full_prepare_scope": 900,
}

STEP_ORDER = [
    "repo_size",
    "git_status_untracked",
    "git_status_tracked",
    "git_diff_numstat",
    "repoexplore",
    "scope_all_files",
    "scope_changed_files",
    "callgraph_index",
    "impact_find_apis",
    "impact_callgraph",
    "impact_type_reference",
    "auth_clues",
    "workspace_fingerprint",
    "full_prepare_scope",
]


def emit(text):
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except Exception:
        pass


# ── 参数 ────────────────────────────────────────────────────────────────


def parse_args(argv):
    parsed = {
        "plugin_root": "",
        "repo": "",
        "feature": "",
        "project_dir": "",
        "keep_cache": False,
        "only": "",
        "full_timeout": 900,
        "step": "",
    }
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--plugin-root" and index + 1 < len(argv):
            parsed["plugin_root"] = argv[index + 1]
            index += 2
            continue
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1]
            index += 2
            continue
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1]
            index += 2
            continue
        if token == "--project-dir" and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1]
            index += 2
            continue
        if token == "--only" and index + 1 < len(argv):
            parsed["only"] = argv[index + 1]
            index += 2
            continue
        if token == "--full-timeout" and index + 1 < len(argv):
            try:
                parsed["full_timeout"] = int(argv[index + 1])
            except ValueError:
                pass
            index += 2
            continue
        if token == "--keep-cache":
            parsed["keep_cache"] = True
            index += 1
            continue
        if token == "--step" and index + 1 < len(argv):
            parsed["step"] = argv[index + 1]
            index += 2
            continue
        index += 1
    return parsed


# ── 公共工具 ────────────────────────────────────────────────────────────


def plugin_path(plugin_root):
    if plugin_root not in sys.path:
        sys.path.insert(0, plugin_root)
    return plugin_root


def run_git(repo_root, args, timeout=180):
    """跑一条 git 命令 → ``(耗时秒, 退出码, stdout 字节数)``。"""
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root] + list(args),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout, check=False)
        return time.perf_counter() - start, proc.returncode, len(proc.stdout)
    except Exception as error:
        return time.perf_counter() - start, -1, str(error)


def shared_state_path():
    """步骤之间传递「改动文件列表」的临时文件。"""
    return os.path.join(tempfile.gettempdir(), "autobizdevops-diag-state.json")


def load_shared_state():
    try:
        with open(shared_state_path(), "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (IOError, OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_shared_state(payload):
    try:
        with open(shared_state_path(), "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
    except (IOError, OSError):
        pass


# ── 单个步骤 ────────────────────────────────────────────────────────────


def step_repo_size(repo, _shared):
    """一次全仓 walk 的成本 + 仓库体量。"""
    start = time.perf_counter()
    files = 0
    java_files = 0
    java_bytes = 0
    total_bytes = 0
    skip_dirs = (".git", "node_modules", "target", "build", "dist", ".idea",
                 "__pycache__", ".gradle", "venv", ".venv", "out")
    for root, dirs, names in os.walk(repo):
        dirs[:] = [name for name in dirs if name not in skip_dirs]
        for name in names:
            files += 1
            try:
                size = os.path.getsize(os.path.join(root, name))
            except OSError:
                size = 0
            total_bytes += size
            if name.lower().endswith(".java"):
                java_files += 1
                java_bytes += size
    elapsed = time.perf_counter() - start
    return {
        "elapsed": elapsed,
        "info": {
            "files": files,
            "javaFiles": java_files,
            "javaMB": round(java_bytes / 1024.0 / 1024.0, 1),
            "totalMB": round(total_bytes / 1024.0 / 1024.0, 1),
            "note": "这就是一次全仓 walk 的耗时 —— 插件里这一步要做 2~4 次",
        },
    }


def step_git_status_untracked(repo, _shared):
    """``scan.collect_files`` 用的那条 git status。"""
    elapsed, code, size = run_git(
        repo, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    return {
        "elapsed": elapsed,
        "info": {"exitCode": code, "stdoutBytes": size,
                 "note": "collect_files 用的是这条；-uall 会列出每个未跟踪文件"},
    }


def step_git_status_tracked(repo, _shared):
    """不带 ``-uall`` 的对照。"""
    elapsed, code, size = run_git(repo, ["status", "--porcelain=v1", "-z"])
    return {
        "elapsed": elapsed,
        "info": {"exitCode": code, "stdoutBytes": size,
                 "note": "对照：省掉 -uall 快多少"},
    }


def step_git_diff_numstat(repo, _shared):
    """``scan._file_line_counts`` 用的那条。"""
    elapsed, code, size = run_git(repo, ["diff", "--numstat", "HEAD"])
    return {
        "elapsed": elapsed,
        "info": {"exitCode": code, "stdoutBytes": size},
    }


def step_repoexplore(repo, shared):
    """prepare 步骤 2。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import repoexplore
    start = time.perf_counter()
    result = repoexplore.explore_repo(repo, "backend")
    elapsed = time.perf_counter() - start
    return {
        "elapsed": elapsed,
        "info": {"launch": len(result.get("launch") or []),
                 "port": result.get("port") or 0,
                 "notes": len(result.get("notes") or [])},
    }


def step_scope_all_files(repo, shared):
    """prepare 步骤 3 的 ``_all_files``。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import testscope
    start = time.perf_counter()
    files = testscope._all_files(repo)
    elapsed = time.perf_counter() - start
    return {"elapsed": elapsed, "info": {"files": len(files)}}


def step_scope_changed_files(repo, shared):
    """prepare 步骤 3 的 ``_changed_files``。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import testscope
    start = time.perf_counter()
    files = testscope._changed_files(repo)
    elapsed = time.perf_counter() - start
    payload = load_shared_state()
    payload["changedFiles"] = list(files)
    save_shared_state(payload)
    return {"elapsed": elapsed, "info": {"changedFiles": len(files)}}


def step_callgraph_index(repo, shared):
    """影响分析里最重的一段：全仓 Java 索引。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import callgraph
    start = time.perf_counter()
    index = callgraph.build_index(repo)
    elapsed = time.perf_counter() - start
    return {
        "elapsed": elapsed,
        "info": {
            "scannedFiles": getattr(index, "scanned_files", 0),
            "truncated": bool(getattr(index, "truncated", False)),
            "reason": getattr(index, "reason", ""),
            "note": "**只在进程内缓存**（callgraph._INDEX_CACHE）—— "
                    "换个进程就重建，这多半就是每次重试都超时的元凶",
        },
    }


def step_impact_find_apis(repo, shared):
    """``impact.find_changed_apis``。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import impact
    changed = load_shared_state().get("changedFiles") or []
    start = time.perf_counter()
    apis = impact.find_changed_apis(repo, changed)
    elapsed = time.perf_counter() - start
    return {"elapsed": elapsed, "info": {"apis": len(apis or [])}}


def step_impact_callgraph(repo, shared):
    """``impact.find_apis_via_callgraph``。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import impact
    changed = load_shared_state().get("changedFiles") or []
    start = time.perf_counter()
    apis, notes = impact.find_apis_via_callgraph(repo, changed)
    elapsed = time.perf_counter() - start
    return {"elapsed": elapsed, "info": {"apis": len(apis), "notes": len(notes)}}


def step_impact_type_reference(repo, shared):
    """``impact.find_apis_via_type_reference`` —— 调用链没认出入口时才走。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import impact
    changed = load_shared_state().get("changedFiles") or []
    start = time.perf_counter()
    apis, notes = impact.find_apis_via_type_reference(repo, changed)
    elapsed = time.perf_counter() - start
    return {"elapsed": elapsed, "info": {"apis": len(apis), "notes": len(notes)}}


def step_auth_clues(repo, shared):
    """``probe.detect_auth_clues``。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import probe
    changed = load_shared_state().get("changedFiles") or []
    start = time.perf_counter()
    clues = probe.detect_auth_clues(repo, changed)
    elapsed = time.perf_counter() - start
    return {"elapsed": elapsed,
            "info": {"items": len((clues or {}).get("items") or [])}}


def step_workspace_fingerprint(repo, shared):
    """PostToolUse 的 digest guard 成本。"""
    plugin_path(shared["plugin_root"])
    from board_core.review import postverify
    start = time.perf_counter()
    postverify.workspace_fingerprint(repo)
    elapsed = time.perf_counter() - start
    return {
        "elapsed": elapsed,
        "info": {"note": "verified_digest_guard 每次 execute 之后都会算一次"},
    }


def step_full_prepare_scope(repo, shared):
    """真实端到端：跑一遍 ``prepare_test.py --stage scope``。"""
    plugin_root = shared["plugin_root"]
    feature = shared.get("feature") or ""
    project_dir = shared.get("project_dir") or ""
    if not feature or not project_dir:
        return {"elapsed": 0.0,
                "info": {"skipped": "没给 --feature/--project-dir，跳过端到端"}}
    command = [sys.executable, "-X", "utf8",
               os.path.join(plugin_root, "hooks", "prepare_test.py"),
               "--feature", feature, "--stage", "scope", "--backend", repo]
    env = dict(os.environ)
    env["PROJECT_DIR"] = project_dir
    env["PLUGIN_WORKSPACE"] = project_dir
    start = time.perf_counter()
    try:
        proc = subprocess.run(command, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=shared["full_timeout"],
                              env=env)
        elapsed = time.perf_counter() - start
        text = proc.stdout.decode("utf-8", "replace") if proc.stdout else ""
        return {
            "elapsed": elapsed,
            "info": {"exitCode": proc.returncode,
                     "outputTail": text[-1500:] if text else "(无输出)"},
        }
    except subprocess.TimeoutExpired:
        elapsed = time.perf_counter() - start
        return {"elapsed": elapsed,
                "info": {"exitCode": "TIMEOUT",
                         "outputTail": "超过 %s 秒仍未结束" % shared["full_timeout"]}}


STEP_FUNCS = {
    "repo_size": step_repo_size,
    "git_status_untracked": step_git_status_untracked,
    "git_status_tracked": step_git_status_tracked,
    "git_diff_numstat": step_git_diff_numstat,
    "repoexplore": step_repoexplore,
    "scope_all_files": step_scope_all_files,
    "scope_changed_files": step_scope_changed_files,
    "callgraph_index": step_callgraph_index,
    "impact_find_apis": step_impact_find_apis,
    "impact_callgraph": step_impact_callgraph,
    "impact_type_reference": step_impact_type_reference,
    "auth_clues": step_auth_clues,
    "workspace_fingerprint": step_workspace_fingerprint,
    "full_prepare_scope": step_full_prepare_scope,
}


# ── 缓存清理 ────────────────────────────────────────────────────────────


def clear_caches():
    """清掉插件写在临时目录里的仓库级缓存 —— 测冷启动。"""
    pattern = os.path.join(tempfile.gettempdir(), "autobizdevops-*.json")
    removed = []
    for path in glob.glob(pattern):
        try:
            os.remove(path)
            removed.append(os.path.basename(path))
        except OSError:
            continue
    return removed


# ── 驱动 ────────────────────────────────────────────────────────────────


def run_one(step, shared, limit):
    """跑一个步骤（子进程 + 超时）→ 结果行。"""
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", os.path.abspath(__file__),
             "--step", step,
             "--plugin-root", shared["plugin_root"], "--repo", shared["repo"]],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=limit)
    except subprocess.TimeoutExpired:
        return {"step": step, "elapsed": time.perf_counter() - start,
                "status": "TIMEOUT", "info": {}}
    text = proc.stdout.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not text:
        err = proc.stderr.decode("utf-8", "replace").strip()[-600:]
        return {"step": step, "elapsed": time.perf_counter() - start,
                "status": "ERROR", "info": {"stderr": err}}
    try:
        payload = json.loads(text.splitlines()[-1])
    except ValueError:
        return {"step": step, "elapsed": time.perf_counter() - start,
                "status": "ERROR", "info": {"stdout": text[-600:]}}
    payload["step"] = step
    payload.setdefault("status", "OK")
    return payload


def main(argv):
    args = parse_args(argv)
    if args["step"]:
        shared = {
            "plugin_root": args["plugin_root"],
            "repo": args["repo"],
            "feature": args["feature"],
            "project_dir": args["project_dir"],
            "full_timeout": args["full_timeout"],
        }
        func = STEP_FUNCS.get(args["step"])
        if not func:
            emit("未知步骤：%s\n" % args["step"])
            return 2
        payload = func(args["repo"], shared)
        payload["elapsed"] = round(payload.get("elapsed") or 0.0, 3)
        emit(json.dumps(payload, ensure_ascii=False) + "\n")
        return 0

    if not args["plugin_root"] or not args["repo"]:
        emit("用法：--plugin-root <插件目录> --repo <后端仓库路径>\n")
        return 2
    if not os.path.isdir(args["repo"]):
        emit("仓库路径不存在：%s\n" % args["repo"])
        return 2

    steps = STEP_ORDER
    if args["only"]:
        wanted = [item.strip() for item in args["only"].split(",") if item.strip()]
        steps = [item for item in STEP_ORDER if item in wanted]

    if not args["keep_cache"]:
        removed = clear_caches()
        if removed:
            emit("已清理临时缓存（冷启动）：%s\n" % u"、".join(removed))

    shared = {
        "plugin_root": args["plugin_root"],
        "repo": args["repo"],
        "feature": args["feature"],
        "project_dir": args["project_dir"],
        "full_timeout": args["full_timeout"],
    }

    emit("\n仓库：%s\n插件：%s\n\n" % (args["repo"], args["plugin_root"]))
    results = []
    for step in steps:
        limit = STEP_TIMEOUTS.get(step, DEFAULT_TIMEOUT)
        result = run_one(step, shared, limit)
        results.append(result)
        flag = "TIMEOUT" if result.get("status") == "TIMEOUT" else (
            "ERROR" if result.get("status") == "ERROR" else "")
        emit("  · %-24s %7.1fs %s\n" % (
            step, result.get("elapsed") or 0.0, flag))

    emit("\n──────── 结果明细 ────────\n")
    for item in results:
        emit("\n[%s]  %.1fs  %s\n" % (
            item.get("step"), item.get("elapsed") or 0.0,
            item.get("status") or "OK"))
        info = item.get("info") or {}
        for key in sorted(info):
            value = info[key]
            if isinstance(value, str) and len(value) > 300:
                value = value[:300] + u" …"
            emit("    %s: %s\n" % (key, value))

    total = sum(item.get("elapsed") or 0.0 for item in results)
    emit("\n──────── 汇总（预算 60s） ────────\n")
    emit("  全部步骤合计：%.1fs\n" % total)
    for item in results:
        elapsed = item.get("elapsed") or 0.0
        budget = "OVER" if elapsed > 20 else ("warn" if elapsed > 8 else "ok")
        emit("    %-24s %7.1fs  %s\n" % (
            item.get("step"), elapsed, budget))
    emit("\n  判读：单步 > 20s 记 OVER —— 它一个人就能吃掉 60 秒预算的大半；"
         "多步叠加超过 60s 就是这次 124 的成因。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
