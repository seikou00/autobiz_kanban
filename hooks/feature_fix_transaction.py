"""Multi-repository Feature Fix staging, source ownership and publication."""
from __future__ import annotations

import base64
import difflib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Collection
from contextlib import ExitStack, contextmanager
from pathlib import Path

from board_core import state_store
from board_core.workflow_compiler import workflow_template_uses_main_chain
from hooks import batch_fix as fix, feature_fix_lite as lite_fix, lite_delivery as lite
from hooks.code_dialogue_ownership import (
    batch_fix_binding, batch_fix_dir, code_dialogue_ledger, fix_status_view, fix_task_binding, require_batch_fix_owner,
)
from hooks.evidence_kernel import EvidenceLock, FileLock, _atomic_write_bytes
from hooks.evidence_store import copy_fix_publication_input, index_path, stream_path
from hooks.json_writer_common import atomic_write_json
from hooks.plan_json import find_task, load_plan_bundle, task_contract_sha256
from hooks.task_run_integrity import strict_task_run_integrity_error, task_run_integrity_sha256
from hooks.path_utils import normalize_path, path_within, relative_path, same_path

STANDARD_DOCS = {"PRD.md", "proposal.md", "design.md", ".design-contract.lock.json"}
LITE_DOCS = {lite.SPEC, lite.SUMMARY, lite.RUNTIME.as_posix()}
FIX_SCHEMA = 2


def digest(value) -> str:
    return fix._hash(json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode())


def directory(session: dict) -> Path:
    return batch_fix_dir(Path(session["featureDir"]), session["fixId"])


def save_session(session: dict) -> None:
    atomic_write_json(directory(session) / "session.json",
                      {key: value for key, value in session.items() if not key.startswith("_")})


def view(session: dict) -> dict:
    return {**fix_status_view(session), **{key: session[key] for key in
            ("checkpoint", "selectionDigest", "batches", "tasks", "lite")}, "repos": {
        key: {field: entry[field] for field in ("root", "workspaceRefs", "editComponents", "verifyComponents",
                                               "sourceAttribution", "blockedDirtyPaths")}
        for key, entry in session["repos"].items()
    }, **({"candidateDir": str(directory(session) / "staged"), "backupDir": str(directory(session) / "backup")}
          if session["fixId"] else {}), **(approval_fields(session) if session["lite"] else {})}


def preview_view(session: dict) -> dict:
    result = view(session)
    base = Path(session["featureDir"])
    changed = {key: [path for task in session["tasks"].values() if task["repoId"] == key
                     for path in task["taskOwnedPaths"]] for key in session["repos"]}
    result["impact"] = _impact(session, base, changed, {})
    result["artifactPaths"] = sorted(name for name in _contract_paths(base, session["workflowTemplate"])
                                     if session["artifactBaselines"].get(name))
    return result


def approval_fields(session: dict) -> dict:
    return {key: session["lite"][key] for key in ("liteSpecChanged", "litePlanSha256")}


def _record(workspace: Path, feature: str) -> dict:
    record = state_store.load_state_json_records_result(workspace).records.get(feature)
    if not record:
        raise fix.BatchFixError("batch_fix_feature_record_missing", feature=feature)
    return record


def assert_checkpoint(workspace: Path, session: dict) -> None:
    record = _record(workspace, session["feature"])
    if (record["checkpoint"] != session["checkpoint"]
            or record.get("workflowTemplate", "standard") != session["workflowTemplate"]):
        raise fix.BatchFixError("batch_fix_checkpoint_changed")


def _contract_paths(base: Path, template: str) -> set[str]:
    if template == "lite-v1":
        return set(LITE_DOCS)
    return STANDARD_DOCS | {"plan.json", "PLAN.md"} | {
        path.relative_to(base).as_posix() for pattern in ("specs/**/*.md", "plans/*/plan.json")
        for path in base.glob(pattern) if path.is_file() or path.is_symlink()
    }


def _watched_paths(base: Path, template: str) -> set[str]:
    paths = _contract_paths(base, template) | set(fix.STALE_REPORTS) | {"CICD_CHECKLIST.md", "PR_BODY.md"}
    if workflow_template_uses_main_chain(template):
        paths |= fix._artifact_paths(base) | {"UI_CONTEXT.json", "IMPLEMENTATION_SCOPE.json", "source-context.json"}
        paths.update(path.relative_to(base).as_posix() for parent in ("sources", ".frontend")
                     for path in (base / parent).rglob("*") if path.is_file() or path.is_symlink())
        paths |= {path.relative_to(base).as_posix() for path in (index_path(base), stream_path(base))}
    return paths


def _hashes(base: Path, paths: set[str]) -> dict:
    return {name: fix._sha(fix._path(base, name)) for name in sorted(paths)}


def _candidate_hashes(session: dict, staged: Path) -> dict:
    paths = _contract_paths(staged, session["workflowTemplate"])
    if not session["lite"]:
        paths |= {"UI_CONTEXT.json", "UI_CONTEXT.md", "IMPLEMENTATION_SCOPE.json", "source-context.json"}
        paths.update(path.relative_to(staged).as_posix() for parent in ("sources",)
                     for path in (staged / parent).rglob("*") if path.is_file() or path.is_symlink())
    return _hashes(staged, paths)


def assert_candidate(session: dict) -> None:
    if digest(_candidate_hashes(session, directory(session) / "staged")) != session["candidateDigest"]:
        raise fix.BatchFixError("batch_fix_candidate_changed", requiredAction="stage-docs")


def assert_artifacts(session: dict) -> None:
    base = Path(session["featureDir"])
    before = session["artifactBaselines"]
    for path, current in _hashes(base, _watched_paths(base, session["workflowTemplate"]) | before.keys()).items():
        if current != before.get(path):
            raise fix.BatchFixError("batch_fix_formal_artifact_drift", path=path)


def _repo_identity(session: dict, repo_id: str, *, timeout: float | None = None) -> dict:
    repo = Path(session["repos"][repo_id]["root"])
    if session["lite"]:
        return {"head": fix._git(repo, "rev-parse", "HEAD", timeout=timeout).decode().strip(),
                "branch": fix._git(repo, "rev-parse", "--symbolic-full-name", "HEAD", timeout=timeout).decode().strip(),
                "index": fix._hash(fix._git(repo, "ls-files", "--stage", "-z", timeout=timeout))}
    return fix._identity(repo, timeout=timeout)


