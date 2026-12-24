"""Delivered Lite scope, provenance, verification and handoff for Feature Fix."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from hooks import batch_fix as fix, lite_delivery as lite
from hooks.code_dialogue_ownership import batch_fix_dir
from hooks.path_utils import same_path

CHECKPOINTS = {"lite_code_done", "cicd_in_progress", "cicd_done"}
GIT_KEYS = ("head", "headRef", "index")


def summary_paths(base: Path) -> dict[str, list[str]]:
    """Read the path rows emitted by Lite summarize, without trusting ownership."""
    paths: dict[str, list[str]] = {}
    summary = fix._path(base, lite.SUMMARY)
    if not summary.is_file():
        return paths
    repo_id = None
    for line in summary.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            repo_id = line[3:] if re.fullmatch(r"R\d{2,}", line[3:]) else None
        if repo_id and line.startswith("- 改动 `") and line.endswith("`"):
            relative = lite._relative_path(line[len("- 改动 `"):-1]).as_posix()
            paths.setdefault(repo_id, []).append(relative)
    return paths


def _runtime(base: Path, record: dict) -> tuple[dict, dict]:
    runtime = lite.read_runtime(base)
    lite._require_approval(base, runtime, record)
    if lite._file_digest(base / lite.SUMMARY) != runtime.get("summarySha256"):
        raise lite.LiteError("Lite 交付摘要已变化")
    return runtime, lite._selected(runtime)


def _latest(base: Path, runtime: dict, record: dict) -> dict | None:
    history = runtime.get("fixHistory", [])
    if not history:
        return None
    if (not isinstance(history, list) or any(not isinstance(item, dict) for item in history)
            or len({item.get("fixId") for item in history}) != len(history)):
        raise lite.LiteError("Lite Fix 历史无效")
    previous = None
    for item in history:
        receipt = fix._read(batch_fix_dir(base, item["fixId"]) / "receipt.json")
        if (receipt.get("schemaVersion") != 2 or receipt.get("feature") != base.name
                or receipt.get("fixId") != item["fixId"] or receipt.get("workflowTemplate") != "lite-v1"
                or receipt.get("reviewStatus") != "passed" or item != receipt.get("lite")
                or item.get("prevFixId") != (previous["fixId"] if previous else None)
                or (previous and (item["previousSummarySha256"] != previous["summarySha256"]
                                  or item["beforeLitePlanSha256"] != previous["litePlanSha256"]))):
            raise lite.LiteError("Lite Fix 回执无效")
        previous = item
    if (previous["litePlanSha256"] != record.get("litePlanSha256")
            or previous["summarySha256"] != runtime.get("summarySha256")):
        raise lite.LiteError("Lite Fix 摘要或规格已变化")
    return previous


def _selection(runtime: dict, selectors: list[str]) -> dict[str, list[str]]:
    chosen = {}
    repositories = lite._selected(runtime)
    for selector in selectors:
        repo_id, separator, component = selector.partition(":")
        if repo_id not in repositories:
            raise fix.BatchFixError("batch_fix_repo_out_of_scope", repoId=repo_id)
        modes = lite._component_modes(repositories[repo_id])
        available = {path for path, mode in modes.items() if mode == "edit"}
        requested = {lite._relative_path(component).as_posix()} if separator else available
        if not requested or not requested <= available:
            raise fix.BatchFixError("batch_fix_component_read_only", repoId=repo_id, component=component)
        chosen.setdefault(repo_id, set()).update(requested)
    return {key: sorted(paths) for key, paths in chosen.items()}


def _same_git(left: dict, right: dict) -> bool:
    return all(left[key] == right[key] for key in GIT_KEYS)


def _forward(root: Path, before: dict, now: dict) -> bool:
    if before["headRef"] != now["headRef"] or before["head"] == now["head"]:
        return False
    try:
        lite._git(root, "merge-base", "--is-ancestor", before["head"], now["head"])
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _original_paths(base: Path, runtime: dict, repo_id: str, repo: dict, summary: dict) -> set[str]:
    changes = lite._changes(base, runtime, repo_id, repo)
    receipts = [item for item in runtime.get("receipts", {}).values()
                if item["repoId"] == repo_id and item["changeSha256"] == lite._digest(changes)]
    covered = {item.get("scopePath") for item in receipts if item["exitCode"] == 0}
    if (not receipts or any(item["exitCode"] != 0 for item in receipts)
            or (runtime["version"] == 2 and not set(repo["scope"]) <= covered)
            or set(changes) != set(summary.get(repo_id, ()))):
        raise fix.BatchFixError("batch_fix_lite_delivery_drift", repoId=repo_id)
    return set(changes)


def _outstanding(base: Path, runtime: dict, repo_id: str, repo: dict, now: dict,
                 latest: dict | None, summary: dict, edit_components: list[str]) -> tuple[str, list[str]]:
    original = runtime["baselines"].get(repo_id)
    if original is None:
        raise fix.BatchFixError("batch_fix_lite_baseline_missing", repoId=repo_id)
    root = Path(repo["repoRoot"])
    if latest:
        previous = latest["repos"][repo_id]
        anchor = previous["snapshot"]
    else:
        previous = None
        anchor = original
    if _same_git(anchor, now):
        if previous:
            preserved = previous["outstandingPaths"]
            if now["dirty"] != anchor["dirty"]:
                raise fix.BatchFixError("batch_fix_lite_delivery_drift", repoId=repo_id)
            return previous["baselineKind"], preserved
        return "delivery", sorted(_original_paths(base, runtime, repo_id, repo, summary))
    if not _forward(root, anchor, now):
        raise fix.BatchFixError("batch_fix_git_drift", repoId=repo_id, checkout=str(root))

    # Latest Fix revisions can prove still-uncommitted paths. Original receipts
    # seal the whole change set, so summary names alone cannot prove partial dirt.
    previous_paths = set(previous["outstandingPaths"]) if previous else set()
    verified = {path for path in previous_paths
                if path in now["dirty"] and now["dirty"][path] == anchor["dirty"].get(path)}
    staged = fix.staged_source_paths(root)
    dirty_targets = {path for path in now["dirty"] if _within(root, path, edit_components)}
    blocked = (dirty_targets - verified) | {path for path in staged if _within(root, path, edit_components)}
    if blocked:
        raise fix.BatchFixError("batch_fix_unattributed_dirty_target", repoId=repo_id, paths=sorted(blocked))
    return "committed", sorted(verified - staged)


def _within(root: Path, relative: str, components: list[str]) -> bool:
    path = lite._relative_path(relative)
    return any(lite._under_component(root, path, Path(component)) for component in components)


def list_targets(base: Path, record: dict) -> dict:
    runtime, repositories = _runtime(base, record)
    return {"checkpoint": record["checkpoint"], "workflowTemplate": "lite-v1", "repos": [
        {"repoId": key, "root": repo["repoRoot"], "components": lite._component_modes(repo)}
        for key, repo in repositories.items()
    ]}


def select(base: Path, record: dict, selectors: list[str]) -> tuple[dict, dict]:
    if record["checkpoint"] not in CHECKPOINTS:
        raise fix.BatchFixError("batch_fix_unsupported_checkpoint", checkpoint=record["checkpoint"])
    runtime, repositories = _runtime(base, record)
    latest = _latest(base, runtime, record)
    chosen = _selection(runtime, selectors)
    delivered = summary_paths(base)
    result = {}
    for key, repo in repositories.items():
        root = lite._bound_root(repo)
        modes = lite._bound_components(repo, root)
        now = lite._snapshot(root, base, version=runtime["version"])
        edit = chosen.get(key, [])
        kind, outstanding = _outstanding(base, runtime, key, repo, now, latest, delivered, edit)
        current_staged = fix.staged_source_paths(root)
        blocked = sorted(path for path in (set(now["dirty"]) - set(outstanding)) | current_staged)
        conflicts = [path for path in blocked if _within(root, path, edit)]
        if kind == "committed" and conflicts:
            raise fix.BatchFixError("batch_fix_unattributed_dirty_target", repoId=key, paths=conflicts)
        result[key] = {
            "root": str(root), "git": {"head": now["head"], "branch": now["headRef"], "index": now["index"]},
            "workspaceRefs": [], "editComponents": edit, "verifyComponents": sorted(modes),
            "sourceAttribution": {path: {"kind": "lite_delivery", "digest": now["dirty"].get(path)} for path in outstanding},
            "blockedDirtyPaths": blocked, "baselineKind": kind, "outstandingPaths": outstanding,
            "liteSnapshot": now,
        }
    approved = record["litePlanSha256"]
    return result, {"originalLitePlanSha256": approved, "litePlanSha256": approved,
                    "liteSpecChanged": False, "priorFixId": latest["fixId"] if latest else None}


def assert_write_path(session: dict, repo_id: str, path: str) -> None:
    repo = session["repos"][repo_id]
    root = Path(repo["root"])
    target = lite._relative_path(path)
    if not _within(root, path, repo["editComponents"]):
        raise fix.BatchFixError("batch_fix_component_read_only", repoId=repo_id, path=path)
    lite._safe_path(root, target)
    lite._check_git_boundary(root, target, lite._gitlinks(root))
    if lite._preexisting_dirty(root, target, dict.fromkeys(repo["blockedDirtyPaths"])):
        raise fix.BatchFixError("batch_fix_unattributed_dirty_target", repoId=repo_id, paths=[path])


def verify_target(session: dict, repo_id: str, subdir: str | None, argv: list[str]) -> tuple[Path, str, Path]:
    if session["workflowTemplate"] != "lite-v1" or session["status"] != "active" or repo_id not in session["repos"]:
        raise fix.BatchFixError("batch_fix_lite_verify_scope", repoId=repo_id)
    base = Path(session["featureDir"])
    runtime = lite.read_runtime(base)
    root, component, cwd = lite.verification_target(runtime, repo_id, subdir, argv)
    repo = session["repos"][repo_id]
    if not same_path(root, repo["root"]) or component not in repo["verifyComponents"]:
        raise fix.BatchFixError("batch_fix_lite_verify_scope", repoId=repo_id)
    return root, component, cwd


def verify(session: dict, repo_id: str, subdir: str | None, argv: list[str]) -> dict:
    from hooks import feature_fix_transaction as transaction

    root, component, cwd = verify_target(session, repo_id, subdir, argv)
    transaction.assert_candidate(session)
    before, _ = transaction.checked_source(session)
    plan = session["lite"]["litePlanSha256"]
    canonical = cwd.relative_to(root).as_posix()
    key = lite._digest([repo_id, canonical, argv])
    receipt = {"repoId": repo_id, "scopePath": component, "subdir": canonical, "argv": argv,
               "fixId": session["fixId"], "litePlanSha256": plan,
               "sourceDigest": transaction.digest(before[repo_id]), "exitCode": 1, "inProgress": True}
    receipts = session["verificationReceipts"]
    receipts[key] = receipt
    transaction.save_session(session)
    code, output = lite.run_verification(cwd, argv)
    try:
        after, _ = transaction.checked_source(session)
        if before != after:
            raise fix.BatchFixError("batch_fix_verify_source_changed")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        for item in receipts.values():
            item["exitCode"] = 1
        session.update(status="conflict", conflict={"error": str(exc), **getattr(exc, "details", {})})
        receipt.pop("inProgress")
        transaction.save_session(session)
        raise
    receipt.update(exitCode=code)
    receipt.pop("inProgress")
    fix._atomic_write_bytes(transaction.directory(session) / "staged" / "verification" / (key + ".json"),
                            fix._json_bytes(receipt))
    transaction.save_session(session)
    return {**receipt, "output": output}


def reviewed_receipts(session: dict, source: dict) -> dict:
    staged = batch_fix_dir(Path(session["featureDir"]), session["fixId"]) / "staged" / "verification"
    for key, item in session["verificationReceipts"].items():
        path = fix._path(staged, key + ".json")
        if not item.get("inProgress") and fix._sha(path) != fix._hash(fix._json_bytes(item)):
            raise fix.BatchFixError("batch_fix_lite_verification_drift", repoId=item["repoId"])
    results = {}
    for repo_id, repo in session["repos"].items():
        current = [item for item in session["verificationReceipts"].values()
                   if item["repoId"] == repo_id and item["fixId"] == session["fixId"]
                   and item["litePlanSha256"] == session["lite"]["litePlanSha256"]
                   and item["sourceDigest"] == source[repo_id]
                   and item["scopePath"] in repo["verifyComponents"]]
        passed = {item["scopePath"] for item in current if item["exitCode"] == 0 and not item.get("inProgress")}
        missing = set(repo["verifyComponents"]) - passed
        if missing or any(item["exitCode"] != 0 or item.get("inProgress") for item in current):
            raise fix.BatchFixError("batch_fix_lite_verification_required", repoId=repo_id, components=sorted(missing))
        results[repo_id] = current
    return results


def publication(session: dict, review: dict, summary: str) -> tuple[bytes, dict, dict]:
    base = Path(session["featureDir"])
    runtime = lite.read_runtime(base)
    old_summary = runtime["summarySha256"]
    rows = ["# 轻量交付摘要", "", "## 验收与自审", "", summary, "", f"修复 {session['fixId']}", ""]
    repos = {}
    selected = lite._selected(runtime)
    for repo_id, repo in session["repos"].items():
        changed = review["changedPaths"][repo_id]
        snapshot = lite._snapshot(Path(repo["root"]), base, version=runtime["version"])
        outstanding = sorted((set(repo["outstandingPaths"]) | set(changed)) & snapshot["dirty"].keys())
        receipts = review["verification"][repo_id]
        rows.extend(lite.summary_repo_lines(repo_id, selected[repo_id], runtime["version"]))
        rows.extend(f"- 改动 `{name}`" for name in outstanding)
        rows.extend(f"- 修复改动 `{name}`" for name in changed)
        rows.extend(f"- 验证通过 `{json.dumps(item['argv'], ensure_ascii=True)}` （目录 `{item['subdir']}`）"
                    for item in receipts)
        rows.append("")
        repos[repo_id] = {"baselineKind": repo["baselineKind"], "snapshot": snapshot,
                         "outstandingPaths": outstanding, "changedPaths": changed, "verificationReceipts": receipts}
    content = ("\n".join(rows) + "\n").encode("utf-8", errors="backslashreplace")
    revision = {
        "fixId": session["fixId"], "prevFixId": session["lite"]["priorFixId"],
        "beforeLitePlanSha256": session["lite"]["originalLitePlanSha256"],
        "litePlanSha256": session["lite"]["litePlanSha256"], "previousSummarySha256": old_summary,
        "summarySha256": fix._hash(content), "repos": repos,
    }
    runtime.setdefault("fixHistory", []).append(revision)
    runtime["summarySha256"] = revision["summarySha256"]
    return content, runtime, revision


def validate_revised_delivery(base: Path, runtime: dict, record: dict) -> None:
    revision = _latest(base, runtime, record)
    if not revision or set(revision["repos"]) != lite._selected(runtime).keys():
        raise lite.LiteError("Lite Fix 交付记录无效")
    for repo_id, repo in lite._selected(runtime).items():
        entry = revision["repos"][repo_id]
        current = lite._snapshot(lite._bound_root(repo), base, version=runtime["version"])
        if current != entry["snapshot"]:
            raise lite.LiteError(f"Lite Fix 交付状态已变化: {repo_id}")
