"""Durable Code Batch ownership and TASK run provenance."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

try:
    from hooks.path_utils import same_path
except ImportError:  # Direct module execution compatibility.
    from path_utils import same_path


def code_dialogue_ledger(feature_dir: Path) -> Path:
    return feature_dir / ".task-runs" / "code-dialogues.json"


def read_code_dialogues(feature_dir: Path) -> dict:
    path = code_dialogue_ledger(feature_dir)
    if not path.is_file():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("invalid_code_dialogue_ledger")
    return state


def code_dialogue_threads(entry: dict) -> tuple[str, ...]:
    previous = entry.get("previousThreadIds", [])
    if not isinstance(previous, list):
        raise ValueError("invalid_code_dialogue_ownership")
    threads = (*previous, entry.get("threadId"))
    if any(not isinstance(thread, str) or not thread for thread in threads):
        raise ValueError("invalid_code_dialogue_ownership")
    return threads


def code_dialogue_run_matches(run: dict, session_id: str, batch_id: str, threads: tuple[str, ...]) -> bool:
    return (run.get("codeSessionRunId") == session_id and run.get("batchId") == batch_id
            and run.get("codeSessionThreadId") in threads)


# A repair has its own execution context. The delivered dialogue is immutable.
batch_fix_binding: ContextVar[dict[str, Any] | None] = ContextVar("batch_fix_binding", default=None)
FIX_ID = re.compile(r"fix-[a-f0-9]{32}")
FIX_BLOCKING_STATES = {"active", "publishing", "conflict", "aborting"}
BASELINE_VERSION = 1
BASELINE_PATH_LISTS = (
    "baselineDirtyPaths", "baselineUntrackedPaths", "baselineFlaggedPaths", "baselineFilteredPaths",
)
BASELINE_METADATA = (*BASELINE_PATH_LISTS, "baselineIndexStats", "baselineRecentStats")
SOURCE_SHA256 = re.compile(r"[0-9a-f]{64}")


def batch_fix_root(feature_dir: Path) -> Path:
    return feature_dir / ".runtime" / "batch-fixes"


def batch_fix_dir(feature_dir: Path, fix_id: str) -> Path:
    if not FIX_ID.fullmatch(fix_id):
        raise ValueError("batch_fix_invalid_id")
    return batch_fix_root(feature_dir) / fix_id


def _read_batch_fix_session(feature_dir: Path, fix_id: str) -> dict:
    path = batch_fix_dir(feature_dir, fix_id) / "session.json"
    if not path.is_file():
        raise ValueError("batch_fix_not_found")
    session = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(session, dict) or session.get("fixId") != fix_id or session.get("feature") != feature_dir.name:
        raise ValueError("batch_fix_invalid_session")
    if session.get("schemaVersion") == 2:
        if (not same_path(session.get("featureDir", ""), feature_dir) or path.resolve() != path
                or not all(isinstance(session.get(key), dict) for key in ("repos", "batches", "tasks"))):
            raise ValueError("batch_fix_invalid_session")
        if session.get("status") == "active" and (path.parent / "journal.json").is_file():
            session["status"] = "publishing"
    return session


def _hydrate_batch_fix(feature_dir: Path, session: dict) -> dict:
    if session.get("schemaVersion") == 2:
        path = batch_fix_dir(feature_dir, session["fixId"]) / "baseline.json"
        try:
            content = path.read_bytes()
            sidecar = json.loads(content)
            if (hashlib.sha256(content).hexdigest() != session["baselineSha256"]
                    or sidecar["schemaVersion"] != 2 or sidecar["fixId"] != session["fixId"]
                    or set(sidecar["repos"]) != set(session["repos"])
                    or any(entry["git"] != session["repos"][key]["git"]
                           for key, entry in sidecar["repos"].items())):
                raise ValueError("batch_fix_invalid_baseline")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError("batch_fix_invalid_baseline") from exc
        return {**session, "_baseline": sidecar["repos"]}
    if "baselineVersion" not in session:
        return session
    path = batch_fix_dir(feature_dir, session["fixId"]) / "baseline.json"
    try:
        sidecar = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("batch_fix_invalid_baseline") from exc
    if (not isinstance(sidecar, dict) or session["baselineVersion"] != BASELINE_VERSION
            or sidecar.get("version") != BASELINE_VERSION or sidecar.get("fixId") != session["fixId"]):
        raise ValueError("batch_fix_invalid_baseline")
    files = sidecar.get("sourceBaseline")
    synthetic = sidecar.get("syntheticBaseline")
    adopted = session.get("syntheticBaselinePaths", [])
    if (not isinstance(files, dict) or not isinstance(synthetic, dict)
            or any(value is not None and (not isinstance(value, str) or SOURCE_SHA256.fullmatch(value) is None)
                   for value in files.values())
            or any(value is not None or name in files for name, value in synthetic.items())
            or not isinstance(adopted, list)
            or any(not isinstance(name, str) or name not in synthetic for name in adopted)):
        raise ValueError("batch_fix_invalid_baseline")
    # The sidecar can be ahead of session.json if stage-docs was interrupted.
    files.update(dict.fromkeys(adopted))
    session["sourceBaseline"] = files
    for key in BASELINE_METADATA:
        if key in sidecar:
            session[key] = sidecar[key]
    stats = session.get("baselineIndexStats")
    recent = session.get("baselineRecentStats")
    if any(key in sidecar for key in BASELINE_METADATA):
        if (not isinstance(stats, dict) or any(not isinstance(value, str) for value in stats.values())
                or not isinstance(recent, dict) or not recent.keys() <= stats.keys()
                or any(value is not None and not isinstance(value, str) for value in recent.values())
                or any(not isinstance(sidecar.get(key), list) or
                       any(not isinstance(name, str) for name in sidecar[key]) for key in BASELINE_PATH_LISTS)):
            raise ValueError("batch_fix_invalid_baseline")
        if (stats.keys() | set(session["baselineUntrackedPaths"]) != files.keys() - set(adopted)
                or any(name not in stats for key in BASELINE_PATH_LISTS if key != "baselineUntrackedPaths"
                       for name in session[key])):
            raise ValueError("batch_fix_invalid_baseline")
    return session


def read_batch_fix(feature_dir: Path, fix_id: str) -> dict:
    return _hydrate_batch_fix(feature_dir, _read_batch_fix_session(feature_dir, fix_id))


def active_batch_fix(feature_dir: Path, *, hydrate: bool = True) -> dict | None:
    sessions = [
        session for session in _batch_fix_sessions(feature_dir) if session.get("status") in FIX_BLOCKING_STATES
    ]
    if len(sessions) > 1:
        raise ValueError("batch_fix_multiple_active_sessions")
    if not sessions:
        return None
    return _hydrate_batch_fix(feature_dir, sessions[0]) if hydrate else sessions[0]


def _batch_fix_sessions(feature_dir: Path) -> Iterator[dict]:
    for path in batch_fix_root(feature_dir).glob("fix-*/session.json"):
        yield _read_batch_fix_session(feature_dir, path.parent.name)


def fix_repositories(session: dict) -> dict:
    if session.get("schemaVersion") == 2:
        return session["repos"]
    return {"legacy": {"root": session["repo"], "git": session["git"]}}


def fix_task_ids(session: dict) -> list[str]:
    return list(session["tasks"]) if session.get("schemaVersion") == 2 else session["taskIds"]


def fix_task_binding(session: dict, task_id: str) -> dict:
    if task_id not in fix_task_ids(session):
        raise ValueError("batch_fix_task_out_of_scope")
    if session.get("schemaVersion") != 2:
        return session
    task = session["tasks"][task_id]
    repo = session["repos"][task["repoId"]]
    batch = session["batches"][task["batchId"]]
    baseline = session.get("_baseline", {}).get(task["repoId"], {})
    return {
        **batch, "batchId": task["batchId"], "repo": repo["root"], "git": repo["git"],
        "repoId": task["repoId"], "taskIds": [task_id],
        "taskPaths": {task_id: task["taskPaths"]}, "taskOwnedPaths": {task_id: task["taskOwnedPaths"]},
        "priorEvidenceIds": {task_id: task["priorEvidenceId"]},
        "compileReferences": {task_id: task["compileReference"]} if task["compileReference"] else {},
        "blockedDirtyPaths": repo["blockedDirtyPaths"],
        "sourceBaseline": {path: value["sha256"] if value else None
                           for path, value in baseline.get("sourceBaseline", {}).items()},
    }


def fix_receipt_batch(receipt: dict, batch_id: str) -> dict:
    if receipt.get("schemaVersion") == 2:
        return receipt["batches"][batch_id]
    if receipt["batchId"] != batch_id:
        raise ValueError("batch_fix_receipt_batch_mismatch")
    return receipt


def fix_status_view(session: dict) -> dict:
    if session.get("schemaVersion") != 2:
        keys = ("fixId", "batchId", "status", "impact") if session["status"] == "completed" else (
            "fixId", "batchId", "status")
        return {key: session[key] for key in keys}
    batch_ids = list(session["batches"])
    return {
        **{key: session[key] for key in ("schemaVersion", "fixId", "feature", "workflowTemplate", "status")},
        "batchId": batch_ids[0] if len(batch_ids) == 1 else None,
        "batchIds": batch_ids, "taskIds": fix_task_ids(session), "repoIds": list(session["repos"]),
        **({"impact": session["impact"]} if session["status"] == "completed" else {}),
        **({"conflict": session["conflict"]} if "conflict" in session else {}),
    }


def batch_fix_status(feature_dir: Path) -> dict | None:
    active = active_batch_fix(feature_dir, hydrate=False)
    if active:
        return fix_status_view(active)
    completed = [session for session in _batch_fix_sessions(feature_dir) if session.get("status") == "completed"]
    return fix_status_view(max(completed, key=lambda item: item["completedAt"])) if completed else None


def require_batch_fix_owner(
    feature_dir: Path, fix_id: str, thread: str | None = None, task_id: str | None = None,
) -> dict:
    """Validate a fix and optional task; thread is accepted for caller compatibility."""
    session = read_batch_fix(feature_dir, fix_id)
    if task_id is not None and task_id not in fix_task_ids(session):
        raise ValueError("batch_fix_task_out_of_scope")
    return session


def batch_fix_artifacts(feature_dir: Path) -> Path:
    session = batch_fix_binding.get()
    if session and same_path(session.get("featureDir", ""), feature_dir):
        return batch_fix_dir(feature_dir, session["fixId"]) / "staged"
    return feature_dir
