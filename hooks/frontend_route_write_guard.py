#!/usr/bin/env python3
"""Block business-code writes until task and route gates authorize them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.state_store import load_state_json_records_result  # noqa: E402
from paths import get_plugin_output_workspace, resolve_project_dir  # noqa: E402
from resolve_frontend_html_route import (  # noqa: E402
    FrontendRouteError,
    ROUTE_ABSOLUTE,
    ROUTE_MISSING,
    ROUTE_NONE,
    ROUTE_SPEC_DRIVEN,
    ROUTE_STANDARD,
    existing_evidence_path,
    feature_dir,
    read_json,
    resolve_frontend_route,
)
from hooks.code_dialogue_ownership import code_dialogue_run_matches, code_dialogue_threads, read_code_dialogues  # noqa: E402
try:
    from hooks.path_utils import path_within  # noqa: E402
except ImportError:  # Direct hook execution from the plugin hooks directory.
    from path_utils import path_within  # noqa: E402
from hooks.task_run_integrity import strict_task_run_integrity_error  # noqa: E402
from hooks.plan_write_ownership import is_test_asset_path  # noqa: E402
from hooks.utest_test_environment import prospective_content, validate_worktree_pom  # noqa: E402
from hooks.merge_resolution import resolution_write_error  # noqa: E402
from hooks.runtime_artifact_guard import (  # noqa: E402
    FILE_WRITE_TOOLS, tool_call_id, tool_name, tool_session_id, tool_working_directory, tool_write_paths,
)
from ui_context import UIContextError, load_ui_context  # noqa: E402


BLOCK_EXIT_CODE = 2
FRONTEND_CODE_SUFFIXES = {
    ".tsx",
    ".jsx",
    ".vue",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".styl",
    ".ts",
    ".js",
    ".mjs",
    ".cjs",
}
BACKEND_CODE_SUFFIXES = {
    ".java",
    ".kt",
    ".kts",
    ".groovy",
    ".scala",
    ".py",
    ".go",
    ".rs",
    ".cs",
    ".rb",
    ".php",
    ".xml",
    ".sql",
    ".properties",
    ".yaml",
    ".yml",
    ".json",
}
BUSINESS_CODE_SUFFIXES = FRONTEND_CODE_SUFFIXES | BACKEND_CODE_SUFFIXES


def read_stdin_text() -> str:
    raw = sys.stdin.buffer.read()
    if not raw:
        return ""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode(sys.stdin.encoding or "utf-8", errors="replace")


def workspace_from_payload(payload: dict) -> Path | None:
    plugin_workspace = str(os.environ.get("PLUGIN_WORKSPACE") or "").strip()
    project_code = resolve_project_dir(os.environ)
    if plugin_workspace and project_code and "/" not in project_code and "\\" not in project_code:
        return (Path(plugin_workspace).expanduser() / project_code).resolve(strict=False)
    try:
        return get_plugin_output_workspace()
    except ValueError:
        if workspace := os.environ.get("WORKSPACE_PATH"):
            return Path(workspace).resolve(strict=False)
        return tool_working_directory(payload) if payload.get("cwd") else None


def current_feature() -> str:
    return str(os.environ.get("FEATURE_ID") or "").strip()


def current_checkpoint(workspace: Path, feature: str) -> str:
    result = load_state_json_records_result(workspace)
    if not result.exists or result.fatal_errors:
        return ""
    record = result.records.get(feature)
    if not isinstance(record, dict):
        return ""
    checkpoint = record.get("checkpoint", "")
    return checkpoint if isinstance(checkpoint, str) else ""


_CURRENT_PAYLOAD: dict | None = None


def _classify_write_block_code(reason: str) -> str:
    lowered = reason.lower()
    if ".task-runs artifacts are runner-owned" in lowered:
        return "TASK_RUN_DIRECT_EDIT_FORBIDDEN"
    if "requires exactly one active task run" in lowered:
        return "MISSING_ACTIVE_TASK_RUN"
    if "authorization invalid" in lowered or "identity mismatch" in lowered:
        return "TASK_RUN_INTEGRITY_INVALID"
    if "does not authorize source writes" in lowered or "does not permit business source writes" in lowered:
        return "TASK_RUN_MODE_OR_STATUS_FORBIDDEN"
    if "merge" in lowered and "resolution" in lowered:
        return "MERGE_RESOLUTION_WRITE_FORBIDDEN"
    if "test" in lowered:
        return "TEST_ASSET_WRITE_FORBIDDEN"
    return "FRONTEND_ROUTE_WRITE_BLOCKED"


def block(reason: str, *, system_message: str | None = None) -> int:
    try:
        from hooks.parallel_failure import record_hook_block
        payload = _CURRENT_PAYLOAD if isinstance(_CURRENT_PAYLOAD, dict) else {}
        target = next(iter(tool_write_paths(payload)), None)
        record_hook_block(
            workspace=workspace_from_payload(payload),
            feature=current_feature() or None,
            hook_name="frontend_route_write_guard",
            error_code=_classify_write_block_code(reason),
            blocked_tool=tool_name(payload) or "write_file",
            target_path=target,
            host_dispatch_auth=payload.get("hostDispatchAuth") if isinstance(payload.get("hostDispatchAuth"), dict) else None,
        )
    except Exception:
        pass
    print(reason, file=sys.stderr)
    json.dump(
        {
            "decision": "block",
            "reason": reason,
            "systemMessage": system_message or (
                "前端代码生成必须先进入 with-absolute-html 或 with-standard-html：运行 route resolver、"
                "完整读取 route SKILL.md，创建 route write_todos，并由 route SKILL 转交 parser 后再写前端源码。"
            ),
        },
        sys.stdout,
        ensure_ascii=False,
    )
    return BLOCK_EXIT_CODE


def is_frontend_code_path(path: Path) -> bool:
    return path.suffix.lower() in FRONTEND_CODE_SUFFIXES


def is_business_code_path(path: Path) -> bool:
    return path.suffix.lower() in BUSINESS_CODE_SUFFIXES


def is_managed_task_run_path(path: Path, workspace: Path, feature: str) -> bool:
    managed_root = (feature_dir(workspace, feature) / ".task-runs").resolve(strict=False)
    try:
        path.resolve(strict=False).relative_to(managed_root)
        return True
    except ValueError:
        return False


def is_any_task_run_artifact_path(path: Path) -> bool:
    parts = path.resolve(strict=False).parts
    for index, part in enumerate(parts):
        if part != ".autobizdevops":
            continue
        if index + 3 < len(parts) and parts[index + 1] == "features":
            return ".task-runs" in parts[index + 3:]
    return False


def missing_protocol_flags(evidence: dict) -> list[str]:
    required = ("routeSkillReadComplete", "routeTodosCreated", "parserRead")
    return [flag for flag in required if evidence.get(flag) is not True]


def protocol_next_step(feature: str, missing: list[str], task_id: str | None = None) -> str:
    task_option = f" --task-id {task_id}" if task_id else ""
    if "routeSkillReadComplete" in missing:
        return (
            "read route SKILL.md to EOF, then run "
            f"`python hooks/resolve_frontend_html_route.py --feature {feature}{task_option} "
            "--mark route-skill-read-complete --json`"
        )
    if "routeTodosCreated" in missing:
        return (
            "create route write_todos, then run "
            f"`python hooks/resolve_frontend_html_route.py --feature {feature}{task_option} "
            "--mark route-todos-created --json`"
        )
    if "parserRead" in missing:
        return (
            "read delegated parser, then run "
            f"`python hooks/resolve_frontend_html_route.py --feature {feature}{task_option} "
            "--mark parser-read --json`"
        )
    return "rerun frontend route protocol"


def validate_frontend_write(workspace: Path, feature: str, *, target_path: Path | None = None,
                            repair_scope: tuple[str, str] | None = None) -> int:
    try:
        ui_context = load_ui_context(feature_dir(workspace, feature))
    except UIContextError as exc:
        return block(f"UI_CONTEXT.json 非法，无法解析前端 route: {exc}")
    if isinstance(ui_context, dict) and ui_context.get("uiRequired") is False:
        return block("UI_CONTEXT.json 标记 uiRequired=false，当前任务不允许写前端业务代码")

    batch_id, task_id = repair_scope or _frontend_route_scope(workspace, feature, target_path)
    try:
        evidence_file = existing_evidence_path(workspace, feature, task_id)
    except FrontendRouteError as exc:
        return block(f"活动 TASK 的前端 route 身份无效: {exc}")
    evidence = read_json(evidence_file)
    if not evidence and repair_scope:
        return block("batch fix requires fresh task-scoped FRONTEND_ROUTE.json")
    if not evidence:
        try:
            resolved = resolve_frontend_route(
                workspace,
                feature,
                write_evidence=False,
                batch_id=batch_id,
                task_id=task_id,
            )
        except FrontendRouteError as exc:
            return block(
                f"UI_CONTEXT.json 与 Plan 作用域无法解析前端 route: {exc}",
                system_message=(
                    "前端 route 必须能在当前 Batch/TASK 作用域内解析："
                    "固定并行模式不写 activeBatchId，请携带 --task-id 或 --batch-id 重跑 resolver。"
                ),
            )
        if resolved.get("source") == "UI_CONTEXT.json" and resolved.get("route") == ROUTE_NONE:
            return block("UI_CONTEXT.json 标记 uiRequired=false，当前任务不允许写前端业务代码")
        if resolved.get("triggered"):
            return block(f"写前端代码前缺少 FRONTEND_ROUTE.json: {evidence_file}")
        return 0

    route = evidence.get("route")
    if route == ROUTE_NONE and evidence.get("source") == "UI_CONTEXT.json":
        return block("UI_CONTEXT.json 标记 uiRequired=false，当前任务不允许写前端业务代码")
    if route == ROUTE_SPEC_DRIVEN:
        return 0
    if route == ROUTE_MISSING and evidence.get("source") == "UI_CONTEXT.json":
        return 0
    if route not in {ROUTE_ABSOLUTE, ROUTE_STANDARD}:
        return block(f"当前 frontend route 不允许写前端代码: {route}")
    missing = missing_protocol_flags(evidence)
    if missing:
        return block(
            "frontend route protocol incomplete: "
            f"missing={','.join(missing)}; next={protocol_next_step(feature, missing, task_id)}"
        )
    if evidence.get("routeSkillReadComplete") is not True:
        return block("写前端代码前必须完整读取对应 route SKILL.md")
    if evidence.get("routeTodosCreated") is not True:
        return block("写前端代码前必须按 route SKILL.md 创建 write_todos 清单")
    if evidence.get("parserRead") is not True:
        return block("写前端代码前必须由 route SKILL 转交并读取对应 parser 文档")
    return 0


def _path_within(path: Path, root: Path) -> bool:
    return path_within(path, root)


def _active_runs_for_write_target(
    active_runs: list[tuple[Path, dict]],
    target_path: Path | None,
) -> list[tuple[Path, dict]]:
    """Return the most-specific active runs that own ``target_path``.

    Native Git worktrees for parallel Batches can live below the primary
    checkout.  A simple ancestor match could therefore select both a legacy
    primary-checkout run and the Batch run.  Keep only the deepest matching
    ``codeWorkspace`` so a write in one worktree is authorized by its own
    task run, never by a sibling Batch or a parent checkout.
    """
    if target_path is None:
        return active_runs
    matches: list[tuple[Path, dict, Path]] = []
    for run_path, run in active_runs:
        raw_workspace = run.get("codeWorkspace")
        if not isinstance(raw_workspace, str) or not raw_workspace.strip():
            continue
        code_workspace = Path(raw_workspace).expanduser().resolve(strict=False)
        if _path_within(target_path, code_workspace):
            matches.append((run_path, run, code_workspace))
    if not matches:
        return []
    deepest = max(len(item[2].parts) for item in matches)
    return [(run_path, run) for run_path, run, root in matches if len(root.parts) == deepest]


def _test_stage_worktrees(manifest: dict) -> list[tuple[str, Path, dict, str]]:
    """Return test-authorized worktrees declared by one runtime manifest.

    Delivery Batches own UTest in ``test``.  The one post-merge validation
    Batch owns E2E in ``e2e_test`` and can have one worktree per repository.
    Neither is a global workflow checkpoint.
    """

    candidates: list[tuple[str, Path, dict, str]] = []
    for batch_id, batch in (manifest.get("batches") or {}).items():
        if not isinstance(batch_id, str) or not isinstance(batch, dict):
            continue
        worktree = batch.get("worktreePath")
        if isinstance(worktree, str) and worktree.strip():
            candidates.append((batch_id, Path(worktree).expanduser().resolve(strict=False), batch, "test"))
    for batch_id, batch in (manifest.get("validationBatches") or {}).items():
        if not isinstance(batch_id, str) or not isinstance(batch, dict):
            continue
        worktrees = batch.get("worktrees")
        if not isinstance(worktrees, dict):
            continue
        for worktree in worktrees.values():
            if isinstance(worktree, str) and worktree.strip():
                candidates.append((batch_id, Path(worktree).expanduser().resolve(strict=False), batch, "e2e_test"))
    return candidates


def _test_write_owner(
    workspace: Path,
    feature: str,
    target_path: Path,
    *, test_environment: bool = False,
) -> tuple[str, Path, dict, str] | None:
    """Find the deepest runtime Worktree that owns a test-asset write."""

    manifests = (feature_dir(workspace, feature) / ".parallel-runs").glob("*/manifest.json")
    matches: list[tuple[str, Path, dict, str]] = []
    for manifest_path in manifests:
        manifest = read_json(manifest_path)
        for batch_id, worktree, batch, stage in _test_stage_worktrees(manifest):
            if not _path_within(target_path, worktree):
                continue
            relative = target_path.resolve(strict=False).relative_to(worktree)
            if is_test_asset_path(relative.as_posix()) or (test_environment and relative.name == "pom.xml"):
                owner_batch = batch
                if test_environment:
                    lease = read_json(manifest_path.parent / "leases" / (batch_id + ".json"))
                    owner_batch = dict(batch, testEnvironmentLeaseValid=isinstance(lease, dict) and
                                       isinstance(lease.get("expiresEpoch"), (int, float)) and lease["expiresEpoch"] > time.time())
                matches.append((batch_id, worktree, owner_batch, stage))
    if not matches:
        return None
    depth = max(len(worktree.parts) for _, worktree, _, _ in matches)
    deepest = [item for item in matches if len(item[1].parts) == depth]
    return deepest[0] if len(deepest) == 1 else None


def validate_test_asset_write(workspace: Path, feature: str, *, target_path: Path,
                              test_environment: bool = False, content: str | None = None) -> int:
    """Authorize test writes only during their owning Batch test substage."""

    owner = _test_write_owner(workspace, feature, target_path, test_environment=test_environment)
    if owner is None:
        return block(
            f"test asset write is outside an active Batch Worktree: {target_path}",
            system_message="测试资产只能在当前 Batch 的原生 Worktree 且 test 子阶段运行时写入。",
        )
    batch_id, worktree, batch, stage = owner
    states = batch.get("stageStates") if isinstance(batch.get("stageStates"), dict) else {}
    stage_state = states.get(stage)
    if not isinstance(stage_state, dict) or stage_state.get("status") != "running":
        actual = stage_state.get("status") if isinstance(stage_state, dict) else None
        return block(
            f"test asset write requires {stage} stage=running for Batch {batch_id}: found={actual}",
            system_message="测试资产写入必须由固定 Code Workflow 启动对应 Batch 的测试子阶段授权。",
        )
    if stage == "test":
        review = states.get("review")
        if not isinstance(review, dict) or review.get("status") != "passed":
            return block(
                f"test asset write requires review=passed for Batch {batch_id}",
                system_message="UTest 只能在当前 Batch 的生产代码 Review 通过后执行。",
            )
    if test_environment:
        if not batch.get("testEnvironmentLeaseValid"):
            return block("test_environment_lease_invalid", system_message="POM 测试环境写入要求当前 Batch 的有效 lease；无需启动生产 TASK。")
        result = validate_worktree_pom(worktree, target_path.relative_to(worktree), after=content)
        if not result["allowed"]:
            return block(result["reason"] + ": " + result.get("detail", ""),
                         system_message="test 阶段允许修改 POM 的测试依赖和测试插件；生产依赖、parent/BOM 和共享属性变更须回实现阶段。")
    return 0


def validate_merge_resolution_write(workspace: Path, feature: str, target_path: Path) -> int | None:
    """Conflict edits belong to the candidate stage, not a completed TASK run."""
    matches = []
    for manifest_path in (feature_dir(workspace, feature) / ".parallel-runs").glob("*/manifest.json"):
        manifest = read_json(manifest_path)
        for record in (manifest.get("workspaceSync") or {}).values():
            if not isinstance(record, dict) or not isinstance(record.get("worktreePath"), str):
                continue
            worktree = Path(record["worktreePath"]).resolve(strict=False)
            if _path_within(target_path, worktree):
                matches.append((worktree, manifest, record, "workspace_sync"))
        for record in (manifest.get("mergeTrains") or {}).values():
            if not isinstance(record, dict) or not isinstance(record.get("worktreePath"), str):
                continue
            worktree = Path(record["worktreePath"]).resolve(strict=False)
            if _path_within(target_path, worktree):
                matches.append((worktree, manifest, record, "candidate"))
        if manifest.get("integrationMode") == "isolated":
            for ref, binding in (manifest.get("repositories") or {}).items():
                if binding.get("integrationRepositoryRef", ref) != ref:
                    continue
                integration = binding.get("integration") or {}
                if not isinstance(integration.get("worktreePath"), str):
                    continue
                worktree = Path(integration["worktreePath"]).resolve(strict=False)
                if _path_within(target_path, worktree):
                    matches.append((worktree, manifest, binding, "integration"))
    if not matches:
        return None
    deepest = max(len(item[0].parts) for item in matches)
    owners = [item for item in matches if len(item[0].parts) == deepest]
    if len(owners) != 1:
        return block("candidate_resolution_owner_ambiguous")
    _, manifest, record, kind = owners[0]
    if kind == "workspace_sync":
        from hooks.parallel_workspace_sync import resolution_write_error as workspace_resolution_write_error
        error = workspace_resolution_write_error(workspace, manifest, record, target_path)
        if error:
            return block(error, system_message="工作区同步只允许编辑 Runtime 登记的临时冲突文件；交还 complete 写回，禁止直接修改用户目录或提交。")
        return 0
    if kind == "integration":
        from hooks.parallel_integration import integration_sync_write_error
        error = integration_sync_write_error(manifest, record, target_path)
        if error:
            return block(error, system_message="集成 Worktree 仅允许编辑 sync-main 返回的冲突文件；完成后交还 complete-sync 提交并重新验证。")
        return 0
    error = resolution_write_error(manifest, record, target_path)
    if error:
        return block(error, system_message="冲突文件写入需由 prepare-resolution 授权当前候选；解决后交还插件 complete-resolution 提交。")
    return 0


def _active_task_runs(workspace: Path, feature: str) -> list[tuple[Path, dict]]:
    """Return runner-owned Task runs that may still authorize a write."""

    target = feature_dir(workspace, feature)
    active_runs: list[tuple[Path, dict]] = []
    for path in (target / ".task-runs").glob("T*/*.json"):
        payload = read_json(path)
        if (
            payload.get("featureId") == feature
            and payload.get("status") not in {"implemented", "done", "failed", "aborted"}
        ):
            active_runs.append((path, payload))
    return active_runs


def _frontend_route_scope(
    workspace: Path,
    feature: str,
    target_path: Path | None,
) -> tuple[str | None, str | None]:
    """Return the ``(batchId, taskId)`` that own one frontend write.

    A fixed parallel Code run clears the root ``activeBatchId`` and drives
    execution from the scheduler manifest, so the resolver cannot scope visual
    sources from the Plan alone.  The owning Task run still records both ids and
    is the only durable, per-write scope signal available here.
    """

    active_runs = _active_task_runs(workspace, feature)
    authorized = _active_runs_for_write_target(active_runs, target_path)
    if len(authorized) != 1:
        if len(active_runs) != 1:
            return None, None
        authorized = active_runs
    run = authorized[0][1]
    batch_id = run.get("batchId")
    task_id = run.get("taskId")
    return (
        batch_id if isinstance(batch_id, str) and batch_id.strip() else None,
        task_id if isinstance(task_id, str) and task_id.strip() else None,
    )


def validate_code_task_run_write(
    workspace: Path,
    feature: str,
    *,
    target_path: Path | None = None,
) -> int:
    active_runs = _active_task_runs(workspace, feature)
    authorized_runs = _active_runs_for_write_target(active_runs, target_path)
    if len(authorized_runs) != 1:
        location = f" for write target {target_path}" if target_path is not None else ""
        return block(
            "business code write requires exactly one active task run"
            f"{location}: found={len(authorized_runs)}; totalActive={len(active_runs)}; "
            "next=run task_runner.py start",
            system_message="业务代码写入前必须存在一个由 task_runner 创建的活动 run。",
        )
    run_path, run = authorized_runs[0]
    integrity_error = strict_task_run_integrity_error(run)
    if integrity_error is not None:
        return block(
            f"active task run authorization invalid: {integrity_error}",
            system_message="活动 task run 不是完整且可验证的 v2 runner 产物，禁止据此授权写代码。",
        )
    if run_path.parent.name != run.get("taskId") or run_path.stem != run.get("runId"):
        return block(
            "active task run path identity mismatch",
            system_message="活动 task run 的路径身份与密封内容不一致，禁止据此授权写代码。",
        )
    if run.get("codeSessionRunId") is not None or run.get("codeSessionThreadId") is not None:
        hook_session = tool_session_id(_CURRENT_PAYLOAD or {})
        batch_id = run["batchId"]
        try:
            ledger = read_code_dialogues(feature_dir(workspace, feature))
            entry = ledger.get("batches", {}).get(batch_id)
            authorized = (entry and not entry.get("receiptId") and entry["threadId"] == hook_session
                          and code_dialogue_run_matches(run, ledger["id"], batch_id, code_dialogue_threads(entry)))
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            authorized = False
        if not authorized:
            return block("Code TASK belongs to a different conversation", system_message="请在当前拥有 Batch 的对话修改源码。")
    if run.get("status") != "started":
        return block(
            f"task run status={run.get('status')} does not authorize source writes",
            system_message="只有 started 状态的活动 task run 可以授权业务源码写入。",
        )
    execution_mode = run.get("executionMode")
    if execution_mode != "code":
        return block(
            f"executionMode={execution_mode} does not permit business source writes",
            system_message="verified_existing 与 external_dependency 任务不得写入业务源码。",
        )
    return 0


def _validate_code_writes(workspace: Path, feature: str, candidate_paths: list[Path], payload: dict) -> int:
    for target_path in candidate_paths:
        resolution_result = validate_merge_resolution_write(workspace, feature, target_path)
        if resolution_result is not None:
            if resolution_result:
                return resolution_result
            continue
        # A mixed Maven manifest has semantic test ownership. Never globally
        # mark every pom.xml as a test asset, including during Code/Review.
        if target_path.name == "pom.xml":
            owner = _test_write_owner(workspace, feature, target_path, test_environment=True)
            if owner is not None:
                states = owner[2].get("stageStates", {})
                if states.get(owner[3], {}).get("status") == "running":
                    try:
                        content = prospective_content(target_path, payload.get("tool_input", {}))
                    except (ValueError, OSError) as exc:
                        return block(str(exc), system_message="POM 测试环境修改需提供完整内容或精确替换；也可使用 utest_runtime.py apply-pom。")
                    result = validate_test_asset_write(workspace, feature, target_path=target_path,
                                                       test_environment=True, content=content)
                    if result:
                        return result
                    continue
        # A unified Code checkpoint spans implementation, review, UTest and
        # final E2E.  Test assets therefore need their own runtime-stage
        # authorization before extension-based production-code checks.
        if is_test_asset_path(target_path.as_posix()):
            result = validate_test_asset_write(workspace, feature, target_path=target_path)
            if result:
                return result
            continue
        if is_frontend_code_path(target_path):
            result = validate_frontend_write(workspace, feature, target_path=target_path)
            if result:
                return result
        if is_business_code_path(target_path):
            result = validate_code_task_run_write(workspace, feature, target_path=target_path)
            if result:
                return result
    return 0


def main() -> int:
    global _CURRENT_PAYLOAD
    raw_input = read_stdin_text()
    if not raw_input.strip():
        return 0
    payload = json.loads(raw_input)
    if not isinstance(payload, dict):
        return 0
    _CURRENT_PAYLOAD = payload
    try:
        candidate_paths = tool_write_paths(payload)
        if any(is_any_task_run_artifact_path(path) for path in candidate_paths):
            return block(
                ".task-runs artifacts are runner-owned and cannot be edited directly",
                system_message=".task-runs 只能由 task_runner 原子写入，禁止手工创建或修改。",
            )
        feature = current_feature()
        workspace = workspace_from_payload(payload)
        if workspace is None:
            return 0
        from hooks.batch_fix import check_fix_source_writes, related_batch_fixes
        from hooks.lite_delivery import feature_base, lite_record, validate_write_targets

        missing_paths = not candidate_paths and tool_name(payload) in FILE_WRITE_TOOLS
        cwd = tool_working_directory(payload) if missing_paths else None
        lexical = tool_write_paths(payload, preserve_lexical=True) if candidate_paths else []
        related = related_batch_fixes(workspace, candidate_paths, feature=feature if missing_paths else None,
                                      cwd=cwd, lexical_paths=lexical)
        if len(related) > 1:
            return block("batch_fix_multiple_write_owners")
        base, targets = next(iter(related.items()), (None, []))
        lite = lite_record(workspace, feature) if feature else None
        if base is not None:
            from hooks.code_dialogue_ownership import active_batch_fix
            from hooks.runtime_artifact_guard import _fix_target

            active_fix = active_batch_fix(base, hydrate=False)
            if active_fix and active_fix.get("schemaVersion") == 2:
                if [str(path) for path in lexical] != [str(path) for path in candidate_paths]:
                    return block("batch_fix_unsafe_path")
                if feature and feature != base.name:
                    return block("batch_fix_feature_context_mismatch")
                if any(path not in targets and _fix_target(path) is not False for path in candidate_paths):
                    return block("batch_fix_source_write_unowned")
                if len(targets) != len(candidate_paths):
                    return block("batch_fix_separate_source_and_document_writes")
            if not targets:
                return block("batch_fix_source_write_paths_required")
        if lite and base is None and lite["checkpoint"] in {"lite_plan_in_progress", "lite_code_in_progress"}:
            validate_write_targets(feature_base(workspace, feature), lite, lexical)
        if feature and current_checkpoint(workspace, feature) == "code_in_progress":
            fix_targets = {str(path) for path in targets}
            remaining = [path for path in candidate_paths if str(path) not in fix_targets]
            if result := _validate_code_writes(workspace, feature, remaining, payload):
                return result
        if base is not None and not check_fix_source_writes(
            base, targets, call_id=tool_call_id(payload),
        ):
            return block("batch_fix_source_write_unowned")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        return block(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
