#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transactional execution entrypoint for structured code tasks."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, TypedDict


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.evidence_store import EvidenceStoreError, append_evidence, read_records, stream_path  # noqa: E402
from hooks.evidence_kernel import FileLock  # noqa: E402
from hooks.code_dialogue_ownership import (  # noqa: E402
    active_batch_fix,
    batch_fix_artifacts,
    batch_fix_binding,
    fix_repositories,
    fix_task_binding,
    fix_task_ids,
    code_dialogue_ledger as _code_dialogue_ledger,
    code_dialogue_run_matches,
    code_dialogue_threads,
    read_code_dialogues as _read_code_dialogues,
)
from hooks.runtime_guidance import RuntimeArgumentParser
from hooks.json_writer_common import atomic_write_json, resolve_feature, resolve_workspace  # noqa: E402
from hooks.plan_json import (  # noqa: E402
    PlanBundle,
    defer_to_test_stages_enabled,
    find_task,
    load_plan_bundle,
    normalize_status,
    task_contract_sha256,
    task_set_digest,
    task_execution_mode,
    task_execution_lane,
    task_workspace_roots,
)
from hooks.plan_writer import (  # noqa: E402
    PlanWriterInputError,
    record_task_implementation,
    set_task_execution_status,
)
from hooks.parallel_runtime import batch_workspace_ref, load_manifest, renew_lease  # noqa: E402
from hooks.parallel_batch_stage import begin_implementation  # noqa: E402
from hooks.parallel_batch_scheduler import (  # noqa: E402
    assert_batch_worktree_isolated,
)
from hooks.repository_snapshot import (  # noqa: E402
    RepositoryMap,
    RepositorySnapshotError,
    capture_file_snapshot,
    capture_untracked_files,
    resolve_git_root,
    resolve_repositories,
    snapshot_changes,
    unignored_runtime_artifact_paths,
    working_tree_changed_files,
)
from hooks.task_run_integrity import (  # noqa: E402
    task_run_integrity_error,
    task_run_integrity_sha256,
)
from hooks.code_execution_guard import (  # noqa: E402
    ACTIVE_CODE_RUN_STATUSES,
    FORBIDDEN_COMMAND_RE,
    _maven_arguments,
    _production_compile_argv,
)
from hooks.backend_compile_policy import assess_backend_compile_requirement  # noqa: E402

try:
    from hooks.path_utils import path_within, resolve_path, same_path
except ImportError:  # Direct hook execution compatibility.
    from path_utils import path_within, resolve_path, same_path


class CodeSessionBinding(TypedDict):
    workspace: str
    feature: str
    batchId: str
    runId: str
    repoRoot: str
    threadId: str
    threads: tuple[str, ...]


code_session_binding: ContextVar[CodeSessionBinding | None] = ContextVar("code_session_binding", default=None)


