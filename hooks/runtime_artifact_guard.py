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


def _mutates(command):
    words = _words(command)
    executable = Path(words[0]).name.lower() if words else ""
    mutators = {Path(item).name.lower() for item in words} & MUTATING_COMMANDS
    if mutators - {"sed"}:
        return True
    if "sed" in mutators and any(item == "-i" or item.startswith("-i") for item in words[1:]):
        return True
    if executable in {"python", "python3", "node", "ruby", "bash", "sh", "zsh"}:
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


def guard(payload):
    name = tool_name(payload)
    tool_input = _tool_input(payload)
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
