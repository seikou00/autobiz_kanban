#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PreToolUse ownership guard for Runtime-owned Feature artifacts."""

from __future__ import print_function

import json
import os
import re
import shlex
import sys
import hashlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.review import node_scope  # noqa: E402


PROTECTED_ROOT_FILES = {
    "ARTIFACT_CATALOG.json",
    "FIX_REQUEST.json",
    "PLAN.md",
    "UNIT_TEST_RESULT.json",
    "UTEST_ENVIRONMENT.json",
    "UTEST_EXECUTION.json",
    "VERIFY_DECISION.json",
    "plan.json",
}
PROTECTED_RUNTIME_FILES = {
    "CRITIC_REVIEWS.jsonl",
    "workflow-prepare-state.json",
}
PROTECTED_EVIDENCE_FILES = {"EVIDENCE.jsonl", "EVIDENCE.index.json"}
PROTECTED_STATE_FILES = {"state.json"}
PROTECTED_DRAFT_MARKER = ".tmp/plan_writer/draft"
MUTATING_COMMANDS = {
    "cp", "dd", "install", "mv", "perl", "rm", "sed", "tee", "touch", "truncate",
}
FILE_WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch", "Write", "Edit"})


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _raw_tool_input(payload):
    return payload.get("tool_input") or payload.get("input")


def _tool_input(payload):
    return _as_dict(_raw_tool_input(payload))


def _workspace_root():
    plugin_workspace = str(os.environ.get("PLUGIN_WORKSPACE", "") or "").strip()
    project = str(os.environ.get("PROJECT_DIR", "") or os.environ.get("PROJECT_CODE", "") or "").strip()
    if not plugin_workspace or not project or "/" in project or "\\" in project:
        return None
    return (Path(plugin_workspace).expanduser() / project).resolve(strict=False)


def _feature_root():
    workspace = _workspace_root()
    feature = str(os.environ.get("FEATURE_ID", "") or "").strip()
    if workspace is None or not feature:
        return None
    return (workspace / ".autobizdevops" / "features" / feature).resolve(strict=False)