class TaskRunnerError(ValueError):
    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details = details


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _emit(ok: bool, **data: Any) -> int:
    print(json.dumps({"ok": ok, **data}, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def _emit_error(exc: ValueError) -> int:
    details = dict(exc.details) if isinstance(exc, TaskRunnerError) else {}
    message = str(exc)
    if "errorCategory" not in details:
        if "integrity" in message:
            details["errorCategory"] = "runner_integrity_failure"
        elif "workspace" in message and ("changed" in message or "mismatch" in message):
            details["errorCategory"] = "workspace_changed"
        elif message.startswith(("validation_command_policy_violation", "invalid_validation_")):
            details["errorCategory"] = "validation_contract_failure"
    return _emit(False, error=str(exc), **details)


def _feature_dir(workspace: Path, feature: str) -> Path:
    return workspace / ".autobizdevops" / "features" / feature


def _runs_dir(feature_dir: Path, task_id: str) -> Path:
    return feature_dir / ".task-runs" / task_id


def _run_path(feature_dir: Path, task_id: str, run_id: str) -> Path:
    return _runs_dir(feature_dir, task_id) / f"{run_id}.json"


def _task_run_lock(feature_dir: Path) -> FileLock:
    return FileLock(feature_dir / ".task-runs" / ".lock")


def _assert_parallel_context(
    workspace: Path,
    feature: str,
    parallel_run_id: str | None,
    batch_id: str,
    lease_token: str | None,
    code_workspace: Path | list[Path] | None = None,
) -> None:
    session = code_session_binding.get()
    if session is not None:
        requested = [code_workspace] if isinstance(code_workspace, Path) else code_workspace
        if (parallel_run_id is not None or not same_path(session["workspace"], workspace)
                or session["feature"] != feature or session["batchId"] != batch_id
                or not requested or len(requested) != 1
                or not same_path(resolve_git_root(requested[0]), session["repoRoot"])):
            raise TaskRunnerError("code_session_task_binding_mismatch")
        return
    if parallel_run_id is None:
        return
    if not lease_token:
        raise TaskRunnerError("parallel_lease_token_required", batchId=batch_id)
    try:
        manifest = load_manifest(workspace, feature, parallel_run_id)
    except ValueError as exc:
        raise TaskRunnerError(str(exc), batchId=batch_id) from exc
    entry = manifest.get("batches", {}).get(batch_id)
    if not isinstance(entry, dict):
        raise TaskRunnerError(f"parallel_batch_not_found:{batch_id}")
    try:
        # The agent executor has no persistent child-process guarantee.  Renew
        # the durable lease whenever a lease-bearing plugin command crosses a
        # workflow boundary instead of relying on a background daemon.
        renew_lease(workspace, feature, parallel_run_id, batch_id, lease_token)
    except ValueError as exc:
        raise TaskRunnerError(f"parallel_batch_lease_invalid:{batch_id}") from exc
    if code_workspace is not None:
        requested = [code_workspace] if isinstance(code_workspace, Path) else list(code_workspace)
        if len(requested) == 1:
            try:
                assert_batch_worktree_isolated(manifest, batch_id, requested[0])
            except ValueError as exc:
                raise TaskRunnerError(str(exc), batchId=batch_id) from exc


def _active_parallel_batch_runs(feature_dir: Path, parallel_run_id: str, batch_id: str) -> list[str]:
    active: list[str] = []
    for path in (feature_dir / ".task-runs").glob("T*/*.json"):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            item.get("parallelRunId") == parallel_run_id
            and item.get("batchId") == batch_id
            and item.get("status") not in {"implemented", "done", "failed", "aborted"}
        ):
            active.append(f"{item.get('taskId', path.parent.name)}:{item.get('runId', path.stem)}")
    return sorted(active)

def _begin_parallel_implementation(workspace: Path, feature: str, parallel_run_id: str | None, batch_id: str) -> None:
    if parallel_run_id is None:
        return
    try:
        begin_implementation(workspace, feature, parallel_run_id, batch_id)
    except ValueError as exc:
        raise TaskRunnerError(
            str(exc), batchId=batch_id, parallelRunId=parallel_run_id,
            errorCategory="batch_stage_authority_failure",
            requiredAction="inspect_batch_stage_before_start_or_resume",
        ) from exc


def recover_interrupted_parallel_runs(
    workspace: Path,
    feature: str,
    parallel_run_id: str,
    batch_id: str,
    code_workspace: Path,
    *,
    workspace_ref: str | None = None,
    abort_why: str = "automatic_batch_retry",
) -> dict[str, Any]:
    """Close abandoned task runs before a scheduler-owned Batch retry.

    A workflow child can disappear after ``start`` has durably made the Plan
    task in-progress.  This native recovery path deliberately operates only
    on runs attributable to the same parallel run and Batch; it preserves
    source changes by force-aborting and restores ``implemented`` only when a
    previously recorded implementation evidence item still proves that state.
    """
    feature_dir = _feature_dir(workspace, feature)
    recovered: list[dict[str, Any]] = []
    with _task_run_lock(feature_dir):
        candidates: list[tuple[str, str, dict[str, Any]]] = []
        for path in sorted((feature_dir / ".task-runs").glob("*/*.json")):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(state, dict):
                continue
            if (
                state.get("parallelRunId") != parallel_run_id
                or state.get("batchId") != batch_id
                or state.get("status") not in {"started", "implementation_recording"}
            ):
                continue
            task_id = state.get("taskId")
            run_id = state.get("runId")
            if isinstance(task_id, str) and task_id and isinstance(run_id, str) and run_id:
                candidates.append((task_id, run_id, state))
        for task_id, run_id, prior_state in candidates:
            recovery_workspace = _interrupted_run_requested_workspace(
                prior_state,
                code_workspace,
                task_id=task_id,
                run_id=run_id,
            )
            state = _abort_task_unlocked(
                workspace,
                feature,
                task_id,
                recovery_workspace,
                run_id,
                force_with_changes=True,
                abort_why=abort_why,
                workspace_ref=workspace_ref,
            )
            restored_implemented = False
            try:
                bundle = load_plan_bundle(feature_dir)
                _, task = find_task(bundle, task_id)
                evidence_id = task.get("latestImplementationEvidenceId")
                evidence_exists = isinstance(evidence_id, str) and any(
                    record.get("action") == "implementation"
                    and record.get("taskId") == task_id
                    and record.get("evidenceId") == evidence_id
                    for record in read_records(stream_path(feature_dir))
                )
                if evidence_exists:
                    result = set_task_execution_status(
                        workspace,
                        feature,
                        task_id,
                        "implemented",
                        expected_task_contract_sha256=task_contract_sha256(task),
                        parallel=True,
                    )
                    restored_implemented = bool(result.ok)
            except (PlanWriterInputError, ValueError):
                # The forced abort remains durable and auditable.  A malformed
                # plan must not be masked by inventing an implementation state.
                restored_implemented = False
            recovered.append({
                "taskId": task_id,
                "runId": run_id,
                "priorStatus": prior_state.get("status"),
                "status": state.get("status"),
                "restoredImplemented": restored_implemented,
            })
    return {"recovered": recovered, "count": len(recovered)}


def _interrupted_run_requested_workspace(
    state: dict[str, Any],
    batch_worktree: Path,
    *,
    task_id: str,
    run_id: str,
) -> Path:
    """Use the exact workspace persisted by ``start`` when aborting a run.

    Batch-level recovery receives the worktree root, but a TASK can have been
    started against a component-root subdirectory within that worktree.  The
    run's requested path is authoritative for the abort contract; validate it
    remains inside the same worktree and Git repository before trusting it.
    Older task-run records without the requested-workspace contract continue
    to use the batch worktree root.
    """
    if state.get("scopePathBase") != "requested_code_workspace":
        return batch_worktree

    requested = state.get("requestedCodeWorkspaces")
    if (
        not isinstance(requested, list)
        or len(requested) != 1
        or not isinstance(requested[0], str)
        or not requested[0].strip()
    ):
        raise TaskRunnerError(
            "task_run_requested_workspace_state_invalid",
            taskId=task_id,
            runId=run_id,
            requestedCodeWorkspaces=requested,
        )

    stored_path = Path(requested[0])
    if not stored_path.is_absolute():
        raise TaskRunnerError(
            "task_run_requested_workspace_not_absolute",
            taskId=task_id,
            runId=run_id,
            requestedCodeWorkspace=requested[0],
        )

    worktree_root = batch_worktree.resolve()
    requested_path = stored_path.resolve()
    try:
        requested_path.relative_to(worktree_root)
    except ValueError as exc:
        raise TaskRunnerError(
            "task_run_requested_workspace_outside_batch_worktree",
            taskId=task_id,
            runId=run_id,
            batchWorktree=str(worktree_root),
            requestedCodeWorkspace=str(requested_path),
        ) from exc

    batch_git_root = _git_root(worktree_root)
    requested_git_root = _git_root(requested_path)
    if requested_git_root != batch_git_root:
        raise TaskRunnerError(
            "task_run_requested_workspace_repository_mismatch",
            taskId=task_id,
            runId=run_id,
            batchGitRoot=str(batch_git_root),
            requestedGitRoot=str(requested_git_root),
            requestedCodeWorkspace=str(requested_path),
        )
    return requested_path


def _load_plan_and_task(
    feature_dir: Path,
    task_id: str,
    *,
    require_active_batch: bool = True,
) -> tuple[PlanBundle, str, dict[str, Any]]:
    try:
        bundle = load_plan_bundle(batch_fix_artifacts(feature_dir))
        batch_id, task = find_task(bundle, task_id)
    except ValueError as exc:
        raise TaskRunnerError(f"invalid_plan_json:{exc}") from exc
    if require_active_batch and len(_unfinished_batch_ids(bundle)) > 1:
        raise TaskRunnerError(
            "multi_batch_requires_parallel_workflow",
            requiredAction="start_parallel_batch_workflow",
            batchIds=_unfinished_batch_ids(bundle),
        )
    active_batch = bundle.root.get("activeBatchId")
    if require_active_batch and active_batch != batch_id:
        raise TaskRunnerError(f"task_not_in_active_batch:{task_id}:active={active_batch}:taskBatch={batch_id}")
    return bundle, batch_id, task


def _unfinished_batch_ids(bundle: PlanBundle) -> list[str]:
    return [
        str(entry.get("id"))
        for entry in bundle.root.get("batches", [])
        if isinstance(entry, dict)
        and isinstance(entry.get("id"), str)
        and normalize_status(entry.get("status")) not in {"done", "failed"}
    ]


def _require_parallel_workflow_for_multi_batch(
    bundle: PlanBundle,
    *,
    parallel_run_id: str | None,
) -> None:
    """Prevent the legacy one-active-batch runner from serializing a DAG."""
    if parallel_run_id is not None or code_session_binding.get() is not None or batch_fix_binding.get():
        return
    batch_ids = _unfinished_batch_ids(bundle)
    if len(batch_ids) > 1:
        raise TaskRunnerError(
            "multi_batch_requires_parallel_workflow",
            requiredAction="start_parallel_batch_workflow",
            batchIds=batch_ids,
        )


def _unfinished_dependencies(plan: PlanBundle, task: dict[str, Any]) -> list[str]:
    by_id = {
        item.get("id"): item
        for item in plan.tasks
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    task_id = str(task.get("id", ""))
    task_batch = plan.task_batches.get(task_id)
    deferred = defer_to_test_stages_enabled(plan.root)
    unfinished: list[str] = []
    for dep in task.get("deps", []):
        if not isinstance(dep, str):
            continue
        status = normalize_status(by_id.get(dep, {}).get("status"))
        same_batch = task_batch is not None and plan.task_batches.get(dep) == task_batch
        satisfied = status == "done" or (deferred and same_batch and status == "implemented")
        if not satisfied:
            unfinished.append(dep)
    return unfinished


def _git_root(code_workspace: Path) -> Path:
    try:
        return resolve_git_root(code_workspace)
    except RepositorySnapshotError as exc:
        raise TaskRunnerError(str(exc)) from exc


def _resolve_repositories(
    code_workspaces: Path | list[Path],
    workspace_ref: str | None = None,
) -> RepositoryMap:
    try:
        repositories = resolve_repositories(code_workspaces)
        # Native Dynamic Workflow worktrees have temporary directory names,
        # while the plan addresses the repository by its logical workspaceRef.
        # Keep the logical key for the task-run contract when one repository is
        # explicitly supplied by the workflow.
        if workspace_ref and len(repositories) == 1 and workspace_ref not in repositories:
            root = next(iter(repositories.values()))
            return {workspace_ref: root}
        return repositories
    except RepositorySnapshotError as exc:
        raise TaskRunnerError(str(exc)) from exc


def _repository_state(repositories: RepositoryMap) -> list[dict[str, Any]]:
    return [
        {
            "id": repository_id,
            "path": str(repo),
            "snapshot": _git_snapshot(repo),
            "untrackedFiles": _git_untracked_files(repo),
        }
        for repository_id, repo in repositories.items()
    ]


def _assert_runtime_artifacts_ignored(repositories: RepositoryMap) -> None:
    for repository_id, repo in repositories.items():
        unignored = unignored_runtime_artifact_paths(repo)
        if unignored:
            raise TaskRunnerError(
                f"runtime_artifact_path_not_ignored:{repository_id}:{unignored[0]}",
                requiredAction="configure_git_ignore_and_retry",
                resolvedGitRoots=[str(item) for item in repositories.values()],
                runtimeArtifactPaths=unignored,
            )


def _normalize_git_relative_path(raw: str, *, error: str) -> str:
    normalized = raw.replace("\\", "/")
    path = PurePosixPath(normalized)
    windows_path = PureWindowsPath(raw)
    value = normalized.strip("/")
    if (
        not value
        or value == "."
        or path.is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
        or ".." in path.parts
    ):
        raise TaskRunnerError(f"{error}:{raw}")
    return PurePosixPath(value).as_posix()


def _scope_workspaces(
    requested_workspaces: list[Path],
    repositories: RepositoryMap,
) -> list[dict[str, str]]:
    contexts: list[dict[str, str]] = []
    seen_roots: dict[Path, Path] = {}
    for requested in requested_workspaces:
        requested = requested.resolve()
        root = _git_root(requested)
        previous = next((item for known_root, item in seen_roots.items()
                         if same_path(known_root, root)), None)
        if previous is not None:
            if not same_path(previous, requested):
                raise TaskRunnerError(
                    f"ambiguous_code_workspace_base:{root}",
                    requestedCodeWorkspaces=[str(previous), str(requested)],
                )
            continue
        repository_id = next(
            (key for key, repository_root in repositories.items() if same_path(repository_root, root)),
            root.name,
        )
        if repositories.get(repository_id) is None or not same_path(repositories[repository_id], root):
            raise TaskRunnerError(f"task_run_repository_snapshot_missing:{repository_id}")
        try:
            relative = requested.relative_to(root)
        except ValueError as exc:
            raise TaskRunnerError(f"code_workspace_outside_git_root:{requested}") from exc
        prefix = "" if relative == Path(".") else relative.as_posix()
        contexts.append(
            {
                "repository": repository_id,
                "requestedPath": str(requested),
                "resolvedGitRoot": str(root),
                "workspacePrefix": prefix,
            }
        )
        seen_roots[root] = requested
    return contexts


def _assert_workspace_roots_match(
    workspace_roots: dict[str, str],
    contexts: list[dict[str, str]],
    *,
    contract_name: str,
) -> None:
    if not workspace_roots:
        return
    if "default" in workspace_roots:
        expected = workspace_roots["default"]
        if len(contexts) != 1 or contexts[0].get("workspacePrefix") != ("" if expected == "." else expected):
            raise TaskRunnerError(
                "code_workspace_contract_mismatch",
                contract=contract_name,
                expectedWorkspaceRoots=workspace_roots,
                requestedCodeWorkspaces=[item.get("requestedPath") for item in contexts],
                workspacePrefixes=[item.get("workspacePrefix") for item in contexts],
            )
        return
    actual = {
        str(item.get("repository")): str(item.get("workspacePrefix") or ".")
        for item in contexts
    }
    if actual != workspace_roots:
        raise TaskRunnerError(
            "code_workspace_contract_mismatch",
            contract=contract_name,
            expectedWorkspaceRoots=workspace_roots,
            actualWorkspaceRoots=actual,
            requestedCodeWorkspaces=[item.get("requestedPath") for item in contexts],
        )


def _assert_workspace_ref_matches(
    workspace_ref: Any,
    contexts: list[dict[str, str]],
    *,
    contract_name: str,
) -> None:
    if len(contexts) != 1:
        raise TaskRunnerError(
            "task_workspace_ref_requires_single_repository",
            contract=contract_name,
            workspaceRef=workspace_ref,
        )
    actual = contexts[0].get("repository")
    if workspace_ref != "default" and workspace_ref != actual:
        raise TaskRunnerError(
            "task_workspace_ref_mismatch",
            contract=contract_name,
            workspaceRef=workspace_ref,
            actualRepository=actual,
        )


def _resolved_scope_paths(
    task: dict[str, Any],
    contexts: list[dict[str, str]],
) -> tuple[list[str], list[str]]:
    scope = task.get("scope")
    raw_paths = scope.get("paths") if isinstance(scope, dict) else []
    raw_paths = raw_paths if isinstance(raw_paths, list) else []
    declared = [item for item in raw_paths if isinstance(item, str)]
    if not declared:
        return [], []
    multiple = len(contexts) > 1
    by_repository = {item["repository"]: item for item in contexts}
    resolved: list[str] = []
    for raw in declared:
        repository_id: str | None = None
        relative = raw
        if multiple or ":" in raw:
            repository_id, separator, relative = raw.partition(":")
            if not separator:
                raise TaskRunnerError(f"scope_path_repository_prefix_required:{raw}")
            if repository_id not in by_repository:
                raise TaskRunnerError(f"scope_path_repository_not_found:{raw}")
        context = by_repository[repository_id] if repository_id is not None else contexts[0]
        normalized = _normalize_git_relative_path(relative, error="invalid_scope_path")
        prefix = context["workspacePrefix"]
        projected = f"{prefix}/{normalized}" if prefix else normalized
        resolved.append(f"{repository_id}:{projected}" if multiple else projected)
    return declared, sorted(set(resolved))


def _assert_requested_workspaces_match(
    state: dict[str, Any],
    requested_workspaces: list[Path],
    repositories: RepositoryMap,
) -> None:
    if state.get("scopePathBase") != "requested_code_workspace":
        return
    actual_contexts = _scope_workspaces(requested_workspaces, repositories)
    actual = [item["requestedPath"] for item in actual_contexts]
    expected = state.get("requestedCodeWorkspaces")
    if (not isinstance(expected, list) or len(expected) != len(actual)
            or any(not same_path(item, value) for item, value in zip(expected, actual))):
        raise TaskRunnerError(
            "task_run_requested_workspace_mismatch",
            expectedRequestedCodeWorkspaces=expected,
            requestedCodeWorkspaces=actual,
            resolvedGitRoots=[str(item) for item in repositories.values()],
        )


def _state_repositories(state: dict[str, Any]) -> list[dict[str, Any]]:
    repositories = state.get("repositories")
    if isinstance(repositories, list) and repositories:
        return [item for item in repositories if isinstance(item, dict)]
    workspace = state.get("codeWorkspace")
    snapshot = state.get("snapshot")
    if isinstance(workspace, str) and isinstance(snapshot, dict):
        return [{"id": Path(workspace).name, "path": workspace, "snapshot": snapshot}]
    return []


def _assert_repositories_match(state: dict[str, Any], repositories: RepositoryMap) -> None:
    expected = [(str(item.get("id")), str(item.get("path"))) for item in _state_repositories(state)]
    actual = [(repository_id, str(repo)) for repository_id, repo in repositories.items()]
    if (len(expected) != len(actual)
            or any(expected_id != actual_id or not same_path(expected_path, actual_path)
                   for (expected_id, expected_path), (actual_id, actual_path) in zip(expected, actual))):
        raise TaskRunnerError("task_run_code_workspace_mismatch")


def _git_snapshot(repo: Path) -> dict[str, str | None]:
    try:
        fix = batch_fix_binding.get()
        if fix and fix["status"] == "active":
            if fix.get("schemaVersion") == 2:
                from hooks.feature_fix_transaction import source_snapshot

                for repo_id, entry in fix_repositories(fix).items():
                    if same_path(repo, entry["root"]):
                        return {name: value["sha256"] if value else None
                                for name, value in source_snapshot(fix, repo_id).items()}
            elif same_path(repo, fix["repo"]):
                from hooks.batch_fix import live_source_snapshot

                return live_source_snapshot(fix)
        if code_session_binding.get() is not None or fix:
            return capture_file_snapshot(repo, exclude_feature_artifacts=True)
        return capture_file_snapshot(repo)
    except RepositorySnapshotError as exc:
        raise TaskRunnerError(str(exc)) from exc


def _git_untracked_files(repo: Path) -> list[str]:
    try:
        return capture_untracked_files(repo)
    except RepositorySnapshotError as exc:
        raise TaskRunnerError(str(exc)) from exc


def _snapshot_changes(
    before: dict[str, str | None],
    after: dict[str, str | None],
) -> list[dict[str, str]]:
    return snapshot_changes(before, after)


def _changed_files(file_changes: list[dict[str, str]]) -> list[str]:
    return sorted(
        {
            value
            for change in file_changes
            for value in (change.get("path"), change.get("fromPath"))
            if isinstance(value, str)
        }
    )


def _merge_file_changes(
    *change_sets: list[dict[str, str]] | None,
) -> list[dict[str, str]]:
    """Keep a stable, de-duplicated history of changes across task runs."""

    merged: list[dict[str, str]] = []
    seen: set[str] = set()
    for change_set in change_sets:
        if not isinstance(change_set, list):
            continue
        for change in change_set:
            if not isinstance(change, dict):
                continue
            normalized = {
                str(key): value
                for key, value in change.items()
                if isinstance(value, str)
            }
            if not normalized:
                continue
            key = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if key in seen:
                continue
            seen.add(key)
            merged.append(normalized)
    return merged


def _historical_task_file_changes(
    feature_dir: Path,
    task_id: str,
    current_run_id: str,
) -> list[dict[str, str]]:
    """Read implementation changes from prior runs, including forced aborts."""

    fix = batch_fix_binding.get()
    if fix:
        from hooks.batch_fix import evidence_chain
        binding = fix_task_binding(fix, task_id)
        chain = evidence_chain(feature_dir, task_id, binding["priorEvidenceIds"][task_id],
                               _read_code_dialogues(feature_dir), binding["batchId"])
        return _merge_file_changes(*(record.get("fileChanges") for record, _ in reversed(chain)))
    run_dir = _runs_dir(feature_dir, task_id)
    if not run_dir.is_dir():
        return []
    historical: list[dict[str, str]] = []
    session = code_session_binding.get()
    for run_path in sorted(run_dir.glob("*.json")):
        if run_path.stem == current_run_id:
            continue
        try:
            state = json.loads(run_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TaskRunnerError(f"invalid_historical_task_run:{run_path.name}") from exc
        if not isinstance(state, dict) or state.get("taskId") != task_id:
            continue
        if session is not None and state.get("codeSessionRunId") != session["runId"]:
            continue
        abort_changes = state.get("fileChangesAtAbort")
        run_changes = state.get("fileChanges")
        historical.extend(
            _merge_file_changes(
                abort_changes if isinstance(abort_changes, list) else None,
                run_changes if isinstance(run_changes, list) else None,
            )
        )
    return _merge_file_changes(historical)


def _repository_changes(
    state: dict[str, Any],
    repositories: RepositoryMap,
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    repository_states = _state_repositories(state)
    if not repository_states:
        raise TaskRunnerError("task_run_snapshot_missing")
    multiple = len(repository_states) > 1
    changes: list[dict[str, str]] = []
    final: list[dict[str, Any]] = []
    for repository_state in repository_states:
        repository_id = str(repository_state.get("id", ""))
        before = repository_state.get("snapshot")
        repo = repositories.get(repository_id)
        if not isinstance(before, dict) or repo is None:
            raise TaskRunnerError(f"task_run_repository_snapshot_missing:{repository_id}")
        after = _git_snapshot(repo)
        untracked_files = _git_untracked_files(repo)
        repo_changes = _snapshot_changes(before, after)
        if multiple:
            for change in repo_changes:
                change["path"] = f"{repository_id}:{change['path']}"
                if "fromPath" in change:
                    change["fromPath"] = f"{repository_id}:{change['fromPath']}"
                change["repository"] = repository_id
        changes.extend(repo_changes)
        final.append(
            {
                "id": repository_id,
                "path": str(repo),
                "snapshot": after,
                "untrackedFiles": untracked_files,
            }
        )
    return changes, final


def _repository_worktree_changes(repositories: RepositoryMap) -> list[str]:
    """List current dirty paths using the same repository identifiers as runs."""
    multiple = len(repositories) > 1
    changed: list[str] = []
    for repository_id, repo in repositories.items():
        for path in working_tree_changed_files(repo):
            changed.append(f"{repository_id}:{path}" if multiple else path)
    return sorted(set(changed))


def _requested_workspace_relative_path(
    state: dict[str, Any],
    repository_id: str,
    path: str,
) -> str | None:
    contexts = state.get("scopeWorkspaces")
    if not isinstance(contexts, list):
        return None
    for context in contexts:
        if not isinstance(context, dict) or context.get("repository") != repository_id:
            continue
        prefix = context.get("workspacePrefix")
        if not isinstance(prefix, str):
            return None
        if not prefix:
            return path
        if path.startswith(f"{prefix}/"):
            return path[len(prefix) + 1 :]
        return None
    return None


def _is_transient_validation_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    if parts and parts[0] in {"test", "tests"}:
        return True
    return any(parts[index : index + 2] == ("src", "test") for index in range(len(parts) - 1))


_CODE_STAGE_TEST_CONFIG_FILENAMES = frozenset({
    "pytest.ini",
    "tox.ini",
    ".coveragerc",
    "phpunit.xml",
    "testng.xml",
})
_CODE_STAGE_TEST_CONFIG_PREFIXES = (
    "jest.config.",
    "vitest.config.",
    "playwright.config.",
    "cypress.config.",
    "ava.config.",
    "karma.conf.",
    "codecept.conf.",
    ".mocharc",
)
_CODE_STAGE_TEST_ASSET_DIRECTORIES = frozenset({
    "__tests__",
    "__mocks__",
    "__fixtures__",
    "test-fixtures",
    "test-fixture",
})


def _is_code_stage_test_asset_path(path: str) -> bool:
    """Return whether a changed path belongs exclusively to the UTest stage.

    The Code and implementation-rework stages may read existing tests as a
    contract, but they must not add or alter test sources, fixtures/mocks, or
    test-runner configuration.  Keep this list deliberately path-based: it is
    evaluated from Git changes at ``finish-implementation`` and therefore
    cannot depend on a particular language or build tool being present.
    """
    normalized = path.replace("\\", "/").lstrip("./")
    parts = PurePosixPath(normalized).parts
    lowered_parts = tuple(part.casefold() for part in parts)
    if _is_transient_validation_path("/".join(lowered_parts)):
        return True
    if any(part in _CODE_STAGE_TEST_ASSET_DIRECTORIES for part in lowered_parts):
        return True
    # Root-level fixture and mock trees conventionally exist solely to support
    # tests.  Do not classify arbitrary production directories named "mock".
    if lowered_parts and lowered_parts[0] in {"fixtures", "fixture", "mocks"}:
        return True
    if len(lowered_parts) != 1:
        return False
    filename = lowered_parts[0]
    return (
        filename in _CODE_STAGE_TEST_CONFIG_FILENAMES
        or filename.startswith(_CODE_STAGE_TEST_CONFIG_PREFIXES)
    )


def _partition_transient_validation_changes(
    state: dict[str, Any],
    file_changes: list[dict[str, str]],
    final_repositories: list[dict[str, Any]],
) -> tuple[list[dict[str, str]], list[str]]:
    repositories = {
        str(item.get("id")): item
        for item in final_repositories
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    default_repository_id = next(iter(repositories)) if len(repositories) == 1 else None
    formal_changes: list[dict[str, str]] = []
    transient_files: list[str] = []
    for change in file_changes:
        display_path = change.get("path")
        repository_id = change.get("repository") or default_repository_id
        if not isinstance(display_path, str) or not isinstance(repository_id, str):
            formal_changes.append(change)
            continue
        repository_path = display_path
        if change.get("repository") == repository_id and display_path.startswith(f"{repository_id}:"):
            repository_path = display_path[len(repository_id) + 1 :]
        relative_path = _requested_workspace_relative_path(state, repository_id, repository_path)
        if (
            change.get("operation") == "created"
            and isinstance(relative_path, str)
            and _is_transient_validation_path(relative_path)
        ):
            transient_files.append(display_path)
            continue
        formal_changes.append(change)
    return formal_changes, sorted(set(transient_files))


def _new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"run-{stamp}-{uuid.uuid4().hex[:8]}"


def _verify_task_run_integrity(state: dict[str, Any]) -> None:
    error = task_run_integrity_error(state)
    if error is not None:
        raise TaskRunnerError(error)


def _save_run(path: Path, state: dict[str, Any]) -> None:
    _verify_task_run_integrity(state)
    state["updatedAt"] = _utc_now()
    atomic_write_json(path, state)


def _active_feature_runs(feature_dir: Path, *, exclude: Path | None = None) -> list[str]:
    active: list[str] = []
    for path in (feature_dir / ".task-runs").glob("T*/*.json"):
        if exclude is not None and path == exclude:
            continue
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if item.get("status") not in {"implemented", "done", "failed", "aborted"}:
            active.append(f"{item.get('taskId', path.parent.name)}:{item.get('runId', path.stem)}")
    return sorted(active)


def _start_task_unlocked(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    *,
    repair_context: dict[str, Any] | None = None,
    require_active_batch: bool = True,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    session = code_session_binding.get()
    fix = batch_fix_binding.get()
    if fix:
        if task_id in fix.get("implementationRuns", {}):
            raise TaskRunnerError("batch_fix_task_already_implemented", taskId=task_id)
        repair_context = {"taskRepair": True, "priorEvidenceId": fix_task_binding(fix, task_id)["priorEvidenceIds"][task_id],
                          "originalStatus": "done", "fixId": fix["fixId"]}
    feature_dir = _feature_dir(workspace, feature)
    plan, batch_id, task = _load_plan_and_task(
        feature_dir,
        task_id,
        require_active_batch=require_active_batch and parallel_run_id is None and session is None and fix is None,
    )
    _require_parallel_workflow_for_multi_batch(plan, parallel_run_id=parallel_run_id)
    _assert_parallel_context(workspace, feature, parallel_run_id, batch_id, lease_token, code_workspace)

    # Check if this is a task repair
    is_task_repair = (
        isinstance(repair_context, dict)
        and repair_context.get("taskRepair") is True
    )
    if defer_to_test_stages_enabled(plan.root):
        if normalize_status(task.get("status")) == "implemented" and not is_task_repair:
            raise TaskRunnerError(
                f"task_implementation_already_ready:{task_id}",
                requiredAction="await_review",
            )
    if task.get("blockers"):
        raise TaskRunnerError(f"task_has_blockers:{task_id}")
    unfinished = _unfinished_dependencies(plan, task)
    if unfinished:
        raise TaskRunnerError("unfinished_task_dependencies:" + ",".join(unfinished))

    # Allow task repair to restart "done" or "implemented" tasks
    if normalize_status(task.get("status")) == "done" and not is_task_repair:
        raise TaskRunnerError(f"task_already_done:{task_id}")
    requested_workspaces = (
        [code_workspace] if isinstance(code_workspace, Path) else list(code_workspace)
    )
    if len(requested_workspaces) != 1:
        raise TaskRunnerError(
            "task_requires_single_code_workspace",
            taskId=task_id,
            workspaceRef=task.get("workspaceRef"),
            requestedCodeWorkspaces=[str(path.resolve()) for path in requested_workspaces],
        )
    repositories = _resolve_repositories(requested_workspaces, workspace_ref)
    if session is None and fix is None:
        _assert_runtime_artifacts_ignored(repositories)
    scope_workspaces = _scope_workspaces(requested_workspaces, repositories)
    workspace_roots = task_workspace_roots(task)
    _assert_workspace_ref_matches(task.get("workspaceRef"), scope_workspaces, contract_name=task_id)
    _assert_workspace_roots_match(workspace_roots, scope_workspaces, contract_name=task_id)
    active = (
        _active_parallel_batch_runs(feature_dir, parallel_run_id, batch_id)
        if parallel_run_id is not None
        else _active_feature_runs(feature_dir)
    )
    if active:
        active_tasks = sorted({item.partition(":")[0] for item in active})
        if task_id in active_tasks:
            raise TaskRunnerError(
                "active_task_run_exists:" + ",".join(active),
                requiredAction="inspect_and_retry_existing_run",
                activeRuns=active,
            )
        raise TaskRunnerError(
            "active_feature_task_run_exists:" + ",".join(active_tasks),
            requiredAction="inspect_and_retry_existing_run",
            activeRuns=active,
        )
    execution_mode = task_execution_mode(task)
    declared_scope_paths, resolved_scope_paths = _resolved_scope_paths(task, scope_workspaces)
    if session is None and fix is None:
        # Worktree runs allow changes already recorded by this Batch's tasks.
        in_workspace_dirty_paths = {
            path for path in _repository_worktree_changes(repositories)
            if _paths_within_workspace_contexts([path], scope_workspaces)
        }
        claimed_paths = _claimed_batch_change_paths(
            feature_dir, plan, batch_id, excluding_task_id=task_id,
        )
        claimed_paths.update(_changed_files(_historical_task_file_changes(feature_dir, task_id, "")))
        unattributed_paths = sorted(in_workspace_dirty_paths - claimed_paths)
        if unattributed_paths:
            raise TaskRunnerError(
                "prestart_unattributed_changes_detected:" + ",".join(unattributed_paths),
                requiredAction="recover_prestart_changes_in_clean_worktree",
                taskId=task_id,
                batchId=batch_id,
                unattributedFiles=unattributed_paths,
                claimedFiles=sorted(claimed_paths),
            )
    repository_state = _repository_state(repositories)
    compile_policy = assess_backend_compile_requirement(
        task=task,
        execution_mode=execution_mode,
        scope_workspaces=scope_workspaces,
        snapshots={item["id"]: item["snapshot"] for item in repository_state},
        repositories=repositories,
        resolved_scope_paths=resolved_scope_paths,
    )

    _begin_parallel_implementation(workspace, feature, parallel_run_id, batch_id)
    run_id = _new_run_id()
    state = {
        "version": 2,
        "runId": run_id,
        "featureId": feature,
        "batchId": batch_id,
        "taskId": task_id,
        "taskContractSha256": task_contract_sha256(task),
        "executionMode": execution_mode,
        "productionCompileRequired": compile_policy["required"],
        "productionCompilePolicy": compile_policy,
        "status": "started",
        "codeWorkspace": str(next(iter(repositories.values()))),
        "requestedCodeWorkspaces": [item["requestedPath"] for item in scope_workspaces],
        "resolvedGitRoots": [item["resolvedGitRoot"] for item in scope_workspaces],
        "workspacePrefixes": [item["workspacePrefix"] for item in scope_workspaces],
        "scopeWorkspaces": scope_workspaces,
        "scopePathBase": "requested_code_workspace",
        "declaredScopePaths": declared_scope_paths,
        "resolvedScopePaths": resolved_scope_paths,
        "repositories": repository_state,
        "snapshotMode": "git_visible_file_content_sha256",
        "stagingAffectsSnapshot": False,
        "startedAt": _utc_now(),
        "snapshot": repository_state[0]["snapshot"],
        "evidenceIds": [],
    }
    if task.get("uiRequired") is True and execution_mode == "code":
        state["frontendVerificationVersion"] = 1
    if parallel_run_id is not None:
        state["parallelRunId"] = parallel_run_id
    if session is not None:
        state["codeSessionRunId"] = session["runId"]
        state["codeSessionThreadId"] = session["threadId"]
    pending_revalidation = task.get("pendingRevalidation")
    if isinstance(pending_revalidation, dict):
        state["revalidation"] = dict(pending_revalidation)
    if isinstance(repair_context, dict):
        state["repairContext"] = dict(repair_context)
    if fix:
        state["fixId"] = fix["fixId"]
        if fix.get("schemaVersion") == 2:
            state["fixCandidateDigest"] = fix["candidateDigest"]
    state["integritySha256"] = task_run_integrity_sha256(state)
    path = _run_path(feature_dir, task_id, run_id)
    _save_run(path, state)
    if fix:
        return state
    result = set_task_execution_status(
        workspace,
        feature,
        task_id,
        "in_progress",
        expected_task_contract_sha256=str(state["taskContractSha256"]),
        parallel=parallel_run_id is not None or session is not None,
    )
    if not result.ok:
        state["status"] = "aborted"
        state["abortReason"] = "plan_status_update_failed"
        _save_run(path, state)
        raise TaskRunnerError("plan_status_update_failed")
    return state


def _load_run(feature_dir: Path, task_id: str, run_id: str) -> tuple[Path, dict[str, Any]]:
    path = _run_path(feature_dir, task_id, run_id)
    if not path.is_file():
        raise TaskRunnerError(f"task_run_not_found:{run_id}")
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TaskRunnerError(f"invalid_task_run:{run_id}") from exc
    if not isinstance(state, dict):
        raise TaskRunnerError(f"invalid_task_run:{run_id}")
    _verify_task_run_integrity(state)
    fix = batch_fix_binding.get()
    if state.get("fixId") or fix:
        if (not fix or state.get("fixId") != fix["fixId"] or task_id not in fix_task_ids(fix)
                or state.get("runId") != run_id or state.get("taskId") != task_id
                or state.get("integritySha256") != task_run_integrity_sha256(state)):
            raise TaskRunnerError("batch_fix_run_binding_mismatch")
    session = code_session_binding.get()
    if state.get("codeSessionRunId") is not None or session is not None:
        if session is None or not code_dialogue_run_matches(state, session["runId"], session["batchId"], session["threads"]):
            raise TaskRunnerError("code_session_task_binding_mismatch")
    return path, state


def _validate_supporting_files(repositories: RepositoryMap, supporting_files: list[str]) -> list[str]:
    normalized: list[str] = []
    for raw in supporting_files:
        repository_id: str | None = None
        relative = raw
        if len(repositories) > 1:
            repository_id, separator, relative = raw.partition(":")
            if not separator or repository_id not in repositories:
                raise TaskRunnerError(f"supporting_file_requires_repository_prefix:{raw}")
        repo = repositories[repository_id] if repository_id else next(iter(repositories.values()))
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts:
            raise TaskRunnerError(f"invalid_supporting_file:{raw}")
        if not (repo / path).is_file():
            raise TaskRunnerError(f"missing_supporting_file:{raw}")
        value = path.as_posix()
        normalized.append(f"{repository_id}:{value}" if repository_id else value)
    return normalized


def _compile_source_digest(snapshots: dict) -> str:
    sources = {
        name: {path: digest for path, digest in snapshot.items()
               if not _is_transient_validation_path(path)}
        for name, snapshot in snapshots.items()
    }
    return hashlib.sha256(json.dumps(sources, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _compile_changed_paths(state: dict[str, Any], snapshots: dict[str, dict[str, str | None]]) -> list[str]:
    if not state.get("resolvedScopePaths"):
        return []
    changed = []
    multiple = len(snapshots) > 1
    for repository in _state_repositories(state):
        repo_id = repository["id"]
        before = repository.get("snapshot")
        if not isinstance(before, dict):
            raise TaskRunnerError(f"task_run_repository_snapshot_missing:{repo_id}")
        after = snapshots[repo_id]
        changed.extend(f"{repo_id}:{name}" if multiple else name
                       for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    return changed


def _update_compile_policy(state: dict[str, Any], policy: dict[str, Any]) -> None:
    state["productionCompileRequired"] = policy["required"]
    state["productionCompilePolicy"] = policy
    if policy["required"]:
        return
    for attempt in state.get("compileAttempts", []):
        if attempt.get("status") == "prepared":
            attempt["status"] = "superseded_not_required"
            if attempt.get("attemptId") == state.get("latestCompileAttemptId"):
                state.pop("latestCompileAttemptId", None)


def _is_compile_skip_argv(argv: list[str]) -> bool:
    if not argv:
        return True
    executable = argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    return (
        re.fullmatch(r"python(?:3(?:\.\d+)?)?(?:\.exe)?", executable) is not None
        and argv[1:3] in (["-m", "compileall"], ["-m", "py_compile"])
        and FORBIDDEN_COMMAND_RE.search(" ".join(argv)) is None
    )


def _compile_context(workspace: Path, feature: str, task_id: str, code_workspace: Path | list[Path],
                     run_id: str, parallel_run_id: str | None, lease_token: str | None,
                     workspace_ref: str | None) -> tuple[Path, dict[str, Any], RepositoryMap, dict[str, Any]]:
    feature_dir = _feature_dir(workspace, feature)
    _, batch_id, task = _load_plan_and_task(feature_dir, task_id, require_active_batch=False)
    _assert_parallel_context(workspace, feature, parallel_run_id, batch_id, lease_token, code_workspace)
    path, state = _load_run(feature_dir, task_id, run_id)
    if state.get("taskId") != task_id or state.get("runId") != run_id or state.get("featureId") != feature:
        raise TaskRunnerError("compile_task_identity_mismatch")
    if state.get("status") not in {"started", "in_progress"} or state.get("executionMode") != "code":
        raise TaskRunnerError("compile_task_run_inactive", reason=f"TASK run 状态为 {state.get('status')}、executionMode={state.get('executionMode')}，不能登记生产编译")
    if task_execution_lane(task) != "backend":
        raise TaskRunnerError("production_compile_not_required", reason="前端 TASK 使用前端回检。")
    if state.get("parallelRunId") != parallel_run_id or state.get("batchId") != batch_id:
        raise TaskRunnerError("compile_task_batch_binding_mismatch", reason="编译结果必须属于当前 TASK 的同一 Batch/run")
    if state.get("taskContractSha256") != task_contract_sha256(task):
        raise TaskRunnerError("task_contract_changed_after_start", reason="TASK 契约在启动后发生变化，旧编译尝试不能继续使用")
    requested = [code_workspace] if isinstance(code_workspace, Path) else list(code_workspace)
    repositories = _resolve_repositories(requested, workspace_ref)
    _assert_repositories_match(state, repositories)
    _assert_requested_workspaces_match(state, requested, repositories)
    _begin_parallel_implementation(workspace, feature, parallel_run_id, batch_id)
    return path, state, repositories, task


def _java_sources(state, snapshots):
    selected = {}
    for repo in state["repositories"]:
        key = repo["id"]
        before = repo["snapshot"]
        for name, digest in snapshots[key].items():
            if not name.lower().endswith(".java") or not digest or before.get(name) == digest:
                continue
            relative = _requested_workspace_relative_path(state, key, name)
            if relative is None or _is_code_stage_test_asset_path(relative) or _is_code_stage_test_asset_path(name):
                continue
            scoped = f"{key}:{name}" if len(snapshots) > 1 else name
            scope = state.get("resolvedScopePaths", [])
            if scope and not any(scoped == p or scoped.startswith(p.rstrip("/") + "/") for p in scope):
                continue
            selected.setdefault(key, {})[name] = digest
    return selected


def _prepare_java_quality(path, state, repositories, snapshots):
    selected = _java_sources(state, snapshots)
    if not selected:
        return snapshots
    previous = state.get("javaQuality", {})
    if previous.get("status") == "CLEAN" and previous.get("sourceDigest") == _compile_source_digest(snapshots):
        return snapshots

    from hooks.java_quality import check_task, publish_report

    fix = batch_fix_binding.get()
    if fix:
        from hooks.batch_fix import assert_run_paths
        binding = fix_task_binding(fix, state["taskId"])
        for files in selected.values():
            assert_run_paths(binding, state["taskId"], list(files))
    report = check_task(state, repositories, selected)
    # Spotless may change source, POM and formatter configuration. Compile only
    # the bytes Checkstyle actually saw, never the pre-format snapshot.
    fresh = {name: _git_snapshot(repo) for name, repo in repositories.items()}
    verified = report["files"]
    if not report["errors"] and (
        any(fresh[key].get(name) != digest for key, files in verified.items() for name, digest in files.items())
        or any(set(files) - verified.get(key, {}).keys() for key, files in _java_sources(state, fresh).items())
    ):
        report["errors"].append("Java sources changed during inspection. Retry preparation.")
    receipt, failure = publish_report(path.parents[2], report, previous)
    receipt["sourceDigest"] = _compile_source_digest(fresh)
    state["javaQuality"] = receipt
    state["integritySha256"] = task_run_integrity_sha256(state)
    _save_run(path, state)
    if failure:
        raise TaskRunnerError(failure["reason"], **failure)
    return fresh


def prepare_compile(workspace: Path, feature: str, task_id: str, code_workspace: Path | list[Path],
                    run_id: str, *, argv: list[str], execution_cwd: Path,
                    parallel_run_id: str | None = None, lease_token: str | None = None,
                    workspace_ref: str | None = None, quality_only: bool = False) -> dict[str, Any]:
    """Bind a forthcoming direct Bash compilation to its source snapshot."""
    with _task_run_lock(_feature_dir(workspace, feature)):
        path, state, repositories, task = _compile_context(workspace, feature, task_id, code_workspace, run_id,
                                                          parallel_run_id, lease_token, workspace_ref)
        cwd = execution_cwd.expanduser().resolve()
        if not cwd.is_dir() or not any(path_within(cwd, repo) for repo in repositories.values()):
            raise TaskRunnerError("compile_workspace_mismatch", reason=f"实际编译目录 {cwd} 不在当前 TASK 的业务工作区内")
        static_argv = all(isinstance(arg, str) and arg and "$" not in arg and "`" not in arg for arg in argv)
        valid_argv = bool(argv and static_argv and _production_compile_argv(argv))
        if not valid_argv and not (static_argv and _is_compile_skip_argv(argv)):
            raise TaskRunnerError("compile_command_not_production_only", reason=f"生产编译命令不得包含测试、打包或动态目标；实际 argv={argv}")
        snapshots = {name: _git_snapshot(repo) for name, repo in repositories.items()}
        compile_policy = assess_backend_compile_requirement(
            task=task,
            execution_mode=state.get("executionMode"),
            scope_workspaces=state.get("scopeWorkspaces"),
            snapshots=snapshots,
            repositories=repositories,
            resolved_scope_paths=state.get("resolvedScopePaths"),
            changed_files=_compile_changed_paths(state, snapshots),
        )
        if not compile_policy["required"] and not valid_argv:
            if quality_only:
                return {"status": "skipped"}
            _update_compile_policy(state, compile_policy)
            state["integritySha256"] = task_run_integrity_sha256(state)
            _save_run(path, state)
            return {
                "taskId": task_id,
                "runId": run_id,
                "parallelRunId": parallel_run_id,
                "batchId": state["batchId"],
                "taskContractSha256": state["taskContractSha256"],
                "argv": list(argv),
                "executionCwd": str(cwd),
                "status": "skipped",
                "skipped": True,
                "productionCompileRequired": False,
                "skipReason": compile_policy["reason"],
                "detectedStack": compile_policy["stack"],
                "reason": f"当前后端工作区为非编译型技术栈（{compile_policy['stack']}），无需执行生产编译或 record-compile，可直接执行 finish-implementation。",
                "nextAction": "finish_implementation",
            }
        if not valid_argv:
            raise TaskRunnerError("compile_command_not_production_only", reason=f"生产编译命令不得包含测试、打包或动态目标；实际 argv={argv}")
        if argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower() in {"mvn", "mvn.cmd", "mvnw", "mvnw.cmd"}:
            _, files, _ = _maven_arguments(argv)
            for file in files:
                target = resolve_path(file, str(cwd))
                if not any(path_within(target, repo) for repo in repositories.values()):
                    raise TaskRunnerError("compile_build_file_workspace_mismatch", reason=f"Maven 构建文件 {target} 超出当前 TASK 的业务工作区")
        snapshots = _prepare_java_quality(path, state, repositories, snapshots)
        if quality_only:
            # PreToolUse must never create a compile attempt.
            return {"status": "checked"}
        from hooks.compile_coverage import production_fingerprint
        attempt = {
            "productionFingerprint": production_fingerprint(repositories, argv, snapshots=snapshots),
            "attemptId": "compile-" + uuid.uuid4().hex,
            "taskId": task_id, "runId": run_id, "parallelRunId": parallel_run_id,
            "batchId": state["batchId"], "taskContractSha256": state["taskContractSha256"],
            "argv": list(argv), "executionCwd": str(cwd), "status": "prepared",
            "sourceDigest": _compile_source_digest(snapshots), "preparedAt": _utc_now(),
        }
        state.setdefault("compileAttempts", []).append(attempt)
        state["latestCompileAttemptId"] = attempt["attemptId"]
        state["productionCompileRequired"] = compile_policy["required"]
        state["productionCompilePolicy"] = compile_policy
        state["integritySha256"] = task_run_integrity_sha256(state)
        _save_run(path, state)
        return dict(attempt)


def _save_compile_log(feature_dir: Path, relative_path: str, content: bytes) -> None:
    try:
        full_log = feature_dir / relative_path
        full_log.parent.mkdir(parents=True, exist_ok=True)
        temporary_log = full_log.with_suffix(".log.tmp")
        temporary_log.write_bytes(content)
        temporary_log.replace(full_log)
    except OSError as exc:
        raise TaskRunnerError("compile_log_storage_failed", reason=f"无法持久保存完整编译日志：{exc}；保留原输出，只重试登记") from exc


def record_compile(workspace: Path, feature: str, task_id: str, code_workspace: Path | list[Path],
                   run_id: str, *, attempt_id: str, exit_code: int, log_exit_code: int, output_file: Path,
                   parallel_run_id: str | None = None, lease_token: str | None = None,
                   workspace_ref: str | None = None) -> dict[str, Any]:
    """Record an existing Bash result; never launches Maven or any compiler."""
    with _task_run_lock(_feature_dir(workspace, feature)):
        feature_dir = batch_fix_artifacts(_feature_dir(workspace, feature))
        path, state, repositories, task = _compile_context(workspace, feature, task_id, code_workspace, run_id,
                                                          parallel_run_id, lease_token, workspace_ref)
        attempts = state.get("compileAttempts", [])
        attempt = next((item for item in attempts if item.get("attemptId") == attempt_id), None)
        if (attempt is None or state.get("latestCompileAttemptId") != attempt_id
                or attempt.get("status") not in {"prepared", "recorded"}):
            raise TaskRunnerError("compile_attempt_not_current", reason="编译结果必须引用当前 TASK/run 最新的 prepare-compile attemptId")
        if attempt.get("sourceDigest") != _compile_source_digest({name: _git_snapshot(repo) for name, repo in repositories.items()}):
            raise TaskRunnerError("compile_sources_changed", reason="生产文件在准备编译后发生变化，请保留日志并对最新代码重新编译")
        if not 0 <= exit_code <= 255 or not 0 <= log_exit_code <= 255:
            raise TaskRunnerError("compile_exit_code_invalid", reason="Bash 退出码必须在 0 到 255 之间")
        try:
            output_bytes = output_file.expanduser().resolve().read_bytes()
        except OSError as exc:
            raise TaskRunnerError("compile_output_unavailable", reason=f"无法读取实际编译日志：{exc}；保留日志并重试登记，不要自动重跑编译") from exc
        output_digest = hashlib.sha256(output_bytes).hexdigest()
        if attempt.get("status") == "recorded":
            if (attempt.get("exitCode"), attempt.get("logExitCode"), attempt.get("outputSha256")) != (exit_code, log_exit_code, output_digest):
                raise TaskRunnerError("compile_result_conflict", reason="该编译尝试已登记，不能用不同退出码或日志覆盖")
            _save_compile_log(feature_dir, attempt["logPath"], output_bytes)
            return dict(attempt)
        result = {
            **attempt, "status": "recorded", "exitCode": exit_code, "logExitCode": log_exit_code,
            "passed": exit_code == 0 and log_exit_code == 0,
            "outputSha256": output_digest, "outputBytes": len(output_bytes),
            "logPath": f".compile-logs/{attempt_id}.log",
        }
        existing = next((record for record in read_records(stream_path(feature_dir))
                         if record.get("action") == "production_compile" and record.get("taskId") == task_id
                         and record.get("runId") == run_id and record.get("compile", {}).get("attemptId") == attempt_id), None)
        if existing:
            stored = existing["compile"]
            if (stored.get("exitCode"), stored.get("logExitCode"), stored.get("outputSha256")) != (exit_code, log_exit_code, output_digest):
                raise TaskRunnerError("compile_result_conflict", reason="Evidence 中已有不同的编译结果，不能覆盖")
            evidence = existing
        # Check an existing result before writing; a conflicting retry must not
        # overwrite the full log referenced by durable Evidence.
        _save_compile_log(feature_dir, result["logPath"], output_bytes)
        if not existing:
            try:
                evidence = append_evidence(feature_dir, {
                    "featureId": feature, "checkpoint": "code_in_progress", "nodeId": "dev.code",
                    "skill": "autodev-code", "taskId": task_id, "runId": run_id,
                    "action": "production_compile", "summary": f"{task_id} production compile {'passed' if result['passed'] else 'failed'}",
                    "compile": result, "specRefs": task.get("specRefs", []),
                })
            except EvidenceStoreError as exc:
                raise TaskRunnerError("compile_evidence_registration_failed", reason=f"编译已执行，但结果登记失败：{exc}；保留输出，只重试 record-compile") from exc
        result["evidenceId"] = evidence["evidenceId"]
        attempt.update(result)
        state["integritySha256"] = task_run_integrity_sha256(state)
        _save_run(path, state)
        return dict(attempt)


def _assert_compile_passed(
    feature_dir: Path,
    task: dict[str, Any],
    state: dict[str, Any],
    final_repositories: list[dict],
    *,
    repositories: RepositoryMap | None = None,
    changed_files: list[str] | None = None,
) -> dict[str, Any]:
    compile_policy = assess_backend_compile_requirement(
        task=task,
        execution_mode=state.get("executionMode"),
        scope_workspaces=state.get("scopeWorkspaces"),
        snapshots={r["id"]: r["snapshot"] for r in final_repositories},
        repositories=repositories,
        resolved_scope_paths=state.get("resolvedScopePaths"),
        changed_files=changed_files,
    )
    _update_compile_policy(state, compile_policy)
    if not compile_policy["required"]:
        return compile_policy
    attempt = next((item for item in state.get("compileAttempts", [])
                    if item.get("attemptId") == state.get("latestCompileAttemptId")), None)
    if not attempt or attempt.get("status") != "recorded":
        raise TaskRunnerError("production_compile_result_missing", reason="后端 TASK 完成前必须执行生产编译并用 prepare-compile/record-compile 登记真实结果", requiredAction="compile_and_record_current_task")
    if attempt.get("exitCode") != 0 or attempt.get("logExitCode") != 0:
        raise TaskRunnerError("production_compile_failed", reason=f"生产编译或日志写入失败：Maven/compiler exit={attempt.get('exitCode')}，log exit={attempt.get('logExitCode')}，Evidence={attempt.get('evidenceId')}")
    if attempt.get("sourceDigest") != _compile_source_digest({r["id"]: r["snapshot"] for r in final_repositories}):
        raise TaskRunnerError("production_compile_result_stale", reason="编译通过后业务文件又发生变化，必须对当前生产代码重新编译")
    evidence = next((record for record in read_records(stream_path(feature_dir))
                     if record.get("evidenceId") == attempt.get("evidenceId") and record.get("action") == "production_compile"
                     and record.get("taskId") == task.get("id") and record.get("runId") == state.get("runId")), None)
    if not evidence or evidence.get("compile", {}).get("sourceDigest") != attempt.get("sourceDigest") or evidence.get("compile", {}).get("exitCode") != 0 or evidence.get("compile", {}).get("logExitCode") != 0:
        raise TaskRunnerError("production_compile_evidence_missing", reason="当前 TASK/run 编译成功记录缺少匹配的持久 Evidence，不能完成实现")
    logged = evidence["compile"]
    try:
        log_content = (feature_dir / logged["logPath"]).read_bytes()
    except (OSError, KeyError) as exc:
        raise TaskRunnerError("production_compile_log_missing", reason="编译 Evidence 的完整日志不可读取，不能完成实现") from exc
    if hashlib.sha256(log_content).hexdigest() != logged.get("outputSha256"):
        raise TaskRunnerError("production_compile_log_changed", reason="编译日志内容与 Evidence 哈希不一致，不能完成实现")
    return compile_policy


def _implementation_record(
    *,
    feature: str,
    task: dict[str, Any],
    run_id: str,
    completion_mode: str,
    file_changes: list[dict[str, str]],
    transient_validation_files: list[str],
    supporting_files: list[str],
    no_change_why: str | None,
    repair_context: dict[str, Any] | None,
    prior_evidence_id: str | None = None,
    compile_evidence_id: str | None = None,
    compile_policy: dict[str, Any] | None = None,
    supporting_file_digests: dict[str, str] | None = None,
) -> dict[str, Any]:
    changed_files = _changed_files(file_changes)
    no_code_change = completion_mode == "verified_existing"
    record = {
        "featureId": feature,
        "checkpoint": "code_in_progress",
        "nodeId": "dev.code",
        "skill": "autodev-code",
        "taskId": task.get("id"),
        "action": "implementation",
        "runId": run_id,
        "completionMode": completion_mode,
        "summary": f"{task.get('id')} implementation ready for review",
        "implementation": {
            "noCodeChange": no_code_change,
            "whatChanged": [] if no_code_change else changed_files,
            "why": no_change_why if no_code_change else str(task.get("goal", "task implementation")),
        },
        "specRefs": task.get("specRefs", []),
        "designRefs": task.get("designRefs", []),
        "changedFiles": changed_files,
        "fileChanges": file_changes,
        "transientValidationFiles": transient_validation_files,
        "supportingFiles": supporting_files,
        "checkedCriteria": [],
    }
    if isinstance(repair_context, dict):
        record["repairContext"] = dict(repair_context)
    if isinstance(prior_evidence_id, str):
        record["priorEvidenceId"] = prior_evidence_id
    if isinstance(compile_evidence_id, str):
        record["productionCompileEvidenceId"] = compile_evidence_id
    if isinstance(compile_policy, dict) and not compile_policy.get("required") and compile_policy.get("reason") == "non_compiled_backend":
        record["productionCompileSkipped"] = True
        record["productionCompilePolicy"] = compile_policy
    if supporting_file_digests:
        record["supportingFileDigests"] = supporting_file_digests
    return record


def _finish_implementation_unlocked(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    run_id: str,
    *,
    no_code_change_why: str | None,
    supporting_files: list[str],
    repair_mode: bool = False,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    session = code_session_binding.get()
    fix = batch_fix_binding.get()
    feature_dir = _feature_dir(workspace, feature)
    evidence_base = batch_fix_artifacts(feature_dir)
    plan, batch_id, task = _load_plan_and_task(feature_dir, task_id, require_active_batch=False)
    _assert_parallel_context(workspace, feature, parallel_run_id, batch_id, lease_token, code_workspace)
    execution_mode = task_execution_mode(task)
    if not defer_to_test_stages_enabled(plan.root):
        raise TaskRunnerError(
            f"finish_implementation_requires_deferred_validation_plan:{task_id}",
            requiredAction="rebuild_plan_with_deferred_validation",
        )
    path, state = _load_run(feature_dir, task_id, run_id)
    if state.get("parallelRunId") != parallel_run_id:
        raise TaskRunnerError(f"parallel_run_mismatch:{task_id}")
    if state.get("taskContractSha256") != task_contract_sha256(task):
        raise TaskRunnerError(f"task_contract_changed_after_start:{task_id}")
    if state.get("batchId") not in {None, batch_id}:
        raise TaskRunnerError(f"task_batch_changed_after_start:{task_id}")
    requested_workspaces = [code_workspace] if isinstance(code_workspace, Path) else list(code_workspace)
    if len(requested_workspaces) != 1:
        raise TaskRunnerError(
            "task_requires_single_code_workspace",
            taskId=task_id,
            workspaceRef=task.get("workspaceRef"),
            requestedCodeWorkspaces=[str(path.resolve()) for path in requested_workspaces],
        )
    repositories = _resolve_repositories(requested_workspaces, workspace_ref)
    _assert_repositories_match(state, repositories)
    _assert_requested_workspaces_match(state, requested_workspaces, repositories)
    if fix and state.get("status") == "implemented":
        from hooks.batch_fix import _save_session
        fix.setdefault("implementationRuns", {})[task_id] = run_id
        _save_session(feature_dir, fix)
        return True, state
    if state.get("status") == "implemented":
        implementation_evidence_id = state.get("implementationEvidenceId")
        latest_implementation_evidence_id = task.get("latestImplementationEvidenceId")
        task_status = normalize_status(task.get("status"))
        if (
            task_status == "implemented"
            and isinstance(implementation_evidence_id, str)
            and latest_implementation_evidence_id == implementation_evidence_id
        ):
            if parallel_run_id:
                from hooks.engineering_context import record_implementation
                state["engineeringHandoff"] = record_implementation(
                    workspace, feature, parallel_run_id, batch_id, requested_workspaces[0], task, state)
                _save_run(path, state)
            return True, state
        latest_implementation_run_id = next(
            (
                record.get("runId")
                for record in read_records(stream_path(evidence_base))
                if record.get("action") == "implementation"
                and record.get("taskId") == task_id
                and record.get("evidenceId") == latest_implementation_evidence_id
                and isinstance(record.get("runId"), str)
            ),
            None,
        )
        raise TaskRunnerError(
            "stale_implementation_run",
            requiredAction=(
                "use_latest_implementation_run"
                if isinstance(latest_implementation_run_id, str)
                else "inspect_task_run_and_resume_workflow"
            ),
            taskId=task_id,
            staleRunId=run_id,
            staleImplementationEvidenceId=implementation_evidence_id,
            currentTaskStatus=task_status,
            latestImplementationRunId=latest_implementation_run_id,
            latestImplementationEvidenceId=latest_implementation_evidence_id,
        )
    if state.get("status") in {"done", "failed", "evidence_written", "validation_running"}:
        raise TaskRunnerError(f"task_run_not_implementation_finishable:{state.get('status')}")

    _begin_parallel_implementation(workspace, feature, parallel_run_id, batch_id)
    file_changes, final_repositories = _repository_changes(state, repositories)
    if fix and state.get("fixRecheckOnly"):
        if file_changes:
            raise TaskRunnerError("batch_fix_recheck_source_changed")
        file_changes = state.get("fixSourceChanges", [])
        no_code_change_why = no_code_change_why or state.get("noCodeChangeWhy")
        supporting_files = supporting_files or state.get("supportingFiles", [])
    repair_context = state.get("repairContext")
    repair_context = repair_context if isinstance(repair_context, dict) else None
    if fix:
        from hooks.batch_fix import assert_run_paths
        binding = fix_task_binding(fix, task_id)
        assert_run_paths(binding, task_id, _changed_files(file_changes))
        if fix.get("schemaVersion") == 2:
            from hooks.feature_fix_transaction import assert_run_changes

            assert_run_changes(fix, task_id, _changed_files(file_changes))
        if state.get("fixRecheckOnly") is False:
            # Rework starts from the current checkout but also owns the earlier
            # edits from this task in the same fix.
            touched = set(_changed_files(file_changes)) | set(_changed_files(state.get("fixSourceChanges", [])))
            baseline = binding["sourceBaseline"]
            current = final_repositories[0]["snapshot"]
            file_changes = _snapshot_changes(
                {name: baseline[name] for name in touched if name in baseline},
                {name: current[name] for name in touched if name in current},
            )
    adopted_file_changes = (
        repair_context.get("adoptedFileChanges", [])
        if isinstance(repair_context, dict)
        else []
    )
    adopted_file_changes = (
        adopted_file_changes if isinstance(adopted_file_changes, list) else []
    )
    repair_file_changes = _merge_file_changes(adopted_file_changes, file_changes)
    test_asset_changes = sorted({
        path
        for change in repair_file_changes
        for path in (change.get("path"), change.get("fromPath"))
        if isinstance(path, str)
        and _is_code_stage_test_asset_path(path.split(":", 1)[-1])
    })
    if test_asset_changes:
        raise TaskRunnerError(
            "code_stage_test_changes_forbidden",
            requiredAction="restore_test_changes_and_continue_production_implementation",
            testFiles=test_asset_changes,
        )
    transient_validation_files: list[str] = []
    historical_file_changes = _historical_task_file_changes(
        feature_dir,
        task_id,
        run_id,
    )
    cumulative_file_changes = _merge_file_changes(
        historical_file_changes,
        adopted_file_changes,
        file_changes,
    )
    adopted_transient_files = (
        repair_context.get("adoptedTransientValidationFiles", [])
        if isinstance(repair_context, dict)
        else []
    )
    transient_validation_files = sorted({
        *transient_validation_files,
        *(
            item
            for item in adopted_transient_files
            if isinstance(item, str)
        ),
    })
    _, scope_paths = _run_scope_paths(state, task)
    outside_workspace = [
        changed_path
        for change in cumulative_file_changes
        for changed_path in (change.get("path"), change.get("fromPath"))
        if isinstance(changed_path, str)
        and not _paths_within_requested_workspaces([changed_path], state)
    ]
    if outside_workspace:
        raise TaskRunnerError(
            "out_of_scope_changes_detected:" + ",".join(sorted(set(outside_workspace))),
            requiredAction="fix_workspace_and_retry_same_run",
            runId=run_id,
            changedFiles=_changed_files(cumulative_file_changes),
            resolvedScopePaths=scope_paths,
        )
    normalized_supporting = _validate_supporting_files(repositories, supporting_files)
    supporting_digests = {}
    if session is not None or fix:
        for relative in normalized_supporting:
            digest = final_repositories[0]["snapshot"].get(relative)
            if not digest:
                raise TaskRunnerError(f"supporting_file_not_in_snapshot:{relative}")
            supporting_digests[relative] = digest
    if (file_changes if fix else cumulative_file_changes) or transient_validation_files:
        if execution_mode == "external_dependency":
            raise TaskRunnerError(
                "external_dependency_code_changes_forbidden",
                requiredAction="restore_task_snapshot_and_finish_as_external_dependency",
                changedFiles=_changed_files(cumulative_file_changes),
                transientValidationFiles=transient_validation_files,
            )
        if execution_mode == "verified_existing":
            raise TaskRunnerError(
                "verified_existing_code_changes_forbidden",
                requiredAction="restore_task_snapshot_or_return_to_plan",
                changedFiles=_changed_files(cumulative_file_changes),
                transientValidationFiles=transient_validation_files,
            )
        if no_code_change_why or normalized_supporting:
            if not file_changes and no_code_change_why:
                conflict = _prior_aborted_run_conflict(
                    feature_dir,
                    task,
                    run_id,
                    repositories,
                    state,
                )
                if conflict:
                    prior_run_id, prior_changed_files = conflict
                    raise TaskRunnerError(
                        f"verified_existing_conflicts_with_prior_run_changes:{prior_run_id}:"
                        + ",".join(prior_changed_files),
                        requiredAction="resume_original_run_or_rebuild_baseline",
                        priorRunId=prior_run_id,
                        changedFiles=prior_changed_files,
                    )
            raise TaskRunnerError("no_code_change_claim_conflicts_with_snapshot")
        completion_mode = "implemented"
    else:
        if not no_code_change_why or not normalized_supporting:
            raise TaskRunnerError("no_code_change_requires_reason_and_supporting_files")
        conflict = _prior_aborted_run_conflict(
            feature_dir,
            task,
            run_id,
            repositories,
            state,
        )
        if conflict:
            prior_run_id, prior_changed_files = conflict
            raise TaskRunnerError(
                f"verified_existing_conflicts_with_prior_run_changes:{prior_run_id}:"
                + ",".join(prior_changed_files),
                requiredAction="resume_original_run_or_rebuild_baseline",
            )
        completion_mode = "verified_existing"

    compile_policy = _assert_compile_passed(
        evidence_base,
        task,
        state,
        final_repositories,
        repositories=repositories,
        changed_files=_changed_files(cumulative_file_changes),
    )
    if state.get("frontendVerificationVersion"):
        from hooks.frontend_verification import assert_current
        try:
            frontend = assert_current(evidence_base, task, state, requested_workspaces[0], final_repositories[0]["snapshot"])
        except ValueError as exc:
            raise TaskRunnerError(str(exc), requiredAction="verify_current_frontend_task") from exc
        state["frontendVerificationPath"] = frontend["reportPath"]

    state.update({
        "status": "implementation_recording",
        "completionMode": completion_mode,
        "changedFiles": _changed_files(cumulative_file_changes),
        "fileChanges": cumulative_file_changes,
        "transientValidationFiles": transient_validation_files,
        "finalSnapshot": final_repositories[0]["snapshot"],
        "finalRepositories": final_repositories,
        "supportingFiles": normalized_supporting,
        "noCodeChangeWhy": no_code_change_why,
    })
    if fix:
        state["fixChangedFiles"] = _changed_files(file_changes)
        state["fixSourceChanges"] = file_changes
    state["integritySha256"] = task_run_integrity_sha256(state)
    _save_run(path, state)
    existing = next(
        (
            record
            for record in read_records(stream_path(evidence_base))
            if record.get("action") == "implementation"
            and record.get("taskId") == task_id
            and record.get("runId") == run_id
            and (not fix or record.get("repairContext", {}).get("fixValidationRevision", 0)
                 == repair_context.get("fixValidationRevision", 0))
        ),
        None,
    )
    if isinstance(existing, dict) and isinstance(existing.get("evidenceId"), str):
        evidence_id = str(existing["evidenceId"])
    else:
        # 在 repair_mode 下，找到之前的 implementation 证据作为 priorEvidenceId
        prior_evidence_id = fix_task_binding(fix, task_id)["priorEvidenceIds"][task_id] if fix else None
        if repair_mode and not fix:
            prior_impl_record = next(
                (
                    record
                    for record in reversed(list(read_records(stream_path(evidence_base))))
                    if record.get("action") == "implementation"
                    and record.get("taskId") == task_id
                    and record.get("runId") != run_id
                    and isinstance(record.get("evidenceId"), str)
                ),
                None,
            )
            if isinstance(prior_impl_record, dict):
                prior_evidence_id = str(prior_impl_record.get("evidenceId"))

        try:
            evidence = append_evidence(
                evidence_base,
                _implementation_record(
                    feature=feature,
                    task=task,
                    run_id=run_id,
                    completion_mode=completion_mode,
                    file_changes=cumulative_file_changes,
                    transient_validation_files=transient_validation_files,
                    supporting_files=normalized_supporting,
                    no_change_why=no_code_change_why,
                    supporting_file_digests=supporting_digests,
                    repair_context=repair_context,
                    prior_evidence_id=prior_evidence_id,
                    compile_evidence_id=(next((item.get("evidenceId") for item in state.get("compileAttempts", [])
                                               if item.get("attemptId") == state.get("latestCompileAttemptId")), None)
                                         if compile_policy["required"] else None),
                    compile_policy=compile_policy,
                ),
            )
        except EvidenceStoreError as exc:
            raise TaskRunnerError(f"evidence_append_failed:{exc}") from exc
        evidence_id = str(evidence["evidenceId"])
    if fix:
        from hooks.batch_fix import _save_session, record_run_changes
        record_run_changes(fix, task_id, state["fixChangedFiles"])
        state.update(status="implemented", success=True, evidenceIds=[evidence_id],
                     implementationEvidenceId=evidence_id)
        state["integritySha256"] = task_run_integrity_sha256(state)
        _save_run(path, state)
        fix.setdefault("implementationRuns", {})[task_id] = run_id
        _save_session(feature_dir, fix)
        return True, state
    result = record_task_implementation(
        workspace,
        feature,
        task_id,
        evidence_id,
        expected_task_contract_sha256=str(state.get("taskContractSha256", "")),
        parallel=parallel_run_id is not None or session is not None,
    )
    if not result.ok:
        raise TaskRunnerError("implementation_plan_binding_failed")

    # Check if this is a repair of a "done" task - restore status to "done"
    repair_context = state.get("repairContext")
    original_status = repair_context.get("originalStatus") if isinstance(repair_context, dict) else None
    if repair_mode and original_status == "done":
        # Update the task status back to "done" in the plan
        result = set_task_execution_status(
            workspace,
            feature,
            task_id,
            "done",
            expected_task_contract_sha256=str(state.get("taskContractSha256", "")),
            parallel=parallel_run_id is not None or session is not None,
        )
        if not result.ok:
            raise TaskRunnerError("failed_to_restore_done_status")

    state.update({
        "status": "implemented",
        "success": True,
        "evidenceIds": [evidence_id],
        "implementationEvidenceId": evidence_id,
    })
    if isinstance(result.data, dict) and isinstance(result.data.get("batchContinuation"), dict):
        state["batchContinuation"] = result.data["batchContinuation"]
    if parallel_run_id:
        from hooks.engineering_context import record_implementation
        state["engineeringHandoff"] = record_implementation(
            workspace, feature, parallel_run_id, batch_id, requested_workspaces[0], task, state)
    _save_run(path, state)
    return True, state


def _run_scope_paths(
    state: dict[str, Any],
    task: dict[str, Any],
) -> tuple[list[str], list[str]]:
    scope = task.get("scope")
    raw_paths = scope.get("paths") if isinstance(scope, dict) else []
    raw_paths = raw_paths if isinstance(raw_paths, list) else []
    declared = [item for item in raw_paths if isinstance(item, str)]
    if state.get("scopePathBase") != "requested_code_workspace":
        return declared, declared
    stored_declared = state.get("declaredScopePaths")
    stored_resolved = state.get("resolvedScopePaths")
    if not isinstance(stored_declared, list) or not all(
        isinstance(item, str) for item in stored_declared
    ):
        raise TaskRunnerError("task_run_declared_scope_paths_missing")
    if not isinstance(stored_resolved, list) or not all(
        isinstance(item, str) for item in stored_resolved
    ):
        raise TaskRunnerError("task_run_resolved_scope_paths_missing")
    return stored_declared, stored_resolved


def _paths_within_workspace_contexts(
    paths: list[str], contexts: list[dict[str, str]] | Any,
) -> bool:
    if not isinstance(contexts, list) or not contexts:
        return False
    by_repository = {
        item.get("repository"): item
        for item in contexts
        if isinstance(item, dict) and isinstance(item.get("repository"), str)
    }
    multiple = len(contexts) > 1
    for raw in paths:
        repository_id: str | None = None
        relative = raw
        if multiple:
            repository_id, separator, relative = raw.partition(":")
            if not separator or repository_id not in by_repository:
                return False
        context = by_repository.get(repository_id) if repository_id is not None else contexts[0]
        if not isinstance(context, dict):
            return False
        prefix = context.get("workspacePrefix")
        if not isinstance(prefix, str):
            return False
        if not prefix:
            continue
        candidate = PurePosixPath(relative)
        workspace = PurePosixPath(prefix)
        if candidate != workspace and workspace not in candidate.parents:
            return False
    return True


def _paths_within_requested_workspaces(paths: list[str], state: dict[str, Any]) -> bool:
    if state.get("scopePathBase") != "requested_code_workspace":
        return False
    return _paths_within_workspace_contexts(paths, state.get("scopeWorkspaces"))


def _implemented_task_ids(plan: PlanBundle, batch_id: str) -> set[str]:
    batch = plan.batches.get(batch_id)
    tasks = batch.get("tasks") if isinstance(batch, dict) else []
    return {
        str(item.get("id"))
        for item in tasks
        if isinstance(item, dict)
        and normalize_status(item.get("status")) in {"implemented", "done"}
        and isinstance(item.get("id"), str)
    }


def _claimed_batch_change_paths(
    feature_dir: Path,
    plan: PlanBundle,
    batch_id: str,
    *,
    excluding_task_id: str,
) -> set[str]:
    """Paths already bound to completed sibling-task implementation evidence."""
    completed_task_ids = _implemented_task_ids(plan, batch_id) - {excluding_task_id}
    claimed: set[str] = set()
    for record in read_records(stream_path(feature_dir)):
        if (
            record.get("action") != "implementation"
            or record.get("completionMode") != "implemented"
            or record.get("taskId") not in completed_task_ids
        ):
            continue
        changed = record.get("changedFiles")
        if isinstance(changed, list):
            claimed.update(item for item in changed if isinstance(item, str))
    return claimed


def _prior_aborted_run_conflict(
    feature_dir: Path,
    task: dict[str, Any],
    current_run_id: str,
    repositories: RepositoryMap,
    current_state: dict[str, Any],
) -> tuple[str, list[str]] | None:
    session = code_session_binding.get()
    for path in sorted(_runs_dir(feature_dir, str(task.get("id"))).glob("*.json")):
        try:
            prior = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if prior.get("runId") == current_run_id or prior.get("status") != "aborted":
            continue
        if session is not None and prior.get("codeSessionRunId") != session["runId"]:
            continue
        changed = prior.get("changedFilesAtAbort")
        if not isinstance(changed, list):
            try:
                prior_changes, prior_final = _repository_changes(prior, repositories)
                prior_changes, _ = _partition_transient_validation_changes(
                    prior,
                    prior_changes,
                    prior_final,
                )
                changed = _changed_files(prior_changes)
            except TaskRunnerError:
                continue
        relevant = [
            item
            for item in changed
            if isinstance(item, str)
            and _paths_within_requested_workspaces([item], current_state)
        ]
        if relevant:
            return str(prior.get("runId")), sorted(set(relevant))
    return None


def _abort_task_unlocked(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    run_id: str,
    *,
    force_with_changes: bool,
    abort_why: str | None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    feature_dir = _feature_dir(workspace, feature)
    path, state = _load_run(feature_dir, task_id, run_id)
    if state.get("status") in {
        "implemented",
        "evidence_written",
        "done",
        "failed",
    }:
        raise TaskRunnerError(f"task_run_cannot_abort:{state.get('status')}")
    requested_workspaces = (
        [code_workspace] if isinstance(code_workspace, Path) else list(code_workspace)
    )
    # A native Workflow worktree is named after its Batch (for example B006),
    # whereas the task-run contract is keyed by its logical workspaceRef.  The
    # same mapping is already used by start/finish/resume; abort must preserve
    # it too or an automatic retry can never clear an interrupted task run.
    repositories = _resolve_repositories(requested_workspaces, workspace_ref)
    _assert_repositories_match(state, repositories)
    _assert_requested_workspaces_match(state, requested_workspaces, repositories)
    file_changes, final_repositories = _repository_changes(state, repositories)
    file_changes, transient_validation_files = _partition_transient_validation_changes(
        state,
        file_changes,
        final_repositories,
    )
    changed_files = _changed_files(file_changes)
    if file_changes and not force_with_changes:
        raise TaskRunnerError(
            "task_run_has_unrecorded_changes:" + ",".join(changed_files),
            requiredAction="fix_workspace_and_retry_finish_implementation_or_force_abort",
            changedFiles=changed_files,
            resolvedGitRoots=[str(item) for item in repositories.values()],
        )
    if file_changes and force_with_changes and not abort_why:
        raise TaskRunnerError(
            "abort_with_changes_requires_reason",
            requiredAction="provide_abort_reason_or_retry_finish_implementation",
            changedFiles=changed_files,
        )
    state["status"] = "aborted"
    if transient_validation_files:
        state["transientValidationFilesAtAbort"] = transient_validation_files
    if file_changes:
        state.update(
            {
                "abortSnapshot": final_repositories[0]["snapshot"],
                "abortRepositories": final_repositories,
                "fileChangesAtAbort": file_changes,
                "changedFilesAtAbort": changed_files,
                "abortWhy": abort_why,
            }
        )
    _save_run(path, state)
    if batch_fix_binding.get():
        from hooks.batch_fix import record_run_changes
        record_run_changes(batch_fix_binding.get(), task_id, changed_files)
        return state
    try:
        result = set_task_execution_status(
            workspace,
            feature,
            task_id,
            "todo",
        )
    except PlanWriterInputError:
        state["planStatusReset"] = False
        state["planStatusResetError"] = "plan_integrity_error"
        _save_run(path, state)
        return state
    if not result.ok:
        state["planStatusReset"] = False
        state["planStatusResetError"] = "plan_status_update_failed"
        _save_run(path, state)
        return state
    state["planStatusReset"] = True
    _save_run(path, state)
    return state


def _resume_task_unlocked(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    run_id: str,
    *,
    rework: bool = False,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    feature_dir = _feature_dir(workspace, feature)
    _, batch_id, task = _load_plan_and_task(feature_dir, task_id, require_active_batch=parallel_run_id is None and not batch_fix_binding.get())
    path, state = _load_run(feature_dir, task_id, run_id)
    fix = batch_fix_binding.get()
    recheck = bool(fix and state.get("status") == "implemented"
                   and fix.get("implementationRuns", {}).get(task_id) == run_id)
    if rework and not recheck:
        raise TaskRunnerError("batch_fix_rework_requires_implemented_task", taskId=task_id)
    if state.get("status") != "aborted" and not recheck:
        raise TaskRunnerError(f"task_run_cannot_resume:{state.get('status')}")
    if state.get("evidenceIds") and not recheck:
        raise TaskRunnerError("task_run_cannot_resume_with_evidence")
    restaged = bool(recheck and fix.get("schemaVersion") == 2
                    and state.get("fixCandidateDigest") != fix["candidateDigest"])
    if not restaged and state.get("taskContractSha256") != task_contract_sha256(task):
        raise TaskRunnerError(f"task_contract_changed_after_start:{task_id}")
    if state.get("batchId") is not None and state.get("batchId") != batch_id:
        raise TaskRunnerError(f"task_batch_changed_after_start:{task_id}")
    state_parallel_run_id = state.get("parallelRunId")
    if state_parallel_run_id is not None and state_parallel_run_id != parallel_run_id:
        raise TaskRunnerError(
            f"parallel_task_run_context_mismatch:{task_id}",
            requiredAction="resume_with_original_parallel_batch_context",
        )
    if parallel_run_id is not None:
        _assert_parallel_context(
            workspace,
            feature,
            parallel_run_id,
            batch_id,
            lease_token,
            code_workspace,
        )
    requested_workspaces = (
        [code_workspace] if isinstance(code_workspace, Path) else list(code_workspace)
    )
    repositories = _resolve_repositories(requested_workspaces, workspace_ref)
    _assert_repositories_match(state, repositories)
    _assert_requested_workspaces_match(state, requested_workspaces, repositories)
    if not batch_fix_binding.get():
        _assert_runtime_artifacts_ignored(repositories)
    active = (
        _active_parallel_batch_runs(feature_dir, parallel_run_id, batch_id)
        if parallel_run_id is not None
        else _active_feature_runs(feature_dir, exclude=path)
    )
    active = [item for item in active if item != f"{task_id}:{run_id}"]
    if active:
        active_tasks = sorted({item.partition(":")[0] for item in active})
        if task_id in active_tasks:
            raise TaskRunnerError(
                "active_task_run_exists:" + ",".join(active),
                requiredAction="finish_or_abort_active_run_before_resume",
                activeRuns=active,
            )
        raise TaskRunnerError(
            "active_feature_task_run_exists:" + ",".join(active_tasks),
            requiredAction="finish_or_abort_active_run_before_resume",
            activeRuns=active,
        )
    if recheck:
        from hooks.batch_fix import _save_session
        snapshots = _repository_state(repositories)
        if restaged:
            from hooks.feature_fix_transaction import assert_run_changes

            assert_run_changes(fix, task_id, list(state.get("fixChangedFiles", [])))
            contexts = _scope_workspaces(requested_workspaces, repositories)
            declared, resolved = _resolved_scope_paths(task, contexts)
            policy = assess_backend_compile_requirement(
                task=task, execution_mode=state["executionMode"], scope_workspaces=contexts,
                snapshots={item["id"]: item["snapshot"] for item in snapshots}, repositories=repositories,
                resolved_scope_paths=resolved,
            )
            state.update(fixCandidateDigest=fix["candidateDigest"], taskContractSha256=task_contract_sha256(task),
                         declaredScopePaths=declared, resolvedScopePaths=resolved,
                         productionCompileRequired=policy["required"], productionCompilePolicy=policy)
        context = state["repairContext"]
        context["fixValidationRevision"] = int(context.get("fixValidationRevision", 0)) + 1
        state.update(repositories=snapshots, snapshot=snapshots[0]["snapshot"],
                     fixRecheckOnly=not rework, evidenceIds=[], implementationEvidenceId=None)
        state.pop("latestCompileAttemptId", None)
    _begin_parallel_implementation(workspace, feature, parallel_run_id, batch_id)
    if not batch_fix_binding.get():
        result = set_task_execution_status(
            workspace,
            feature,
            task_id,
            "in_progress",
            expected_task_contract_sha256=str(state["taskContractSha256"]),
            parallel=parallel_run_id is not None,
        )
        if not result.ok:
            raise TaskRunnerError("plan_status_update_failed")
    state.update(
        {
            "status": "started",
            "resumedAt": _utc_now(),
            "resumeCount": int(state.get("resumeCount", 0)) + 1,
        }
    )
    if fix:
        state["integritySha256"] = task_run_integrity_sha256(state)
    _save_run(path, state)
    if recheck:
        fix["implementationRuns"].pop(task_id)
        _save_session(feature_dir, fix)
    return state


def start_task(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    *,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    feature_dir = _feature_dir(workspace, feature)
    with _task_run_lock(feature_dir):
        return _start_task_unlocked(
            workspace,
            feature,
            task_id,
            code_workspace,
            parallel_run_id=parallel_run_id,
            lease_token=lease_token,
            workspace_ref=workspace_ref,
        )


def finish_implementation(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    run_id: str,
    *,
    no_code_change_why: str | None,
    supporting_files: list[str],
    repair_mode: bool = False,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    feature_dir = _feature_dir(workspace, feature)
    with _task_run_lock(feature_dir):
        return _finish_implementation_unlocked(
            workspace,
            feature,
            task_id,
            code_workspace,
            run_id,
            no_code_change_why=no_code_change_why,
            supporting_files=supporting_files,
            repair_mode=repair_mode,
            parallel_run_id=parallel_run_id,
            lease_token=lease_token,
            workspace_ref=workspace_ref,
        )


def start_task_repair(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    prior_evidence_id: str,
    *,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    """Start a task run to repair a failed validation with prior evidence context."""

    feature_dir = _feature_dir(workspace, feature)
    with _task_run_lock(feature_dir):
        # Load plan and task
        bundle, batch_id, task = _load_plan_and_task(
            feature_dir, task_id,
            require_active_batch=parallel_run_id is None and code_session_binding.get() is None and not batch_fix_binding.get(),
        )
        _assert_parallel_context(workspace, feature, parallel_run_id, batch_id, lease_token, code_workspace)

        # Verify task status (allow both implemented and done)
        task_status = normalize_status(task.get("status"))
        if task_status not in {"implemented", "done"}:
            raise TaskRunnerError(
                f"task_repair_requires_implemented_or_done_status:{task_id}",
                currentStatus=task_status,
            )

        # Verify prior evidence exists
        latest_impl_evidence = str(task.get("latestImplementationEvidenceId", ""))
        if batch_fix_binding.get():
            latest_impl_evidence = fix_task_binding(batch_fix_binding.get(), task_id)["priorEvidenceIds"][task_id]
        if latest_impl_evidence != prior_evidence_id:
            raise TaskRunnerError(
                f"task_repair_prior_evidence_mismatch:{task_id}",
                expectedEvidenceId=prior_evidence_id,
                actualEvidenceId=latest_impl_evidence,
            )

        # Create repair context with original status preserved
        repair_context = {
            "taskRepair": True,
            "priorEvidenceId": prior_evidence_id,
            "originalStatus": task_status,
        }

        # Start task with repair context - this will handle status correctly
        state = _start_task_unlocked(
            workspace,
            feature,
            task_id,
            code_workspace,
            repair_context=repair_context,
            require_active_batch=False,
            parallel_run_id=parallel_run_id,
            lease_token=lease_token,
            workspace_ref=workspace_ref,
        )

        # Add repair metadata to returned state
        state["repairMode"] = True
        state["priorEvidenceId"] = prior_evidence_id
        state["originalTaskStatus"] = task_status
        state["repairContext"] = repair_context

        return state


def abort_task(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    run_id: str,
    *,
    force_with_changes: bool,
    abort_why: str | None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    feature_dir = _feature_dir(workspace, feature)
    with _task_run_lock(feature_dir):
        return _abort_task_unlocked(
            workspace,
            feature,
            task_id,
            code_workspace,
            run_id,
            force_with_changes=force_with_changes,
            abort_why=abort_why,
            workspace_ref=workspace_ref,
        )


def resume_task(
    workspace: Path,
    feature: str,
    task_id: str,
    code_workspace: Path | list[Path],
    run_id: str,
    *,
    rework: bool = False,
    parallel_run_id: str | None = None,
    lease_token: str | None = None,
    workspace_ref: str | None = None,
) -> dict[str, Any]:
    feature_dir = _feature_dir(workspace, feature)
    with _task_run_lock(feature_dir):
        return _resume_task_unlocked(
            workspace,
            feature,
            task_id,
            code_workspace,
            run_id,
            rework=rework,
            parallel_run_id=parallel_run_id,
            lease_token=lease_token,
            workspace_ref=workspace_ref,
        )


def _resolve(args: argparse.Namespace) -> tuple[Path, str, list[Path]]:
    workspace = resolve_workspace(args.workspace)
    feature = resolve_feature(args.feature)
    code_workspaces = [Path(item).expanduser().resolve() for item in (args.code_workspace or [])]
    return workspace, feature, code_workspaces


def _cmd_start(args: argparse.Namespace) -> int:
    try:
        workspace, feature, code_workspace = _resolve(args)
        state = start_task(
            workspace,
            feature,
            args.task_id,
            code_workspace,
            parallel_run_id=args.parallel_run_id,
            lease_token=args.lease_token,
            workspace_ref=args.workspace_ref,
        )
        from hooks.runtime_guidance import task_guidance
        return _emit(True, **state, **task_guidance(args, workspace, feature, code_workspace[0], state))
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)


def _cmd_finish_implementation(args: argparse.Namespace) -> int:
    try:
        workspace, feature, code_workspace = _resolve(args)
        success, state = finish_implementation(
            workspace,
            feature,
            args.task_id,
            code_workspace,
            args.run_id,
            no_code_change_why=args.no_code_change_why,
            supporting_files=args.supporting_file or [],
            repair_mode=getattr(args, 'repair_mode', False),
            parallel_run_id=args.parallel_run_id,
            lease_token=args.lease_token,
            workspace_ref=args.workspace_ref,
        )
        continuation = state.get("batchContinuation")
        continuation = continuation if isinstance(continuation, dict) else None
        return _emit(
            success,
            runId=state.get("runId"),
            status=state.get("status"),
            completionMode=state.get("completionMode"),
            implementationEvidenceId=state.get("implementationEvidenceId"),
            changedFiles=state.get("changedFiles", []),
            **({"fixChangedFiles": state.get("fixChangedFiles", [])} if state.get("fixId") else {}),
            transientValidationFiles=state.get("transientValidationFiles", []),
            batchContinuation=continuation,
            continueCurrentBatch=bool(continuation),
            activeBatchId=continuation.get("activeBatchId") if continuation else None,
            nextTaskId=continuation.get("nextTaskId") if continuation else None,
            requiredAction=continuation.get("requiredAction") if continuation else None,
            engineeringHandoff=state.get("engineeringHandoff"),
        )
    except OSError as exc:
        return _emit(False, error="implementation_handoff_storage_failed", detail=str(exc),
                     requiredAction="retry_same_finish_only_do_not_reimplement_or_recompile")
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)


def _cmd_prepare_compile(args: argparse.Namespace) -> int:
    try:
        workspace, feature, code_workspace = _resolve(args)
        argv = args.argv[1:] if args.argv and args.argv[0] == "--" else args.argv
        attempt = prepare_compile(workspace, feature, args.task_id, code_workspace, args.run_id,
                                  argv=argv, execution_cwd=Path(args.execution_cwd),
                                  parallel_run_id=args.parallel_run_id, lease_token=args.lease_token,
                                  workspace_ref=args.workspace_ref, quality_only=getattr(args, "quality_only", False))
        return _emit(True, **attempt)
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)
    except OSError as exc:
        return _emit(False, error="compile_preparation_storage_failed", reason=f"无法保存编译准备状态：{exc}；编译尚未启动，请检查存储后重试准备")


def _cmd_record_compile(args: argparse.Namespace) -> int:
    try:
        workspace, feature, code_workspace = _resolve(args)
        attempt = record_compile(workspace, feature, args.task_id, code_workspace, args.run_id,
                                attempt_id=args.attempt_id, exit_code=args.exit_code,
                                log_exit_code=args.log_exit_code, output_file=Path(args.output_file),
                                parallel_run_id=args.parallel_run_id, lease_token=args.lease_token,
                                workspace_ref=args.workspace_ref)
        # Registration succeeded even when the actual compiler exited nonzero.
        return _emit(True, **attempt)
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)
    except OSError as exc:
        return _emit(False, error="compile_result_storage_failed", reason=f"编译已执行，但保存登记状态失败：{exc}；保留原日志，只重试 record-compile")


def _cmd_start_task_repair(args: argparse.Namespace) -> int:
    """处理 start-task-repair 子命令"""
    try:
        workspace, feature, code_workspace = _resolve(args)
        state = start_task_repair(
            workspace,
            feature,
            args.task_id,
            code_workspace,
            args.prior_evidence_id,
            parallel_run_id=args.parallel_run_id,
            lease_token=args.lease_token,
            workspace_ref=args.workspace_ref,
        )
        from hooks.runtime_guidance import task_guidance
        return _emit(True, **state, **task_guidance(args, workspace, feature, code_workspace[0], state))
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)


def _cmd_abort(args: argparse.Namespace) -> int:
    try:
        workspace, feature, code_workspace = _resolve(args)
        state = abort_task(
            workspace,
            feature,
            args.task_id,
            code_workspace,
            args.run_id,
            force_with_changes=args.force_with_changes,
            abort_why=args.abort_why,
            workspace_ref=args.workspace_ref,
        )
        return _emit(True, **state)
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)


def _cmd_resume(args: argparse.Namespace) -> int:
    try:
        workspace, feature, code_workspace = _resolve(args)
        state = resume_task(
            workspace,
            feature,
            args.task_id,
            code_workspace,
            args.run_id,
            rework=args.rework,
            parallel_run_id=args.parallel_run_id,
            lease_token=args.lease_token,
            workspace_ref=args.workspace_ref,
        )
        from hooks.runtime_guidance import task_guidance
        return _emit(True, **state, **task_guidance(args, workspace, feature, code_workspace[0], state))
    except (TaskRunnerError, ValueError) as exc:
        return _emit_error(exc)


def _compile_inspection(state: dict[str, Any], task: dict[str, Any] | None) -> dict[str, Any]:
    attempt = next((item for item in state.get("compileAttempts", [])
                    if item.get("attemptId") == state.get("latestCompileAttemptId")
                    and item.get("status") in {"prepared", "recorded"}), None)
    stored_policy = state.get("productionCompilePolicy")
    compile_policy = stored_policy if isinstance(stored_policy, dict) else None
    required = state.get("productionCompileRequired")
    live_snapshots: dict[str, dict[str, str | None]] | None = None
    snapshot_error: str | None = None
    completed = state.get("status") in {"implemented", "done"}

    if not completed and (task is not None or attempt is not None):
        try:
            repositories = {item["id"]: Path(item["path"]) for item in _state_repositories(state)}
            if repositories:
                live_snapshots = {name: _git_snapshot(repo) for name, repo in repositories.items()}
            if task is not None and live_snapshots is not None:
                compile_policy = assess_backend_compile_requirement(
                    task=task,
                    execution_mode=state.get("executionMode"),
                    scope_workspaces=state.get("scopeWorkspaces"),
                    snapshots=live_snapshots,
                    repositories=repositories,
                    resolved_scope_paths=state.get("resolvedScopePaths"),
                    changed_files=_compile_changed_paths(state, live_snapshots),
                )
                required = compile_policy["required"]
        except (TaskRunnerError, OSError, ValueError, KeyError) as exc:
            snapshot_error = str(exc)
    if required is None and task is not None:
        required = task_execution_lane(task) == "backend" and state.get("executionMode") == "code"

    summary: dict[str, Any] = {"required": required, "status": "unknown" if required is None else "missing" if required else "not_required"}
    if compile_policy is not None and compile_policy != stored_policy:
        summary["livePolicy"] = compile_policy
    if not required and isinstance(compile_policy, dict) and compile_policy.get("reason") == "non_compiled_backend":
        summary["skipReason"] = compile_policy["reason"]
        summary["detectedStack"] = compile_policy.get("stack")
    if attempt and required is not False:
        summary.update({key: attempt.get(key) for key in
                        ("attemptId", "executionCwd", "argv", "exitCode", "logExitCode", "evidenceId", "logPath")})
        summary["status"] = "prepared" if attempt.get("status") != "recorded" else "passed" if attempt.get("passed") else "failed"
        if not completed and live_snapshots is not None:
            summary["sourceFresh"] = attempt.get("sourceDigest") == _compile_source_digest(live_snapshots)
            if not summary["sourceFresh"]:
                summary["status"] = "stale"
        elif snapshot_error is not None:
            summary["sourceFresh"] = None
            summary["sourceCheckReason"] = snapshot_error
    return {**state, "compileSummary": summary}


def _cmd_inspect(args: argparse.Namespace) -> int:
    try:
        workspace, feature, _ = _resolve(args)
        feature_dir = _feature_dir(workspace, feature)
        try:
            _, _, task = _load_plan_and_task(feature_dir, args.task_id, require_active_batch=False)
        except ValueError:
            task = None  # Inspect must remain usable to diagnose a broken Plan.
        if args.run_id:
            _, state = _load_run(feature_dir, args.task_id, args.run_id)
            return _emit(True, run=_compile_inspection(state, task))
        runs = []
        for path in sorted(_runs_dir(feature_dir, args.task_id).glob("*.json")):
            state = json.loads(path.read_text(encoding="utf-8"))
            if batch_fix_binding.get() and state.get("fixId") != batch_fix_binding.get()["fixId"]:
                continue
            runs.append(_compile_inspection(state, task))
        return _emit(True, runs=runs)
    except (TaskRunnerError, ValueError, json.JSONDecodeError) as exc:
        return _emit_error(exc)


def _code_dialogue_thread() -> str:
    thread = os.environ.get("SESSION_ID", "").strip()
    if not thread or len(thread) > 128:
        raise TaskRunnerError("code_dialogue_requires_platform_session")
    return thread


def _code_dialogue_checkpoint(workspace: Path, feature: str, checkpoint: str) -> None:
    from board_core.state import load_state_rows
    if load_state_rows(workspace).get(feature) == checkpoint:
        return
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(ROOT / "hooks" / "update_checkpoint.py"),
         "--feature", feature, "--checkpoint", checkpoint, "--json"],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    if result.returncode:
        raise TaskRunnerError("code_dialogue_checkpoint_rejected", checkpoint=checkpoint,
                              output=(result.stdout or result.stderr).strip())


def _reviewed_code_dialogue_batches(ordered: list[dict], entries: dict, run_id: str | None) -> set[str]:
    return {
        item["id"] for item in ordered
        if normalize_status(item.get("status")) == "done"
        and run_id and item.get("deliveryRunId") == run_id
        and item.get("deliveryReceiptId") == entries.get(item["id"], {}).get("receiptId")
        and entries.get(item["id"], {}).get("receiptId")
    }


def _code_dialogue_batch_workspace(plan: PlanBundle, batch_id: str) -> tuple[str, str]:
    workspace_ref = batch_workspace_ref(plan.batches[batch_id])
    checkout = (plan.root.get("codeWorkspaces") or {}).get(workspace_ref)
    if not workspace_ref or not checkout:
        raise TaskRunnerError("code_dialogue_batch_workspace_missing", batchId=batch_id, workspaceRef=workspace_ref)
    return workspace_ref, checkout


def _next_code_dialogue_batch(ordered: list[dict], reviewed: set[str]) -> dict | None:
    return next((item for item in ordered if item["id"] not in reviewed
                 and set(item.get("deps", [])) <= reviewed), None)


def inspect_code_dialogue_handoff(plan: PlanBundle, feature_dir: Path) -> str | None:
    if plan.root.get("taskSetStatus") != "finalized" or not plan.batches:
        return None
    ordered = plan.root["batches"]
    ledger = _read_code_dialogues(feature_dir)
    if ledger and ledger.get("digest") != task_set_digest(plan.root, plan.batches):
        raise TaskRunnerError("code_dialogue_plan_changed")
    entries = ledger.get("batches", {})
    reviewed = _reviewed_code_dialogue_batches(ordered, entries, ledger.get("id"))
    if not reviewed:
        return None
    batch = _next_code_dialogue_batch(ordered, reviewed)
    return batch["id"] if batch is not None else None


def _code_dialogue_handoff(batch_id: str, next_batch: dict | None, entries: dict) -> int:
    notice = f"Batch {batch_id} 已完成 Review 并登记交付。"
    if next_batch is None:
        return _emit(True, status="batch_done", batchId=batch_id, notice=notice + "剩余批次暂不可执行。")
    next_id = next_batch["id"]
    title = next_batch.get("title") or ""
    label = f"{next_id} {title}".strip()
    owner = entries.get(next_id, {}).get("threadId")
    if owner:
        notice += f"下一批 {label} 已在新对话领取。"
    else:
        notice += f"下一批 {label} 使用新对话。托管模式等待看板启动，手动模式请在看板新开 Code 对话。"
    return _emit(True, status="batch_done", batchId=batch_id, nextBatchId=next_id, nextBatchTitle=title,
                 **({"nextThreadId": owner} if owner else {}), notice=notice)


def _code_dialogue_task_progress(
    feature_dir: Path, task: dict, session_id: str, batch_id: str, threads: tuple[str, ...],
) -> dict:
    task_id = task["id"]
    progress = {"taskId": task_id, "title": task.get("title") or "", "status": task["status"]}
    active_run = implemented_run = None
    for path in _runs_dir(feature_dir, task_id).glob("*.json"):
        run = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(run, dict) or not code_dialogue_run_matches(run, session_id, batch_id, threads):
            continue
        if run.get("taskId") != task_id or run.get("runId") != path.stem:
            raise TaskRunnerError("code_dialogue_task_run_identity_mismatch", taskId=task_id)
        _verify_task_run_integrity(run)
        if run.get("status") in ACTIVE_CODE_RUN_STATUSES:
            if active_run is not None:
                raise TaskRunnerError("code_dialogue_active_task_run_not_unique", taskId=task_id)
            active_run = run
        elif (run.get("status") == "implemented" and task.get("latestImplementationEvidenceId")
              and run.get("implementationEvidenceId") == task["latestImplementationEvidenceId"]):
            implemented_run = run
    run = active_run or implemented_run
    if run is not None:
        progress.update(runId=run["runId"], runStatus=run["status"])
        if (run.get("repairContext") or {}).get("taskRepair"):
            progress["repairMode"] = True
    return progress


def _cmd_code_dialogue(args: argparse.Namespace) -> int:
    try:
        workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
        feature_dir = _feature_dir(workspace, feature)
        thread = _code_dialogue_thread()
        with (FileLock(workspace / ".autobizdevops" / ".batch-fix-checkouts.lock", timeout=5),
              FileLock(_code_dialogue_ledger(feature_dir).with_suffix(".lock"))):
            _assert_no_batch_fix(feature_dir)
            plan = load_plan_bundle(feature_dir)
            if plan.root.get("taskSetStatus") != "finalized" or not plan.batches:
                raise TaskRunnerError("code_dialogue_requires_finalized_plan")
            digest = task_set_digest(plan.root, plan.batches)
            state = _read_code_dialogues(feature_dir)
            if not state:
                if any(normalize_status(task.get("status")) != "todo" for task in plan.tasks):
                    raise TaskRunnerError("code_dialogue_requires_code_rollback_for_old_execution")
                state = {"id": "code-dialogue-" + uuid.uuid4().hex, "digest": digest, "batches": {}}
            if state["digest"] != digest:
                raise TaskRunnerError("code_dialogue_plan_changed")
            entries = state["batches"]
            ordered = plan.root["batches"]
            reviewed = _reviewed_code_dialogue_batches(ordered, entries, state["id"])
            previous_id = next((key for key, entry in entries.items() if thread in code_dialogue_threads(entry)), None)
            if len(reviewed) == len(ordered):
                _code_dialogue_checkpoint(workspace, feature, "code_done")
                return _emit(True, status="code_done", notice="全部批次已通过 Review，Code 已完成。")
            batch = _next_code_dialogue_batch(ordered, reviewed)
            if previous_id in reviewed:
                return _code_dialogue_handoff(previous_id, batch, entries)
            if not batch:
                raise TaskRunnerError("code_dialogue_no_ready_batch")
            batch_id = batch["id"]
            if args.command == "next-code-batch" and args.expected_batch and args.expected_batch != batch_id:
                raise TaskRunnerError("code_batch_dispatch_changed", expectedBatchId=args.expected_batch, batchId=batch_id)
            entry = entries.get(batch_id)
            take_over_from = args.take_over_from if args.command == "next-code-batch" else None
            if take_over_from is not None:
                threads = code_dialogue_threads(entry) if entry else ()
                replay = threads[-2:] == (take_over_from, thread)
                if not entry or not (
                    replay or (previous_id is None and entry["threadId"] == take_over_from)
                ):
                    raise TaskRunnerError("code_dialogue_takeover_conflict", batchId=batch_id,
                                          requiredAction="next_code_batch")
            if entry and entry["threadId"] != thread:
                if previous_id is not None:
                    raise TaskRunnerError("code_dialogue_superseded", batchId=previous_id,
                                          notice="本对话的 Batch 执行权已交接，请结束本回合。")
                if args.command != "next-code-batch":
                    raise TaskRunnerError("code_dialogue_already_assigned", batchId=batch_id,
                                          requiredAction="next_code_batch")
                entry = {**entry, "threadId": thread, "previousThreadIds": list(code_dialogue_threads(entry))}
            workspace_ref, checkout = _code_dialogue_batch_workspace(plan, batch_id)
            code = Path(checkout).resolve(strict=True)
            repo = resolve_git_root(code)
            for sibling in feature_dir.parent.glob("*"):
                if not same_path(sibling, feature_dir):
                    fix = active_batch_fix(sibling)
                    if fix and any(same_path(entry["root"], repo) for entry in fix_repositories(fix).values()):
                        raise TaskRunnerError("batch_fix_checkout_busy", feature=sibling.name, fixId=fix["fixId"])
            tasks = plan.batches[batch_id]["tasks"]
            if args.command == "next-code-batch":
                if normalize_status(batch.get("status")) == "done":
                    raise TaskRunnerError("code_dialogue_requires_code_rollback_for_old_delivery")
                entry = entry or {"threadId": thread}
                threads = code_dialogue_threads(entry)
                task_list = [_code_dialogue_task_progress(feature_dir, task, state["id"], batch_id, threads)
                             for task in tasks]
                _code_dialogue_checkpoint(workspace, feature, "code_in_progress")
                entries[batch_id] = entry
                atomic_write_json(_code_dialogue_ledger(feature_dir), state)
                if entry.get("receiptId"):
                    return _emit(True, status="resume_delivery", batchId=batch_id, reviewSummary=entry["reviewSummary"])
                title = batch.get("title") or ""
                label = f"{batch_id} {title}".strip()
                task_lines = "\n".join(f"- {item['taskId']} {item['title']}".rstrip() for item in task_list)
                action = "接管并续跑" if entry.get("previousThreadIds") else "开始执行"
                return _emit(True, status="execute_batch", batchId=batch_id, title=title,
                             notice=f"当前对话{action} Batch {label}。\n\n本批 TASK\n\n{task_lines}",
                             codeWorkspace=str(code), repoRoot=str(repo), workspaceRef=workspace_ref,
                             tasks=task_list)
            summary = args.review_summary.strip()
            if not summary or not entry or args.batch_id != batch_id:
                raise TaskRunnerError("code_dialogue_requires_matching_batch_and_review")
            implementations = {task["id"]: task.get("latestImplementationEvidenceId") for task in tasks}
            if entry.get("receiptId") and (summary != entry.get("reviewSummary")
                                          or implementations != entry.get("implementationEvidenceIds")):
                raise TaskRunnerError("code_batch_delivery_receipt_changed", batchId=batch_id)
            if any(normalize_status(task.get("status")) != "implemented" or not implementations[task["id"]]
                   for task in tasks):
                raise TaskRunnerError("code_dialogue_tasks_not_implemented", batchId=batch_id)
            records = {record["evidenceId"]: record for record in read_records(stream_path(feature_dir))}
            threads = code_dialogue_threads(entry)
            reviewed_files = {}
            for task_id, evidence_id in implementations.items():
                evidence = records.get(evidence_id) or {}
                task_run_id = evidence.get("taskRunId") or evidence.get("runId")
                if not isinstance(task_run_id, str) or Path(task_run_id).name != task_run_id:
                    raise TaskRunnerError("code_dialogue_task_evidence_invalid", taskId=task_id)
                path = _runs_dir(feature_dir, task_id) / (task_run_id + ".json")
                saved = json.loads(path.read_text(encoding="utf-8"))
                _verify_task_run_integrity(saved)
                if (saved.get("implementationEvidenceId") != evidence_id
                        or not code_dialogue_run_matches(saved, state["id"], batch_id, threads)):
                    raise TaskRunnerError("code_dialogue_task_evidence_invalid", taskId=task_id)
                files = [*evidence.get("changedFiles", []), *evidence.get("supportingFiles", [])]
                reviewed_files.update({path: saved["finalSnapshot"].get(path) for path in files})
            snapshot = capture_file_snapshot(repo, exclude_feature_artifacts=True)
            changed = sorted(path for path, sha in reviewed_files.items() if snapshot.get(path) != sha)
            if changed:
                raise TaskRunnerError("code_dialogue_reviewed_source_changed", changedFiles=changed)
            receipt = entry.get("receiptId") or "code-dialogue-" + uuid.uuid4().hex
            entry.update(receiptId=receipt, reviewSummary=summary, implementationEvidenceIds=implementations)
            atomic_write_json(_code_dialogue_ledger(feature_dir), state)
            from hooks.plan_writer import mark_parallel_batch_tasks_merged
            result = mark_parallel_batch_tasks_merged(workspace, feature, batch_id,
                                                       delivery_run_id=state["id"], delivery_receipt_id=receipt)
            if not result.ok:
                raise TaskRunnerError("code_dialogue_delivery_failed", errors=result.errors)
            if len(reviewed) + 1 == len(ordered):
                _code_dialogue_checkpoint(workspace, feature, "code_done")
                return _emit(True, status="code_done", batchId=batch_id,
                             notice=f"最后一批 {batch_id} 已通过 Review，Code 已完成。")
            return _code_dialogue_handoff(batch_id, _next_code_dialogue_batch(ordered, reviewed | {batch_id}), entries)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _emit_error(exc)


@contextmanager
def bind_code_dialogue_task(
    args: argparse.Namespace, workspace: Path, feature: str, state_path: Path,
) -> Iterator[tuple[PlanBundle, str]]:
    """Bind a TASK operation to its assigned Code dialogue while holding the ledger lock."""
    with FileLock(state_path.with_suffix(".lock")):
        feature_dir = state_path.parent.parent
        _assert_no_batch_fix(feature_dir)
        state = _read_code_dialogues(feature_dir)
        plan = load_plan_bundle(feature_dir)
        if state["digest"] != task_set_digest(plan.root, plan.batches):
            raise TaskRunnerError("code_dialogue_plan_changed")
        thread = _code_dialogue_thread()
        batch_id = plan.task_batches.get(args.task_id) if args.task_id else next(
            (key for key, value in state["batches"].items() if thread in code_dialogue_threads(value)), None,
        )
        entry = state["batches"].get(batch_id, {})
        owner, receipt = entry.get("threadId"), entry.get("receiptId")
        if batch_id is None or owner != thread or receipt:
            details = {
                "requiredAction": "next_code_batch",
                "notice": "请在当前 Code 对话运行 task_runner.py next-code-batch，按返回状态继续。",
            }
            if owner and thread in code_dialogue_threads(entry)[:-1]:
                details.update(requiredAction="end_superseded_code_dialogue",
                               notice="本对话的 Batch 执行权已交接，请结束本回合。")
            raise TaskRunnerError("code_dialogue_task_not_assigned", taskId=args.task_id, batchId=batch_id, **details)
        workspace_ref, code = _code_dialogue_batch_workspace(plan, batch_id)
        args.workspace_ref = workspace_ref
        repo = resolve_git_root(Path(code).resolve(strict=True))
        token = code_session_binding.set({
            "workspace": str(workspace), "feature": feature, "batchId": batch_id,
            "runId": state["id"], "repoRoot": str(repo), "threadId": thread,
            "threads": code_dialogue_threads(entry),
        })
        try:
            yield plan, batch_id
        finally:
            code_session_binding.reset(token)


def _run_code_dialogue_task(args: argparse.Namespace, workspace: Path, feature: str, state_path: Path) -> int:
    try:
        with bind_code_dialogue_task(args, workspace, feature, state_path) as (plan, batch_id):
            if args.command in {"prepare-compile", "record-compile"}:
                feature_dir = state_path.parent.parent
                if not args.task_id:
                    matches = [
                        task["id"] for task in plan.batches[batch_id]["tasks"]
                        if any(path.stem == args.run_id for path in _runs_dir(feature_dir, task["id"]).glob("*.json"))
                    ]
                    if len(matches) != 1:
                        raise TaskRunnerError("compile_run_not_unique_in_current_batch", runId=args.run_id, batchId=batch_id)
                    args.task_id = matches[0]
                if not args.code_workspace:
                    _, task_run = _load_run(feature_dir, args.task_id, args.run_id)
                    args.code_workspace = task_run["requestedCodeWorkspaces"]
            return args.func(args)
    except (OSError, ValueError) as exc:
        return _emit_error(exc)


def build_parser() -> argparse.ArgumentParser:
    parser = RuntimeArgumentParser(description="Implement structured code tasks")
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("next-code-batch", "finish-code-batch"):
        batch = subparsers.add_parser(name)
        batch.add_argument("--workspace")
        batch.add_argument("--feature")
        if name == "finish-code-batch":
            batch.add_argument("--batch-id", required=True)
            batch.add_argument("--review-summary", required=True)
        else:
            batch.add_argument("--expected-batch", help="Only accept the Batch named by the board dispatch")
            batch.add_argument("--take-over-from", metavar="THREAD_ID",
                               help="Require this previous owner when taking over an unfinished Batch")
        batch.set_defaults(func=_cmd_code_dialogue)

    def common(subparser: argparse.ArgumentParser, *, needs_run: bool = False, infer_compile_context: bool = False) -> None:
        subparser.add_argument("--workspace")
        subparser.add_argument("--feature")
        subparser.add_argument("--task-id", required=not infer_compile_context)
        subparser.add_argument("--code-workspace", action="append")
        subparser.add_argument("--fix-id")
        subparser.add_argument("--parallel-run-id")
        subparser.add_argument("--lease-token")
        subparser.add_argument("--workspace-ref")
        if needs_run:
            subparser.add_argument("--run-id", required=True)

    start = subparsers.add_parser("start")
    common(start)
    start.set_defaults(func=_cmd_start)

    finish_implementation_parser = subparsers.add_parser("finish-implementation")
    common(finish_implementation_parser, needs_run=True)
    finish_implementation_parser.add_argument("--no-code-change-why")
    finish_implementation_parser.add_argument("--supporting-file", action="append")
    finish_implementation_parser.add_argument("--repair-mode", action="store_true")
    finish_implementation_parser.set_defaults(func=_cmd_finish_implementation)

    prepare = subparsers.add_parser("prepare-compile", help="Bind a direct Bash compile to current sources; does not execute it")
    common(prepare, needs_run=True, infer_compile_context=True)
    prepare.add_argument("--execution-cwd", required=True)
    prepare.add_argument("argv", nargs=argparse.REMAINDER)
    prepare.set_defaults(func=_cmd_prepare_compile)

    record = subparsers.add_parser("record-compile", help="Record an existing Bash compiler result without rerunning it")
    common(record, needs_run=True, infer_compile_context=True)
    record.add_argument("--attempt-id", required=True)
    record.add_argument("--exit-code", type=int, required=True)
    record.add_argument("--log-exit-code", type=int, required=True)
    record.add_argument("--output-file", required=True)
    record.set_defaults(func=_cmd_record_compile)

    task_repair = subparsers.add_parser("start-task-repair")
    common(task_repair)
    task_repair.add_argument("--prior-evidence-id", required=True)
    task_repair.set_defaults(func=_cmd_start_task_repair)

    abort = subparsers.add_parser("abort")
    common(abort, needs_run=True)
    abort.add_argument("--force-with-changes", action="store_true")
    abort.add_argument("--abort-why")
    abort.set_defaults(func=_cmd_abort)

    resume = subparsers.add_parser("resume")
    common(resume, needs_run=True)
    resume.add_argument("--rework", action="store_true", help="Reopen an implemented batch-fix task for review corrections")
    resume.set_defaults(func=_cmd_resume)

    inspect = subparsers.add_parser("inspect")
    common(inspect)
    inspect.add_argument("--run-id")
    inspect.set_defaults(func=_cmd_inspect)

    return parser


def _assert_no_batch_fix(base: Path) -> None:
    fix = active_batch_fix(base)
    if fix:
        raise TaskRunnerError("batch_fix_paused", fixId=fix["fixId"], status=fix["status"])


def _run_batch_fix_task(args: argparse.Namespace) -> int:
    from hooks.batch_fix import bind_fix

    try:
        workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
        with bind_fix(workspace, feature, args.fix_id, args.task_id, read_only=args.command == "inspect") as fix:
            if args.parallel_run_id or args.lease_token:
                raise TaskRunnerError("batch_fix_unsupported_delivery")
            if not args.task_id:
                matches = [key for key in fix_task_ids(fix)
                           if _run_path(_feature_dir(workspace, feature), key, args.run_id).is_file()]
                if len(matches) != 1:
                    raise TaskRunnerError("batch_fix_run_not_unique")
                args.task_id = matches[0]
            binding = fix_task_binding(fix, args.task_id)
            if args.code_workspace and (len(args.code_workspace) != 1
                                        or not same_path(args.code_workspace[0], binding["checkout"])):
                raise TaskRunnerError("batch_fix_checkout_mismatch")
            args.code_workspace = [binding["checkout"]]
            args.workspace_ref = binding["workspaceRef"]
            return args.func(args)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return _emit_error(exc)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = _dispatch_task_command(args)
    if (result == 0 and args.command in {"next-code-batch", "start", "start-task-repair",
                                         "finish-implementation", "finish-code-batch"}
            and not getattr(args, "fix_id", None) and not getattr(args, "parallel_run_id", None)
            and os.environ.get("SESSION_ID")):
        from hooks.review_events import update_guide
        update_guide(args.workspace, args.feature)
    return result


def _dispatch_task_command(args: argparse.Namespace) -> int:
    if getattr(args, "fix_id", None):
        return _run_batch_fix_task(args)
    if hasattr(args, "task_id"):
        try:
            workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
            _assert_no_batch_fix(_feature_dir(workspace, feature))
        except (OSError, ValueError) as exc:
            return _emit_error(exc)
    if hasattr(args, "task_id") and not args.parallel_run_id and os.environ.get("SESSION_ID"):
        try:
            workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
            ledger = _code_dialogue_ledger(_feature_dir(workspace, feature))
        except (OSError, ValueError) as exc:
            return _emit_error(exc)
        if ledger.is_file():
            return _run_code_dialogue_task(args, workspace, feature, ledger)
    if args.command in {"prepare-compile", "record-compile"} and (not args.task_id or not args.code_workspace):
        return _emit(False, error="compile_context_not_bound",
                     reason="请在当前批次对话内使用 TASK runId。独立调用需要 --task-id 和 --code-workspace。")
    if args.command != "inspect" and getattr(args, "parallel_run_id", None):
        resolved_lock = None
        try:
            workspace, feature, _ = _resolve(args)
            feat_dir = _feature_dir(workspace, feature)
            plan = load_plan_bundle(feat_dir)
            batch_id = plan.task_batches.get(args.task_id)
            if batch_id and (feat_dir / ".parallel-runs" / args.parallel_run_id).is_dir():
                from hooks.parallel_runtime import worktree_lock
                resolved_lock = worktree_lock(workspace, feature, args.parallel_run_id, str(batch_id), timeout=30)
        except Exception:
            resolved_lock = None
        if resolved_lock is not None:
            with resolved_lock:
                return args.func(args)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
