#!/usr/bin/env python3
"""Discover, repair and publish a delivered Feature under one Fix ID."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Collection, Iterable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.state_store import load_state_json_records_result
from board_core.workflow_compiler import workflow_template_uses_main_chain
from hooks.code_dialogue_ownership import (
    BASELINE_METADATA, BASELINE_PATH_LISTS, BASELINE_VERSION,
    active_batch_fix, batch_fix_artifacts, batch_fix_binding, batch_fix_dir, batch_fix_root, batch_fix_status,
    code_dialogue_ledger, code_dialogue_run_matches, code_dialogue_threads, fix_receipt_batch, fix_repositories,
    read_batch_fix, read_code_dialogues,
)
from hooks.evidence_kernel import FileLock, _atomic_write_bytes
from hooks.evidence_store import append_evidence, read_records, stream_path
from hooks.git_runtime import git_command
from hooks.json_writer_common import WriterError, atomic_write_json, feature_dir, resolve_feature, resolve_workspace
from hooks.plan_json import (
    find_task, load_plan_bundle, normalize_repository_relative_path, task_contract_sha256, task_set_digest,
)
from hooks import repository_snapshot
from hooks.repository_snapshot import capture_file_snapshot, resolve_git_root, working_tree_changed_files
from hooks.task_run_integrity import strict_task_run_integrity_error, task_run_integrity_sha256
try:
    from hooks.path_utils import path_within, relative_path, same_path
except ImportError:  # Direct hook execution from the plugin hooks directory.
    from path_utils import path_within, relative_path, same_path

CHECKPOINTS = {"code_in_progress", "code_done", "cicd_in_progress", "cicd_done"}
TASK_PATCH_FIELDS = {
    "title", "goal", "implementationPoints", "acceptanceCriteria", "validationBoundary",
    "nonGoals", "specRefs", "designRefs", "apiIds", "dataIds", "decisionIds", "expectedFiles",
}
STALE_REPORTS = ("UNIT_TEST_RESULT.json", "E2E_RESULT.json", "VERIFY_DECISION.json",
                 "VERIFY_REPORT.md", "FEATURE_API_DETAIL.md", "sync-status.json")


class BatchFixError(ValueError):
    def __init__(self, code: str, **details):
        super().__init__(code)
        self.details = details


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read(path: Path) -> dict:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"batch_fix_invalid_object:{path.name}")
    return value


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha(path: Path) -> str | None:
    return _hash(path.read_bytes()) if path.is_file() else None


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _path(base: Path, relative: str) -> Path:
    part = Path(relative)
    target = base / part
    if part.is_absolute() or not part.parts or ".." in part.parts or target.resolve() != target:
        raise BatchFixError("batch_fix_unsafe_path", path=relative)
    return target


def _git(repo: Path, *args: str, timeout: float | None = None) -> bytes:
    return subprocess.run(git_command("-C", str(repo), *args), capture_output=True, check=True,
                          timeout=timeout).stdout


def _identity(repo: Path, *, timeout: float | None = None) -> dict:
    deadline = time.monotonic() + timeout if timeout is not None else None

    def read(*args: str) -> bytes:
        remaining = deadline - time.monotonic() if deadline is not None else None
        if remaining is not None and remaining <= 0:
            raise subprocess.TimeoutExpired(args, timeout)
        return _git(repo, *args, timeout=remaining)

    return {
        "head": read("rev-parse", "HEAD").decode().strip(),
        "branch": read("symbolic-ref", "HEAD").decode().strip(),
        "index": _hash(read("ls-files", "--stage", "-z")),
    }


def _checkpoint(workspace: Path, feature: str) -> str:
    result = load_state_json_records_result(workspace)
    record = result.records.get(feature)
    if record is None:
        raw = result.raw_records.get(feature)
        raise BatchFixError("batch_fix_unsupported_checkpoint",
                            checkpoint=raw.get("checkpoint") if isinstance(raw, dict) else raw)
    checkpoint = record.get("checkpoint")
    if checkpoint not in CHECKPOINTS or not workflow_template_uses_main_chain(record.get("workflowTemplate", "standard")):
        raise BatchFixError("batch_fix_unsupported_checkpoint", checkpoint=checkpoint)
    return checkpoint


def _delivery(base: Path):
    ledger = read_code_dialogues(base)
    if not ledger.get("id"):
        raise BatchFixError("batch_fix_unsupported_delivery", deliveryKind="missing_code_dialogue")
    bundle = load_plan_bundle(base)
    if any(batch.get("mergeCommitSha") for batch in bundle.batches.values()):
        raise BatchFixError("batch_fix_unsupported_delivery", deliveryKind="parallel_worktree")
    if bundle.root.get("taskSetStatus") != "finalized" or ledger.get("digest") != task_set_digest(bundle.root, bundle.batches):
        raise BatchFixError("batch_fix_plan_or_dialogue_drift")
    return bundle, ledger


def _delivered(bundle, ledger: dict, batch_id: str) -> bool:
    batch = bundle.batches.get(batch_id) or {}
    entry = ledger["batches"].get(batch_id) or {}
    return (batch.get("status") == "done" and bool(entry.get("receiptId")) and bool(entry.get("reviewSummary"))
            and batch.get("deliveryRunId") == ledger["id"] and batch.get("deliveryReceiptId") == entry["receiptId"]
            and entry.get("implementationEvidenceIds") == {
                task["id"]: task.get("latestImplementationEvidenceId") for task in batch["tasks"]
            })


def _active_runs(base: Path) -> list[dict]:
    return [run for path in (base / ".task-runs").glob("T*/*.json")
            if (run := _read(path)).get("status") not in {"aborted", "implemented", "failed", "done"}]


def _under_scope(path: str, scope: list[str]) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in scope)


def _source_path(repo: Path, relative: str) -> str:
    normalized = normalize_repository_relative_path(relative)
    if not normalized or any(part.casefold() in {".git", ".autobizdevops"} for part in Path(normalized).parts):
        raise BatchFixError("batch_fix_unsafe_path", path=relative)
    _path(repo, normalized)
    return normalized


def _task_source_paths(repo: Path, checkout: Path, task: dict,
                       chain: list[tuple[dict, dict]]) -> tuple[list[str], list[str], set[str], dict]:
    """Return writable entries, owned files, declared paths, and historical hashes."""
    from hooks.task_runner import _resolved_scope_paths

    history = {
        _source_path(repo, path)
        for record, _ in chain
        for field in ("changedFiles", "supportingFiles")
        for path in record.get(field, [])
    }
    expected = {_source_path(repo, path) for path in task.get("expectedFiles") or []}
    prefix = checkout.relative_to(repo).as_posix() if checkout != repo else ""
    _, resolved = _resolved_scope_paths(task, [{"repository": task.get("workspaceRef", repo.name), "workspacePrefix": prefix}])
    declared = {_source_path(repo, path) for path in resolved}
    owned = history | expected
    paths = sorted(owned | declared)
    if not paths:
        raise BatchFixError("batch_fix_task_scope_missing", taskId=task["id"])
    snapshot = chain[0][1].get("finalSnapshot") or {}
    return paths, sorted(owned), declared, {path: snapshot[path] for path in history if path in snapshot}


def _latest_delivered_writes(base: Path, repo: Path, bundle, ledger: dict,
                             records: dict, targets: set[str]) -> dict:
    if not targets:
        return {}
    positions = {evidence_id: position for position, evidence_id in enumerate(records)}
    relevant_tasks = {record.get("taskId") for record in records.values()
                      if record.get("action") == "implementation" and targets.intersection(record.get("changedFiles", []))}
    delivered = []
    for task_id in sorted(relevant_tasks.intersection(bundle.task_batches)):
        batch_id = bundle.task_batches[task_id]
        if not _delivered(bundle, ledger, batch_id):
            continue
        prior = ledger["batches"][batch_id]["implementationEvidenceIds"][task_id]
        for record, run in evidence_chain(base, task_id, prior, ledger, batch_id, records=records):
            roots = run.get("resolvedGitRoots")
            if (not isinstance(roots, list) or len(roots) != 1
                    or not same_path(roots[0], repo)
                    or not isinstance(run.get("finalSnapshot"), dict)):
                continue
            delivered.append((positions[record["evidenceId"]], batch_id, task_id, record, run))

    latest = {}
    for _, batch_id, task_id, record, run in sorted(delivered, key=lambda item: item[0]):
        final = run["finalSnapshot"]
        is_fix = bool(run.get("fixId"))
        # A fix's formal changedFiles includes inherited changes. Only its delta
        # can supersede another task's attribution.
        written = run.get("fixChangedFiles", []) if is_fix else record.get("changedFiles", [])
        for path in targets.intersection(written):
            sha = final.get(path)
            # A delivered cumulative result can attest to changes kept from an
            # earlier run without taking credit for an already attributed hash.
            if not is_fix and run["snapshot"].get(path) == sha and path in latest and latest[path]["sha256"] == sha:
                continue
            latest[path] = {"batchId": batch_id, "taskId": task_id,
                            "evidenceId": record["evidenceId"], "sha256": sha}
    return latest


def staged_source_paths(repo: Path) -> set[str]:
    raw = _git(repo, "diff", "--cached", "--name-only", "-z", "--no-renames")
    return set(raw.decode("utf-8", "surrogateescape").split("\0")) - {""}


def _assert_scope_clean(base: Path, repo: Path, bundle, ledger: dict, records: dict,
                        scope: list[str], attributed: dict, snapshot: dict | None = None, *,
                        coarse_scope: list[str] | None = None, last_writes: dict | None = None) -> tuple[dict, list[str]]:
    exact = set(scope)
    coarse = coarse_scope or []
    staged = staged_source_paths(repo)
    changed = {name for name in set(working_tree_changed_files(repo)) | staged if _under_scope(name, scope)}
    if snapshot is None:
        # HEAD changes without a staged delta are tracked or already came
        # from Git's non-ignored untracked list.
        snapshot = {name: repository_snapshot.hash_file(repo / name) for name in sorted(changed - staged)
                    if not repository_snapshot.is_snapshot_excluded(name, exclude_feature_artifacts=True)}
    latest = _latest_delivered_writes(base, repo, bundle, ledger, records, changed - staged)
    proven = {**attributed, **{path: proof["sha256"] for path, proof in latest.items()}}
    if last_writes:
        proven.update({name: sha for name, sha in last_writes.items() if snapshot.get(name) == sha})
    dirty = {name for name in changed if name in staged or name not in proven or proven[name] != snapshot.get(name)}
    strict_dirty = {name for name in dirty if name in exact or not _under_scope(name, coarse)}
    if strict_dirty:
        raise BatchFixError("batch_fix_unattributed_dirty_target", paths=sorted(strict_dirty))
    verified = {name: proof for name, proof in latest.items()
                if name not in dirty and name not in staged and proof["sha256"] == snapshot.get(name)}
    return verified, sorted(dirty)


def _original_compile_reference(chain: list[tuple[dict, dict]], records: dict) -> dict | None:
    for implementation, run in reversed(chain):
        record = records.get(implementation.get("productionCompileEvidenceId"), {})
        compile_result = record.get("compile", {})
        if (record.get("action") == "production_compile" and record.get("runId") == run["runId"]
                and record.get("taskId") == run["taskId"] and compile_result.get("passed") is True
                and compile_result.get("argv") and compile_result.get("executionCwd")):
            return {"argv": compile_result["argv"], "executionCwd": compile_result["executionCwd"],
                    "evidenceId": record["evidenceId"]}
    return None


def _select(workspace: Path, feature: str, batch_id: str, task_ids: list[str] | None, *,
            capture_baseline: bool = False) -> dict:
    base = feature_dir(workspace, feature)
    checkpoint = _checkpoint(workspace, feature)
    bundle, ledger = _delivery(base)
    if not _delivered(bundle, ledger, batch_id):
        raise BatchFixError("batch_fix_batch_not_delivered", batchId=batch_id)
    batch = bundle.batches[batch_id]
    selected = list(dict.fromkeys(task_ids or batch["taskIds"]))
    if not set(selected) <= set(batch["taskIds"]):
        raise BatchFixError("batch_fix_task_out_of_scope")
    from hooks.task_runner import _code_dialogue_batch_workspace

    workspace_ref, checkout = _code_dialogue_batch_workspace(bundle, batch_id)
    code = Path(checkout).resolve(strict=True)
    repo = resolve_git_root(code)
    git_dir = _git(repo, "rev-parse", "--git-dir").decode().strip()
    git_common_dir = _git(repo, "rev-parse", "--git-common-dir").decode().strip()
    if (repo / git_dir).resolve() != (repo / git_common_dir).resolve():
        raise BatchFixError("batch_fix_unsupported_delivery", deliveryKind="worktree_checkout")
    git = _identity(repo)
    entry = ledger["batches"][batch_id]
    paths = {}
    owned = {}
    declared = set()
    attributed = {}
    compile_references = {}
    records = {row["evidenceId"]: row for row in read_records(stream_path(base))}
    prior_ids = {key: entry["implementationEvidenceIds"].get(key) for key in selected}
    for task_id in selected:
        _, task = find_task(bundle, task_id)
        if task.get("executionMode", "code") != "code":
            raise BatchFixError("batch_fix_task_read_only", taskId=task_id)
        chain = evidence_chain(base, task_id, prior_ids[task_id], ledger, batch_id, records=records)
        paths[task_id], owned[task_id], task_declared, proof = _task_source_paths(repo, code, task, chain)
        declared.update(task_declared)
        attributed.update(proof)
        reference = _original_compile_reference(chain, records)
        if reference:
            compile_references[task_id] = reference

    from hooks.evidence_integrity_gate import check_batch_fix_history, check_integrity
    issues = check_integrity(base) + check_batch_fix_history(base, batch, ledger)
    if issues:
        raise BatchFixError("batch_fix_evidence_integrity", issues=issues)
    baseline = {}
    try:
        if capture_baseline:
            baseline = _capture_baseline(repo)
        attribution, blocked = _assert_scope_clean(
            base, repo, bundle, ledger, records, sorted({name for names in paths.values() for name in names}),
            attributed, baseline.get("sourceBaseline"), coarse_scope=sorted(declared),
        )
    finally:
        try:
            current_git = _identity(repo)
        except subprocess.CalledProcessError as exc:
            raise BatchFixError("batch_fix_git_drift", checkout=str(code)) from exc
        if current_git != git:
            raise BatchFixError("batch_fix_git_drift", checkout=str(code))
    return {
        "feature": feature, "featureDir": str(base), "batchId": batch_id, "taskIds": selected,
        "checkpoint": checkpoint, "workspaceRef": workspace_ref, "checkout": str(code), "repo": str(repo),
        "git": git, **baseline, "taskPaths": paths, "taskOwnedPaths": owned,
        "blockedDirtyPaths": blocked,
        "priorEvidenceIds": prior_ids, "sourceAttribution": attribution, "compileReferences": compile_references,
        "deliveryRunId": ledger["id"], "deliveryReceiptId": entry["receiptId"],
        "priorFixReceiptId": batch.get("latestFixReceiptId"),
        "planDigest": ledger["digest"], "ledgerSha": _sha(code_dialogue_ledger(base)),
    }


def evidence_chain(base: Path, task_id: str, evidence_id: str, ledger: dict, batch_id: str,
                   *, records: dict | None = None) -> list[tuple[dict, dict]]:
    if records is None:
        records = {row["evidenceId"]: row for row in read_records(stream_path(base))}
    entry = ledger["batches"][batch_id]
    seen = set()
    chain = []
    if not evidence_id:
        raise BatchFixError("batch_fix_prior_evidence_missing", taskId=task_id)
    while evidence_id is not None:
        record = records.get(evidence_id) or {}
        run_id = record.get("runId")
        if (evidence_id in seen or record.get("taskId") != task_id or record.get("featureId") != base.name
                or record.get("action") != "implementation" or not isinstance(run_id, str) or Path(run_id).name != run_id):
            raise BatchFixError("batch_fix_prior_evidence_invalid", taskId=task_id, evidenceId=evidence_id)
        run = _read(base / ".task-runs" / task_id / (run_id + ".json"))
        fix_id = run.get("fixId")
        if fix_id:
            receipt = _read(batch_fix_dir(base, fix_id) / "receipt.json")
            batch_receipt = fix_receipt_batch(receipt, batch_id)
            authorized = (fix_id in entry.get("fixHistory", [])
                          and receipt.get("feature") == base.name and receipt.get("fixId") == fix_id
                          and batch_receipt.get("afterEvidenceIds", {}).get(task_id) == evidence_id
                          and run.get("integritySha256") == task_run_integrity_sha256(run))
        else:
            authorized = code_dialogue_run_matches(run, ledger["id"], batch_id, code_dialogue_threads(entry))
        if (not authorized or strict_task_run_integrity_error(run) or run.get("featureId") != base.name
                or run.get("taskId") != task_id or run.get("implementationEvidenceId") != evidence_id
                or run.get("runId") != run_id or run.get("batchId") != batch_id):
            raise BatchFixError("batch_fix_prior_run_invalid", taskId=task_id, runId=run_id)
        seen.add(evidence_id)
        chain.append((record, run))
        evidence_id = record.get("priorEvidenceId")
    return chain


def _capture_baseline(repo: Path) -> dict:
    started_seconds = int(time.time())
    try:
        inventory = repository_snapshot.working_tree_inventory(repo)
    except repository_snapshot.RepositorySnapshotError:
        inventory = None
    recent = repository_snapshot.recent_worktree_stats(repo, inventory.index_stats, started_seconds) if inventory else {}
    files = capture_file_snapshot(repo, exclude_feature_artifacts=True)
    baseline = {"sourceBaseline": files}
    if inventory is None or not inventory.index_stats.keys() <= files.keys():
        return baseline
    try:
        after = repository_snapshot.working_tree_inventory(repo, inventory.index_stats.keys())
    except repository_snapshot.RepositorySnapshotError:
        return baseline
    if after.index_stats.keys() != inventory.index_stats.keys():
        return baseline
    stat_changed = {name for name, stat in after.index_stats.items() if stat != inventory.index_stats[name]}
    baseline.update(
        baselineDirtyPaths=sorted(inventory.dirty | after.dirty | stat_changed),
        baselineUntrackedPaths=sorted(files.keys() - inventory.index_stats.keys()),
        baselineFlaggedPaths=sorted(inventory.flagged | after.flagged),
        baselineFilteredPaths=sorted(inventory.filtered | after.filtered),
        baselineIndexStats=after.index_stats,
        baselineRecentStats=recent,
    )
    return baseline


def _save_baseline(base: Path, session: dict) -> None:
    synthetic = dict.fromkeys(session.get("syntheticBaselinePaths", []))
    sidecar = {
        "version": session["baselineVersion"],
        "fixId": session["fixId"],
        "sourceBaseline": {name: digest for name, digest in session["sourceBaseline"].items() if name not in synthetic},
        "syntheticBaseline": synthetic,
        **{key: session[key] for key in BASELINE_METADATA if key in session},
    }
    _atomic_write_bytes(batch_fix_dir(base, session["fixId"]) / "baseline.json", _json_bytes(sidecar))


def _save_session(base: Path, session: dict) -> None:
    if session.get("schemaVersion") == 2:
        from hooks.feature_fix_transaction import save_session

        save_session(session)
        return
    data = session
    if "baselineVersion" in session:
        sidecar_keys = {"sourceBaseline", *BASELINE_METADATA}
        data = {key: value for key, value in session.items() if key not in sidecar_keys}
    atomic_write_json(batch_fix_dir(base, session["fixId"]) / "session.json", data)


def _artifact_paths(base: Path) -> set[str]:
    paths = {"plan.json", "PLAN.md", "design.md", ".design-contract.lock.json", "UI_CONTEXT.md",
             ".task-runs/code-dialogues.json", "FRONTEND_ROUTE.json", *STALE_REPORTS}
    for pattern in ("plans/*/plan.json", "specs/**/*.md", "frontend-route/**/FRONTEND_ROUTE.json"):
        paths.update(path.relative_to(base).as_posix() for path in base.glob(pattern) if path.is_file())
    return paths


def _stage_inputs(base: Path, staged: Path) -> None:
    for name in ("plan.json", "PLAN.md", "design.md", ".design-contract.lock.json", "proposal.md",
                 "PRD.md", "UI_CONTEXT.json", "UI_CONTEXT.md", "IMPLEMENTATION_SCOPE.json",
                 "source-context.json", "specs", "plans", "sources", ".frontend"):
        source = _path(base, name)
        destination = staged / name
        if source.is_dir():
            if any(item.is_symlink() for item in source.rglob("*")):
                raise BatchFixError("batch_fix_unsafe_path", path=name)
            shutil.copytree(source, destination)
        elif source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)


def _check_contention(workspace: Path, base: Path, session: dict) -> None:
    roots = [repo["root"] for repo in fix_repositories(session).values()]
    from hooks import lite_delivery

    records = load_state_json_records_result(workspace).records
    for other in base.parent.iterdir():
        if not other.is_dir():
            continue
        active = active_batch_fix(other, hydrate=False)
        if active and (same_path(other, base)
                       or any(any(same_path(repo["root"], root) for root in roots)
                              for repo in fix_repositories(active).values())):
            raise BatchFixError("batch_fix_checkout_busy", feature=other.name, fixId=active["fixId"])
        other_record = records.get(other.name, {})
        if other_record.get("workflowTemplate") == "lite-v1" and other_record.get("checkpoint") == "lite_code_in_progress":
            lite = lite_delivery.read_runtime(other)
            if any(any(same_path(repo["repoRoot"], root) for root in roots)
                   for repo in lite_delivery._selected(lite).values()):
                raise BatchFixError("batch_fix_checkout_busy", feature=other.name)
        for path in (other / ".parallel-runs").glob("*/manifest.json"):
            manifest = _read(path)
            if manifest.get("status") in {"cancelled", "rolled_back", "cleaned", "succeeded", "succeeded_with_issues"}:
                continue
            if any(any(same_path(repo.get("gitRoot"), root) for root in roots)
                   for repo in manifest.get("repositories", {}).values()):
                raise BatchFixError("batch_fix_checkout_busy", feature=other.name)
        dialogue = read_code_dialogues(other)
        active_dialogues = [batch for batch, entry in dialogue.get("batches", {}).items() if not entry.get("receiptId")]
        if active_dialogues:
            if other == base:
                raise BatchFixError("batch_fix_code_dialogue_active", batchIds=active_dialogues)
            other_plan = load_plan_bundle(other)
            entries = (entry for entry in other_plan.root["batches"] if entry["id"] in active_dialogues)
            checkout_paths = (other_plan.root["codeWorkspaces"].get(entry.get("workspaceRef")) for entry in entries)
            if any(path and any(same_path(resolve_git_root(Path(path)), root) for root in roots)
                   for path in checkout_paths):
                raise BatchFixError("batch_fix_checkout_busy", feature=other.name)
        for run in _active_runs(other):
            if (same_path(other, base)
                    or any(any(same_path(path, root) for root in roots)
                           for path in run.get("resolvedGitRoots", []))):
                raise BatchFixError("batch_fix_task_run_active", feature=other.name, runId=run.get("runId"))
    from hooks.rollback_stage import _rollback_root
    if any((_rollback_root(workspace) / "transactions").glob("*")):
        raise BatchFixError("batch_fix_rollback_in_progress")


def begin(
    workspace: Path, feature: str, batch_id: str, task_ids: list[str] | None, thread: str | None = None,
) -> dict:
    from hooks.rollback_stage import _rollback_feature_lock

    thread = (thread or "").strip()
    base = feature_dir(workspace, feature)
    with (FileLock(workspace / ".autobizdevops" / ".batch-fix-checkouts.lock", timeout=2),
          FileLock(workspace / ".autobizdevops" / ".batch-fix-state.lock"),
          _rollback_feature_lock(workspace, feature), FileLock(code_dialogue_ledger(base).with_suffix(".lock"))):
        session = _select(workspace, feature, batch_id, task_ids, capture_baseline=True)
        _check_contention(workspace, base, session)
        fix_id = "fix-" + uuid.uuid4().hex
        directory = batch_fix_dir(base, fix_id)
        staged = directory / "staged"
        staged.mkdir(parents=True)
        _stage_inputs(base, staged)
        session.update(fixId=fix_id, threadId=thread if 0 < len(thread) <= 128 else None,
                       status="active", startedAt=_now(), baselineVersion=BASELINE_VERSION,
                       lastWrites={}, artifacts={name: _sha(_path(base, name)) for name in _artifact_paths(base)})
        strict = {name for paths in session["taskPaths"].values() for name in paths}
        for name in sorted(strict.intersection(session["sourceBaseline"])):
            backup_source(session, name)
        session["candidateDigest"] = _candidate_digest(staged)
        _save_baseline(base, session)
        _save_session(base, session)
        return session_view(session)


def session_view(session: dict) -> dict:
    view = {key: session.get(key) for key in (
        "fixId", "feature", "batchId", "taskIds", "checkout", "checkpoint", "status",
        "taskPaths", "priorEvidenceIds", "sourceAttribution", "compileReferences", "impact", "conflict",
    )}
    if "abortMode" in session:
        view["abortMode"] = session["abortMode"]
    return {**view, "blockedDirtyPaths": session.get("blockedDirtyPaths", [])}


def _candidate_digest(staged: Path) -> str:
    paths = sorted(name for name in _artifact_paths(staged)
                   if name == "plan.json" or name.startswith(("plans/", "specs/"))
                   or name in {"design.md", ".design-contract.lock.json"})
    return _hash(_json_bytes({name: _sha(_path(staged, name)) for name in paths}))


def assert_candidate(session: dict, staged: Path) -> None:
    if _candidate_digest(staged) != session["candidateDigest"]:
        raise BatchFixError("batch_fix_candidate_changed", requiredAction="stage-docs")


@contextmanager
def bind_fix(workspace: Path, feature: str, fix_id: str, task_id: str | None = None, *, read_only: bool = False):
    from hooks.code_dialogue_ownership import require_batch_fix_owner

    base = feature_dir(workspace, feature)
    with FileLock(code_dialogue_ledger(base).with_suffix(".lock")):
        session = require_batch_fix_owner(base, fix_id, task_id=task_id)
        if not read_only:
            if session["status"] != "active":
                raise BatchFixError("batch_fix_session_not_active", status=session["status"])
            if session.get("schemaVersion") == 2:
                from hooks import feature_fix_transaction as transaction

                if session["lite"]:
                    raise BatchFixError("batch_fix_unsupported_delivery")
                transaction.assert_checkpoint(workspace, session)
                transaction.assert_artifacts(session)
                transaction.checked_source(session)
            else:
                if _checkpoint(workspace, feature) != session["checkpoint"]:
                    raise BatchFixError("batch_fix_checkpoint_changed")
                if session.get("pendingWrites"):
                    raise BatchFixError("batch_fix_source_write_pending", paths=session["pendingWrites"])
                _, changed = check_source(session)
                _assert_recordable_sources(session, changed)
        token = batch_fix_binding.set(session)
        try:
            if not read_only:
                if session.get("schemaVersion") == 2:
                    transaction.assert_candidate(session)
                else:
                    assert_candidate(session, batch_fix_artifacts(base))
            yield session
        finally:
            batch_fix_binding.reset(token)


def live_source_snapshot(session: dict) -> dict[str, str | None]:
    repo = Path(session["repo"])
    if _identity(repo) != session["git"]:
        raise BatchFixError("batch_fix_git_drift", checkout=session["checkout"])
    baseline = session["sourceBaseline"]
    if all(key in session for key in BASELINE_METADATA):
        baseline_candidates = {path for key in BASELINE_PATH_LISTS for path in session[key]}
        additional_candidates = set(session.get("syntheticBaselinePaths", ()))
        additional_candidates.update(session["lastWrites"], session.get("pendingWrites", ()))
        additional_candidates.update(path for paths in session.get("taskOwnedPaths", {}).values() for path in paths)
        try:
            return repository_snapshot.incremental_file_snapshot(
                repo, baseline, session["baselineIndexStats"], baseline_candidates, additional_candidates,
                session["baselineRecentStats"],
            )
        except repository_snapshot.RepositorySnapshotError:
            pass
    return capture_file_snapshot(repo, exclude_feature_artifacts=True)


def check_source(session: dict) -> tuple[dict, list[str]]:
    repo = Path(session["repo"])
    live = live_source_snapshot(session)
    baseline = session["sourceBaseline"]
    changed = sorted(path for path in (set(live) | set(baseline)) if live.get(path) != baseline.get(path))
    scope = [path for paths in session["taskPaths"].values() for path in paths]
    outside = [path for path in changed if not _under_scope(path, scope)]
    if outside:
        raise BatchFixError("batch_fix_out_of_scope_source", paths=outside)
    for path in changed:
        _path(repo, path)
    return live, changed


def assert_run_paths(session: dict, task_id: str, paths: list[str]) -> None:
    outside = sorted(path for path in paths if not _under_scope(path, session["taskPaths"][task_id]))
    if outside:
        raise BatchFixError("batch_fix_task_path_out_of_scope", taskId=task_id, paths=outside)


def _assert_not_blocked_dirty(session: dict, paths: Iterable[str]) -> None:
    blocked = sorted(set(session.get("blockedDirtyPaths", [])).intersection(paths))
    if blocked:
        raise BatchFixError("batch_fix_unattributed_dirty_target", paths=blocked)


def _assert_recordable_sources(session: dict, paths: Collection[str]) -> None:
    _assert_not_blocked_dirty(session, paths)
    strict = {name for entries in session["taskPaths"].values() for name in entries}
    baseline = session["sourceBaseline"]
    existing = {name for name in paths if name not in strict and baseline.get(name) is not None}
    if existing:
        backup = batch_fix_dir(Path(session["featureDir"]), session["fixId"]) / "backup"
        missing = sorted(name for name in existing if _sha(_path(backup, name)) != baseline[name])
        if missing:
            raise BatchFixError("batch_fix_source_backup_unavailable", paths=missing)


def record_run_changes(session: dict, task_id: str, paths: list[str]) -> None:
    if session.get("schemaVersion") == 2:
        from hooks.feature_fix_transaction import assert_run_changes

        assert_run_changes(session, task_id, paths)
        return
    assert_run_paths(session, task_id, paths)
    if paths:
        live, changed = check_source(session)
        _assert_recordable_sources(session, set(paths).union(changed))
        session["lastWrites"].update({path: live.get(path) for path in paths})
        _save_session(Path(session["featureDir"]), session)


def _refresh_task_scope(base: Path, session: dict, candidate) -> None:
    repo, checkout = Path(session["repo"]), Path(session["checkout"])
    snapshot, _ = check_source(session)
    ledger = read_code_dialogues(base)
    records = {row["evidenceId"]: row for row in read_records(stream_path(base))}
    paths = {}
    owned = {}
    attributed = {}
    prior_owned = session.get("taskOwnedPaths")
    previous = None
    if prior_owned is None:
        previous = load_plan_bundle(batch_fix_dir(base, session["fixId"]) / "staged")
        prior_owned = {}
    added_owned = set()
    for task_id in session["taskIds"]:
        _, task = find_task(candidate, task_id)
        chain = evidence_chain(
            base, task_id, session["priorEvidenceIds"][task_id], ledger, session["batchId"], records=records,
        )
        paths[task_id], owned[task_id], _, proof = _task_source_paths(repo, checkout, task, chain)
        attributed.update(proof)
        if previous is not None:
            _, previous_task = find_task(previous, task_id)
            _, prior_owned[task_id], _, _ = _task_source_paths(repo, checkout, previous_task, chain)
        added_owned.update(set(owned[task_id]).difference(prior_owned[task_id]))

    added = sorted(added_owned | {name for task_id, names in paths.items() for name in names
                                 if not _under_scope(name, session["taskPaths"][task_id])})
    if added:
        _assert_not_blocked_dirty(session, added)
        attribution, _ = _assert_scope_clean(
            base, repo, load_plan_bundle(base), ledger, records, added, attributed, snapshot,
            last_writes=session["lastWrites"],
        )
        for name in added:
            path = _path(repo, name)
            if name not in snapshot and path.exists():
                raise BatchFixError("batch_fix_target_not_in_snapshot", path=name)
        for name in added:
            if name in snapshot:
                backup_source(session, name)
        synthetic = set(added).difference(session["sourceBaseline"])
        if synthetic:
            session["sourceBaseline"].update(dict.fromkeys(synthetic))
            if "baselineVersion" in session:
                session["syntheticBaselinePaths"] = sorted(synthetic.union(session.get("syntheticBaselinePaths", ())))
                _save_baseline(base, session)
        session.setdefault("sourceAttribution", {}).update(attribution)
    session["taskPaths"] = paths
    session["taskOwnedPaths"] = owned


def stage_docs(workspace: Path, feature: str, session: dict, patches: dict) -> None:
    from hooks import plan_writer
    from hooks.design_contract_lock import sync_batch_fix_design_contract
    from hooks.state_checkpoint import validate_batch_fix_candidate

    base = Path(session["featureDir"])
    directory = batch_fix_dir(base, session["fixId"])
    staged = directory / "staged"
    if _active_runs(base) or session.get("implementationRuns"):
        raise BatchFixError("batch_fix_candidate_locked_by_task_run")
    _check_artifacts(session)
    with tempfile.TemporaryDirectory(prefix="candidate-", dir=directory) as work:
        candidate_base = Path(work) / session["fixId"] / "staged"
        _stage_inputs(staged, candidate_base)
        candidate = plan_writer._load(workspace, feature, base=candidate_base)
        for task_id, fields in patches.items():
            if task_id not in session["taskIds"] or not isinstance(fields, dict) or set(fields) - TASK_PATCH_FIELDS:
                raise BatchFixError("batch_fix_invalid_task_patch", taskId=task_id)
            plan_writer._find_task(candidate, task_id).update(fields)
        outputs = {}
        if _sha(candidate_base / "design.md") != session["artifacts"]["design.md"]:
            result = sync_batch_fix_design_contract(candidate_base, feature, session["fixId"])
            if not result.ok:
                raise BatchFixError("batch_fix_design_invalid", issues=result.errors)
            outputs[".design-contract.lock.json"] = result.path.read_bytes()
        root, batches = plan_writer._project_batches(candidate)
        for name, payload in {"plan.json": root, **{f"plans/{key}/plan.json": value for key, value in batches.items()}}.items():
            outputs[name] = _json_bytes(payload)
            _atomic_write_bytes(candidate_base / name, outputs[name])
        plan_writer.batch_fix_plan_projection(workspace, feature, candidate_base, load_plan_bundle(base))
        # Some existing validators infer the Feature ID from the artifact directory.
        validation_base = Path(work) / feature
        candidate_base.rename(validation_base)
        issues = validate_batch_fix_candidate(workspace, feature, validation_base, legacy=True)
        if issues:
            raise BatchFixError("batch_fix_candidate_artifact_invalid", issues=issues)
        _refresh_task_scope(base, session, load_plan_bundle(validation_base))
        for name, content in outputs.items():
            _atomic_write_bytes(staged / name, content)
    session["candidateDigest"] = _candidate_digest(staged)
    _save_session(base, session)


def _impact(bundle, session: dict, changed: list[str], staged: Path) -> dict:
    affected = set(session["taskIds"])
    fields = ("specRefs", "designRefs", "apiIds", "dataIds")
    docs = set(_docs_changed(session, staged))
    refs = {(key, value.rsplit("#", 1)[-1]) for task in bundle.tasks if task["id"] in affected
            for key in fields for value in task.get(key, [])}
    shared = {task["id"] for task in bundle.tasks if
              any((key, value.rsplit("#", 1)[-1]) in refs for key in fields for value in task.get(key, []))
              or any(value.split("#", 1)[0] in docs for key in ("specRefs", "designRefs") for value in task.get(key, []))
              or any(_under_scope(path, task.get("expectedFiles", []) + task.get("scope", {}).get("paths", []))
                     for path in changed)}
    affected.update(shared)
    batches = {bundle.task_batches[task] for task in affected}
    while True:
        next_tasks = affected | {task["id"] for task in bundle.tasks if set(task.get("deps", [])) & affected}
        next_batches = batches | {bundle.task_batches[task] for task in next_tasks}
        next_batches.update(item["id"] for item in bundle.root["batches"] if set(item.get("deps", [])) & batches)
        next_tasks.update(task["id"] for task in bundle.tasks if bundle.task_batches[task["id"]] in next_batches - {session["batchId"]})
        if next_tasks == affected and next_batches == batches:
            break
        affected, batches = next_tasks, next_batches
    reports = [name for name in STALE_REPORTS if (changed or docs) and session["artifacts"].get(name)]
    return {
        "changedPaths": changed, "changedDocuments": sorted(docs),
        "affectedTaskIds": sorted(affected - set(session["taskIds"])),
        "affectedBatchIds": sorted(batches - {session["batchId"]}),
        "reviewBatchIds": sorted(key for key in batches - {session["batchId"]} if bundle.batches[key]["status"] == "done"),
        "staleArtifacts": reports,
        "requiresRevalidation": any(name in reports for name in STALE_REPORTS[:4]),
        "artifactSyncRequired": bool("sync-status.json" in reports or "FEATURE_API_DETAIL.md" in reports),
    }


def _docs_changed(session: dict, staged: Path) -> list[str]:
    paths = {name for name in set(session["artifacts"]) | _artifact_paths(staged)
             if name in {"design.md", ".design-contract.lock.json"} or name.startswith("specs/")}
    return sorted(name for name in paths if session["artifacts"].get(name) != _sha(_path(staged, name)))


def _check_artifacts(session: dict) -> None:
    base = Path(session["featureDir"])
    for name in _artifact_paths(base) | session["artifacts"].keys():
        if _sha(_path(base, name)) != session["artifacts"].get(name):
            raise BatchFixError("batch_fix_formal_artifact_drift", path=name)


def _runs_for_publication(session: dict, staged: Path, live: dict) -> dict:
    base = Path(session["featureDir"])
    result = {}
    from hooks.task_runner import _compile_source_digest
    from hooks.frontend_verification import assert_current
    records = {record["evidenceId"]: record for record in read_records(stream_path(staged))}
    bundle = load_plan_bundle(staged)
    for task_id in session["taskIds"]:
        run_id = session.get("implementationRuns", {}).get(task_id)
        if not run_id:
            raise BatchFixError("batch_fix_task_not_implemented", taskId=task_id)
        run = _read(base / ".task-runs" / task_id / (run_id + ".json"))
        task = find_task(bundle, task_id)[1]
        evidence = records.get(run.get("implementationEvidenceId"), {})
        if (run.get("status") != "implemented" or run.get("fixId") != session["fixId"]
                or run.get("integritySha256") != task_run_integrity_sha256(run)
                or run["taskContractSha256"] != task_contract_sha256(task)
                or evidence.get("runId") != run_id or evidence.get("priorEvidenceId") != session["priorEvidenceIds"][task_id]):
            raise BatchFixError("batch_fix_task_run_invalid", taskId=task_id)
        if session.get("schemaVersion") == 2:
            expected_repositories = fix_repositories(session)
            repository_states = run.get("repositories")
            expected_id = session.get("repoId")
            expected_repo = expected_repositories.get(expected_id) if isinstance(expected_id, str) else None
            valid_repository_states = (
                isinstance(repository_states, list)
                and (len(repository_states) == 1 if expected_repo is not None else bool(repository_states))
                and all(isinstance(item, dict)
                        and any(same_path(item.get("path"), expected["root"])
                                for expected in expected_repositories.values())
                        for item in repository_states)
                and (expected_repo is None or same_path(repository_states[0].get("path"), expected_repo["root"]))
            )
            if not valid_repository_states:
                raise BatchFixError("batch_fix_task_run_invalid", taskId=task_id)
        changed = set(evidence.get("changedFiles", []))
        _assert_not_blocked_dirty(session, changed.union(run.get("fixChangedFiles", [])))
        paths = changed.union(evidence.get("supportingFiles", []))
        if any(live.get(path) != run["finalSnapshot"].get(path) for path in paths):
            raise BatchFixError("batch_fix_reviewed_source_changed", taskId=task_id, runId=run_id,
                                requiredAction="resume_task_recheck")
        expected = {_source_path(Path(session["repo"]), name) for name in task.get("expectedFiles", [])}
        if expected - paths:
            raise BatchFixError("batch_fix_expected_files_missing", taskId=task_id)
        compile_id = evidence.get("productionCompileEvidenceId")
        compile_record = records.get(compile_id, {})
        if run.get("productionCompileRequired") or compile_id:
            compile_result = compile_record.get("compile", {})
            if (compile_record.get("action") != "production_compile" or compile_record.get("taskId") != task_id
                    or compile_record.get("runId") != run_id or compile_result.get("exitCode") != 0
                    or compile_result.get("logExitCode") != 0):
                raise BatchFixError("batch_fix_compile_required", taskId=task_id, runId=run_id,
                                    requiredAction="resume_task_recheck")
            if compile_result.get("sourceDigest") != _compile_source_digest({run["repositories"][0]["id"]: live}):
                raise BatchFixError("batch_fix_compile_stale", taskId=task_id, runId=run_id,
                                    requiredAction="resume_task_recheck")
            log_path = compile_result.get("logPath")
            log_digest = compile_result.get("outputSha256")
            if not log_path or not log_digest or _sha(_path(staged, log_path)) != log_digest:
                raise BatchFixError("batch_fix_compile_log_invalid", taskId=task_id, runId=run_id,
                                    requiredAction="resume_task_recheck")
        if run.get("frontendVerificationVersion"):
            try:
                assert_current(staged, task, run, Path(session["checkout"]), live)
            except ValueError as exc:
                raise BatchFixError("batch_fix_frontend_verification_stale", taskId=task_id, runId=run_id,
                                    requiredAction="resume_task_recheck") from exc
        result[task_id] = {"run": run, "evidence": evidence, "compile": compile_record}
    return result


def _review_inputs(session: dict, staged: Path, live: dict, changed: list[str]) -> dict:
    if session.get("pendingWrites"):
        raise BatchFixError("batch_fix_source_write_pending", paths=session["pendingWrites"])
    _check_artifacts(session)
    runs = _runs_for_publication(session, staged, live)
    attributed = {name for item in runs.values() for name in item["run"].get("fixChangedFiles", [])}
    if set(changed) - attributed:
        raise BatchFixError("batch_fix_unattributed_source", paths=sorted(set(changed) - attributed))
    source_digest = _hash(_json_bytes(dict(sorted(live.items()))))
    review_digest = _hash(_json_bytes({
        "fixId": session["fixId"],
        "sourceDigest": source_digest,
        "candidateDigest": session["candidateDigest"],
        "runs": {task: {"runDigest": item["run"]["integritySha256"],
                        "implementation": item["evidence"], "compile": item["compile"]}
                 for task, item in runs.items()},
    }))
    return {"sourceDigest": source_digest, "reviewDigest": review_digest, "runs": runs,
            "impact": _impact(load_plan_bundle(staged), session, changed, staged)}


def _operation(base: Path, relative: str, content: bytes | None, group: str) -> dict:
    return {"path": relative, "group": group, "before": _sha(_path(base, relative)),
            "after": _hash(content) if content is not None else None,
            "content": base64.b64encode(content).decode() if content is not None else None}


def apply_publication_files(base: Path, publication: dict, *, group: str) -> bool:
    changed = False
    for operation in publication["files"]:
        if operation["group"] != group:
            continue
        path = _path(base, operation["path"])
        current = _sha(path)
        if current == operation["after"]:
            continue
        if current != operation["before"]:
            raise BatchFixError("batch_fix_publication_conflict", path=operation["path"])
        if operation["content"] is None:
            path.unlink()
        else:
            _atomic_write_bytes(path, base64.b64decode(operation["content"]))
        changed = True
    return changed


def _formal_evidence(base: Path, draft: dict, fix_id: str, *, compile_id: str | None = None) -> str:
    payload = {key: value for key, value in draft.items() if key not in {"evidenceId", "artifactVersion", "createdAt"}}
    payload["fixId"] = fix_id
    if compile_id:
        payload["productionCompileEvidenceId"] = compile_id
    record = append_evidence(base, payload, fix_publication=True)
    return record["evidenceId"]


def _prepare_publication(workspace: Path, feature: str, session: dict, journal: dict) -> dict:
    from hooks.plan_writer import prepare_batch_fix_plan

    base = Path(session["featureDir"])
    directory = batch_fix_dir(base, session["fixId"])
    staged = directory / "staged"
    bundle, ledger = _delivery(base)
    _check_artifacts(session)
    files = []
    evidence_ids = {}
    for task_id, item in journal["runs"].items():
        run = item["run"]
        compile_id = None
        if item["compile"]:
            relative = item["compile"]["compile"]["logPath"]
            files.append(_operation(base, relative, _path(staged, relative).read_bytes(), "logs"))
            apply_publication_files(base, {"files": files}, group="logs")
            compile_id = _formal_evidence(base, item["compile"], session["fixId"])
        evidence_id = _formal_evidence(base, item["evidence"], session["fixId"], compile_id=compile_id)
        evidence_ids[task_id] = evidence_id
        run.update(implementationEvidenceId=evidence_id, evidenceIds=[evidence_id])
        if compile_id:
            for attempt in run.get("compileAttempts", []):
                if attempt.get("attemptId") == item["compile"]["compile"]["attemptId"]:
                    attempt["evidenceId"] = compile_id
        run["integritySha256"] = task_run_integrity_sha256(run)
        files.append(_operation(base, f'.task-runs/{task_id}/{run["runId"]}.json', _json_bytes(run), "metadata"))

    plan = prepare_batch_fix_plan(workspace, feature, staged, bundle, session["batchId"], session["fixId"], evidence_ids)
    for name, value in plan.items():
        content = value.encode("utf-8") if isinstance(value, str) else _json_bytes(value)
        files.append(_operation(base, name, content, "plan"))
    entry = ledger["batches"][session["batchId"]]
    entry.setdefault("baseImplementationEvidenceIds", dict(entry["implementationEvidenceIds"]))
    entry["implementationEvidenceIds"].update(evidence_ids)
    entry.setdefault("fixHistory", []).append(session["fixId"])
    ledger["digest"] = plan["plan.json"]["taskSetDigest"]
    files.append(_operation(base, ".task-runs/code-dialogues.json", _json_bytes(ledger), "metadata"))
    for name in journal["impact"]["changedDocuments"]:
        source = _path(staged, name)
        files.append(_operation(base, name, source.read_bytes() if source.is_file() else None, "documents"))
    for task_id, item in journal["runs"].items():
        if item["run"].get("frontendVerificationVersion"):
            for route in (staged / "frontend-route" / task_id).glob("FRONTEND_ROUTE.json"):
                content = route.read_text(encoding="utf-8").replace(str(staged), str(base)).encode("utf-8")
                files.append(_operation(base, route.relative_to(staged).as_posix(), content, "documents"))
    for name in ("VERIFY_DECISION.json", "FEATURE_API_DETAIL.md"):
        if name in journal["impact"]["staleArtifacts"] and (journal["impact"]["changedPaths"] or journal["impact"]["changedDocuments"]):
            source = base / name
            archive = (directory / "archive" / name).relative_to(base).as_posix()
            files.append(_operation(base, archive, source.read_bytes(), "documents"))
            files.append(_operation(base, name, None, "metadata"))
    receipt = {
        "fixId": session["fixId"], "feature": feature, "batchId": session["batchId"],
        "deliveryRunId": session["deliveryRunId"], "deliveryReceiptId": session["deliveryReceiptId"],
        "prevFixReceiptId": session["priorFixReceiptId"], "beforeEvidenceIds": session["priorEvidenceIds"],
        "afterEvidenceIds": evidence_ids, "runIds": session["implementationRuns"],
        "taskContracts": {key: value["run"]["taskContractSha256"] for key, value in journal["runs"].items()},
        "reviewSummary": journal["reviewSummary"], "sourceDigest": journal["sourceDigest"], "impact": journal["impact"],
    }
    if "reviewDigest" in journal:
        receipt.update(reviewStatus=journal["reviewStatus"], reviewDigest=journal["reviewDigest"])
    files.append(_operation(base, (directory / "receipt.json").relative_to(base).as_posix(),
                            _json_bytes(receipt), "metadata"))
    return {"fixId": session["fixId"], "files": files, "receipt": receipt}


def finish(workspace: Path, feature: str, session: dict, summary: str | None,
           review_status: str | None, review_digest: str | None) -> dict:
    from hooks.evidence_integrity_gate import check_code_done
    from hooks.plan_writer import apply_batch_fix_publication
    from hooks.state_checkpoint import check_stage_outputs

    if session["status"] == "completed":
        return session_view(session)
    if session["status"] not in {"active", "publishing"}:
        raise BatchFixError("batch_fix_session_not_finishable", status=session["status"])
    base = Path(session["featureDir"])
    directory = batch_fix_dir(base, session["fixId"])
    staged = directory / "staged"
    journal_path = directory / "journal.json"
    live, changed = check_source(session)
    if _checkpoint(workspace, feature) != session["checkpoint"]:
        raise BatchFixError("batch_fix_checkpoint_changed")
    assert_candidate(session, staged)
    if review_status == "failed":
        raise BatchFixError("batch_fix_review_failed", requiredAction="rework_and_review")
    if journal_path.is_file():
        journal = _read(journal_path)
        if (journal["sourceDigest"] != _hash(_json_bytes(dict(sorted(live.items()))))
                or (summary and summary.strip() != journal["reviewSummary"])
                or (review_digest and review_digest != journal.get("reviewDigest"))):
            raise BatchFixError("batch_fix_publication_input_changed")
    else:
        if review_status != "passed" or not review_digest or not summary or not summary.strip():
            raise BatchFixError("batch_fix_review_required", requiredAction="review")
        journal = _review_inputs(session, staged, live, changed)
        if journal["reviewDigest"] != review_digest:
            raise BatchFixError("batch_fix_review_stale", requiredAction="review")
        journal.update(reviewStatus=review_status, reviewSummary=summary.strip())
        atomic_write_json(journal_path, journal)
    session["status"] = "publishing"
    _save_session(base, session)
    publication = journal.get("publication")
    if publication is None:
        publication = _prepare_publication(workspace, feature, session, journal)
        journal["publication"] = publication
        atomic_write_json(journal_path, journal)
    apply_publication_files(base, publication, group="documents")
    apply_batch_fix_publication(workspace, feature, publication)
    apply_publication_files(base, publication, group="metadata")
    from hooks.evidence_integrity_gate import check_batch_fix_history
    issues = check_batch_fix_history(base, load_plan_bundle(base).batches[session["batchId"]], read_code_dialogues(base))
    if session["checkpoint"] != "code_in_progress":
        issues.extend(check_code_done(base))
        output_error = check_stage_outputs(workspace, feature, "autodev-code")
        if output_error:
            issues.append(output_error)
    if issues:
        raise BatchFixError("batch_fix_completion_gate_failed", issues=issues)
    verified_snapshot, _ = check_source(session)
    if _hash(_json_bytes(dict(sorted(verified_snapshot.items())))) != journal["sourceDigest"]:
        raise BatchFixError("batch_fix_publication_input_changed")
    session.update(status="completed", completedAt=_now(), impact=journal["impact"])
    _save_session(base, session)
    return session_view(session)


def backup_source(session: dict, relative: str) -> None:
    repo = Path(session["repo"])
    path = _path(repo, relative)
    base = Path(session["featureDir"])
    expected = session["lastWrites"].get(relative, session["sourceBaseline"].get(relative))
    if _sha(path) != expected:
        raise BatchFixError("batch_fix_source_changed_outside_tool", path=relative)
    if expected is not None and relative not in session["lastWrites"]:
        backup = _path(batch_fix_dir(base, session["fixId"]) / "backup", relative)
        if not backup.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=backup.parent) as work:
                candidate = Path(work) / "backup"
                shutil.copy2(path, candidate)
                if _sha(candidate) != expected:
                    raise BatchFixError("batch_fix_source_changed_outside_tool", path=relative)
                candidate.replace(backup)
        elif _sha(backup) != expected:
            raise BatchFixError("batch_fix_source_backup_unavailable", path=relative)


def _complete_abort(base: Path, session: dict) -> dict:
    for run in _active_runs(base):
        if run.get("fixId") == session["fixId"]:
            run.update(status="aborted", abortWhy="batch_fix_aborted")
            atomic_write_json(base / ".task-runs" / run["taskId"] / (run["runId"] + ".json"), run)
    session["status"] = "aborted"
    _save_session(base, session)
    return session_view(session)


def abort(session: dict, *, keep_worktree: bool = False) -> dict:
    base = Path(session["featureDir"])
    directory = batch_fix_dir(base, session["fixId"])
    if (directory / "journal.json").is_file() or session["status"] == "publishing":
        raise BatchFixError("batch_fix_publication_requires_resume")
    if keep_worktree:
        if session["status"] == "conflict":
            session.update(status="aborting", abortMode="keep_worktree")
            _save_session(base, session)
        elif session["status"] not in {"aborting", "aborted"} or session.get("abortMode") != "keep_worktree":
            raise BatchFixError("batch_fix_keep_worktree_requires_conflict", status=session["status"])
        if session["status"] == "aborted":
            return session_view(session)
        return _complete_abort(base, session)
    if session["status"] == "aborted":
        return session_view(session)
    if session.get("abortMode") == "keep_worktree":
        raise BatchFixError("batch_fix_abort_mode_mismatch", requiredAction="abort --keep-worktree")
    if session.get("pendingWrites") and session["status"] == "active":
        pending = [name for name in session["pendingWrites"]
                   if _sha(Path(session["repo"]) / name) != session["lastWrites"].get(name, session["sourceBaseline"].get(name))]
        if pending:
            raise BatchFixError("batch_fix_source_write_pending", paths=pending)
    if session["status"] not in {"active", "conflict", "aborting"}:
        raise BatchFixError("batch_fix_session_not_abortable", status=session["status"])
    repo = Path(session["repo"])
    snapshot = live_source_snapshot(session)
    baseline = session["sourceBaseline"]
    scope = [path for paths in session["taskPaths"].values() for path in paths]
    _assert_not_blocked_dirty(session, session["lastWrites"])
    outside = sorted(relative for relative in session["lastWrites"] if not _under_scope(relative, scope))
    if outside:
        raise BatchFixError("batch_fix_out_of_scope_source", paths=outside)
    conflicts = [relative for relative in set(snapshot) | set(baseline)
                 if _under_scope(relative, scope) and snapshot.get(relative) != baseline.get(relative)
                 and (relative not in session["lastWrites"] or snapshot.get(relative) != session["lastWrites"][relative])]
    if conflicts:
        raise BatchFixError("batch_fix_abort_source_conflict", paths=sorted(conflicts))
    session["status"] = "aborting"
    _save_session(base, session)
    for relative, last in session["lastWrites"].items():
        path = _path(repo, relative)
        if _sha(path) == baseline.get(relative):
            continue
        if _sha(path) != last:
            raise BatchFixError("batch_fix_abort_source_conflict", path=relative)
        if baseline.get(relative) is None:
            path.unlink()
        else:
            backup = _path(directory / "backup", relative)
            if _sha(backup) != baseline[relative]:
                raise BatchFixError("batch_fix_abort_backup_unavailable", path=relative)
            _atomic_write_bytes(path, backup.read_bytes())
            shutil.copymode(backup, path)
    return _complete_abort(base, session)


def related_batch_fixes(workspace: Path, paths: Collection[Path], *, feature: str | None = None,
                        cwd: Path | None = None, thread: str | None = None,
                        call_id: str | None = None, lexical_paths: Collection[Path] = ()) -> dict[Path, list[Path]]:
    """Find fixes for file targets, and the relevant checkout(s) for observation."""
    def lexical_within(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except (TypeError, ValueError):
            return False

    root = workspace / ".autobizdevops" / "features"
    bases: Iterable[Path] = [root / feature] if feature else []
    if root.is_dir() and (paths or lexical_paths or cwd or call_id):
        bases = root.iterdir()
    related = {}
    for base in bases:
        session = active_batch_fix(base, hydrate=False) if base.is_dir() else None
        if session is None:
            continue
        roots = [Path(repo["root"]) for repo in fix_repositories(session).values()]
        v2 = session.get("schemaVersion") == 2
        exclude = base.parents[1] if v2 else base
        targets = [path for path in paths if not path_within(path, exclude)
                   and any(path_within(path, repo) for repo in roots)]
        lexical_match = v2 and any(
            not lexical_within(path, exclude) and any(
                lexical_within(path, repo)
                or any(same_path(parent, repo) for parent in path.parents)
                for repo in roots
            ) for path in lexical_paths
        )
        if (targets or lexical_match or base.name == feature
                or (cwd is not None and any(path_within(cwd, repo) for repo in roots))
                or (call_id and call_id in session.get("pendingWriteCalls", {}))):
            related[base] = targets
    return related


def observe_fix_sources(
    base: Path, paths: list[Path], thread: str | None = None, *, call_id: str | None = None,
) -> bool:
    """Reconcile post-tool changes; a fix owns only writes its pre-hook recorded."""
    with FileLock(code_dialogue_ledger(base).with_suffix(".lock")):
        session = active_batch_fix(base)
        if not session:
            return False
        if session.get("schemaVersion") == 2:
            from hooks.feature_fix_transaction import observe_sources

            return observe_sources(session, paths, call_id)
        if session["status"] != "active":
            return True
        repo = Path(session["repo"])
        try:
            live, changed = check_source(session)
            pending = session.get("pendingWrites", [])
            calls = session.get("pendingWriteCalls", {})
            if call_id is not None:
                # Use the keys recorded at PreToolUse. Deleted or renamed files may
                # no longer resolve to the same on-disk spelling in PostToolUse.
                confirmed = set(pending).intersection(calls.get(call_id, ()))
            else:
                bound = {relative for entries in calls.values() for relative in entries}
                observed = {relative for p in paths
                            if (relative := relative_path(p, repo)) is not None}
                confirmed = set(pending).intersection(observed) - bound
            for relative in confirmed:
                session["lastWrites"][relative] = live.get(relative)
            if confirmed:
                session["pendingWrites"] = [relative for relative in pending if relative not in confirmed]
                if call_id is not None:
                    calls.pop(call_id)
                if not calls:
                    session.pop("pendingWriteCalls", None)
            unexplained = [name for name in changed if (name not in session["lastWrites"] or live.get(name) != session["lastWrites"][name])
                           and name not in session.get("pendingWrites", [])]
            if unexplained:
                raise BatchFixError("batch_fix_unattributed_source", paths=unexplained)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            session.update(status="conflict", conflict={"error": str(exc), **getattr(exc, "details", {})})
            _save_session(base, session)
            raise
        if confirmed:
            _save_session(base, session)
        return True


def check_fix_source_write(base: Path, target: Path, thread: str | None = None) -> bool:
    """Authorize a file-tool target if this Feature owns an active fix."""
    return check_fix_source_writes(base, [target])


def check_fix_source_writes(base: Path, targets: Collection[Path], thread: str | None = None,
                            *, call_id: str | None = None) -> bool:
    """Authorize one tool call and persist all of its fix targets together."""
    from hooks.frontend_route_write_guard import (
        is_frontend_code_path, validate_frontend_write,
    )
    from hooks.plan_write_ownership import is_test_asset_path

    if not batch_fix_root(base).is_dir():
        return False
    with FileLock(code_dialogue_ledger(base).with_suffix(".lock"), timeout=5):
        session = active_batch_fix(base)
        if not session:
            return False
        if session.get("schemaVersion") == 2:
            from hooks.feature_fix_transaction import authorize_sources

            return authorize_sources(session, list(targets), call_id)
        repo = Path(session["repo"])
        by_relative = {}
        for target in targets:
            relative = relative_path(target, repo)
            if relative is not None and not path_within(target, base):
                by_relative[relative] = target
        if not by_relative:
            return False
        if session["status"] != "active":
            raise BatchFixError("batch_fix_source_write_unowned")
        try:
            git = _identity(repo, timeout=15)
        except subprocess.TimeoutExpired as exc:
            raise BatchFixError("batch_fix_git_identity_timeout", checkout=session["checkout"]) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise BatchFixError("batch_fix_git_drift", checkout=session["checkout"]) from exc
        if git != session["git"]:
            raise BatchFixError("batch_fix_git_drift", checkout=session["checkout"])
        runs = [run for run in _active_runs(base) if run.get("fixId") == session["fixId"]
                and run.get("status") == "started" and not run.get("fixRecheckOnly") and run.get("executionMode") == "code"
                and strict_task_run_integrity_error(run) is None]
        if len(runs) != 1 or runs[0].get("taskId") not in session["taskIds"]:
            raise BatchFixError("batch_fix_active_task_run_required")
        task_id = runs[0]["taskId"]
        relatives = sorted(by_relative)
        assert_run_paths(session, task_id, relatives)
        _assert_not_blocked_dirty(session, relatives)
        pending = set(session.get("pendingWrites", []))
        calls = session.get("pendingWriteCalls", {})
        previous = calls.get(call_id) if call_id is not None else None
        overlap = pending.intersection(relatives)
        if previous != relatives and (previous is not None or overlap):
            raise BatchFixError("batch_fix_source_write_pending", paths=sorted(overlap or previous))
        for relative in relatives:
            target = by_relative[relative]
            if is_test_asset_path(relative):
                raise BatchFixError("code_stage_test_changes_forbidden")
            if is_frontend_code_path(target):
                token = batch_fix_binding.set(session)
                try:
                    if validate_frontend_write(base.parents[2], base.name, target_path=target,
                                               repair_scope=(session["batchId"], task_id)):
                        raise BatchFixError("batch_fix_frontend_route_blocked")
                finally:
                    batch_fix_binding.reset(token)
            backup_source(session, relative)
        session["pendingWrites"] = sorted(pending.union(relatives))
        if call_id is not None:
            session.setdefault("pendingWriteCalls", {})[call_id] = relatives
        _save_session(base, session)
        return True


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("locate", "list", "preview", "begin", "stage-docs", "verify", "review", "finish", "status", "resume", "abort"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--workspace")
        command.add_argument("--feature")
        if name == "locate":
            command.add_argument("--query", default="")
            command.add_argument("--file", action="append", default=[])
            command.add_argument("--ref", action="append", default=[])
            command.add_argument("--all-features", action="store_true")
        if name in {"preview", "begin"}:
            selection = command.add_mutually_exclusive_group(required=True)
            selection.add_argument("--batch-id")
            selection.add_argument("--target", action="append", default=[])
            selection.add_argument("--repo", action="append", default=[])
            command.add_argument("--task-id", action="append")
            if name == "begin":
                command.add_argument("--selection-digest")
        if name in {"stage-docs", "verify", "review", "finish", "status", "resume", "abort"}:
            command.add_argument("--fix-id", required=name != "status")
        if name == "stage-docs":
            command.add_argument("--tasks-file", type=Path, help="JSON object keyed by selected TASK id")
        if name == "verify":
            command.add_argument("--repo", required=True)
            command.add_argument("--subdir")
        if name == "finish":
            command.add_argument("--review-summary", required=True)
            command.add_argument("--review-status", choices=("passed", "failed"))
            command.add_argument("--review-digest")
            command.add_argument("--expected-lite-plan-sha256")
            command.add_argument("--dry-run", action="store_true")
        if name == "abort":
            command.add_argument("--keep-worktree", action="store_true", help="Abandon a conflicted fix and preserve source files")
    return parser


def parse_verify_args(tokens: list[str]) -> argparse.Namespace:
    """Parse the outer Fix binding and keep the verification argv opaque."""
    if not tokens or tokens[0] != "verify" or "--" not in tokens:
        raise BatchFixError("batch_fix_verify_argv_required")
    split = tokens.index("--")
    import io
    from contextlib import redirect_stderr

    try:
        with redirect_stderr(io.StringIO()):
            args = build_parser().parse_args(tokens[:split])
    except SystemExit as exc:
        raise BatchFixError("batch_fix_lite_verify_scope") from exc
    args.verify_argv = tokens[split + 1:]
    if not args.verify_argv:
        raise BatchFixError("batch_fix_verify_argv_required")
    return args


def _dispatch(args) -> dict:
    from hooks.code_dialogue_ownership import require_batch_fix_owner
    from hooks import feature_fix_transaction as transaction, feature_fix_lite

    workspace = resolve_workspace(args.workspace)
    if args.command == "locate":
        from hooks.feature_fix_match import locate

        return locate(workspace, args.feature, query=args.query, files=args.file, refs=args.ref,
                      all_features=args.all_features)
    feature = resolve_feature(args.feature)
    base = feature_dir(workspace, feature)
    if args.command in {"preview", "begin"} and not args.batch_id:
        if args.task_id:
            raise BatchFixError("batch_fix_task_out_of_scope", requiredAction="use_target")
        if args.command == "preview":
            session = transaction.select(workspace, feature, args.target, args.repo)
            return transaction.preview_view(session)
        return transaction.begin(workspace, feature, args.target, args.repo, args.selection_digest)
    if args.command == "list" and (record := feature_fix_lite.lite.lite_record(workspace, feature)):
        if record["checkpoint"] not in feature_fix_lite.CHECKPOINTS:
            raise BatchFixError("batch_fix_unsupported_checkpoint", checkpoint=record["checkpoint"])
        return feature_fix_lite.list_targets(base, record)
    if getattr(args, "fix_id", None):
        session = require_batch_fix_owner(base, args.fix_id)
        if session.get("schemaVersion") == 2:
            return transaction.dispatch(workspace, feature, args, session)
        if args.command == "verify":
            raise BatchFixError("batch_fix_unsupported_delivery")
        if args.command == "finish" and args.expected_lite_plan_sha256 is not None:
            raise BatchFixError("batch_fix_unexpected_lite_plan_approval")
        if args.command == "finish" and args.dry_run:
            return _legacy_dry_run(workspace, feature, session, args)
    if args.command == "list":
        checkpoint = _checkpoint(workspace, feature)
        bundle, ledger = _delivery(base)
        return {"checkpoint": checkpoint, "batches": [
            {"batchId": key, "taskIds": value["taskIds"], "title": value["title"]}
            for key, value in bundle.batches.items() if _delivered(bundle, ledger, key)]}
    if args.command == "preview":
        session = _select(workspace, feature, args.batch_id, args.task_id)
        session["artifacts"] = {name: _sha(_path(base, name)) for name in _artifact_paths(base)}
        paths = sorted({name for names in session["taskPaths"].values() for name in names})
        session["impact"] = _impact(load_plan_bundle(base), session, paths, base)
        return session_view(session)
    if args.command == "begin":
        return begin(workspace, feature, args.batch_id, args.task_id, os.environ.get("SESSION_ID"))
    if args.command == "status":
        if args.fix_id:
            return session_view(read_batch_fix(base, args.fix_id))
        return {"batchFix": batch_fix_status(base)}
    with FileLock(code_dialogue_ledger(base).with_suffix(".lock")):
        session = require_batch_fix_owner(base, args.fix_id)
        if args.command == "abort":
            return abort(session, keep_worktree=args.keep_worktree)
        if args.command == "finish" or (args.command == "resume" and (batch_fix_dir(base, args.fix_id) / "journal.json").is_file()):
            return finish(workspace, feature, session, getattr(args, "review_summary", None),
                          getattr(args, "review_status", None), getattr(args, "review_digest", None))
        if args.command == "resume" and session["status"] == "conflict":
            snapshot, changed_paths = check_source(session)
            unexplained = [name for name in changed_paths if name not in session["lastWrites"]
                           or snapshot.get(name) != session["lastWrites"][name]]
            if unexplained:
                raise BatchFixError("batch_fix_unattributed_source", paths=unexplained)
            session.update(status="active", pendingWrites=[])
            session.pop("pendingWriteCalls", None)
            session.pop("conflict", None)
            _save_session(base, session)
        if session["status"] != "active":
            raise BatchFixError("batch_fix_session_not_active", status=session["status"])
        live, changed = check_source(session)
        if args.command == "review":
            if _checkpoint(workspace, feature) != session["checkpoint"]:
                raise BatchFixError("batch_fix_checkpoint_changed")
            directory = batch_fix_dir(base, session["fixId"])
            staged = directory / "staged"
            assert_candidate(session, staged)
            review = _review_inputs(session, staged, live, changed)
            return {**session_view(session), "reviewDigest": review["reviewDigest"], "impact": review["impact"],
                    "runIds": {task: item["run"]["runId"] for task, item in review["runs"].items()},
                    "candidateDir": str(staged), "backupDir": str(directory / "backup")}
        if args.command == "stage-docs":
            stage_docs(workspace, feature, session, _read(args.tasks_file) if args.tasks_file else {})
        return session_view(session)


def _legacy_dry_run(workspace: Path, feature: str, session: dict, args) -> dict:
    if session["status"] != "active" or _checkpoint(workspace, feature) != session["checkpoint"]:
        raise BatchFixError("batch_fix_session_not_finishable")
    staged = batch_fix_dir(Path(session["featureDir"]), session["fixId"]) / "staged"
    assert_candidate(session, staged)
    live, changed = check_source(session)
    result = _review_inputs(session, staged, live, changed)
    if args.review_status != "passed" or not args.review_digest or not args.review_summary.strip():
        raise BatchFixError("batch_fix_review_required")
    if args.review_digest != result["reviewDigest"]:
        raise BatchFixError("batch_fix_review_stale")
    return {**session_view(session), "dryRun": True, "reviewDigest": result["reviewDigest"]}


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        args = (parse_verify_args(raw) if raw[:1] == ["verify"] and any(arg not in {"-h", "--help"} for arg in raw[1:])
                else build_parser().parse_args(raw))
        if args.command == "verify" and not hasattr(args, "verify_argv"):
            raise BatchFixError("batch_fix_verify_argv_required")
        result = _dispatch(args)
        result = {"ok": result.get("exitCode", 0) == 0, **result}
        if args.command in {"finish", "resume", "abort"} and result.get("status") in {"completed", "aborted"}:
            from hooks.review_events import update_guide
            update_guide(args.workspace, args.feature)
    except (OSError, ValueError, KeyError, WriterError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": str(exc), **getattr(exc, "details", {})}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