def _is_under(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def protected_path(raw_path):
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    raw = raw_path.strip()
    workspace = _workspace_root()
    feature = _feature_root()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (Path.cwd() / candidate).resolve(strict=False)
    else:
        candidate = candidate.resolve(strict=False)
    candidate_parts = candidate.parts
    if {"frontend-verification", "frontend-route"}.intersection(candidate_parts) and ".autobizdevops" in candidate_parts:
        return True
    if ".task-runs" in candidate_parts and candidate.name in {"code-dialogues.json", "code-dialogues.lock"}:
        return True
    if ".engineering" in candidate_parts and ".autobizdevops" in candidate_parts:
        return True
    if ".autobizdevops" in candidate_parts and (
        candidate_parts[-2:] == (".runtime", "lite.json") or ".lite-locks" in candidate_parts
        or ".fix-repo-locks" in candidate_parts
    ):
        return True
    if ".parallel-runs" in candidate_parts:
        index = candidate_parts.index(".parallel-runs")
        if len(candidate_parts) > index + 2 and candidate_parts[index + 2] in {"utest", "engineering", "dispatch", "recovery-archives", "diagnostics"}:
            return True
    if (
        candidate.name in PROTECTED_RUNTIME_FILES
        and ".runtime" in candidate_parts
    ):
        return True
    if PROTECTED_DRAFT_MARKER in candidate.as_posix():
        return True
    if all(part in candidate_parts for part in (".autobizdevops", "features")):
        if "review-guide" in candidate_parts:
            return True
        if candidate.name in PROTECTED_ROOT_FILES | PROTECTED_EVIDENCE_FILES:
            return True
    if workspace is not None and candidate == workspace / ".autobizdevops" / "state.json":
        return True
    if feature is None or not _is_under(candidate, feature):
        return False
    relative = candidate.relative_to(feature)
    parts = relative.parts
    if len(parts) == 1 and parts[0] in PROTECTED_ROOT_FILES:
        return True
    if len(parts) == 3 and parts[0] == "plans" and parts[2] == "plan.json":
        return True
    if len(parts) >= 2 and parts[0] == ".runtime" and parts[-1] in PROTECTED_RUNTIME_FILES:
        return True
    if len(parts) >= 3 and parts[:3] == (".tmp", "plan_writer", "draft"):
        return True
    if len(parts) == 2 and parts[0] == "evidence" and parts[1] in PROTECTED_EVIDENCE_FILES:
        return True
    return False


def tool_name(payload: dict) -> str:
    return str(payload.get("tool_name") or payload.get("toolName") or "")


def tool_session_id(payload: dict) -> str | None:
    session = payload.get("session_id") or payload.get("sessionId") or os.environ.get("SESSION_ID")
    return session if isinstance(session, str) else None


def tool_call_id(payload: dict) -> str | None:
    for key in ("tool_use_id", "toolUseId", "tool_call_id", "toolCallId"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _candidate_paths(tool_input, *, patch):
    for key in ("filePath", "file_path", "path", "targetPath", "target_path", "absolutePath", "relativePath", "filename"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            yield value
        elif isinstance(value, list):
            yield from (item for item in value if isinstance(item, str) and item.strip())
    if patch:
        for key in ("patch", "input", "content"):
            value = tool_input.get(key)
            if isinstance(value, str):
                yield from re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): ([^\r\n]+)\r?$", value, re.M)


def _absolute_tool_path(raw: str, cwd: Path, *, preserve_lexical: bool = False) -> Path:
    if not isinstance(raw, str):
        raise ValueError("invalid_tool_path")
    if raw[:5].lower() == "file:":
        uri = urlsplit(raw)
        if uri.query or uri.fragment or not uri.path.startswith("/"):
            raise ValueError("invalid_tool_file_uri")
        path = unquote(uri.path, errors="strict")
        host = unquote(uri.netloc, errors="strict")
        if host and host.lower() != "localhost":
            if os.name != "nt" or any(char in host for char in "/\\:@"):
                raise ValueError("unsupported_tool_file_uri_host")
            path = f"//{host}{path}"
        elif os.name == "nt" and re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]
        raw = path
    path = Path(raw).expanduser()
    if (path.drive or (preserve_lexical and path.root)) and not path.is_absolute():
        raise ValueError("ambiguous_drive_relative_tool_path")
    absolute = cwd / path
    return absolute if preserve_lexical else absolute.resolve(strict=False)


def tool_working_directory(payload: dict, *, preserve_lexical: bool = False) -> Path:
    tool_input = _tool_input(payload)
    cwd = payload.get("cwd") or tool_input.get("cwd")
    workspace = (payload.get("workspaceRoot") or payload.get("workspace_root")
                 or tool_input.get("workspaceRoot") or tool_input.get("workspace_root"))
    root = Path.cwd()
    if workspace:
        root = _absolute_tool_path(workspace, root, preserve_lexical=preserve_lexical)
    elif not preserve_lexical:
        root = root.resolve()
    return _absolute_tool_path(cwd, root, preserve_lexical=preserve_lexical) if cwd else root


def tool_write_paths(payload: dict, *, preserve_lexical: bool = False) -> list[Path]:
    name = tool_name(payload)
    if name and name not in FILE_WRITE_TOOLS:
        return []
    raw_input = _raw_tool_input(payload)
    tool_input = _as_dict(raw_input)
    if not name and _command(tool_input, payload):
        return []
    if name == "apply_patch" and isinstance(raw_input, str):
        tool_input = {"patch": raw_input}
    cwd = tool_working_directory(payload, preserve_lexical=preserve_lexical)
    paths = _candidate_paths(tool_input, patch=name in {"apply_patch", ""})
    # String keys retain distinct spellings in case-sensitive directories.
    normalized = (_absolute_tool_path(raw, cwd, preserve_lexical=preserve_lexical) for raw in paths)
    return list({str(path): path for path in normalized}.values())


def _fix_target(candidate: Path) -> bool | None:
    """Return True for owned runtime files, False for authorized doc drafts."""
    parts = candidate.parts
    if ".autobizdevops" not in parts or "batch-fixes" not in parts:
        return None
    index = parts.index("batch-fixes")
    if parts[index - 1] != ".runtime":
        return None
    relative = parts[index + 1:]
    draft = relative[2:]
    if len(relative) <= 2 or relative[1] != "staged":
        return True
    from hooks.code_dialogue_ownership import require_batch_fix_owner
    try:
        session = require_batch_fix_owner(Path(*parts[:index - 1]), relative[0])
        if session.get("status") != "active":
            return True
        if session.get("workflowTemplate") == "lite-v1":
            return draft != ("LITE_SPEC.md",)
        allowed = {("design.md",)}
        if session.get("schemaVersion") == 2:
            allowed.update({("PRD.md",), ("proposal.md",)})
        return draft not in allowed and not (len(draft) > 1 and draft[0] == "specs" and draft[-1].endswith(".md"))
    except (OSError, ValueError, KeyError):
        return True


def _fix_protects_formal_contract(candidate: Path) -> bool:
    for base in candidate.parents:
        if base.parent.parts[-2:] == (".autobizdevops", "features"):
            relative = candidate.relative_to(base)
            if (relative.as_posix() in {"PRD.md", "proposal.md", "design.md", ".design-contract.lock.json",
                                         "FEATURE_API_DETAIL.md", "LITE_SPEC.md", "DELIVERY_SUMMARY.md"}
                    or relative.parts[0] == "specs"):
                from hooks.code_dialogue_ownership import active_batch_fix

                return active_batch_fix(base, hydrate=False) is not None
            break
    return False


def _command(tool_input, payload):
    for value in (
        tool_input.get("command"), tool_input.get("cmd"), tool_input.get("script"),
        payload.get("command"), payload.get("cmd"),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _words(command):
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _mentions_protected_artifact(command):
    markers = PROTECTED_ROOT_FILES | PROTECTED_RUNTIME_FILES | PROTECTED_EVIDENCE_FILES | PROTECTED_STATE_FILES
    normalized = command.replace("\\", "/")
    if "/review-guide/" in normalized.lower() and ".autobizdevops/" in normalized.lower():
        return True
    if ".runtime/lite.json" in normalized or ".lite-locks/" in normalized or ".batch-fix-" in normalized or ".fix-repo-locks/" in normalized:
        return True
    return "/batch-fixes/" in normalized or "code-dialogues.json" in normalized or "code-dialogues.lock" in normalized or "/frontend-verification/" in normalized or "/frontend-route/" in normalized or "/.engineering/" in normalized or (".parallel-runs/" in normalized and any(
        marker in normalized for marker in ("/utest/", "/engineering/", "/dispatch/", "/recovery-archives/", "/diagnostics/"))) or PROTECTED_DRAFT_MARKER in normalized or any(
        marker in command for marker in markers
    )


def _verified_utest_script(words):
    if len(words) != 2 or Path(words[0]).name not in {"bash", "bash.exe"}:
        return False
    script = Path(words[1]).resolve()
    if not re.fullmatch(r"execute-[0-9a-f]{20}\.sh", script.name) or not protected_path(str(script)):
        return False
    try:
        state = json.loads((script.parent / "UTEST_EXECUTION.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(script.read_bytes()).hexdigest()
        return any(command.get("scriptPath") == str(script) and command.get("scriptSha256") == digest
                   for task in state["tasks"].values() for group in ("commands", "setupCommands")
                   for command in task.get(group, {}).values())
    except (OSError, ValueError, KeyError):
        return False


def _missing_context():
    missing = []
    if not str(os.environ.get("PLUGIN_WORKSPACE", "") or "").strip():
        missing.append("PLUGIN_WORKSPACE")
    if not str(os.environ.get("PROJECT_DIR", "") or os.environ.get("PROJECT_CODE", "") or "").strip():
        missing.append("PROJECT_DIR")
    if not str(os.environ.get("FEATURE_ID", "") or "").strip():
        missing.append("FEATURE_ID")
    return missing


def _guard_reason(reason):
    missing = _missing_context()
    if not missing:
        return reason
    return "RUNTIME_ARTIFACT_GUARD_CONTEXT_MISSING: missing={}; 已按产物路径特征阻断。{}".format(
        ",".join(missing), reason
    )


#: 命令里出现这些词 → **可能**在改写产物（读一下不算）。
_MUTATION_HINTS = (
    ">", ">>", "write", "dump(", "shutil", "unlink", "remove",
    "rm ", "mv ", "cp ", "tee", "sed -i", "truncate", "rename", "replace(",
)

#: **解释器里「确实在写」的判据** —— 只有命中这些才算改写产物。
#:
#: 以前是「解释器一律算写」：``python -m json.tool runtime-state.json``
#: （**只是读**）也被拦下（实测踩过：读产物被迫绕道写脚本）。
#: 现在按写法判断：读文件（``open(x)`` 不带模式）不算写，
#: 带 ``w/a/x/+`` 模式、写文件、删文件才算。
_WRITE_EVIDENCE = (
    re.compile(r"open\([^)]*,\s*['\"][wax+]"),
    re.compile(r"\.write\s*\("),
    re.compile(r"\.write_text\s*\("),
    re.compile(r"\.write_bytes\s*\("),
    re.compile(r"\bjson\.dump\s*\("),
    re.compile(r"\bshutil\."),
    re.compile(r"\bos\.(remove|unlink|rmdir|rename|replace|makedirs|mkdir)\s*\("),
    re.compile(r">\s*\S"),
    re.compile(r"\btee\b"),
)

#: **明确只读的模块**（``python -m <模块>``）。
_READ_ONLY_MODULES = frozenset((
    "json.tool", "pydoc", "timeit", "base64", "difflib", "tokenize",
    "this", "calendar", "statistics",
))


def _has_write_evidence(text):
    """这段命令文本里有没有「确实在写」的迹象。"""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _WRITE_EVIDENCE)


def _has_redirect(command):
    """命令里有没有输出重定向（``>`` / ``>>``）。"""
    return bool(re.search(r"(?:^|[\s;&|])(?:[012]?>>?)\s*\S", command or ""))


def _python_mutates(words, command=""):
    """``python`` 这条命令会不会改写产物。

    **重定向也算写** —— ``python -c "print(1)" > 产物.json`` 照样改了文件。
    """
    if "-m" in words:
        index = words.index("-m")
        module = words[index + 1] if index + 1 < len(words) else ""
        if module in _READ_ONLY_MODULES:
            # `python -m json.tool x.json > y.json` 也是写。
            return _has_redirect(command)
        return True
    if "-c" in words:
        index = words.index("-c")
        code = words[index + 1] if index + 1 < len(words) else ""
        if _has_write_evidence(code):
            return True
        return _has_redirect(command)
    # `python xxx.py` —— 脚本里干什么不知道，保守当写。
    return True


def _mutates(command):
    """这条命令**会不会改写**产物。

    **解释器不再一律算写** —— ``python -m json.tool <产物>``、
    ``python -c "print(open(x).read())"`` 都是**只读**，
    以前一律被拦（实测踩过：读 runtime-state.json 得绕道写脚本）。
    现在按写法判断：**有明确的写迹象才算写**。
    """
    words = _words(command)
    executable = Path(words[0]).name.lower() if words else ""
    mutators = {Path(item).name.lower() for item in words} & MUTATING_COMMANDS
    if mutators - {"sed"}:
        return True
    if "sed" in mutators and any(item == "-i" or item.startswith("-i") for item in words[1:]):
        return True
    if executable in {"python", "python3"}:
        return _python_mutates(words, command)
    if executable == "node":
        # `node -e "<代码>"` —— 有写迹象才算写；`node script.js` 保守当写。
        if "-e" in words or "--eval" in words:
            index = words.index("-e" if "-e" in words else "--eval")
            code = words[index + 1] if index + 1 < len(words) else ""
            return _has_write_evidence(code)
        return True
    if executable in {"ruby"}:
        return True
    if executable in {"bash", "sh", "zsh"}:
        return True
    return bool(re.search(r"(?:^|[\s;&|])(?:[012]?>>?)\s*\S", command))


def _record_block(payload, error_code, target_path=None, command=""):
    try:
        from hooks.parallel_failure import record_hook_block
        record_hook_block(
            workspace=_workspace_root(),
            feature=str(os.environ.get("FEATURE_ID", "") or "").strip() or None,
            hook_name="runtime_artifact_guard",
            error_code=error_code,
            blocked_tool=str((payload or {}).get("tool_name") or (payload or {}).get("toolName") or "execute"),
            command=command,
            target_path=target_path,
            host_dispatch_auth=(payload or {}).get("hostDispatchAuth") if isinstance((payload or {}).get("hostDispatchAuth"), dict) else None,
        )
    except Exception:
        pass


def _current_node(feature_root, payload):
    """**本会话负责哪个看板节点**（认不出来返回空串）。

    认不出来 → **放行**：宁可少拦，也不能把正常流程卡死。
    """
    session_id = tool_session_id(payload)
    if not session_id:
        return ""
    return node_scope.session_node(str(feature_root), session_id)


def _foreign_artifact(feature_root, absolute_path, payload):
    """这个路径是不是「别的节点的产物」→ ``(归属节点列表, 相对路径)``；不是就返回 None。

    **判据是 ``board_config.json`` 的 ``artifacts.outputs`` 声明**
    （归属事实源见 ``board_core/review/node_scope.py``）。

    - 没有节点声明这份产物 → 不是看板产物，放行；
    - 认不出本会话是哪个节点 → 放行；
    - 本节点就是归属者之一 → 放行（**多写者产物不算越界**）。
    """
    if feature_root is None:
        return None
    try:
        relative = absolute_path.relative_to(feature_root)
    except ValueError:
        return None
    rel = relative.as_posix()
    owners = node_scope.artifact_owner(rel)
    if not owners:
        return None
    node_id = _current_node(feature_root, payload)
    if not node_id:
        return None
    if node_id in owners:
        return None
    return owners, rel


def _mutates_near(command, needle):
    """命令里 ``needle`` 附近有没有"在改写"的迹象。

    **读一下不算改写** —— 跨节点对账时读别的节点的产物是常事。
    """
    normalized = command.replace("\\", "/")
    start = 0
    while True:
        index = normalized.find(needle, start)
        if index < 0:
            return False
        window = normalized[max(0, index - 120): index + len(needle) + 120]
        if any(hint in window for hint in _MUTATION_HINTS):
            return True
        if _has_write_evidence(window):
            return True
        start = index + len(needle)


def _foreign_artifact_in_command(command, feature_root, payload):
    """命令要改「别的节点的产物」→ ``(归属节点列表, 相对路径)``；不是就返回 None。

    **只认「明确提到路径 + 明确在改」** —— 读一下别的节点的产物是允许的
    （跨节点对账很常见）。
    """
    if feature_root is None:
        return None
    node_id = _current_node(feature_root, payload)
    if not node_id:
        return None
    for path, owners in node_scope.artifact_owners().items():
        if node_id in owners or "*" in path:
            continue
        base = path.rsplit("/", 1)[-1]
        if path in command or (base and base in command):
            if _mutates_near(command, path if path in command else base):
                return owners, path
    return None


def _foreign_script(command, feature_root, payload):
    """命令要跑「别的节点的破坏性脚本」→ ``(归属节点列表, 脚本名)``。

    例：``hooks/prune_shots.py`` 会**直接删掉**端到端截图 ——
    那是 ``test.e2e`` 的取证产物，别的节点跑它就是越界。
    """
    if feature_root is None:
        return None
    node_id = _current_node(feature_root, payload)
    if not node_id:
        return None
    normalized = command.replace("\\", "/")
    for script, owner in node_scope.SCRIPT_OWNERS.items():
        if owner == node_id:
            continue
        if script in normalized:
            return [owner], script
    return None


def _ownership_reason(owners, target):
    """归属文案 —— 说清「这份产物归谁」，**不给补齐步骤**。"""
    labels = []
    for owner in owners:
        label = node_scope.node_label(owner) or owner
        text = "%s（%s）" % (owner, label) if label != owner else owner
        if text not in labels:
            labels.append(text)
    return (
        "NODE_ARTIFACT_OWNED: {} 属于 {} 节点，本节点不要改它"
        "（各节点产物归属见 board_config.json 的 artifacts.outputs）。"
        "修复：本节点只写自己的产物；这份产物留给它自己收口时处理。"
        .format(target, "、".join(labels))
    )


def _ownership_reason(owners, target):
    """归属文案 —— 说清「这份产物归谁」，**不给补齐步骤**。"""
    labels = []
    for owner in owners:
        label = node_scope.node_label(owner) or owner
        text = "%s（%s）" % (owner, label) if label != owner else owner
        if text not in labels:
            labels.append(text)
    return (
        "NODE_ARTIFACT_OWNED: {} 属于 {} 节点，本节点不要改它"
        "（各节点产物归属见 board_config.json 的 artifacts.outputs）。"
        "修复：本节点只写自己的产物；这份产物留给它自己收口时处理。"
        .format(target, "、".join(labels))
    )



def guard(payload):
    name = tool_name(payload)
    tool_input = _tool_input(payload)
    feature_root = _feature_root()
    if name in FILE_WRITE_TOOLS:
        try:
            paths = tool_write_paths(payload)
        except (OSError, RuntimeError, ValueError) as exc:
            return _guard_reason(str(exc))
        for candidate in paths:
            path = str(candidate)
            fix_target = _fix_target(candidate)
            if fix_target is True or (fix_target is None and (
                _fix_protects_formal_contract(candidate) or protected_path(path)
            )):
                _record_block(payload, "RUNTIME_ARTIFACT_DIRECT_WRITE", target_path=path)
                return _guard_reason(
                    "RUNTIME_ARTIFACT_OWNED: {} 只能由对应 Runtime writer 生成；修复：调用 hooks 下的专用 writer/runner。".format(path)
                )
            hit = _foreign_artifact(feature_root, candidate, payload)
            if hit:
                owners, rel = hit
                _record_block(payload, "NODE_ARTIFACT_DIRECT_WRITE", target_path=path)
                return _guard_reason(_ownership_reason(owners, rel))
    if name.lower() in {"execute", "bash", "shell"}:
        command = _command(tool_input, payload)
        if not command:
            return None
        words = _words(command)
        if _verified_utest_script(words):
            return None
        if "evidence_store" in command or any(
            Path(token).name == "evidence_store.py" for token in words
        ):
            _record_block(payload, "EVIDENCE_STORE_DIRECT_APPEND", command=command)
            return _guard_reason(
                "RUNTIME_ARTIFACT_OWNED: 禁止直接 append Evidence；修复：使用 task/test runner 记录真实执行。"
            )
        if _mentions_protected_artifact(command) and _mutates(command):
            _record_block(payload, "RUNTIME_ARTIFACT_COMMAND_MUTATION", command=command)
            return _guard_reason(
                "RUNTIME_ARTIFACT_OWNED: 命令将修改 Runtime-owned 产物；修复：使用对应 Runtime writer/runner。"
            )
        hit = _foreign_script(command, feature_root, payload)
        if hit:
            owners, script = hit
            _record_block(payload, "NODE_ARTIFACT_SCRIPT_MUTATION", command=command)
            return _guard_reason(_ownership_reason(owners, script))
        hit = _foreign_artifact_in_command(command, feature_root, payload)
        if hit:
            owners, rel = hit
            _record_block(payload, "NODE_ARTIFACT_COMMAND_MUTATION", command=command)
            return _guard_reason(_ownership_reason(owners, rel))
    return None


def main():
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except ValueError:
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
