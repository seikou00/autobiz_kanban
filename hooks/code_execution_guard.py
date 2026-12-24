#!/usr/bin/env python3
"""Enforce Code production compilation and Batch UTest validation boundaries.

The fixed Code Workflow gives backend implementation a production-only
compile gate before task completion; behavioral tests and other validation
belong to UTest. Prompt wording is not sufficient by itself: an implementation
or review agent can still run broader commands. This pre-tool hook identifies
active Code task worktrees and fixed-workflow Batch worktrees. A Batch may run
validation only after Review passed and while its durable ``test`` stage is
running. Active Code/repair tasks may compile production sources, and read-only
version/help queries are allowed. Review never inherits Code compile authority.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PureWindowsPath
from typing import Any


ACTIVE_CODE_RUN_STATUSES = frozenset({"started", "in_progress", "implementation_recording"})
GUARD_VERSION = "code-stage-v3"
FRONTEND_VALIDATION_TOOLS = {"vite", "webpack", "tsc", "vue-tsc", "eslint", "jest", "vitest", "pytest"}

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
HOOKS_ROOT = ROOT / "hooks"
if str(HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(HOOKS_ROOT))

from hooks.code_dialogue_ownership import FIX_ID, code_dialogue_threads, read_code_dialogues

try:
    from hooks.code_shell_analysis import analyze_script, normalize_path, absolute_path, executable, Invocation, _tokens
    from hooks.path_utils import path_within, resolve_local_path, resolve_path, same_path
except ImportError:  # Direct hook execution from the plugin hooks directory.
    from code_shell_analysis import analyze_script, normalize_path, absolute_path, executable, Invocation, _tokens
    from path_utils import path_within, resolve_local_path, resolve_path, same_path

# Keep this focused on executable validation entrypoints rather than generic
# commands such as git or package-manager inspection.
FORBIDDEN_COMMAND_RE = re.compile(
    r"(?:"
    r"(?<![\w.-])(?:mvn(?:\.cmd)?|mvnw(?:\.cmd)?|gradle(?:\.bat)?|gradlew(?:\.bat)?)(?![\w.-])"
    r"|(?<![\w.-])(?:npm|pnpm|yarn)(?:\.cmd)?\s+(?:(?:run|exec)\s+)?(?:build|compile|typecheck|lint|test|check)(?![\w.-])"
    r"|(?<![\w.-])(?:npx\s+)?(?:vite|webpack|tsc|vue-tsc|eslint|jest|vitest|pytest)(?![\w.-])"
    r"|(?<![\w.-])go\s+(?:build|test|vet)(?![\w.-])"
    r"|(?<![\w.-])cargo\s+(?:build|check|test|clippy)(?![\w.-])"
    r")",
    re.IGNORECASE,
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(payload.get("tool_input") or payload.get("input"))


def _command(payload: dict[str, Any], tool_input: dict[str, Any]) -> str:
    for value in (
        tool_input.get("command"),
        tool_input.get("cmd"),
        tool_input.get("script"),
        payload.get("command"),
        payload.get("cmd"),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _workspace_root() -> Path | None:
    plugin_workspace = str(os.environ.get("PLUGIN_WORKSPACE", "") or "").strip()
    project = str(os.environ.get("PROJECT_DIR", "") or os.environ.get("PROJECT_CODE", "") or "").strip()
    if not plugin_workspace or not project or "/" in project or "\\" in project:
        return None
    return (Path(plugin_workspace).expanduser() / project).resolve(strict=False)


def _feature_dir() -> Path | None:
    workspace = _workspace_root()
    feature = str(os.environ.get("FEATURE_ID", "") or "").strip()
    if workspace is None or not feature:
        return None
    return workspace / ".autobizdevops" / "features" / feature


def _superseded_dialogue_batch(payload: dict[str, Any]) -> str | None:
    session = payload.get("session_id") or os.environ.get("SESSION_ID")
    feature_dir = _feature_dir()
    if not session or feature_dir is None:
        return None
    try:
        entries = read_code_dialogues(feature_dir).get("batches", {})
        return next((batch_id for batch_id, entry in entries.items()
                     if session in code_dialogue_threads(entry)[:-1]), None)
    except (OSError, ValueError, AttributeError, TypeError):
        return None


def _normalize_path(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    return normalize_path(raw.strip().strip('"').strip("'"))


def _code_workspaces(*, active_only: bool = True) -> dict[str, list[dict[str, str]]]:
    feature_dir = _feature_dir()
    if feature_dir is None:
        return {}

    active: dict[str, list[dict[str, str]]] = {}
    for run_path in feature_dir.glob(".task-runs/*/*.json"):
        try:
            state = json.loads(run_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(state, dict) or (active_only and state.get("status") not in ACTIVE_CODE_RUN_STATUSES):
            continue
        identity = "{}:{}".format(
            state.get("taskId", run_path.parent.name),
            state.get("runId", run_path.stem),
        )
        candidates = [state.get("codeWorkspace")]
        for key in ("requestedCodeWorkspaces", "resolvedGitRoots"):
            value = state.get(key)
            if isinstance(value, list):
                candidates.extend(value)
        for candidate in candidates:
            normalized = _normalize_path(candidate)
            if normalized:
                active.setdefault(normalized, []).append({
                    "identity": identity,
                    "status": str(state.get("status") or "unknown"),
                    "codeWorkspace": str(state.get("codeWorkspace") or ""),
                    "parallelRunId": str(state.get("parallelRunId") or ""),
                    "batchId": str(state.get("batchId") or ""),
                })
    return active


def _active_code_workspaces() -> dict[str, list[dict[str, str]]]:
    return _code_workspaces()


def _parallel_batch_workspaces() -> dict[str, dict[str, str | bool]]:
    """Return fixed-workflow Batch worktrees and their durable test authority.

    ``task_runner.py finish-implementation`` deliberately completes the Code
    task before Review begins. Looking only at ``.task-runs`` therefore leaves
    a gap in Review. The parallel manifest is the durable authority for the
    Batch stage, including across agent restarts.
    """
    feature_dir = _feature_dir()
    if feature_dir is None:
        return {}

    batches_by_workspace: dict[str, dict[str, str | bool]] = {}
    for manifest_path in feature_dir.glob(".parallel-runs/*/manifest.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(manifest, dict):
            continue
        run_id = str(manifest.get("runId") or manifest_path.parent.name)
        batches = manifest.get("batches")
        if not isinstance(batches, dict):
            continue
        for batch_id, batch in batches.items():
            if not isinstance(batch, dict):
                continue
            workspace = _normalize_path(batch.get("worktreePath"))
            if not workspace:
                continue
            states = _as_dict(batch.get("stageStates"))
            review = _as_dict(states.get("review"))
            test = _as_dict(states.get("test"))
            implement = _as_dict(states.get("implement"))
            stage = str(batch.get("activeStage") or "none")
            batches_by_workspace[workspace] = {
                "identity": f"{run_id}:{batch_id}",
                "runId": run_id,
                "batchId": str(batch_id),
                "batchStatus": str(batch.get("status") or "unknown"),
                "implementStatus": str(implement.get("status") or "pending"),
                "reviewStatus": str(review.get("status") or "pending"),
                "testStatus": str(test.get("status") or "pending"),
                "testRunning": (
                    stage == "test"
                    and review.get("status") == "passed"
                    and test.get("status") == "running"
                ),
                # Initial implementation and controlled repair can precede
                # durable stage registration. A completed implementation or
                # a running Review/UTest must not inherit stale Code authority.
                "codeAllowed": (
                    stage in {"none", "implement"}
                    and batch.get("status") not in {"retry_pending", "blocked", "failed", "cancelled", "merged", "ready_to_candidate"}
                    and review.get("status") != "running"
                    and test.get("status") != "running"
                    and implement.get("status") not in {"passed", "skipped", "deferred", "needs_triage"}
                ),
                "stage": stage,
            }
    return batches_by_workspace


def _executable(token: str) -> str:
    return executable(token)


def _execution_directory(payload: dict[str, Any], tool_input: dict[str, Any], cd: str = "") -> str:
    cwd = next((value for value in (
        tool_input.get("cwd"), tool_input.get("workdir"), tool_input.get("workingDirectory"),
        payload.get("cwd"), payload.get("workdir"),
    ) if isinstance(value, str) and value.strip()), "")
    base = _normalize_path(cwd)
    root = next((value for value in (
        tool_input.get("workspaceRoot"), tool_input.get("workspace_root"),
        payload.get("workspaceRoot"), payload.get("workspace_root"),
    ) if isinstance(value, str) and value.strip()), "")
    if not absolute_path(base) and root:
        base = resolve_path(base, root)
    if cd:
        return resolve_path(cd, base)
    return base


def _within(directory: str, workspace: str) -> bool:
    return path_within(directory, workspace)


def _is_environment_query(argv: list[str]) -> bool:
    executable = _executable(argv[0])
    lookup_args = argv[1:]
    if executable in {"pwd", "ls", "dir"}:
        return True
    if executable in {"command", "type"}:
        if not lookup_args or lookup_args[0] not in {"-v", "-a"}:
            return False
        lookup_args = lookup_args[1:]
    if executable in {"which", "where", "command", "type"}:
        return bool(lookup_args) and all(
            _executable(arg) in {"mvn", "mvnw", "gradle", "gradlew", "go", "cargo"} | FRONTEND_VALIDATION_TOOLS
            for arg in lookup_args
        )
    if executable in {"mvn", "mvnw", "gradle", "gradlew", "cargo"} | FRONTEND_VALIDATION_TOOLS:
        return len(argv) == 2 and argv[1] in {"-v", "-V", "--version", "-version", "-h", "--help"}
    return executable == "go" and argv[1:] == ["version"]


_SCAN_TOOL = re.compile(r"(?<![\w.-])(?:rg|grep|ls|tree|find)(?:\.exe)?(?![\w.-])", re.I)


def _restricted_scan_roots(active: dict[str, list[dict[str, str]]]) -> set[str]:
    roots = {"/"}
    workspace = _workspace_root()
    if workspace is not None:
        roots.add(_normalize_path(str(workspace)))
    primary_paths = {
        str(run.get("codeWorkspace")) for runs in active.values() for run in runs
        if isinstance(run, dict) and run.get("codeWorkspace")
    } or set(active)
    for path in primary_paths:
        normalized = _normalize_path(path)
        if not normalized:
            continue
        roots.add(normalized)
        if absolute_path(normalized):
            path_type = Path if normalized.startswith("/") else PureWindowsPath
            roots.update(ancestor.as_posix() for ancestor in path_type(normalized).parents)
    return roots


def _resolved_scan_path(raw: str, cwd: str) -> str:
    return resolve_path(raw or ".", cwd or "/")


def _scan_depth(argv: list[str], names: set[str]) -> int | None:
    for index, value in enumerate(argv[1:], 1):
        if value in names and index + 1 < len(argv):
            try:
                return int(argv[index + 1])
            except ValueError:
                return None
        for name in names:
            if name in {"-L", "-d"} and value.startswith(name) and value[2:].isdigit():
                return int(value[2:])
            if value.startswith(name + "="):
                try:
                    return int(value.split("=", 1)[1])
                except ValueError:
                    return None
    return None


def _search_paths(argv: list[str]) -> list[str]:
    """Distinguish positional patterns, --files, options with values, and paths."""
    rg = _executable(argv[0]).removesuffix(".exe") == "rg"
    with_value = {"-e", "--regexp", "-f", "--file", "-m", "--max-count", "-A", "-B", "-C",
                  "--after-context", "--before-context", "--context", "--include", "--exclude", "--exclude-dir"}
    if rg:
        with_value.update({"-g", "--glob", "--iglob", "--type", "-t", "-T", "--type-not",
                           "--max-depth", "-d", "--max-filesize", "--encoding", "-j", "--threads"})
    operands = []
    pattern = False
    args = iter(argv[1:])
    for arg in args:
        if arg == "--":
            operands.extend(args)
            break
        if arg == "-" or not arg.startswith("-"):
            operands.append(arg)
            continue
        if arg in {"-e", "-f", "--regexp", "--file"} or arg.startswith(("--regexp=", "--file=")):
            pattern = True
        if (rg and arg == "--files") or (not arg.startswith("--") and arg.startswith(("-e", "-f"))):
            pattern = True
        if arg in with_value:
            next(args, None)
    return operands if pattern else operands[1:]


def _scan_argv(argv: list[str]) -> list[str]:
    while argv:
        name = _executable(argv[0])
        if name == "env":
            argv = argv[1:]
            while argv and argv[0] in {"--", "-i", "--ignore-environment", "-u", "--unset"}:
                argv = argv[2:] if argv[0] in {"-u", "--unset"} else argv[1:]
        elif name == "command" or re.match(r"^[A-Za-z_]\w*=", argv[0]):
            argv = argv[1:]
        elif name in {"timeout", "gtimeout"}:
            args = iter(argv[1:])
            for arg in args:
                if arg in {"-s", "--signal", "-k", "--kill-after"}:
                    next(args, None)
                elif not arg.startswith("-"):
                    break  # duration
            argv = list(args)
        else:
            break
    return argv


def _scan_commands(command: str, base: str, depth: int = 0) -> list[tuple[Invocation, bool, bool]]:
    """Extract filesystem-scanning commands, including pipeline RHS commands."""
    if depth > 2:
        return []
    try:
        tokens = _tokens(command)
    except (ValueError, TypeError):
        return []
    found: list[tuple[Invocation, bool, bool]] = []
    words = []
    piped = False
    current = _normalize_path(base or os.getcwd())
    statement_index = 0
    offset = 0

    def flush() -> None:
        nonlocal words, statement_index, current
        if not words:
            return
        batch, words = words, []
        statement_index += 1
        argv: list[str] = []
        stdin_redirect = False
        skip_redirect_value = False
        for pos, token in enumerate(batch):
            if skip_redirect_value:
                skip_redirect_value = False
                continue
            if token.operator and token.raw in {"<", "<<", "<<<", ">", ">>", ">&", "&>"}:
                if argv and argv[-1].isdigit() and batch[pos-1].offset + len(batch[pos-1].raw) == token.offset:
                    argv.pop()  # descriptor in 2> or 2>&1, not a search path
                if token.raw in {"<", "<<", "<<<"}:
                    stdin_redirect = True
                skip_redirect_value = True
                continue
            if not token.operator:
                try:
                    argv.append(token.value)
                except ValueError:
                    return
        argv = _scan_argv(argv)
        if not argv:
            return
        name = _executable(argv[0])
        if name == "cd" and len(argv) >= 2:
            path = argv[1] if argv[1] != "--" and len(argv) == 2 else argv[2] if len(argv) == 3 and argv[1] == "--" else ""
            if path:
                current = _resolved_scan_path(path, current)
            return
        invocation = Invocation(argv, current, command.count("\n", 0, offset) + 1, statement_index,
                                name + " …")
        found.append((invocation, stdin_redirect, piped))
        if name in {"bash", "sh", "zsh"} and len(argv) >= 3 and argv[1] in {"-c", "-lc", "-cl"}:
            found.extend(_scan_commands(argv[2], current, depth + 1))

    for token in tokens:
        if token.operator and token.raw in {"|", ";", "\n", "&&", "||", "&"}:
            flush()
            piped = token.raw == "|"
            offset = token.offset + len(token.raw)
        else:
            words.append(token)
    flush()
    return found


def _recursive_scan_issue(command: str, base: str, analysis, active: dict[str, list[dict[str, str]]]) -> dict[str, Any] | None:
    """Reject only unbounded recursive enumeration at a Code workspace root.

    The analyzer intentionally does not authorize arbitrary pipeline filters. A
    right-hand ``rg``/``grep`` that consumes stdin is therefore ignored here,
    while a standalone recursive query is checked using its resolved cwd.
    """
    if not active:
        return None
    restricted = _restricted_scan_roots(active)
    scan_invocations = _scan_commands(command, base) or [(inv, False, False) for inv in analysis.invocations]
    for invocation, stdin_redirect, piped in scan_invocations:
        argv = invocation.argv
        name = _executable(argv[0]).removesuffix(".exe")
        if name not in {"find", "rg", "grep", "ls", "tree"} or argv[1:] in (["--help"], ["--version"]):
            continue
        depth = None
        if name == "find":
            # Paths precede the expression. Do not mistake -name or -exec operands for roots.
            paths = []
            for arg in argv[1:]:
                if not paths and arg in {"-H", "-L", "-P", "--"}:
                    continue
                if arg.startswith("-") or arg in {"(", "!"}:
                    break
                paths.append(arg)
            depth = _scan_depth(argv, {"-maxdepth", "--maxdepth"})
        elif name in {"rg", "grep"}:
            if name == "grep" and not any(arg in {"--recursive", "--dereference-recursive"}
                                           or re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*", arg) for arg in argv[1:]):
                continue
            paths = _search_paths(argv)
            if (stdin_redirect or piped) and not paths and "--files" not in argv:
                continue
            if name == "rg":
                depth = _scan_depth(argv, {"--max-depth", "-d"})
        else:
            if name == "ls" and not any(arg == "--recursive" or re.fullmatch(r"-[A-Za-z]*R[A-Za-z]*", arg)
                                        for arg in argv[1:]):
                continue
            args = iter(argv[1:])
            paths = []
            for arg in args:
                if name == "tree" and arg in {"-L", "--level", "-I", "-P"}:
                    next(args, None)
                elif not arg.startswith("-"):
                    paths.append(arg)
            if name == "tree":
                depth = _scan_depth(argv, {"-L", "--level"})
        if depth is not None and 0 <= depth <= 2:
            continue
        paths = paths or ["."]
        # An explicit whole-disk or active checkout target also matters from
        # the default conversation cwd, which need not be inside that checkout.
        if any(path != "-" and _resolved_scan_path(path, invocation.cwd) in restricted for path in paths):
            return {"code": "ROOT_RECURSIVE_SCAN_FORBIDDEN",
                    "reason": "请把 Code 检索限定到目标模块、明确文件或最多 2 层的目录。"
                              f" 已拒绝 {_executable(argv[0])} 的根路径扫描。",
                    "line": invocation.line, "statementIndex": invocation.statement_index,
                    "statement": invocation.statement, "executable": name}
    return None


def _is_validation_invocation(argv: list[str]) -> bool:
    name = _executable(argv[0])
    if name in {"mvn", "mvnw", "gradle", "gradlew"} | FRONTEND_VALIDATION_TOOLS:
        return True
    if name in {"python", "python3", "python.exe", "python3.exe"}:
        args = argv[3:] if argv[1:3] == ["-X", "utf8"] else argv[1:]
        if len(args) < 2:
            return False
        if args[0] == "-c":
            return bool(FORBIDDEN_COMMAND_RE.search(args[1]))
        return _executable(args[0]) == "task_runner.py" and args[1] in {"prepare-compile", "record-compile"}
    if name in {"npm", "pnpm", "yarn", "npx", "go", "cargo", "node", "bun", "pnpx",
                "command", "nohup", "time", "bash", "sh", "zsh", "eval", "xargs",
                "sudo", "nice", "stdbuf", "timeout", "cmd", "powershell", "pwsh", "uv", "uvx", "poetry", "pipenv"}:
        return bool(FORBIDDEN_COMMAND_RE.search(" ".join([name, *argv[1:]])))
    return False


def _is_backend_production_compile(command: str) -> bool:
    analysis = analyze_script(command, "")
    return not analysis.issues and bool(analysis.invocations) and all(
        _production_compile_argv(invocation.argv) for invocation in analysis.invocations
    )


def _maven_arguments(argv: list[str]) -> tuple[list[str], list[str], str | None]:
    goals: list[str] = []
    files: list[str] = []
    values = {"-f", "--file", "-pl", "--projects", "-P", "--activate-profiles", "-D", "--define",
              "-s", "--settings", "-gs", "--global-settings", "-t", "--toolchains", "-gt", "--global-toolchains",
              "-T", "--threads", "-rf", "--resume-from", "-l", "--log-file"}
    index = 1
    while index < len(argv):
        token = argv[index]
        if "$" in token:
            return goals, files, "Maven 参数包含无法确定的运行时变量"
        if token in values:
            if index + 1 >= len(argv) or argv[index + 1].startswith("-"):
                return goals, files, f"Maven 选项 {token} 缺少参数值"
            if token in {"-f", "--file"}:
                files.append(argv[index + 1])
            index += 2
            continue
        if token.startswith("--file=") or token.startswith("-f="):
            files.append(token.split("=", 1)[1])
        elif token.startswith("-f") and len(token) > 2:
            files.append(token[2:])
        elif not token.startswith("-"):
            goals.append(token)
        index += 1
    if any(not path or "$" in path for path in files):
        return goals, files, "Maven -f/--file 必须指定明确的构建文件"
    return goals, files, None


def _production_compile_argv(tokens: list[str]) -> bool:
    if any("$" in token for token in tokens):
        return False
    executable = _executable(tokens[0])
    if executable in {"mvn", "mvnw"}:
        goals, _, error = _maven_arguments(tokens)
        return error is None and "compile" in goals and set(goals) <= {"compile", "clean"}
    if executable in {"gradle", "gradlew"}:
        tasks = {token.rsplit(":", 1)[-1] for token in tokens[1:] if not token.startswith("-")}
        return bool(tasks) and tasks <= {
            "classes", "compileJava", "compileKotlin", "compileGroovy", "compileScala"
        }
    if executable == "go":
        return len(tokens) >= 2 and tokens[1] == "build" and not any(
            token in {"test", "vet", "run", "install"} for token in tokens[1:]
        )
    if executable == "cargo":
        return len(tokens) >= 2 and tokens[1] == "check" and not any(
            token in {"test", "build", "clippy", "bench"} for token in tokens[1:]
        )
    return False


def _command_issue(invocation: Invocation) -> dict[str, Any] | None:
    argv = invocation.argv
    if _is_environment_query(argv) or _production_compile_argv(argv):
        return None
    goals: list[str] = []
    error = None
    if _executable(argv[0]) in {"mvn", "mvnw"}:
        goals, _, error = _maven_arguments(argv)
    return {
        "code": "VALIDATION_GOALS_NOT_ALLOWED_IN_CODE",
        "reason": error or f"Code 仅允许生产编译；实际程序 {_executable(argv[0])}、Maven 目标 {goals} 不属于生产 compile-only 或环境查询",
        "line": invocation.line, "statementIndex": invocation.statement_index,
        "statement": invocation.statement, "executable": _executable(argv[0]), "goals": goals,
    }


def _is_compile_writer(argv: list[str]) -> bool:
    """The trusted writer checks its own TASK/lease/stage and compile argv."""
    if _executable(argv[0]) not in {"python", "python3", "python.exe", "python3.exe"}:
        return False
    args = argv[1:]
    if args[:2] == ["-X", "utf8"]:
        args = args[2:]
    if len(args) < 2:
        return False
    script = Path(args[0]).expanduser().resolve()
    return script == Path(__file__).resolve().with_name("task_runner.py") and args[1] in {"prepare-compile", "record-compile"}


def _block_reason(prefix: str, failures: list[dict[str, Any]], directory: str,
                  batch: dict[str, Any] | None, runs: list[dict[str, str]], command_kind: str,
                  tool_input: dict[str, Any], payload: dict[str, Any] | None = None) -> str:
    codes = list(dict.fromkeys(failure["code"] for failure in failures))
    try:
        from hooks.parallel_failure import record_hook_block
        first_failure = failures[0] if failures else {}
        record_hook_block(
            workspace=_workspace_root(),
            feature=str(os.environ.get("FEATURE_ID", "") or "").strip() or None,
            hook_name="code_execution_guard",
            error_code=str(first_failure.get("code") or prefix),
            blocked_tool=str((payload or {}).get("tool_name") or (payload or {}).get("toolName") or "execute"),
            command=_command(payload or {}, tool_input),
            executable_name=str(first_failure.get("executable") or ""),
            target_path=directory,
            run_id_hint=str(batch["runId"]) if isinstance(batch, dict) and batch.get("runId") else None,
            batch_id_hint=str(batch["batchId"]) if isinstance(batch, dict) and batch.get("batchId") else None,
            host_dispatch_auth=(payload or {}).get("hostDispatchAuth") if isinstance((payload or {}).get("hostDispatchAuth"), dict) else None,
        )
    except Exception:
        pass
    details = {
        "guardVersion": GUARD_VERSION, "guardPath": str(Path(__file__).resolve()),
        "failedChecks": codes, "failures": failures,
        "featureDir": str(_feature_dir()) if _feature_dir() else None,
        "batch": batch, "commandKind": command_kind, "executionCwd": directory,
        "toolCwd": tool_input.get("cwd") or tool_input.get("workdir") or tool_input.get("workingDirectory"),
        "taskRuns": list({run["identity"]: run for run in runs}.values()),
    }
    explanations = "；".join(
        f'{failure["code"]}: ' + (f'第 {failure["line"]} 行，' if failure.get("line") else "") + failure["reason"]
        for failure in failures
    )
    return f"{prefix}: {explanations}\nGUARD_DIAGNOSTICS: " + json.dumps(details, ensure_ascii=False)


FIX_BOUND_SCRIPTS = {"task_runner.py", "code_task_context.py", "frontend_verification.py",
                     "resolve_frontend_html_route.py"}


def _python_script(invocation: Invocation) -> tuple[Path | None, list[str]]:
    if not _executable(invocation.argv[0]).startswith("python"):
        return None, []
    args = invocation.argv[1:]
    while args:
        if args[:2] == ["-X", "utf8"]:
            args = args[2:]
        elif args[0] == "-B":
            args = args[1:]
        else:
            try:
                return (Path(invocation.cwd) / args[0]).resolve(), args[1:]
            except (OSError, RuntimeError):
                break
    return None, []


def _explicit_batch_fix_command(invocation: Invocation) -> bool:
    if not re.fullmatch(r"python(?:3(?:\.\d+)?)?(?:\.exe)?", _executable(invocation.argv[0])):
        return False
    script, args = _python_script(invocation)
    if invocation.output_files or not args or script is None or script.parent != ROOT / "hooks":
        return False
    if script.name == "batch_fix.py":
        if args[0] == "verify":
            from hooks.batch_fix import parse_verify_args
            from hooks.lite_delivery import verification_argv

            try:
                parsed = parse_verify_args(args)
                return FIX_ID.fullmatch(parsed.fix_id) is not None and verification_argv(parsed.verify_argv)
            except ValueError:
                return False
        return args[0] in {"locate", "list", "preview", "begin", "status", "stage-docs",
                           "review", "finish", "resume", "abort"}
    if script.name not in FIX_BOUND_SCRIPTS:
        return False
    if script.name == "task_runner.py":
        command, *args = args
        if command in {"next-code-batch", "finish-code-batch"}:
            return False
        if command == "prepare-compile":
            # The runner consumes the remaining tokens once the compiler argv starts.
            end = 0
            while end < len(args) and args[end].startswith("--") and args[end] != "--":
                end += 1 if "=" in args[end] else 2
            args = args[:end]
    for index, arg in enumerate(args):
        if arg == "--":
            break
        option, separator, value = arg.partition("=")
        if option == "--fix-id":
            fix_id = args[index + 1] if not separator and index + 1 < len(args) else value
            return FIX_ID.fullmatch(fix_id) is not None
    return False


_MAVEN_PATH_OPTIONS = {"-f", "--file"}


def _compile_executable(token: str) -> str:
    """Return the comparison identity for a Maven launcher."""
    name = _executable(token)
    return "maven" if name in {"mvn", "mvnw"} else name


def _compile_argv_equivalent(expected: Any, actual: list[str], cwd: str) -> bool:
    """Compare compile argv without changing its persisted representation."""
    if not isinstance(expected, list) or len(expected) != len(actual):
        return False
    for index, (stored, observed) in enumerate(zip(expected, actual)):
        if not isinstance(stored, str) or not isinstance(observed, str):
            return False
        if index == 0:
            if _compile_executable(stored) != _compile_executable(observed):
                return False
            continue
        previous = actual[index - 1] if index else ""
        stored_previous = expected[index - 1] if index else ""
        path_value = previous in _MAVEN_PATH_OPTIONS or stored_previous in _MAVEN_PATH_OPTIONS
        stored_file_option = stored.startswith(("-f=", "--file="))
        observed_file_option = observed.startswith(("-f=", "--file="))
        if stored_file_option or observed_file_option:
            if not (stored_file_option and observed_file_option):
                return False
            stored_prefix, stored_value = stored.split("=", 1)
            observed_prefix, observed_value = observed.split("=", 1)
            if (stored_prefix != observed_prefix
                    or not same_path(resolve_path(stored_value, cwd), resolve_path(observed_value, cwd))):
                return False
            continue
        stored_normalized = _normalize_path(stored)
        observed_normalized = _normalize_path(observed)
        if path_value or absolute_path(stored_normalized) or absolute_path(observed_normalized):
            if not same_path(resolve_path(stored, cwd), resolve_path(observed, cwd)):
                return False
        elif stored != observed:
            return False
    return True


def _invocation_path_candidates(invocation: Invocation) -> list[str]:
    paths = [invocation.cwd]
    argv = invocation.argv
    for index, arg in enumerate(argv[:-1]):
        if arg == "-C" or arg in _MAVEN_PATH_OPTIONS:
            paths.append(resolve_path(argv[index + 1], invocation.cwd))
    for arg in argv:
        if arg.startswith(("-f=", "--file=")):
            paths.append(resolve_path(arg.split("=", 1)[1], invocation.cwd))
    paths.extend(resolve_path(path, invocation.cwd) for path in invocation.output_files)
    return [path for path in paths if path]


def _repo_text_matches(command: str, repo: str) -> bool:
    raw_repo = str(repo or "")
    if raw_repo and raw_repo in command:
        return True
    normalized_repo = _normalize_path(raw_repo)
    if not normalized_repo:
        return False
    normalized_command = command.replace("\\", "/")
    windows = bool(re.match(r"^[a-z]:/", normalized_repo) or normalized_repo.startswith("//"))
    if windows:
        folded_command = normalized_command.casefold()
        if normalized_repo.casefold() in folded_command:
            return True
        if re.match(r"^[a-z]:/", normalized_repo):
            git_bash_repo = f"/{normalized_repo[0]}/{normalized_repo[3:]}"
            return git_bash_repo.casefold() in folded_command
        return False
    return normalized_repo in normalized_command


def _resolved_output_path(raw: str, cwd: str) -> tuple[str, Path | None]:
    local = resolve_local_path(raw, cwd)
    return (str(local), local) if local is not None else (resolve_path(raw, cwd), None)


def _repair_command_reason(analysis, fix: dict) -> str | None:
    from hooks.batch_fix import _active_runs
    from hooks.task_run_integrity import strict_task_run_integrity_error

    from hooks.code_dialogue_ownership import fix_repositories, fix_task_binding

    repos = [str(repo["root"]) for repo in fix_repositories(fix).values()]
    base = Path(fix["featureDir"])
    lite_fix = fix.get("workflowTemplate") == "lite-v1"
    runs = [] if lite_fix else [
        run for run in _active_runs(base) if run.get("fixId") == fix["fixId"]
        and run.get("status") == "started" and strict_task_run_integrity_error(run) is None
    ]
    inspection = {"cat", "head", "tail", "rg", "grep", "wc", "diff", "stat", "tree"}
    git_queries = {"status", "diff", "log", "show", "rev-parse", "ls-files", "branch"}
    trusted = FIX_BOUND_SCRIPTS | {"batch_fix.py", "resolve_next_skill.py"}
    if analysis.issues:
        return "BATCH_FIX_UNSUPPORTED_SHELL_FORM"
    for invocation in analysis.invocations:
        argv = invocation.argv
        name = _executable(argv[0])
        args = argv[1:]
        temp_root = str(resolve_local_path(tempfile.gettempdir()) or _normalize_path(tempfile.gettempdir()))
        for output in invocation.output_files:
            resolved_output, _ = _resolved_output_path(output, invocation.cwd)
            output_in_temp = path_within(resolved_output, temp_root)
            output_in_repo = any(path_within(resolved_output, repo) for repo in repos)
            output_in_feature = path_within(resolved_output, str(base))
            if not output_in_temp or output_in_repo or output_in_feature:
                return "BATCH_FIX_SHELL_OUTPUT_OUT_OF_SCOPE"
        script, options = _python_script(invocation)
        if script and script.parent == ROOT / "hooks" and script.name in trusted and not invocation.output_files:
            if script.name == "resolve_next_skill.py":
                continue
            if not _explicit_batch_fix_command(invocation):
                return "BATCH_FIX_COMMAND_NOT_AUTHORIZED"
            if script.name == "batch_fix.py" and options[:1] == ["verify"]:
                from hooks.batch_fix import parse_verify_args
                from hooks.feature_fix_lite import verify_target
                from hooks.json_writer_common import resolve_feature, resolve_workspace

                try:
                    parsed = parse_verify_args(options)
                    feature = resolve_feature(parsed.feature)
                    workspace = resolve_workspace(parsed.workspace)
                    if (parsed.fix_id != fix["fixId"] or feature != fix["feature"]
                            or not same_path(workspace, base.parents[2]) or not lite_fix):
                        return "BATCH_FIX_LITE_VERIFY_SCOPE"
                    verify_target(fix, parsed.repo, parsed.subdir, parsed.verify_argv)
                except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                    return "BATCH_FIX_LITE_VERIFY_SCOPE"
            continue
        if script in {ROOT / "read_state_json.py", ROOT / "inspect_state.py"} and not invocation.output_files:
            continue
        if not invocation.output_files and (_is_environment_query(argv) or name in inspection):
            continue
        while name == "git" and len(args) >= 2 and args[0] == "-C":
            args = args[2:]
        if (name == "git" and args and args[0] in git_queries and not invocation.output_files
                and not any(value in {"-d", "-D", "-m", "-M", "-c", "-C", "--edit-description", "--set-upstream-to"}
                            or value.startswith(("--output", "--ext-diff", "--textconv", "--exec"))
                            for value in args[1:])
                and (args[0] != "branch" or args[1:] in ([], ["--show-current"], ["--list"]))):
            continue
        if fix["status"] == "active" and len(runs) == 1 and _production_compile_argv(argv):
            binding = fix_task_binding(fix, runs[0]["taskId"])
            if not _within(invocation.cwd, binding["repo"]):
                return "BATCH_FIX_COMPILE_NOT_PREPARED"
            for attempt in runs[0].get("compileAttempts", []):
                if (attempt.get("status") == "prepared"
                        and _compile_argv_equivalent(attempt.get("argv"), argv, invocation.cwd)
                        and same_path(attempt.get("executionCwd"), invocation.cwd)):
                    break
            else:
                return "BATCH_FIX_COMPILE_NOT_PREPARED"
            continue
        return "BATCH_FIX_COMMAND_NOT_AUTHORIZED"
    return None


def _lite_execution_issue(fd: Path, analysis, command: str) -> str | None:
    from hooks.lite_delivery import lite_record, read_runtime, verification_argv, verification_target

    record = lite_record(fd.parent.parent.parent, fd.name)
    if not record or record["checkpoint"] not in {"lite_plan_in_progress", "lite_code_in_progress"}:
        return None
    for invocation in analysis.invocations:
        argv = invocation.argv
        tool = _executable(argv[0]).removesuffix(".exe")
        script_index = 3 if argv[1:3] == ["-X", "utf8"] else 1
        if (re.fullmatch(r"py|python(?:3(?:\.\d+)?)?", tool) and len(argv) > script_index + 1
                and _executable(argv[script_index]) == "lite_delivery.py" and argv[script_index + 1] == "verify"):
            if record["checkpoint"] != "lite_code_in_progress" or "--" not in argv:
                return "LITE_VERIFY_REQUIRES_CODE：请先进入 Lite 实现阶段，再运行仓库验证。"
            split = argv.index("--")
            options = argv[script_index + 2:split]
            values = {}
            while options:
                flag, equals, value = options.pop(0).partition("=")
                if flag not in {"--repo", "--subdir", "--feature"} or (not equals and not options):
                    return "LITE_VERIFY_INVALID_SCOPE：请在当前 Feature 会话按 repoId 调用验证。"
                values[flag] = value if equals else options.pop(0)
            if values.get("--feature", fd.name) != fd.name:
                return "LITE_VERIFY_INVALID_SCOPE：验证目标须属于当前 Feature。"
            verification_target(read_runtime(fd), values.get("--repo", ""), values.get("--subdir"), argv[split + 1:])
            continue
        if tool == "git":
            args = iter(argv[1:])
            action = next(args, "")
            while action == "-C":
                next(args, "")
                action = next(args, "")
            if action not in {"status", "diff", "log", "show", "rev-parse", "ls-files", "branch", "--version"}:
                return "LITE_DEV_GIT_WRITE_FORBIDDEN：提交及发布由 CI/CD 阶段处理。"
            if action == "branch" and any(option not in {"--show-current", "--list", "-a", "-r", "-v", "-vv"} for option in args):
                return "LITE_DEV_GIT_WRITE_FORBIDDEN：开发期间保留原有分支。"
        if not _is_environment_query(argv) and (verification_argv(argv) or _is_validation_invocation(argv)):
            return "LITE_VERIFY_REQUIRES_BOUND_REPO：请使用 lite_delivery.py verify --repo <repoId> -- <命令>。"
    if re.search(r"\bgit(?:\.exe)?\b[^\r\n;&|]*\b(?:commit|push)\b", command, re.IGNORECASE):
        if analysis.issues or not any(_executable(inv.argv[0]).removesuffix(".exe") == "git"
                                      for inv in analysis.invocations):
            return "LITE_DEV_GIT_WRITE_FORBIDDEN：提交及发布由 CI/CD 阶段处理。"
    if analysis.issues and FORBIDDEN_COMMAND_RE.search(command):
        return "LITE_VERIFY_REQUIRES_BOUND_REPO：请使用 lite_delivery.py verify 绑定验证仓库。"
    return None


def guard(payload: dict[str, Any]) -> str | None:
    """Authorize every executable statement, with a concrete reason on rejection."""
    tool_name = str(payload.get("tool_name") or payload.get("toolName") or "").lower()
    if tool_name not in {"execute", "bash", "shell"}:
        return None
    tool_input = _tool_input(payload)
    command = _command(payload, tool_input)
    if not command:
        return None
    base = _execution_directory(payload, tool_input)
    superseded_batch = _superseded_dialogue_batch(payload)
    analysis = analyze_script(command, base)
    if (superseded_batch and not analysis.issues and analysis.invocations
            and all(_explicit_batch_fix_command(invocation) for invocation in analysis.invocations)):
        superseded_batch = None
    fd = _feature_dir()
    from hooks.code_dialogue_ownership import active_batch_fix, fix_repositories
    from hooks.frontend_route_write_guard import workspace_from_payload

    workspace = fd.parents[2] if fd else workspace_from_payload(payload)
    features = workspace / ".autobizdevops" / "features" if workspace else None
    if features is not None:
        invocation_paths = [base, *(inv.cwd for inv in analysis.invocations)]
        for inv in analysis.invocations:
            invocation_paths.extend(_invocation_path_candidates(inv))
        matching = []
        for feature_dir in features.glob("*"):
            try:
                fix = active_batch_fix(feature_dir, hydrate=False)
                if not fix:
                    continue
                repos = [item["root"] for item in fix_repositories(fix).values()]
                if (not same_path(feature_dir, fd)
                        and not any(_repo_text_matches(command, repo)
                                    or any(_within(directory, repo) for directory in invocation_paths)
                                    for repo in repos)):
                    continue
                matching.append(fix)
            except (OSError, ValueError, KeyError):
                if same_path(feature_dir, fd):
                    return _block_reason("CODE_EXECUTION_FORBIDDEN",
                                         [{"code": "BATCH_FIX_GUARD_STATE_INVALID",
                                           "reason": "BATCH_FIX_GUARD_STATE_INVALID"}],
                                         base, None, [], "batch_fix", tool_input, payload)
        for fix in matching:
            try:
                reason = _repair_command_reason(analysis, fix)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                reason = "BATCH_FIX_GUARD_STATE_INVALID"
            if superseded_batch and (reason or not analysis.invocations or not all(
                _explicit_batch_fix_command(invocation) or _production_compile_argv(invocation.argv)
                for invocation in analysis.invocations
            )):
                break
            if reason:
                return _block_reason("CODE_EXECUTION_FORBIDDEN", [{"code": reason, "reason": reason}],
                                     base, None, [], "batch_fix", tool_input, payload)
        else:
            if matching:
                return None
    if superseded_batch:
        failure = {"code": "CODE_DIALOGUE_SUPERSEDED",
                   "reason": f"Batch {superseded_batch} 的执行权已交给新对话，请结束本回合"}
        return _block_reason("CODE_EXECUTION_FORBIDDEN", [failure], base, None, [], "shell", tool_input, payload)
    active_code = None
    if _SCAN_TOOL.search(command):
        active_code = _active_code_workspaces()
        scan_roots = active_code
        if not scan_roots and fd is not None:
            from hooks.lite_delivery import lite_record, read_runtime, RUNTIME
            if (fd / RUNTIME).is_file():
                try:
                    if (lite_record(fd.parents[2], fd.name) or {}).get("checkpoint") == "lite_code_in_progress":
                        runtime = read_runtime(fd)
                        scan_roots = {_normalize_path(r["repoRoot"]): [] for r in runtime["candidateRepos"]
                                      if r["repoId"] in runtime.get("baselines", {})}
                except (OSError, ValueError, KeyError):
                    pass  # The Lite authority check below handles invalid state.
        scan_failure = _recursive_scan_issue(command, base, analysis, scan_roots)
        if scan_failure:
            return _block_reason("CODE_EXECUTION_FORBIDDEN", [scan_failure], base, None, [], "exploration", tool_input, payload)
    if fd is not None:
        try:
            issue = _lite_execution_issue(fd, analysis, command)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            issue = f"LITE_STATE_INVALID：{exc}"
        if issue:
            return _block_reason("CODE_EXECUTION_FORBIDDEN", [{"code": issue.split("：", 1)[0], "reason": issue}],
                                 base, None, [], "shell", tool_input, payload)
    has_validation = any(_is_validation_invocation(inv.argv) for inv in analysis.invocations)
    if not has_validation and not (analysis.issues and FORBIDDEN_COMMAND_RE.search(command)):
        return None
    active = active_code if active_code is not None else _active_code_workspaces()
    batches = _parallel_batch_workspaces()
    all_runs = _code_workspaces(active_only=False)
    # Lexical failures must not escape the guard because their cd could not be parsed.
    fallback_directories = [base]
    for workspace in [*batches, *active]:
        if _repo_text_matches(command, workspace):
            fallback_directories.append(workspace)
    scopes = [(inv.cwd, inv) for inv in analysis.invocations]
    if analysis.issues:
        scopes += [(directory, None) for directory in fallback_directories]
    for directory, invocation in scopes:
        if invocation and (_is_environment_query(invocation.argv) or _is_compile_writer(invocation.argv)):
            continue
        matching_runs = [run for workspace, runs in active.items() if _within(directory, workspace) for run in runs]
        batch = next((batches[workspace] for workspace in sorted(batches, key=len, reverse=True) if _within(directory, workspace)), None)
        if not batch and not matching_runs:
            # A relative tool cwd without its root cannot be compared to absolute runtime paths.
            if not absolute_path(directory) and (active or batches):
                failure = {"code": "EXECUTION_CWD_UNRESOLVED", "reason": "执行目录是相对路径，但工具未提供绝对 workspaceRoot；无法核对 TASK 绑定，请提供实际 workspaceRoot 或明确的 cd 目录"}
                return _block_reason("CODE_EXECUTION_VALIDATION_FORBIDDEN", [failure], directory, None,
                                     [run for runs in active.values() for run in runs], "unresolved_directory", tool_input, payload)
            continue  # Preserve authorization boundaries of unrelated workspaces.
        if batch and batch["testRunning"] is True:
            continue
        failures = list(analysis.issues)
        compile_only = bool(invocation and _production_compile_argv(invocation.argv))
        if invocation:
            command_issue = _command_issue(invocation)
            if command_issue:
                failures.append(command_issue)
            if _executable(invocation.argv[0]) in {"mvn", "mvnw"}:
                _, files, _ = _maven_arguments(invocation.argv)
                roots = [workspace for workspace in active if _within(directory, workspace)]
                if batch:
                    roots = [workspace for workspace, value in batches.items() if value == batch]
                for file in files:
                    target = resolve_path(file, directory)
                    if not any(_within(target, root) for root in roots):
                        failures.append({"code": "BUILD_FILE_WORKSPACE_MISMATCH", "reason": f"Maven 构建文件 {target} 超出当前授权工作区 {roots}", "line": invocation.line, "statementIndex": invocation.statement_index})
        bound_runs: list[dict[str, str]] = []
        if batch:
            bound_runs = [run for runs in all_runs.values() for run in runs
                          if run["parallelRunId"] == batch["runId"] and run["batchId"] == batch["batchId"]]
            if batch["codeAllowed"] is not True:
                if batch["batchStatus"] in {"retry_pending", "blocked", "failed", "cancelled", "merged", "ready_to_candidate"}:
                    failures.append({"code": "BATCH_NOT_EXECUTABLE", "reason": f'Batch {batch["identity"]} 状态为 {batch["batchStatus"]}'})
                if batch["stage"] not in {"none", "implement"}:
                    failures.append({"code": "BATCH_STAGE_NOT_CODE_OR_REPAIR", "reason": f'当前阶段为 {batch["stage"]}；生产编译只允许活动 Code/修复，其他验证要求 Review passed 且 test running'})
                elif batch["reviewStatus"] == "running" or batch["testStatus"] == "running":
                    failures.append({"code": "CODE_STAGE_STATE_INCONSISTENT", "reason": f'阶段指针为 {batch["stage"]}，但 review={batch["reviewStatus"]}、test={batch["testStatus"]}'})
                elif batch["implementStatus"] in {"passed", "skipped", "deferred", "needs_triage"}:
                    failures.append({"code": "IMPLEMENTATION_ALREADY_FINISHED", "reason": f'实现阶段已结束，implement={batch["implementStatus"]}，不能继承旧 TASK 编译权限'})
            if not any(run["parallelRunId"] == batch["runId"] and run["batchId"] == batch["batchId"] for run in matching_runs):
                if matching_runs:
                    code, reason = "TASK_BATCH_BINDING_MISMATCH", f'执行目录的 TASK 不属于 Batch/run {batch["identity"]}'
                elif not bound_runs:
                    code, reason = "ACTIVE_TASK_RUN_MISSING", f'Batch/run {batch["identity"]} 没有登记 TASK run'
                elif any(run["status"] in ACTIVE_CODE_RUN_STATUSES for run in bound_runs):
                    code, reason = "TASK_WORKSPACE_MISMATCH", f'实际执行目录 {directory} 不匹配当前 Batch/run 活动 TASK 的工作区'
                else:
                    code, reason = "TASK_RUN_INACTIVE", "当前 Batch/run 的 TASK 已结束或中止，不能继续使用其编译权限"
                failures.append({"code": code, "reason": reason})
        if failures:
            return _block_reason("BATCH_STAGE_VALIDATION_FORBIDDEN" if batch else "CODE_EXECUTION_VALIDATION_FORBIDDEN",
                                 failures, directory, batch, [*matching_runs, *bound_runs],
                                 "production_compile" if compile_only else "validation" if invocation else "unsupported_shell_form", tool_input, payload)
    return None


def main() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0
    if not isinstance(payload, dict):
        return 0
    reason = guard(payload)
    if reason:
        print(reason)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
