"""Read-only search of active Feature contracts and delivered source ownership."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from board_core.state_store import load_state_json_records_result
from board_core.workflow_compiler import workflow_template_uses_main_chain
from hooks import batch_fix as fix
from hooks.code_dialogue_ownership import read_code_dialogues
from hooks.evidence_store import read_records, stream_path
from hooks.json_writer_common import resolve_feature
from hooks.plan_json import load_plan_bundle
from hooks.repository_snapshot import resolve_git_root

REF = re.compile(r"\b(?:REQ|SCN|API|DATA|DEC|D|B|T|R)-?\d+\b", re.I)
DESIGN_ROW = re.compile(r"^\|[ \t]*((?:API|DATA|D)-\d+)[ \t]*\|([^\n]+)", re.M)
CAPABILITY = re.compile(r"^[ \t]*[-*][ \t]+`?([a-z0-9]+(?:-[a-z0-9]+)*)`?[ \t]*[:：]", re.M)
HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.M)
WORDS = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+", re.I)
TASK_REFS = ("specRefs", "designRefs", "apiIds", "dataIds", "decisionIds")


def _terms(text: str) -> set[str]:
    terms = set(WORDS.findall(text.casefold()))
    for word in list(terms):
        if ord(word[0]) >= 0x3400:
            terms.update(word[index:index + 2] for index in range(len(word) - 1))
    return terms


def _documents(base: Path) -> list[dict]:
    names = {"PRD.md", "proposal.md", "design.md", "PLAN.md", "LITE_SPEC.md", "DELIVERY_SUMMARY.md"}
    names.update(path.relative_to(base).as_posix() for path in (base / "specs").rglob("*.md"))
    result = []
    for name in sorted(names):
        path = fix._path(base, name)
        if not path.is_file():
            continue
        content = path.read_text(encoding="utf-8")
        headings = list(HEADING.finditer(content))
        spans = [(0, "")] + [(match.start(), match[1]) for match in headings]
        for index, (start, title) in enumerate(spans):
            end = spans[index + 1][0] if index + 1 < len(spans) else len(content)
            body = content[start:end]
            if body.strip():
                result.append({"kind": "document", "path": name, "anchor": title,
                               "line": content.count("\n", 0, start) + 1,
                               "refs": sorted(set(REF.findall(body.upper()))), "_text": name + " " + body})
        if name == "proposal.md":
            for entry in CAPABILITY.finditer(content):
                result.append({"kind": "document", "path": name, "anchor": entry[1],
                               "capability": entry[1], "line": content.count("\n", 0, entry.start()) + 1,
                               "refs": [], "_text": entry[1]})
        elif name == "design.md":
            for entry in DESIGN_ROW.finditer(content):
                result.append({"kind": "document", "path": name, "anchor": entry[1],
                               "line": content.count("\n", 0, entry.start()) + 1,
                               "refs": [entry[1]], "_text": entry.group()})
    return result


def _standard(base: Path, record: dict) -> tuple[list[dict], dict, list[str]]:
    bundle = load_plan_bundle(base)
    ledger = read_code_dialogues(base)
    records = {row["evidenceId"]: row for row in read_records(stream_path(base))}
    rows, diagnostics = [], []
    parallel = any(batch.get("mergeCommitSha") for batch in bundle.batches.values())
    supported = (
        workflow_template_uses_main_chain(record.get("workflowTemplate", "standard"))
        and record["checkpoint"] in fix.CHECKPOINTS
    )
    delivery_error = None
    if parallel:
        delivery_error = "batch_fix_unsupported_delivery:parallel_worktree"
    elif supported:
        try:
            fix._delivery(base)
        except ValueError as exc:
            delivery_error = str(exc)
    for batch_id, batch in bundle.batches.items():
        entry = ledger.get("batches", {}).get(batch_id, {})
        ref = batch.get("workspaceRef") or next(
            (item.get("workspaceRef") for item in bundle.root["batches"] if item["id"] == batch_id), None)
        checkout = bundle.root.get("codeWorkspaces", {}).get(ref)
        repo = None
        if checkout:
            try:
                repo = str(resolve_git_root(Path(checkout)))
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                diagnostics.append(str(exc))
        delivered = bool(ledger.get("id") and fix._delivered(bundle, ledger, batch_id))
        for task in batch["tasks"]:
            task_id = task["id"]
            evidence_id = entry.get("implementationEvidenceIds", {}).get(task_id) or task.get("latestImplementationEvidenceId")
            evidence = records.get(evidence_id, {})
            reason = delivery_error
            if not reason and not supported:
                reason = "batch_fix_unsupported_checkpoint"
            if not reason and not delivered:
                reason = "batch_fix_batch_not_delivered"
            if not reason and (not repo or task.get("executionMode", "code") != "code"):
                reason = "batch_fix_task_read_only" if repo else "batch_fix_repository_unavailable"
            history = [evidence]
            if delivered and not reason:
                try:
                    history = [item for item, _ in fix.evidence_chain(base, task_id, evidence_id, ledger, batch_id, records=records)]
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    reason = str(exc)
            refs = sorted({value for field in TASK_REFS for value in task.get(field, [])})
            declaration = []
            for value in task.get("scope", {}).get("paths", []):
                relative = value.partition(":")[2] if ":" in value else value
                prefix = Path(checkout).relative_to(repo).as_posix() if checkout and repo and Path(checkout).is_relative_to(repo) else "."
                declaration.append(relative if prefix == "." else f"{prefix}/{relative}")
            rows.append({
                "kind": "task", "batchId": batch_id, "taskId": task_id, "title": task.get("title"),
                "planPaths": ["PLAN.md", "plan.json", f"plans/{batch_id}/plan.json"],
                "batchTitle": batch.get("title"), "goal": task.get("goal"), "workspaceRef": ref, "checkout": checkout,
                "repo": repo, "acceptanceCriteria": task.get("acceptanceCriteria", []), "refs": refs,
                "expectedFiles": task.get("expectedFiles", []), "scope": declaration,
                "changedFiles": sorted({p for item in history for p in item.get("changedFiles", [])}),
                "supportingFiles": sorted({p for item in history for p in item.get("supportingFiles", [])}),
                "evidenceIds": [item["evidenceId"] for item in history if item.get("evidenceId")],
                "deps": task.get("deps", []), "eligible": reason is None, "reason": reason,
                "_text": " ".join(str(value or "") for value in
                                  (batch.get("title"), task.get("title"), task.get("goal"), task.get("acceptanceCriteria"))),
            })
    return rows, {row["id"]: row.get("deps", []) for row in bundle.root["batches"]}, diagnostics


def _lite(base: Path, record: dict) -> list[dict]:
    from hooks import lite_delivery as lite
    from hooks.feature_fix_lite import CHECKPOINTS, summary_paths

    runtime = lite.read_runtime(base)
    delivered = summary_paths(base)
    rows = []
    scope = lite._selected(runtime) if runtime.get("scope") else {}
    paths = (fix._path(base, name) for name in (lite.SPEC, lite.SUMMARY))
    summary = "\n".join(path.read_text(encoding="utf-8") for path in paths if path.is_file())
    for repo_id, repo in scope.items():
        for component, mode in lite._component_modes(repo).items():
            rows.append({
                "kind": "component", "repoId": repo_id, "repo": repo["repoRoot"], "component": component,
                "mode": mode, "refs": [repo_id], "scope": [component],
                "changedFiles": [path for path in delivered.get(repo_id, [])
                                 if component == "." or fix._under_scope(path, [component])],
                "eligible": record["checkpoint"] in CHECKPOINTS and mode == "edit",
                "reason": "batch_fix_unsupported_checkpoint" if record["checkpoint"] not in CHECKPOINTS
                else "batch_fix_verify_only" if mode != "edit" else None, "_text": summary,
            })
    return rows


def _score(row: dict, terms: set[str], files: list[str], refs: set[str]) -> tuple[int, list[dict]]:
    matches = []
    aliases = {str(row.get(field) or "") for field in ("repo", "repoId", "workspaceRef")}
    aliases.update(Path(alias).name for alias in list(aliases) if alias)
    row_refs = {str(value).upper() for value in row.get("refs", [])}
    row_refs.update(value.rsplit("#", 1)[-1] for value in list(row_refs))
    row_refs.update(str(row.get(key, "")).upper() for key in ("taskId", "batchId"))
    for value in sorted(refs & row_refs):
        matches.append({"kind": "ref", "value": value, "score": 100})
    for query in files:
        qualifier, sep, name = query.partition(":")
        if not sep or query.startswith(("/", "\\")) or (len(qualifier) == 1 and name.startswith(("/", "\\"))):
            qualifier, name = "", query
        repo = row.get("repo")
        name = name.replace("\\", "/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:/", name):
            root = repo.replace("\\", "/").rstrip("/") + "/" if repo else ""
            if not root or not name.startswith(root):
                continue
            qualifier, name = qualifier or repo, name[len(root):]
        if qualifier and qualifier not in aliases:
            continue
        name = name.removeprefix("./")
        if name in [row.get("path"), *row.get("changedFiles", []), *row.get("supportingFiles", []), *row.get("planPaths", [])]:
            weight = 70
        elif name in row.get("expectedFiles", []):
            weight = 58
        elif "." in row.get("scope", []) or fix._under_scope(name, row.get("scope", [])):
            weight = 30
        else:
            continue
        matches.append({"kind": "file", "value": query, "score": weight + (40 if qualifier else 0)})
    for value in sorted(terms & _terms(row["_text"])):
        matches.append({"kind": "text", "value": value, "score": 2})
    direct = sum(item["score"] for item in matches if item["kind"] != "text")
    return direct + min(24, sum(item["score"] for item in matches if item["kind"] == "text")), matches


def _impact(rows: list[dict], seeds: list[dict], batch_deps: dict, refs: set[str]) -> list[dict]:
    affected = {row["taskId"] for row in seeds if row["kind"] == "task"}
    if not affected:
        return []
    linked = {ref.rsplit("#", 1)[-1].upper() for row in seeds for ref in row.get("refs", [])} | refs
    owned = {(row.get("repo"), path) for row in seeds for path in
             row.get("changedFiles", []) + row.get("expectedFiles", []) if row.get("repo")}
    batches = {row["batchId"] for row in seeds}
    while True:
        downstream = {batch for batch, deps in batch_deps.items() if set(deps) & batches}
        added = {row["taskId"] for row in rows if row["kind"] == "task" and (
            row["batchId"] in downstream or set(row["deps"]) & affected
            or any(ref.rsplit("#", 1)[-1].upper() in linked for ref in row["refs"])
            or any(root == row.get("repo") and (path in row["expectedFiles"] or fix._under_scope(path, row["scope"]))
                   for root, path in owned))}
        if added <= affected and downstream <= batches:
            break
        affected |= added
        batches |= downstream | {row["batchId"] for row in rows if row.get("taskId") in affected}
    chosen = {row["taskId"] for row in seeds}
    return [{"batchId": row["batchId"], "taskId": row["taskId"], "eligible": row["eligible"]}
            for row in rows if row.get("taskId") in affected - chosen]


def locate(workspace: Path, feature: str | None, *, query: str, files: list[str],
           refs: list[str], all_features: bool = False) -> dict:
    if not (query.strip() or files or refs):
        raise fix.BatchFixError("batch_fix_query_required")
    if all_features and feature:
        raise fix.BatchFixError("batch_fix_conflicting_feature_selection")
    feature = None if all_features else (feature or os.environ.get("FEATURE_ID"))
    if feature:
        feature = resolve_feature(feature, env={})
    state = load_state_json_records_result(workspace)
    terms = _terms(query)
    ref_set = {value.upper() for value in [*refs, *REF.findall(query)]}
    file_queries = list(dict.fromkeys([*files, *re.findall(r"[^\s`]+/[^\s`]+", query)]))
    candidates = []
    diagnostics = [{"error": error} for error in state.fatal_errors]
    if not state.exists:
        diagnostics.append({"error": "batch_fix_state_missing"})
    if feature and feature not in state.raw_records and feature not in state.records:
        diagnostics.append({"feature": feature, "error": "batch_fix_feature_record_missing"})
    for slug in sorted(state.raw_records.keys() | state.records.keys()):
        if feature and slug != feature:
            continue
        record = state.records.get(slug)
        base = fix.feature_dir(workspace, slug)
        if record is None:
            diagnostics.append({"feature": slug, "error": "batch_fix_invalid_feature_record"})
            continue
        if record["checkpoint"] == "archived":
            continue
        if not base.is_dir() or base.is_symlink():
            diagnostics.append({"feature": slug, "error": "batch_fix_feature_artifacts_unavailable"})
            continue
        try:
            docs = _documents(base)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            docs = []
            diagnostics.append({"feature": slug, "error": str(exc)})
        template = record.get("workflowTemplate", "standard")
        rows, deps = [], {}
        try:
            if template == "lite-v1":
                rows = _lite(base, record)
            elif (base / "plan.json").is_file():
                rows, deps, errors = _standard(base, record)
                diagnostics.extend({"feature": slug, "error": error} for error in errors)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            diagnostics.append({"feature": slug, "error": str(exc)})
        ranked = []
        linked_refs = {ref.rsplit("#", 1)[-1].upper() for artifact in docs
                       if _score(artifact, terms, file_queries, ref_set)[0] for ref in artifact["refs"]}
        for row in docs + rows:
            score, matches = _score(row, terms, file_queries, ref_set)
            if row["kind"] == "task" and not score:
                if linked_refs.intersection(ref.rsplit("#", 1)[-1].upper() for ref in row["refs"]):
                    score, matches = 10, [{"kind": "linked_document", "score": 10}]
            if score:
                ranked.append({**{key: value for key, value in row.items() if key != "_text"},
                               "score": score, "matches": matches})
        if not ranked:
            continue
        ranked.sort(key=lambda row: -row["score"])
        targets = [row for row in ranked if row["kind"] != "document" and row["eligible"]]
        target_refs = {ref.rsplit("#", 1)[-1].upper() for row in targets for ref in row["refs"]}
        target_specs = {ref.split("#", 1)[0] for row in targets for ref in row["refs"] if ref.startswith("specs/")}
        capability_names = {Path(path).parent.name for path in target_specs}
        artifact_links = [{"path": doc["path"], "anchor": doc["anchor"], "line": doc["line"]}
                          for doc in docs if (target_refs.intersection(doc["refs"]) or doc["path"] in target_specs
                                             or doc.get("capability") in capability_names)]
        linked_paths = {"PRD.md", "proposal.md", "design.md", "plan.json", "PLAN.md"} if workflow_template_uses_main_chain(template) else {
            "LITE_SPEC.md", "DELIVERY_SUMMARY.md"}
        linked_paths.update(path for row in targets for path in row.get("planPaths", ()))
        artifact_links.extend({"path": name} for name in sorted(linked_paths)
                              if (base / name).is_file() and not any(link["path"] == name for link in artifact_links))
        candidates.append({
            "feature": slug, "workflowTemplate": template, "checkpoint": record["checkpoint"],
            "score": ranked[0]["score"], "eligible": bool(targets), "matches": ranked,
            "linkedArtifacts": artifact_links,
            "proposedTargets": [
                {"batchId": row["batchId"], "taskId": row["taskId"]} if row["kind"] == "task"
                else {"repoId": row["repoId"], "component": row["component"]} for row in targets
            ], "impact": _impact(rows, targets, deps, ref_set),
        })
    candidates.sort(key=lambda row: (-row["score"], row["feature"]))
    return {"candidates": candidates, "diagnostics": diagnostics,
            "ambiguous": len(candidates) > 1 and candidates[0]["score"] == candidates[1]["score"]}