def _check_git(session: dict, repo_id: str, timeout: float | None = None) -> None:
    try:
        current = _repo_identity(session, repo_id, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise fix.BatchFixError("batch_fix_git_identity_timeout", repoId=repo_id) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise fix.BatchFixError("batch_fix_git_drift", repoId=repo_id) from exc
    if current != session["repos"][repo_id]["git"]:
        raise fix.BatchFixError("batch_fix_git_drift", repoId=repo_id)


def _common_dir(root: Path) -> str:
    return str((root / os.fsdecode(fix._git(root, "rev-parse", "--git-common-dir").rstrip(b"\r\n"))).resolve())


def _select_standard(workspace: Path, feature: str, selectors: list[str]) -> tuple[dict, dict, dict]:
    base = fix.feature_dir(workspace, feature)
    bundle, _ = fix._delivery(base)
    chosen = {}
    for selector in selectors:
        batch_id, separator, task_id = selector.partition(":")
        batch = bundle.batches.get(batch_id)
        if not batch:
            raise fix.BatchFixError("batch_fix_batch_not_delivered", batchId=batch_id)
        ids = {task["id"] for task in batch["tasks"] if task.get("executionMode", "code") == "code"}
        requested = {task_id} if separator else ids
        if not requested or not requested <= ids:
            raise fix.BatchFixError("batch_fix_task_out_of_scope", batchId=batch_id, taskId=task_id)
        chosen.setdefault(batch_id, set()).update(requested)

    batches, tasks, repos = {}, {}, {}
    for batch_id in sorted(chosen):
        selected = fix._select(workspace, feature, batch_id, sorted(chosen[batch_id]))
        root = Path(selected["repo"])
        repo_id = next((key for key, repo in repos.items() if same_path(repo["root"], root)), f"R{len(repos) + 1:02}")
        repo = repos.setdefault(repo_id, {"root": str(root), "git": selected["git"], "workspaceRefs": [],
                                          "editComponents": [], "verifyComponents": [],
                                          "sourceAttribution": {}, "blockedDirtyPaths": []})
        if repo["git"] != selected["git"]:
            raise fix.BatchFixError("batch_fix_git_drift", repoId=repo_id)
        batch = {key: selected[key] for key in ("taskIds", "workspaceRef", "checkout", "deliveryRunId",
                                                "deliveryReceiptId", "priorFixReceiptId")}
        batches[batch_id] = {**batch, "repoId": repo_id}
        repo["workspaceRefs"] = sorted(set(repo["workspaceRefs"]) | {batch["workspaceRef"]})
        repo["sourceAttribution"].update(selected["sourceAttribution"])
        repo["blockedDirtyPaths"] = sorted(set(repo["blockedDirtyPaths"]) | set(selected["blockedDirtyPaths"]))
        for task_id in selected["taskIds"]:
            tasks[task_id] = {"batchId": batch_id, "repoId": repo_id, "taskPaths": selected["taskPaths"][task_id],
                              "taskOwnedPaths": selected["taskOwnedPaths"][task_id],
                              "priorEvidenceId": selected["priorEvidenceIds"][task_id],
                              "compileReference": selected["compileReferences"].get(task_id)}
    return batches, tasks, repos


def select(workspace: Path, feature: str, targets: list[str], lite_repos: list[str]) -> dict:
    base = fix.feature_dir(workspace, feature)
    record = _record(workspace, feature)
    template = record.get("workflowTemplate", "standard")
    if targets and workflow_template_uses_main_chain(template):
        fix._checkpoint(workspace, feature)
        batches, tasks, repos = _select_standard(workspace, feature, targets)
        lite_state = None
    elif lite_repos and template == "lite-v1":
        repos, lite_state = lite_fix.select(base, record, lite_repos)
        batches, tasks = {}, {}
    else:
        raise fix.BatchFixError("batch_fix_invalid_workflow_selection", workflowTemplate=template)
    for repo in repos.values():
        root = Path(repo["root"])
        repo.update(gitCommonDir=_common_dir(root), lastWrites={}, pendingWrites=[], adoptedAbsentPaths=[])
        if any(not same_path(root, other["root"]) and path_within(root, other["root"])
               for other in repos.values()):
            raise fix.BatchFixError("batch_fix_nested_repository", checkout=str(root))
    artifacts = _hashes(base, _watched_paths(base, template))
    selection = {"feature": feature, "workflowTemplate": template, "checkpoint": record["checkpoint"],
                 "batches": batches, "tasks": tasks, "repos": repos, "lite": lite_state, "artifactBaselines": artifacts}
    return {**selection, "schemaVersion": FIX_SCHEMA, "selectionDigest": digest(selection),
            "featureDir": str(base), "fixId": None, "status": "preview", "impact": {}}


@contextmanager
def workspace_locks(workspace: Path, feature: str, *, roots: Collection[str] = (), lite_lock: bool = False):
    """Common checkout → state → rollback → Lite → dialogue lock order."""
    from hooks.rollback_stage import _rollback_feature_lock

    meta = workspace / ".autobizdevops"
    with ExitStack() as stack:
        if roots:
            stack.enter_context(FileLock(meta / ".batch-fix-checkouts.lock", timeout=5))
            for root in sorted({normalize_path(item) for item in roots}):
                stack.enter_context(FileLock(meta / ".fix-repo-locks" / (digest(root) + ".lock"), timeout=5))
        stack.enter_context(FileLock(meta / ".batch-fix-state.lock", timeout=5))
        stack.enter_context(_rollback_feature_lock(workspace, feature))
        if lite_lock:
            stack.enter_context(lite.runtime_lock(workspace, feature))
        stack.enter_context(FileLock(code_dialogue_ledger(fix.feature_dir(workspace, feature)).with_suffix(".lock"), timeout=5))
        yield


def _file_state(path: Path, sha: str | None = None) -> dict | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
        return {"sha256": None, "mode": info.st_mode, "link": os.readlink(path)}
    if not stat.S_ISREG(info.st_mode):
        return {"sha256": None, "mode": info.st_mode}
    return {"sha256": sha if sha is not None else fix._sha(path), "mode": stat.S_IMODE(info.st_mode)}


def _baseline(session: dict, repo_id: str) -> dict:
    repo = Path(session["repos"][repo_id]["root"])
    _check_git(session, repo_id)
    captured = fix._capture_baseline(repo)
    snapshot = {name: _file_state(repo / name, sha) for name, sha in captured.pop("sourceBaseline").items()}
    _check_git(session, repo_id)
    return {"git": session["repos"][repo_id]["git"], "sourceBaseline": snapshot, "snapshotMetadata": captured}


def begin(workspace: Path, feature: str, targets: list[str], lite_repos: list[str], expected: str | None) -> dict:
    proposed = select(workspace, feature, targets, lite_repos)
    roots = [repo["gitCommonDir"] for repo in proposed["repos"].values()]
    with workspace_locks(workspace, feature, roots=roots, lite_lock=bool(lite_repos)):
        session = select(workspace, feature, targets, lite_repos)
        if session["selectionDigest"] != proposed["selectionDigest"] or (
                expected is not None and expected != session["selectionDigest"]):
            raise fix.BatchFixError("batch_fix_selection_changed", requiredAction="preview")
        base = Path(session["featureDir"])
        fix._check_contention(workspace, base, session)
        snapshots = {repo_id: _baseline(session, repo_id) for repo_id in session["repos"]}
        # Reconcile the selection after snapshotting, including dirty ownership and delivery state.
        if select(workspace, feature, targets, lite_repos)["selectionDigest"] != session["selectionDigest"]:
            raise fix.BatchFixError("batch_fix_selection_changed", requiredAction="preview")
        thread = os.environ.get("SESSION_ID", "").strip()
        session.update(fixId="fix-" + uuid.uuid4().hex, status="active", startedAt=fix._now(),
                       threadId=thread if 0 < len(thread) <= 128 else None,
                       implementationRuns={}, verificationReceipts={}, pendingWriteCalls={})
        staged = directory(session) / "staged"
        staged.mkdir(parents=True)
        try:
            if session["lite"]:
                for name in LITE_DOCS:
                    target = staged / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(fix._path(base, name), target)
            else:
                fix._stage_inputs(base, staged)
            session.update(_baseline=snapshots, candidateDigest=digest(_candidate_hashes(session, staged)))
            sidecar = fix._json_bytes({"schemaVersion": FIX_SCHEMA, "fixId": session["fixId"], "repos": snapshots})
            _atomic_write_bytes(directory(session) / "baseline.json", sidecar)
            session["baselineSha256"] = fix._hash(sidecar)
            assert_artifacts(session)
            save_session(session)
        except BaseException:
            shutil.rmtree(directory(session))
            raise
        return view(session)


def source_snapshot(session: dict, repo_id: str) -> dict:
    entry = session["repos"][repo_id]
    baseline = session["_baseline"][repo_id]
    legacy = {
        "repo": entry["root"], "checkout": entry["root"], "git": entry["git"],
        "sourceBaseline": {path: item["sha256"] if item else None for path, item in baseline["sourceBaseline"].items()},
        **baseline["snapshotMetadata"], "lastWrites": entry["lastWrites"], "pendingWrites": entry["pendingWrites"],
        "taskOwnedPaths": {key: task["taskOwnedPaths"] for key, task in session["tasks"].items() if task["repoId"] == repo_id},
        "syntheticBaselinePaths": entry["adoptedAbsentPaths"],
    }
    root = Path(entry["root"])
    if session["lite"]:
        _check_git(session, repo_id)
        hashes = fix.capture_file_snapshot(root, exclude_feature_artifacts=True)
    else:
        hashes = fix.live_source_snapshot(legacy)
    snapshot = {path: _file_state(root / path, sha) for path, sha in hashes.items()}
    for path in set(entry["lastWrites"]) | set(entry["pendingWrites"]):
        if path not in snapshot:
            snapshot[path] = _file_state(root / path)
    _check_git(session, repo_id)
    return snapshot


def _delta(before: dict, after: dict) -> list[str]:
    return sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))


