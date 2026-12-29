#!/usr/bin/env python3
"""PreToolUse adapter. Parse a Runner command without executing the supplied shell."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def preflight(payload):
    from hooks.code_execution_guard import (
        _command, _execution_directory, _python_script, _tool_input, _workspace_root, analyze_script,
    )

    if str(payload.get("tool_name") or payload.get("toolName") or "execute").lower() != "execute":
        return None
    tool = _tool_input(payload)
    command = _command(payload, tool)
    if "prepare-compile" not in command:
        return None
    analysis = analyze_script(command, _execution_directory(payload, tool))
    # Compound or dynamic commands are checked by the Runner itself, when
    # the actual environment and arguments are known.
    if analysis.issues or len(analysis.invocations) != 1:
        return None
    invocation = analysis.invocations[0]
    script, argv = _python_script(invocation)
    if script != ROOT / "hooks/task_runner.py" or argv[:1] != ["prepare-compile"]:
        return None
    from hooks import task_runner

    output = io.StringIO()
    with redirect_stdout(output):
        try:
            args = task_runner.build_parser().parse_args(argv)
            workspace = _workspace_root()
            if workspace and args.workspace and Path(args.workspace).resolve() != workspace:
                return None
            args.quality_only = True
            result = task_runner._dispatch_task_command(args)
        except SystemExit:
            return None  # Runner supplies its normal argument diagnostics.
    if result:
        data = json.loads(output.getvalue())
        if data.get("additionalContext") and data.get("reason", "").startswith("JAVA_"):
            return {"decision": "block", "reason": data["reason"], "systemMessage": data["systemMessage"],
                    "additionalContext": data["additionalContext"]}
    return None


def main():
    raw = sys.stdin.read()
    if "prepare-compile" not in raw:
        return 0
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            return 0
        response = preflight(payload)
    except Exception as exc:
        response = {"decision": "block", "reason": "JAVA_QUALITY_HOOK_ERROR",
                    "systemMessage": "Java 编译前检查执行失败。",
                    "additionalContext": f"Stop and report the preflight failure: {str(exc)[:400]}"}
    if response:
        print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
