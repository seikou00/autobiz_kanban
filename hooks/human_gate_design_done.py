#!/usr/bin/env python3
"""Request confirmation before committing technical design or the Lite plan."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any

if __package__:
    from .code_shell_analysis import _tokens, analyze_script
else:
    from code_shell_analysis import _tokens, analyze_script


DESIGN_DONE_CHECKPOINT = "design_done"
LITE_PLAN_DONE_CHECKPOINT = "lite_plan_done"
SYSTEM_MESSAGE = "请确认技术设计产物无误，再将该阶段推进为完成！"
LITE_SYSTEM_MESSAGE = "请确认 LITE_SPEC.md、验收标准和本次参与的仓库后，再进入实现。"


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def command_words(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def command_variants(command: str) -> list[str]:
    """Include the command passed to common shell ``-c`` / ``-lc`` wrappers."""
    variants = [command]
    normalized = command.replace("\\", "/")
    if normalized != command:
        variants.append(normalized)
    for candidate in tuple(variants):
        tokens = command_words(candidate)
        for index, token in enumerate(tokens):
            if token in {"-c", "-lc"} and index + 1 < len(tokens):
                variants.append(tokens[index + 1])
    return variants


def is_update_checkpoint_script(token: str) -> bool:
    return token.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] == "update_checkpoint.py"


def option_value(tokens: list[str], *names: str) -> str | None:
    for index in range(len(tokens) - 1, -1, -1):
        token = tokens[index]
        for name in names:
            if token == name:
                return tokens[index + 1] if index + 1 < len(tokens) else None
            if token.startswith(name + "="):
                return token[len(name) + 1 :]
    return None


def has_option(tokens: list[str], *names: str) -> bool:
    return any(token == name or token.startswith(name + "=") for token in tokens for name in names)


def command_statements(command: str) -> list[list[str]]:
    try:
        tokens = _tokens(command)
        statements: list[list[str]] = [[]]
        for token in tokens:
            if token.operator and token.raw in {";", "\n", "&&", "||", "|", "&", "(", ")"}:
                statements.append([])
            elif not token.operator:
                statements[-1].append(token.value)
        return statements
    except ValueError:
        return [command_words(command)]


def approval_checkpoint(command: str) -> str | None:
    for variant in command_variants(command):
        for tokens in command_statements(variant):
            for index, token in enumerate(tokens):
                if not is_update_checkpoint_script(token):
                    continue
                args = tokens[index + 1 :]
                checkpoint = option_value(args, "--checkpoint", "-c")
                if not has_option(args, "--dry-run") and checkpoint in {DESIGN_DONE_CHECKPOINT, LITE_PLAN_DONE_CHECKPOINT}:
                    return checkpoint
    return None


def is_design_done_checkpoint_command(command: str) -> bool:
    return approval_checkpoint(command) == DESIGN_DONE_CHECKPOINT


def extract_command(payload: dict[str, Any]) -> str:
    tool_input = as_dict(payload.get("tool_input") or payload.get("input"))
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


def lite_fix_approval(command: str) -> bool:
    """Recognize only the CLI's actual Finish approval option."""
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from hooks.batch_fix import build_parser
    from hooks.code_dialogue_ownership import read_batch_fix
    from hooks.json_writer_common import WriterError, feature_dir, resolve_feature, resolve_workspace

    for variant in command_variants(command):
        analyzed = analyze_script(variant, str(Path.cwd()))
        for tokens in [*command_statements(variant), *(item.argv for item in analyzed.invocations)]:
            if not tokens or not re.fullmatch(r"(?:py|python(?:3(?:\.\d+)?)?)(?:\.exe)?",
                                               tokens[0].replace("\\", "/").rsplit("/", 1)[-1]):
                continue
            args = tokens[1:]
            while args and (args[:2] == ["-X", "utf8"] or args[0] == "-B"):
                args = args[2:] if args[0] == "-X" else args[1:]
            if (len(args) < 2 or args[0].replace("\\", "/").rsplit("/", 1)[-1] != "batch_fix.py"
                    or args[1] != "finish" or "--" in args[2:]):
                continue
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    parsed = build_parser().parse_args(args[1:])
            except SystemExit:
                continue
            expected = parsed.expected_lite_plan_sha256
            if parsed.dry_run or not expected:
                continue
            # Payload-only clients can identify the approval request without a
            # Feature fixture. The CLI always enforces session state and digest.
            try:
                workspace = resolve_workspace(parsed.workspace)
                feature = resolve_feature(parsed.feature)
                base = feature_dir(workspace, feature)
                session = read_batch_fix(base, parsed.fix_id)
            except (OSError, ValueError, KeyError, WriterError):
                if not parsed.workspace and not os.environ.get("PLUGIN_WORKSPACE"):
                    return True
                continue
            from hooks.feature_fix_transaction import _approval, assert_candidate

            if session.get("workflowTemplate") == "lite-v1" and session.get("lite", {}).get("liteSpecChanged"):
                try:
                    assert_candidate(session)
                    _approval(session, expected)
                except (OSError, ValueError):
                    continue
                return True
    return False


def should_request_human_gate(payload: dict[str, Any]) -> bool:
    if payload.get("tool_name") not in (None, "execute"):
        return False
    command = extract_command(payload)
    return approval_checkpoint(command) is not None or lite_fix_approval(command)


def main() -> int:
    raw_input = sys.stdin.read()
    if not raw_input.strip():
        return 0
    try:
        payload = json.loads(raw_input)
    except json.JSONDecodeError:
        return 0
    if isinstance(payload, dict) and should_request_human_gate(payload):
        json.dump(
            {"decision": "human_gate", "systemMessage": (
                LITE_SYSTEM_MESSAGE if (approval_checkpoint(extract_command(payload)) == LITE_PLAN_DONE_CHECKPOINT
                                        or lite_fix_approval(extract_command(payload)))
                else SYSTEM_MESSAGE
            )},
            sys.stdout,
            ensure_ascii=False,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