def checked_source(session: dict, *, allow_pending: bool = False) -> tuple[dict, dict]:
    live, changes = {}, {}
    for key, repo in session["repos"].items():
        pending = set(repo["pendingWrites"])
        if pending and not allow_pending:
            raise fix.BatchFixError("batch_fix_source_write_pending", repoId=key, paths=sorted(pending))
        live[key] = source_snapshot(session, key)
        changes[key] = _delta(session["_baseline"][key]["sourceBaseline"], live[key])
        unknown = [path for path in changes[key] if path not in pending and (
            path not in repo["lastWrites"] or live[key].get(path) != repo["lastWrites"][path])]
        if unknown:
            raise fix.BatchFixError("batch_fix_unattributed_source", repoId=key, paths=unknown)
    return live, changes


def _source_target(session: dict, target: Path) -> tuple[str, str] | None:
    base = Path(session["featureDir"])
    if path_within(target, base.parents[1]):
        return None
    for key, repo in session["repos"].items():
        root = Path(repo["root"])
        relative = relative_path(target, root)
        if relative is not None:
            return key, fix._source_path(root, relative)
    return None


def _write_source(path: Path, content: bytes, mode: int) -> None:
    """Install bytes and mode together, including when replaying an abort."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".fix-restore-", dir=path.parent) as temp:
        candidate = Path(temp) / "file"
        _atomic_write_bytes(candidate, content)
        candidate.chmod(mode)
        candidate.replace(path)


def _backup(session: dict, repo_id: str, relative: str) -> None:
    repo = session["repos"][repo_id]
    root = Path(repo["root"])
    baseline = session["_baseline"][repo_id]["sourceBaseline"]
    path = fix._path(root, relative)
    live = _file_state(path)
    if live != repo["lastWrites"].get(relative, baseline.get(relative)):
        raise fix.BatchFixError("batch_fix_source_changed_outside_tool", repoId=repo_id, path=relative)
    if live and live["sha256"] is None:
        raise fix.BatchFixError("batch_fix_unsafe_path", repoId=repo_id, path=relative)
    if live and relative not in repo["lastWrites"]:
        backup = fix._path(directory(session) / "backup" / repo_id, relative)
        if not backup.exists():
            _write_source(backup, path.read_bytes(), live["mode"])
        if _file_state(backup) != live:
            raise fix.BatchFixError("batch_fix_source_backup_unavailable", repoId=repo_id, path=relative)


def authorize_sources(session: dict, targets: list[Path], call_id: str | None) -> bool:
    from hooks.frontend_route_write_guard import is_frontend_code_path, validate_frontend_write
    from hooks.plan_write_ownership import is_test_asset_path

    keys = {binding: target for target in targets if (binding := _source_target(session, target))}
    if not keys:
        return False
    if session["status"] != "active":
        raise fix.BatchFixError("batch_fix_source_write_unowned")
    assert_candidate(session)
    base = Path(session["featureDir"])
    task_id, task = None, None
    if not session["lite"]:
        runs = [run for run in fix._active_runs(base) if run.get("fixId") == session["fixId"]
                and run.get("status") == "started" and not run.get("fixRecheckOnly")
                and run.get("executionMode") == "code" and strict_task_run_integrity_error(run) is None]
        if len(runs) != 1 or runs[0].get("taskId") not in session["tasks"]:
            raise fix.BatchFixError("batch_fix_active_task_run_required")
        task_id = runs[0]["taskId"]
        task = session["tasks"][task_id]
    for repo_id in sorted({key for key, _ in keys}):
        _check_git(session, repo_id, timeout=15)
    call = [{"repoId": key, "path": name} for key, name in sorted(keys)]
    previous = session["pendingWriteCalls"].get(call_id) if call_id else None
    if previous != call and (previous is not None or any(
            name in session["repos"][key]["pendingWrites"] for key, name in keys)):
        raise fix.BatchFixError("batch_fix_source_write_pending")
    for (repo_id, relative), target in keys.items():
        repo = session["repos"][repo_id]
        root = Path(repo["root"])
        lite._check_git_boundary(root, Path(relative), lite._gitlinks(root))
        if relative not in session["_baseline"][repo_id]["sourceBaseline"]:
            try:
                fix._git(root, "check-ignore", "-q", "--", relative)
            except subprocess.CalledProcessError as exc:
                if exc.returncode != 1:
                    raise
            else:
                raise fix.BatchFixError("batch_fix_ignored_source_path", repoId=repo_id, path=relative)
        if relative in repo["blockedDirtyPaths"]:
            raise fix.BatchFixError("batch_fix_unattributed_dirty_target", repoId=repo_id, paths=[relative])
        if session["lite"]:
            lite_fix.assert_write_path(session, repo_id, relative)
        else:
            if task["repoId"] != repo_id or not fix._under_scope(relative, task["taskPaths"]):
                raise fix.BatchFixError("batch_fix_task_path_out_of_scope", taskId=task_id, repoId=repo_id, paths=[relative])
            if is_test_asset_path(relative):
                raise fix.BatchFixError("code_stage_test_changes_forbidden")
            if is_frontend_code_path(target):
                token = batch_fix_binding.set(session)
                try:
                    if validate_frontend_write(base.parents[2], base.name, target_path=target,
                                               repair_scope=(task["batchId"], task_id)):
                        raise fix.BatchFixError("batch_fix_frontend_route_blocked")
                finally:
                    batch_fix_binding.reset(token)
        _backup(session, repo_id, relative)
    for repo_id, relative in keys:
        entry = session["repos"][repo_id]
        entry["pendingWrites"] = sorted(set(entry["pendingWrites"]) | {relative})
    if call_id:
        session["pendingWriteCalls"][call_id] = call
    save_session(session)
    return True


def observe_sources(session: dict, paths: list[Path], call_id: str | None) -> bool:
    if session["status"] != "active":
        return True
    try:
        live, _ = checked_source(session, allow_pending=True)
        calls = session["pendingWriteCalls"]
        if call_id:
            confirmed = [(item["repoId"], item["path"]) for item in calls.pop(call_id, ())]
        else:
            bound = {(item["repoId"], item["path"]) for call in calls.values() for item in call}
            confirmed = [key for path in paths if (key := _source_target(session, path)) and key not in bound]
        observed = False
        for repo_id, path in confirmed:
            entry = session["repos"][repo_id]
            if path in entry["pendingWrites"]:
                actual = live[repo_id].get(path)
                if actual and actual["sha256"] is None:
                    raise fix.BatchFixError("batch_fix_unsafe_path", repoId=repo_id, path=path)
                entry["lastWrites"][path] = actual
                entry["pendingWrites"].remove(path)
                observed = True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        session.update(status="conflict", conflict={"error": str(exc), **getattr(exc, "details", {})})
        save_session(session)
        raise
    if observed:
        save_session(session)
    return True


def assert_run_changes(session: dict, task_id: str, paths: list[str]) -> None:
    binding = fix_task_binding(session, task_id)
    fix.assert_run_paths(binding, task_id, paths)
    live, _ = checked_source(session)
    repo_id = binding["repoId"]
    repo = session["repos"][repo_id]
    unknown = [path for path in paths if path in repo["blockedDirtyPaths"]
               or (live[repo_id].get(path) != session["_baseline"][repo_id]["sourceBaseline"].get(path)
                   and path not in repo["lastWrites"])]
    if unknown:
        raise fix.BatchFixError("batch_fix_unattributed_source", repoId=repo_id, paths=unknown)


def _refresh_paths(session: dict, candidate) -> None:
    base = Path(session["featureDir"])
    bundle, ledger = fix._delivery(base)
    records = {row["evidenceId"]: row for row in fix.read_records(stream_path(base))}
    for task_id, entry in session["tasks"].items():
        repo_id, batch_id = entry["repoId"], entry["batchId"]
        repo = session["repos"][repo_id]
        root = Path(repo["root"])
        chain = fix.evidence_chain(base, task_id, entry["priorEvidenceId"], ledger, batch_id, records=records)
        paths, owned, _, proof = fix._task_source_paths(root, Path(session["batches"][batch_id]["checkout"]),
                                                       find_task(candidate, task_id)[1], chain)
        added = sorted(set(owned) - set(entry["taskOwnedPaths"]) | {
            name for name in paths if not fix._under_scope(name, entry["taskPaths"])})
        if set(added) & set(repo["blockedDirtyPaths"]):
            raise fix.BatchFixError("batch_fix_unattributed_dirty_target", repoId=repo_id, paths=added)
        attribution, _ = fix._assert_scope_clean(
            base, root, bundle, ledger, records, added, proof,
            last_writes={name: value["sha256"] if value else None for name, value in repo["lastWrites"].items()},
        )
        for name in added:
            if name not in session["_baseline"][repo_id]["sourceBaseline"]:
                if (root / name).exists():
                    raise fix.BatchFixError("batch_fix_target_not_in_snapshot", repoId=repo_id, path=name)
                repo["adoptedAbsentPaths"] = sorted(set(repo["adoptedAbsentPaths"]) | {name})
        repo["sourceAttribution"].update(attribution)
        entry.update(taskPaths=paths, taskOwnedPaths=owned)


def stage_docs(workspace: Path, session: dict, patches: dict) -> dict:
    from hooks import plan_writer
    from hooks.design_contract_lock import sync_batch_fix_design_contract
    from hooks.state_checkpoint import validate_batch_fix_candidate

    base = Path(session["featureDir"])
    staged = directory(session) / "staged"
    assert_artifacts(session)
    checked_source(session)
    if session["lite"]:
        if patches:
            raise fix.BatchFixError("batch_fix_invalid_task_patch")
        current = lite.plan_digest(staged)
        changed = fix._sha(staged / lite.SPEC) != session["artifactBaselines"][lite.SPEC]
        session["lite"].update(litePlanSha256=current, liteSpecChanged=changed)
    else:
        if fix._active_runs(base):
            raise fix.BatchFixError("batch_fix_candidate_locked_by_task_run")
        feature = session["feature"]
        with tempfile.TemporaryDirectory(prefix="candidate-", dir=directory(session)) as temp:
            draft = Path(temp) / session["fixId"] / "staged"
            draft.mkdir(parents=True)
            fix._stage_inputs(staged, draft)
            live = load_plan_bundle(base)
            plan = plan_writer.batch_fix_plan_projection(workspace, feature, draft, live)
            for task_id, fields in patches.items():
                if task_id not in session["tasks"] or not isinstance(fields, dict) or set(fields) - fix.TASK_PATCH_FIELDS:
                    raise fix.BatchFixError("batch_fix_invalid_task_patch", taskId=task_id)
                plan_writer._find_task(plan, task_id).update(fields)
            if fix._sha(draft / "design.md") != session["artifactBaselines"].get("design.md") and (draft / "design.md").is_file():
                result = sync_batch_fix_design_contract(draft, feature, session["fixId"])
                if not result.ok:
                    raise fix.BatchFixError("batch_fix_design_invalid", issues=result.errors)
            plan["reviewContextDigest"] = plan_writer.review_context_digest(draft, plan["codeWorkspaces"])
            root, batches = plan_writer._project_batches(plan)
            outputs = {"plan.json": root, "PLAN.md": plan_writer._render_plan_md(plan),
                       **{f"plans/{key}/plan.json": value for key, value in batches.items()}}
            for name, payload in outputs.items():
                target = fix._path(draft, name)
                _atomic_write_bytes(target, payload.encode("utf-8") if isinstance(payload, str) else fix._json_bytes(payload))
            plan_writer.batch_fix_plan_projection(workspace, feature, draft, live)
            for task in load_plan_bundle(draft).tasks:
                if (task["id"] not in session["tasks"]
                        and task_contract_sha256(task) != task_contract_sha256(find_task(live, task["id"])[1])):
                    raise fix.BatchFixError("batch_fix_unselected_task_patch", taskId=task["id"])
            issues = validate_batch_fix_candidate(workspace, feature, draft)
            if issues:
                raise fix.BatchFixError("batch_fix_candidate_artifact_invalid", issues=issues)
            _refresh_paths(session, load_plan_bundle(draft))
            if (draft / ".design-contract.lock.json").is_file():
                outputs[".design-contract.lock.json"] = None
            for name in outputs:
                _atomic_write_bytes(fix._path(staged, name), fix._path(draft, name).read_bytes())
    candidate = digest(_candidate_hashes(session, staged))
    if session["candidateDigest"] != candidate:
        session["verificationReceipts"] = {}
    session["candidateDigest"] = candidate
    save_session(session)
    return view(session)


def _diff(before: bytes | None, after: bytes | None, label: str) -> str:
    try:
        old, new = ((value or b"").decode("utf-8").splitlines(keepends=True) for value in (before, after))
    except UnicodeDecodeError:
        return "Binary file changed"
    return "".join(difflib.unified_diff(old, new, fromfile=label if before is not None else "/dev/null",
                                       tofile=label if after is not None else "/dev/null", n=3))


def _bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _impact(session: dict, staged: Path, changed: dict, documents: dict) -> dict:
    affected, batches = set(), set()
    if not session["lite"]:
        bundle = load_plan_bundle(staged)
        affected = set(session["tasks"])
        batches = set(session["batches"])
        fields = ("specRefs", "designRefs", "apiIds", "dataIds", "decisionIds")
        refs = {value.rsplit("#", 1)[-1] for key in affected for field in fields
                for value in find_task(bundle, key)[1].get(field, [])}
        roots = {entry["root"]: key for key, entry in session["repos"].items()}
        paths = {}
        for ref, checkout in bundle.root["codeWorkspaces"].items():
            try:
                paths[ref] = changed.get(roots.get(str(fix.resolve_git_root(Path(checkout)))), [])
            except (OSError, ValueError, subprocess.SubprocessError):
                paths[ref] = []
        for task in bundle.tasks:
            task_refs = [value for field in fields for value in task.get(field, [])]
            ref = bundle.batches[bundle.task_batches[task["id"]]].get("workspaceRef")
            if (any(value.rsplit("#", 1)[-1] in refs or value.split("#", 1)[0] in documents for value in task_refs)
                    or any(fix._under_scope(path, task.get("expectedFiles", []) + task.get("scope", {}).get("paths", []))
                           for path in paths.get(ref, []))):
                affected.add(task["id"])
        while True:
            downstream = {row["id"] for row in bundle.root["batches"] if set(row.get("deps", [])) & batches}
            next_tasks = affected | {row["id"] for row in bundle.tasks if set(row.get("deps", [])) & affected
                                     or bundle.task_batches[row["id"]] in downstream}
            next_batches = batches | downstream | {bundle.task_batches[key] for key in next_tasks}
            if next_tasks == affected and next_batches == batches:
                break
            affected, batches = next_tasks, next_batches

    modified = any(changed.values()) or bool(documents)
    stale = [name for name in fix.STALE_REPORTS if modified and session["artifactBaselines"].get(name)]
    cicd = (modified and session["checkpoint"] in {"cicd_in_progress", "cicd_done"})
    return {
        "changedPaths": [{"repoId": key, "path": name} for key, paths in changed.items() for name in paths],
        "changedDocuments": sorted(documents), "affectedTaskIds": sorted(affected - session["tasks"].keys()),
        "affectedBatchIds": sorted(batches - session["batches"].keys()),
        "reviewBatchIds": sorted(key for key in batches - session["batches"].keys()
                                 if not session["lite"] and bundle.batches[key]["status"] == "done"),
        "staleArtifacts": stale, "requiresRevalidation": bool(set(stale) & set(fix.STALE_REPORTS[:4])),
        "artifactSyncRequired": any(name in stale for name in ("FEATURE_API_DETAIL.md", "sync-status.json")),
        "requiresCicdRevalidation": cicd,
        "staleCicdArtifacts": [name for name in ("CICD_CHECKLIST.md", "PR_BODY.md")
                               if cicd and session["artifactBaselines"].get(name)],
    }


def review(workspace: Path, session: dict) -> dict:
    from hooks.state_checkpoint import validate_batch_fix_candidate

    if session["status"] != "active":
        raise fix.BatchFixError("batch_fix_session_not_active", status=session["status"])
    base = Path(session["featureDir"])
    staged = directory(session) / "staged"
    assert_checkpoint(workspace, session)
    assert_artifacts(session)
    assert_candidate(session)
    live, changed = checked_source(session)
    source = {key: digest(snapshot) for key, snapshot in live.items()}
    documents, runs, verification = {}, {}, {}
    for path in sorted(_contract_paths(base, session["workflowTemplate"]) | _contract_paths(staged, session["workflowTemplate"])):
        if session["lite"] and path != lite.SPEC:
            continue
        before, after = fix._path(base, path), fix._path(staged, path)
        if fix._sha(before) != fix._sha(after):
            documents[path] = _diff(_bytes(before), _bytes(after), path)
    if session["lite"]:
        verification = lite_fix.reviewed_receipts(session, source)
    else:
        issues = validate_batch_fix_candidate(workspace, session["feature"], staged)
        if issues:
            raise fix.BatchFixError("batch_fix_candidate_artifact_invalid", issues=issues)
        attributed = {key: set() for key in live}
        for task_id, task in session["tasks"].items():
            binding = fix_task_binding(session, task_id)
            repo_id = binding["repoId"]
            run_id = session["implementationRuns"].get(task_id)
            if run_id and fix._read(base / ".task-runs" / task_id / (run_id + ".json")).get(
                    "fixCandidateDigest") != session["candidateDigest"]:
                raise fix.BatchFixError("batch_fix_task_candidate_stale", taskId=task_id,
                                        requiredAction="resume_task_recheck")
            # Use the historical runner's verification and compile checks against
            # the final snapshot of this TASK's canonical repository.
            token = batch_fix_binding.set(session)
            try:
                result = fix._runs_for_publication(
                    {**session, **binding}, staged,
                    {name: value["sha256"] if value else None for name, value in live[repo_id].items()},
                )[task_id]
            finally:
                batch_fix_binding.reset(token)
            run = result["run"]
            roots = run.get("resolvedGitRoots")
            if (run["batchId"] != task["batchId"] or run["taskId"] != task_id
                    or run["featureId"] != session["feature"]
                    or not isinstance(roots, list) or len(roots) != 1
                    or not same_path(roots[0], binding["repo"])):
                raise fix.BatchFixError("batch_fix_task_run_invalid", taskId=task_id)
            if run.get("frontendVerificationVersion"):
                from hooks.frontend_verification import report_path

                result["frontendSha256"] = fix._sha(report_path(staged, task_id, run["runId"]))
            attributed[repo_id].update(run.get("fixChangedFiles", []))
            runs[task_id] = result
        for key, paths in changed.items():
            outside = set(paths) - attributed[key]
            if outside:
                raise fix.BatchFixError("batch_fix_unattributed_source", repoId=key, paths=sorted(outside))
    repo_diffs = {}
    for key, paths in changed.items():
        root = Path(session["repos"][key]["root"])
        repo_diffs[key] = {name: _diff(_bytes(fix._path(directory(session) / "backup" / key, name)),
                                     _bytes(fix._path(root, name)), f"{key}/{name}") for name in paths}
    artifact_hashes = _candidate_hashes(session, staged)
    if digest(artifact_hashes) != session["candidateDigest"]:
        raise fix.BatchFixError("batch_fix_candidate_changed", requiredAction="stage-docs")
    result = {"sourceDigests": source, "changedPaths": changed, "documentDiffs": documents, "repoDiffs": repo_diffs,
              "_artifactHashes": artifact_hashes,
              "verification": verification, "runs": runs, "impact": _impact(session, staged, changed, documents)}
    result["reviewDigest"] = digest({
        "fixId": session["fixId"], "selectionDigest": session["selectionDigest"],
        "baselineSha256": session["baselineSha256"], "candidateDigest": session["candidateDigest"],
        "sourceDigests": source, "runs": runs, "verification": verification,
    })
    return result


def review_view(session: dict, result: dict) -> dict:
    return {**view(session), **{key: value for key, value in result.items() if not key.startswith("_") and key != "runs"},
            "runIds": {key: item["run"]["runId"] for key, item in result["runs"].items()}}


def _plan_publication(workspace: Path, session: dict, result: dict, op) -> dict:
    from hooks.plan_writer import prepare_batch_fix_plan

    base = Path(session["featureDir"])
    staged = directory(session) / "staged"
    bundle, ledger = fix._delivery(base)
    ids = {}
    with tempfile.TemporaryDirectory(prefix="publish-", dir=directory(session)) as temp:
        project = Path(temp) / base.name
        copy_fix_publication_input(base, project)
        for task_id, item in result["runs"].items():
            run = dict(item["run"])
            compile_id = None
            if item["compile"]:
                name = item["compile"]["compile"]["logPath"]
                op(name, fix._path(staged, name).read_bytes(), "logs")
                compile_id = fix._formal_evidence(project, item["compile"], session["fixId"])
                run["compileAttempts"] = [
                    {**attempt, "evidenceId": compile_id}
                    if attempt["attemptId"] == item["compile"]["compile"]["attemptId"] else attempt
                    for attempt in run["compileAttempts"]
                ]
            ids[task_id] = fix._formal_evidence(project, item["evidence"], session["fixId"], compile_id=compile_id)
            run.update(implementationEvidenceId=ids[task_id], evidenceIds=[ids[task_id]])
            run["integritySha256"] = task_run_integrity_sha256(run)
            op(f'.task-runs/{task_id}/{run["runId"]}.json', fix._json_bytes(run), "metadata")
            if run.get("frontendVerificationVersion"):
                from hooks.frontend_verification import report_path

                report = report_path(staged, task_id, run["runId"])
                route = staged / "frontend-route" / task_id / "FRONTEND_ROUTE.json"
                for artifact in (route, report):
                    if artifact.is_file():
                        op(artifact.relative_to(staged).as_posix(),
                           artifact.read_text(encoding="utf-8").replace(str(staged), str(base)).encode("utf-8"),
                           "documents")
        # The Evidence store prepares the exact append and index in isolation.
        # The journal replays those bytes under EvidenceLock without reallocating IDs.
        for path in (stream_path(base), index_path(base)):
            relative = path.relative_to(base).as_posix()
            op(relative, (project / relative).read_bytes(), "evidence")

    plan = prepare_batch_fix_plan(workspace, session["feature"], staged, bundle, fix_id=session["fixId"],
                                  batch_ids=session["batches"].keys(), evidence_ids=ids)
    for name, value in plan.items():
        op(name, value.encode("utf-8") if isinstance(value, str) else fix._json_bytes(value), "plan")
    batch_receipts = {}
    for batch_id, batch in session["batches"].items():
        selected = batch["taskIds"]
        entry = ledger["batches"][batch_id]
        entry.setdefault("baseImplementationEvidenceIds", dict(entry["implementationEvidenceIds"]))
        evidence = {key: ids[key] for key in selected}
        entry["implementationEvidenceIds"].update(evidence)
        entry.setdefault("fixHistory", []).append(session["fixId"])
        batch_receipts[batch_id] = {
            "deliveryRunId": batch["deliveryRunId"], "deliveryReceiptId": batch["deliveryReceiptId"],
            "prevFixReceiptId": batch["priorFixReceiptId"],
            "beforeEvidenceIds": {key: session["tasks"][key]["priorEvidenceId"] for key in selected},
            "afterEvidenceIds": evidence, "runIds": {key: session["implementationRuns"][key] for key in selected},
            "taskContracts": {key: result["runs"][key]["run"]["taskContractSha256"] for key in selected},
        }
    ledger["digest"] = plan["plan.json"]["taskSetDigest"]
    op(".task-runs/code-dialogues.json", fix._json_bytes(ledger), "metadata")
    return batch_receipts


def prepare_publication(workspace: Path, session: dict, result: dict, summary: str) -> dict:
    base = Path(session["featureDir"])
    staged = directory(session) / "staged"
    files = []

    def op(path: str, content: bytes | None, group: str) -> None:
        operation = fix._operation(base, path, content, group)
        if operation["before"] != operation["after"]:
            files.append(operation)

    receipt = {
        "schemaVersion": FIX_SCHEMA, "fixId": session["fixId"], "feature": session["feature"],
        "workflowTemplate": session["workflowTemplate"], "checkpoint": session["checkpoint"],
        "completedAt": fix._now(), "reviewStatus": "passed", "reviewSummary": summary,
        "reviewDigest": result["reviewDigest"], "candidateDigest": session["candidateDigest"], "impact": result["impact"],
        "repos": {key: {"git": entry["git"], "baselineDigest": digest(session["_baseline"][key]["sourceBaseline"]),
                        "sourceDigest": result["sourceDigests"][key], "changedPaths": result["changedPaths"][key],
                        "verificationReceipts": (result["verification"].get(key, []) if session["lite"] else
                            {task_id: {"runId": item["run"]["runId"], "frontendSha256": item.get("frontendSha256"),
                                       "compileEvidenceId": item["evidence"].get("productionCompileEvidenceId")}
                             for task_id, item in result["runs"].items() if session["tasks"][task_id]["repoId"] == key})}
                  for key, entry in session["repos"].items()}, "batches": {}, "lite": None,
    }
    state = None
    if session["lite"]:
        content, runtime, revision = lite_fix.publication(session, result, summary)
        prepared = staged / "publication"
        runtime_bytes = fix._json_bytes(runtime)
        _atomic_write_bytes(prepared / lite.SUMMARY, content)
        _atomic_write_bytes(prepared / lite.RUNTIME, runtime_bytes)
        op(lite.SUMMARY, content, "documents")
        op(lite.RUNTIME.as_posix(), runtime_bytes, "metadata")
        receipt["lite"] = revision
        if session["lite"]["liteSpecChanged"]:
            state = {"before": _record(workspace, session["feature"])}
            state["after"] = {**state["before"], "litePlanSha256": revision["litePlanSha256"]}
    else:
        receipt["batches"] = _plan_publication(workspace, session, result, op)
    for name in result["documentDiffs"]:
        if name != "PLAN.md" and name != "plan.json" and not name.startswith("plans/"):
            content = _bytes(fix._path(staged, name))
            if (fix._hash(content) if content is not None else None) != result["_artifactHashes"].get(name):
                raise fix.BatchFixError("batch_fix_candidate_changed", path=name, requiredAction="stage-docs")
            op(name, content, "documents")
    for name in ("VERIFY_DECISION.json", "FEATURE_API_DETAIL.md"):
        if name in result["impact"]["staleArtifacts"]:
            target = (directory(session) / "archive" / name).relative_to(base).as_posix()
            op(target, fix._path(base, name).read_bytes(), "documents")
            op(name, None, "metadata")
    if session["lite"]:
        old_summary = (directory(session) / "archive" / lite.SUMMARY).relative_to(base).as_posix()
        op(old_summary, (base / lite.SUMMARY).read_bytes(), "documents")
    receipt["artifactChanges"] = {item["path"]: {"before": item["before"], "after": item["after"]} for item in files}
    op((directory(session) / "receipt.json").relative_to(base).as_posix(), fix._json_bytes(receipt), "receipt")
    return {"schemaVersion": FIX_SCHEMA, "fixId": session["fixId"], "files": files, "receipt": receipt,
            "state": state, "sourceDigests": result["sourceDigests"]}


def _preflight_completion(session: dict, publication: dict) -> None:
    if session["lite"]:
        return
    from hooks.evidence_integrity_gate import check_batch_fix_history, check_code_done, check_integrity

    base = Path(session["featureDir"])
    with tempfile.TemporaryDirectory(prefix="check-publication-", dir=directory(session)) as scratch:
        target = Path(scratch) / base.name
        for name in ("plan.json", "plans", ".task-runs", "evidence"):
            source = fix._path(base, name)
            destination = target / name
            if source.is_dir():
                if any(path.is_symlink() for path in source.rglob("*")):
                    raise fix.BatchFixError("batch_fix_unsafe_path", path=name)
                shutil.copytree(source, destination)
            elif source.is_file():
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        for prior in fix.batch_fix_root(base).glob("fix-*/receipt.json"):
            path = prior.relative_to(base).as_posix()
            destination = fix._path(target, path)
            _atomic_write_bytes(destination, fix._path(base, path).read_bytes())
        # Document operations can target live-only paths. Seed only their before
        # bytes to let the same CAS implementation validate the complete journal.
        for operation in publication["files"]:
            path = operation["path"]
            destination = fix._path(target, path)
            if not destination.is_file():
                source = fix._path(base, path)
                if source.is_file():
                    _atomic_write_bytes(destination, source.read_bytes())
        for group in ("documents", "logs", "evidence", "plan", "metadata", "receipt"):
            fix.apply_publication_files(target, publication, group=group)
        bundle, ledger = fix._delivery(target)
        issues = check_integrity(target)
        for batch_id in session["batches"]:
            issues.extend(check_batch_fix_history(target, bundle.batches[batch_id], ledger))
        if session["checkpoint"] != "code_in_progress":
            issues.extend(check_code_done(target))
        if issues:
            raise fix.BatchFixError("batch_fix_completion_gate_failed", issues=issues)


def _check_publication(workspace: Path, session: dict, publication: dict) -> None:
    base = Path(session["featureDir"])
    operations = {item["path"]: item for item in publication["files"]}
    if len(operations) != len(publication["files"]):
        raise fix.BatchFixError("batch_fix_duplicate_publication_path")
    for path, item in operations.items():
        content = item["content"]
        after = None if content is None else fix._hash(base64.b64decode(content, validate=True))
        if after != item["after"]:
            raise fix.BatchFixError("batch_fix_invalid_journal", path=path)
    watched = _watched_paths(base, session["workflowTemplate"]) | session["artifactBaselines"].keys() | operations.keys()
    for path, current in _hashes(base, watched).items():
        op = operations.get(path)
        allowed = {op["before"], op["after"]} if op else {session["artifactBaselines"].get(path)}
        if current not in allowed:
            raise fix.BatchFixError("batch_fix_publication_conflict", path=path)
    state = publication["state"]
    if state and _record(workspace, session["feature"]) not in (state["before"], state["after"]):
        raise fix.BatchFixError("batch_fix_publication_conflict", path=".autobizdevops/state.json")


def _publish_state(workspace: Path, feature: str, change: dict) -> None:
    if not change:
        return
    state_store.publish_lite_fix_digest(workspace, feature, change["before"], change["after"])


def _completion(workspace: Path, session: dict) -> None:
    from hooks.evidence_integrity_gate import check_batch_fix_history, check_code_done, check_integrity
    from hooks.state_checkpoint import check_stage_outputs

    base = Path(session["featureDir"])
    feature = session["feature"]
    if session["lite"]:
        lite.validate_delivery(base, _record(workspace, feature))
        return
    bundle, ledger = fix._delivery(base)
    issues = check_integrity(base)
    for batch_id in session["batches"]:
        issues.extend(check_batch_fix_history(base, bundle.batches[batch_id], ledger))
    if session["checkpoint"] != "code_in_progress":
        issues.extend(check_code_done(base))
        output_error = check_stage_outputs(workspace, feature, "autodev-code", workflow_record=_record(workspace, feature))
        if output_error:
            issues.append(output_error)
    if issues:
        raise fix.BatchFixError("batch_fix_completion_gate_failed", issues=issues)


def _approval(session: dict, expected: str | None) -> None:
    if not session["lite"] or not session["lite"]["liteSpecChanged"]:
        if expected is not None:
            raise fix.BatchFixError("batch_fix_unexpected_lite_plan_approval")
        return
    if expected is None:
        raise fix.BatchFixError("batch_fix_lite_plan_approval_required")
    staged = directory(session) / "staged"
    if expected != session["lite"]["litePlanSha256"] or expected != lite.plan_digest(staged):
        raise fix.BatchFixError("batch_fix_lite_plan_approval_mismatch")


def finish(workspace: Path, session: dict, args, *, resume: bool = False) -> dict:
    from hooks.plan_writer import apply_batch_fix_publication

    if session["status"] == "completed":
        return view(session)
    if session["status"] not in {"active", "publishing"}:
        raise fix.BatchFixError("batch_fix_session_not_finishable", status=session["status"])
    base = Path(session["featureDir"])
    journal = directory(session) / "journal.json"
    assert_checkpoint(workspace, session)
    assert_candidate(session)
    if journal.is_file():
        publication = fix._read(journal)
        receipt = publication["receipt"]
        if not resume:
            if args.review_status == "failed":
                raise fix.BatchFixError("batch_fix_review_failed")
            if args.review_digest != receipt["reviewDigest"] or args.review_summary.strip() != receipt["reviewSummary"]:
                raise fix.BatchFixError("batch_fix_publication_input_changed")
            _approval(session, args.expected_lite_plan_sha256)
    else:
        if session["status"] != "active":
            raise fix.BatchFixError("batch_fix_journal_missing")
        if args.review_status == "failed":
            raise fix.BatchFixError("batch_fix_review_failed", requiredAction="rework_and_review")
        if args.review_status != "passed" or not args.review_digest or not args.review_summary.strip():
            raise fix.BatchFixError("batch_fix_review_required", requiredAction="review")
        _approval(session, args.expected_lite_plan_sha256)
        result = review(workspace, session)
        if args.review_digest != result["reviewDigest"]:
            raise fix.BatchFixError("batch_fix_review_stale", requiredAction="review")
        if args.dry_run:
            return {**review_view(session, result), "dryRun": True}
        publication = prepare_publication(workspace, session, result, args.review_summary.strip())
        _check_publication(workspace, session, publication)
        _preflight_completion(session, publication)
        assert_artifacts(session)
        assert_candidate(session)
        live, _ = checked_source(session)
        if {key: digest(value) for key, value in live.items()} != publication["sourceDigests"]:
            raise fix.BatchFixError("batch_fix_publication_input_changed")
        atomic_write_json(journal, publication)

    if (publication.get("schemaVersion") != FIX_SCHEMA or publication.get("fixId") != session["fixId"]
            or publication["receipt"]["candidateDigest"] != session["candidateDigest"]):
        raise fix.BatchFixError("batch_fix_invalid_journal")
    _check_publication(workspace, session, publication)
    live, _ = checked_source(session)
    if {key: digest(value) for key, value in live.items()} != publication["sourceDigests"]:
        raise fix.BatchFixError("batch_fix_publication_input_changed")
    if getattr(args, "dry_run", False):
        return {**view(session), "dryRun": True}
    session["status"] = "publishing"
    save_session(session)
    for group in ("documents", "logs", "evidence", "plan", "metadata", "receipt"):
        if group == "plan" and not session["lite"]:
            apply_batch_fix_publication(workspace, session["feature"], publication, lock_held=True)
        else:
            fix.apply_publication_files(base, publication, group=group)
    _publish_state(workspace, session["feature"], publication["state"])
    _completion(workspace, session)
    live, _ = checked_source(session)
    if {key: digest(value) for key, value in live.items()} != publication["sourceDigests"]:
        raise fix.BatchFixError("batch_fix_publication_input_changed")
    session.update(status="completed", completedAt=publication["receipt"]["completedAt"],
                   impact=publication["receipt"]["impact"])
    save_session(session)
    return view(session)


def abort(session: dict, keep_worktree: bool) -> dict:
    base = Path(session["featureDir"])
    if (directory(session) / "journal.json").is_file() or session["status"] == "publishing":
        raise fix.BatchFixError("batch_fix_publication_requires_resume")
    if session["status"] == "aborted" and session.get("abortMode") == ("keep_worktree" if keep_worktree else "restore"):
        return view(session)
    if keep_worktree and not (session["status"] == "conflict"
                             or (session["status"] == "aborting" and session.get("abortMode") == "keep_worktree")):
        raise fix.BatchFixError("batch_fix_keep_worktree_requires_conflict")
    if session["status"] not in {"active", "conflict", "aborting"}:
        raise fix.BatchFixError("batch_fix_session_not_abortable", status=session["status"])
    mode = "keep_worktree" if keep_worktree else "restore"
    if session.get("abortMode", mode) != mode:
        raise fix.BatchFixError("batch_fix_abort_mode_mismatch")
    operations = []
    if not keep_worktree:
        for repo_id, repo in session["repos"].items():
            root = Path(repo["root"])
            original = session["_baseline"][repo_id]["sourceBaseline"]
            snapshot = source_snapshot(session, repo_id)
            for name in repo["pendingWrites"]:
                if snapshot.get(name) != repo["lastWrites"].get(name, original.get(name)):
                    raise fix.BatchFixError("batch_fix_source_write_pending", repoId=repo_id, paths=[name])
            scopes = [path for task in session["tasks"].values() if task["repoId"] == repo_id
                      for path in task["taskPaths"]]
            for name in _delta(original, snapshot):
                within = (lite_fix._within(root, name, repo["editComponents"]) if session["lite"]
                          else fix._under_scope(name, scopes))
                if name not in repo["lastWrites"] and not within:
                    continue
                if repo["lastWrites"].get(name, object()) != snapshot.get(name):
                    raise fix.BatchFixError("batch_fix_abort_source_conflict", repoId=repo_id, paths=[name])
                target = fix._path(root, name)
                lite._check_git_boundary(root, Path(name), lite._gitlinks(root))
                wanted = original.get(name)
                backup = fix._path(directory(session) / "backup" / repo_id, name)
                if wanted and _file_state(backup) != wanted:
                    raise fix.BatchFixError("batch_fix_abort_backup_unavailable", repoId=repo_id, path=name)
                operations.append((repo_id, name, target, backup, wanted, snapshot.get(name)))
    session.update(status="aborting", abortMode=mode)
    save_session(session)
    for repo_id, name, target, backup, wanted, expected in operations:
        _check_git(session, repo_id)
        root = Path(session["repos"][repo_id]["root"])
        fix._path(root, name)
        lite._check_git_boundary(root, Path(name), lite._gitlinks(root))
        if _file_state(target) != expected:
            raise fix.BatchFixError("batch_fix_abort_source_conflict", repoId=repo_id, paths=[name])
        if wanted:
            _write_source(target, backup.read_bytes(), wanted["mode"])
        else:
            target.unlink()
    for run in fix._active_runs(base):
        if run.get("fixId") == session["fixId"]:
            run.update(status="aborted", abortWhy="batch_fix_aborted")
            atomic_write_json(base / ".task-runs" / run["taskId"] / (run["runId"] + ".json"), run)
    session["status"] = "aborted"
    save_session(session)
    return view(session)


def dispatch(workspace: Path, feature: str, args, session: dict) -> dict:
    """Run one v2 operation while excluding checkpoint and delivery writers."""
    if args.command == "status":
        return view(session)
    if args.command == "finish" and args.dry_run:
        return finish(workspace, session, args)
    roots = [repo["gitCommonDir"] for repo in session["repos"].values()]
    with workspace_locks(workspace, feature, roots=roots, lite_lock=bool(session["lite"])):
        base = Path(session["featureDir"])
        session = require_batch_fix_owner(base, args.fix_id)
        if args.command == "abort":
            return abort(session, args.keep_worktree)
        if args.command == "finish" or (args.command == "resume" and (directory(session) / "journal.json").is_file()):
            with ExitStack() as stack:
                if not session["lite"]:
                    from hooks.plan_writer import _plan_lock

                    stack.enter_context(_plan_lock(workspace, session["feature"]))
                    stack.enter_context(EvidenceLock(base))
                return finish(workspace, session, args, resume=args.command == "resume")
        if args.command == "resume" and (session["status"] == "conflict" or (
                session["status"] == "active" and any(repo["pendingWrites"] for repo in session["repos"].values()))):
            live, _ = checked_source(session, allow_pending=True)
            for key, repo in session["repos"].items():
                baseline = session["_baseline"][key]["sourceBaseline"]
                for path in repo["pendingWrites"]:
                    if live[key].get(path) != repo["lastWrites"].get(path, baseline.get(path)):
                        raise fix.BatchFixError("batch_fix_source_write_pending", repoId=key, paths=[path])
                repo["pendingWrites"] = []
            session["pendingWriteCalls"] = {}
            session["status"] = "active"
            session.pop("conflict", None)
            save_session(session)
        if session["status"] != "active":
            raise fix.BatchFixError("batch_fix_session_not_active", status=session["status"])
        assert_checkpoint(workspace, session)
        if args.command == "stage-docs":
            return stage_docs(workspace, session, fix._read(args.tasks_file) if args.tasks_file else {})
        if args.command == "verify":
            return lite_fix.verify(session, args.repo, args.subdir, args.verify_argv)
        if args.command == "review":
            return review_view(session, review(workspace, session))
        return view(session)
