#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Resolve and record the required frontend HTML route for autodev-code."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Iterable


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.paths import get_plugin_output_workspace, resolve_env_feature  # noqa: E402
from hooks.json_writer_common import atomic_write_json  # noqa: E402
from hooks.ui_context import (  # noqa: E402
    visual_source_bundle_sha256,
    visual_source_content_sha256,
)


EVIDENCE_NAME = "FRONTEND_ROUTE.json"
ROUTE_ABSOLUTE = "absolute-html"
ROUTE_STANDARD = "standard-html"
ROUTE_SPEC_DRIVEN = "spec-driven-ui"
ROUTE_MISSING = "missing-html"
ROUTE_NONE = "none"
VALID_ROUTES = {ROUTE_ABSOLUTE, ROUTE_STANDARD, ROUTE_SPEC_DRIVEN, ROUTE_MISSING, ROUTE_NONE}
VALID_REVIEW_STATUSES = {"passed", "has-suggestions", "skipped-by-user", "failed"}
ROUTE_PROTOCOL_FLAGS = (
    "routeSkillRead",
    "routeSkillReadComplete",
    "routeTodosCreated",
    "routeTodosCompleted",
    "parserRead",
)
ROUTE_RUN_TRANSIENT_KEYS = (
    *ROUTE_PROTOCOL_FLAGS,
    "routeSkillReadRanges",
    "reviewStatus",
    "reviewRouteRunId",
)

FRONTEND_POLICY_VERSION = 1

FRONTEND_ROOT = ROOT / "skills" / "autodev" / "autodev-code" / "references" / "frontend-html"
ROUTE_SKILLS = {
    ROUTE_ABSOLUTE: FRONTEND_ROOT / "with-absolute-html" / "SKILL.md",
    ROUTE_STANDARD: FRONTEND_ROOT / "with-standard-html" / "SKILL.md",
}
PARSERS = {
    ROUTE_ABSOLUTE: FRONTEND_ROOT / "with-absolute-html" / "references" / "html-parser.md",
    ROUTE_STANDARD: FRONTEND_ROOT / "with-standard-html" / "references" / "standard-html-parser.md",
}

DOC_NAMES = ("PLAN.md", "design.md", "proposal.md", "PRD.md")
HTML_PATH_RE = re.compile(r"[A-Za-z]:[^\s\"'<>|]+?\.html?", re.IGNORECASE)
FRONTEND_INTENT_RE = re.compile(
    r"(前端|页面|组件|Vue|React|ElementUI|AntD|tsx|jsx|\.vue)", re.IGNORECASE
)
HTML_INTENT_RE = re.compile(r"(HTML|DOM|设计导出|设计稿|静态页面|Figma|MasterGo)", re.IGNORECASE)


class FrontendRouteError(ValueError):
    """Raised when the frontend route cannot be resolved from machine facts."""


def _import_ui_context_helpers():
    try:
        from hooks.ui_context import UIContextError, load_ui_context  # noqa: PLC0415
        from hooks.plan_json import load_plan  # noqa: PLC0415
    except Exception:
        return None, None, None
    return UIContextError, load_ui_context, load_plan


def feature_dir(workspace: Path, feature: str) -> Path:
    from hooks.code_dialogue_ownership import batch_fix_artifacts
    return batch_fix_artifacts(workspace / ".autobizdevops" / "features" / feature)


def evidence_path(workspace: Path, feature: str, task_id: str | None = None) -> Path:
    directory = feature_dir(workspace, feature)
    if task_id is not None:
        if not re.fullmatch(r"T\d{3}", task_id):
            raise FrontendRouteError(f"task_scope_unknown:{task_id}")
        directory = directory / "frontend-route" / task_id
    return directory / EVIDENCE_NAME


def existing_evidence_path(workspace: Path, feature: str, task_id: str | None = None) -> Path:
    path = evidence_path(workspace, feature, task_id)
    if task_id is None or path.is_file():
        return path
    legacy = evidence_path(workspace, feature)
    evidence = read_json(legacy)
    owners = evidence.get("taskSourceBindings", {})
    if evidence.get("routeTaskId") not in {None, task_id} or (owners and task_id not in owners):
        return path
    return legacy


def read_text(path: Path, *, limit: int = 2_000_000) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    return content[:limit]


def read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_json(path, payload)


def write_route_evidence(workspace: Path, feature: str, path: Path, payload: dict[str, Any]) -> None:
    write_json(path, payload)
    legacy = evidence_path(workspace, feature)
    if path != legacy:
        previous = read_json(legacy)
        if not previous or previous.get("routeTaskId") == payload.get("routeTaskId"):
            write_json(legacy, payload)


def new_route_run_id() -> str:
    return "rr_" + uuid.uuid4().hex[:12]


def ensure_route_run_id(payload: dict[str, Any]) -> str:
    route_run_id = payload.get("routeRunId")
    if not isinstance(route_run_id, str) or not route_run_id.strip():
        route_run_id = new_route_run_id()
        payload["routeRunId"] = route_run_id
    return route_run_id


def reset_route_run_state(payload: dict[str, Any]) -> dict[str, Any]:
    for key in ROUTE_RUN_TRANSIENT_KEYS:
        payload.pop(key, None)
    if payload.get("route") in ROUTE_SKILLS:
        payload["routeSkillRead"] = False
        payload["routeSkillReadComplete"] = False
        payload["routeTodosCreated"] = False
        payload["routeTodosCompleted"] = False
        payload["parserRead"] = False
    payload["routeRunId"] = new_route_run_id()
    return payload


def normalize_path(raw: str, cwd: Path | None = None) -> Path:
    path = Path(raw.strip().strip("\"'").replace("\\", "/")).expanduser()
    if not path.is_absolute():
        path = (cwd or Path.cwd()) / path
    return path.resolve(strict=False)


def existing_paths(paths: Iterable[Path]) -> list[Path]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            result.append(path)
    return result


def collect_doc_texts(fd: Path) -> tuple[str, list[Path]]:
    docs: list[Path] = []
    chunks: list[str] = []
    for name in DOC_NAMES:
        path = fd / name
        if path.is_file():
            docs.append(path)
            chunks.append(read_text(path))
    specs_dir = fd / "specs"
    if specs_dir.is_dir():
        for path in sorted(specs_dir.glob("**/*.md")):
            if path.is_file():
                docs.append(path)
                chunks.append(read_text(path, limit=300_000))
    return "\n".join(chunks), docs


def collect_html_sources(workspace: Path, feature: str, html_files: Iterable[str]) -> list[Path]:
    fd = feature_dir(workspace, feature)
    candidates: list[Path] = [normalize_path(raw) for raw in html_files if raw.strip()]

    html_dir = fd / "frontend-html"
    if html_dir.is_dir():
        candidates.extend(path.resolve(strict=False) for path in html_dir.rglob("*.htm*"))

    docs_text, _ = collect_doc_texts(fd)
    candidates.extend(normalize_path(match.group(0)) for match in HTML_PATH_RE.finditer(docs_text))
    return existing_paths(candidates)


def _visual_source_candidate_path(workspace: Path, fd: Path, raw_path: str) -> Path:
    normalized = normalize_path(raw_path, workspace)
    if not normalized.is_file():
        normalized = normalize_path(raw_path, fd)
    return normalized


def _existing_visual_source_paths(workspace: Path, fd: Path, visual_sources: list[dict[str, Any]]) -> list[Path]:
    paths: list[Path] = []
    for source in visual_sources:
        raw_path = source.get("path") if isinstance(source, dict) else None
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        paths.append(_visual_source_candidate_path(workspace, fd, raw_path))
    return existing_paths(paths)


def _unreadable_required_visual_sources(
    workspace: Path,
    fd: Path,
    visual_sources: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return required visual sources whose path is not a readable file.

    A required source that is merely unreadable -- not provided yet, an online
    prototype/design link, or an archived file that disappeared -- no longer
    blocks Code.  The caller falls back to ``spec-driven-ui`` and records the
    missing source, so the outcome is visible instead of silent.

    Defects that prove the declared input itself is corrupt or misplaced still
    raise, because a fallback there would hide a real integrity problem:
    a malformed reference, a summary that is not archived under
    ``frontend-html/``, or a content/bundle digest mismatch.
    """
    gaps: list[dict[str, Any]] = []
    for source in visual_sources:
        if source.get("required") is not True:
            continue
        source_id = source.get("sourceId")
        raw_path = source.get("path")
        if not isinstance(source_id, str) or not isinstance(raw_path, str) or not raw_path.strip():
            raise FrontendRouteError(f"required_visual_source_invalid:{source_id}")
        path = _visual_source_candidate_path(workspace, fd, raw_path)
        if not path.is_file():
            gaps.append({"sourceId": source_id, "path": str(path)})
            continue
        expected_content = source.get("contentSha256")
        normalized_path = raw_path.replace("\\", "/").lstrip("./")
        if isinstance(expected_content, str) and not normalized_path.startswith("frontend-html/"):
            raise FrontendRouteError(f"required_visual_source_not_archived:{source_id}")
        if isinstance(expected_content, str) and visual_source_content_sha256(path) != expected_content:
            raise FrontendRouteError(f"required_visual_source_digest_mismatch:{source_id}")
        expected_bundle = source.get("bundleSha256")
        if isinstance(expected_bundle, str):
            archive_root = fd / "frontend-html" / source_id
            if not archive_root.is_dir() or visual_source_bundle_sha256(archive_root) != expected_bundle:
                raise FrontendRouteError(f"required_visual_source_bundle_digest_mismatch:{source_id}")
    return gaps


def _missing_declared_html_paths(workspace: Path, fd: Path, visual_sources: list[dict[str, Any]]) -> list[str]:
    missing: list[str] = []
    for source in visual_sources:
        if not isinstance(source, dict):
            continue
        source_type = source.get("type")
        route = source.get("route")
        required = source.get("required") is True
        declares_html = (
            source_type in {"high_fidelity_html", "standard_html"}
            or route in {ROUTE_ABSOLUTE, ROUTE_STANDARD, ROUTE_MISSING}
            or required
        )
        raw_path = source.get("path")
        if not declares_html or not isinstance(raw_path, str) or not raw_path.strip():
            continue
        normalized = _visual_source_candidate_path(workspace, fd, raw_path)
        if not normalized.is_file():
            missing.append(str(normalized))
    return missing


def _html_request_message(fd: Path, missing_paths: list[str]) -> str:
    path_hint = f" 缺失路径: {', '.join(missing_paths)}。" if missing_paths else ""
    return (
        "前面阶段已声明需要 HTML/高保真视觉输入，但 code 阶段没有找到可读取的 HTML 文件。"
        f"{path_hint}"
        f"请先引导用户提供 HTML 文件，优先放到 {fd / 'frontend-html'}，"
        "或本轮运行 resolve_frontend_html_route.py 时追加 --html-file <HTML_PATH>。"
        "如果用户不提供，本轮按 spec-driven-ui 的无高保真流程继续，不因缺少 HTML 阻断 code 阶段。"
    )


def _route_from_visual_sources(visual_sources: list[dict[str, Any]], html_sources: list[Path]) -> tuple[str, list[str]]:
    visual_routes = [
        source.get("route")
        for source in visual_sources
        if isinstance(source, dict) and isinstance(source.get("route"), str)
    ]
    if ROUTE_ABSOLUTE in visual_routes:
        return (
            ROUTE_ABSOLUTE if html_sources else ROUTE_MISSING,
            ["UI_CONTEXT visualSources route=absolute-html"],
        )
    if ROUTE_STANDARD in visual_routes:
        return (
            ROUTE_STANDARD if html_sources else ROUTE_MISSING,
            ["UI_CONTEXT visualSources route=standard-html"],
        )
    if ROUTE_MISSING in visual_routes:
        return ROUTE_MISSING, ["UI_CONTEXT visualSources route=missing-html"]
    if ROUTE_SPEC_DRIVEN in visual_routes:
        return ROUTE_SPEC_DRIVEN, ["UI_CONTEXT visualSources route=spec-driven-ui"]
    visual_types = {
        source.get("type")
        for source in visual_sources
        if isinstance(source, dict) and isinstance(source.get("type"), str)
    }
    if "high_fidelity_html" in visual_types:
        return (ROUTE_ABSOLUTE if html_sources else ROUTE_MISSING), ["UI_CONTEXT high_fidelity_html source"]
    if "standard_html" in visual_types:
        return (ROUTE_STANDARD if html_sources else ROUTE_MISSING), ["UI_CONTEXT standard_html source"]
    if html_sources:
        route, reasons = classify_html(html_sources)
        return route, [f"UI_CONTEXT visual source classified as {route}", *reasons]
    if any(source.get("required") is True for source in visual_sources if isinstance(source, dict)):
        return ROUTE_MISSING, ["UI_CONTEXT required visual source is not readable"]
    return ROUTE_SPEC_DRIVEN, ["UI_CONTEXT uiRequired without HTML visual source"]


PLAN_TERMINAL_BATCH_STATUSES = {"done", "failed"}  # plan_json.BATCH_STATUSES 的终态
PLAN_TERMINAL_TASK_RUN_STATUSES = {"implemented", "done", "failed", "aborted"}


def _plan_batch_entries(data: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    batches = data.get("batches")
    if not isinstance(batches, list):
        return []
    return [
        entry
        for entry in batches
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]


def _plan_batch_entry(data: dict[str, Any] | None, batch_id: str) -> dict[str, Any] | None:
    for entry in _plan_batch_entries(data):
        if entry.get("id") == batch_id:
            return entry
    return None


def _batch_is_unfinished(entry: dict[str, Any] | None) -> bool:
    if not isinstance(entry, dict):
        return False
    status = entry.get("status")
    if not isinstance(status, str) or not status.strip():
        return True
    return status not in PLAN_TERMINAL_BATCH_STATUSES


def _started_task_run_batch_ids(fd: Path) -> list[str]:
    """Return Batches that currently own a started Task run.

    The fixed parallel Code Workflow records the owning ``batchId`` on every
    runner-owned Task run, which is the only durable scope signal left once the
    root Plan deliberately clears ``activeBatchId``.
    """
    batch_ids: list[str] = []
    for path in sorted((fd / ".task-runs").glob("T*/*.json")):
        run = read_json(path)
        if not isinstance(run, dict):
            continue
        if run.get("status") in PLAN_TERMINAL_TASK_RUN_STATUSES:
            continue
        batch_id = run.get("batchId")
        if isinstance(batch_id, str) and batch_id.strip() and batch_id not in batch_ids:
            batch_ids.append(batch_id)
    return batch_ids


def _task_owner_batch_id(
    fd: Path,
    data: dict[str, Any] | None,
    task_id: str,
) -> str | None:
    """Locate the unfinished Batch that owns one Task locally.

    Mirrors ``code_task_context.py``: parallel runs intentionally leave the
    ``activeBatchId`` pointer empty, so the owner Batch is derived from the
    unfinished Batches that actually list this Task.
    """
    owners = [
        entry["id"]
        for entry in _plan_batch_entries(data)
        if _batch_is_unfinished(entry) and task_id in {str(value) for value in (entry.get("taskIds") or [])}
    ]
    if len(owners) == 1:
        return owners[0]
    if len(owners) > 1:
        started = set(_started_task_run_batch_ids(fd))
        running = [batch_id for batch_id in owners if batch_id in started]
        if len(running) == 1:
            return running[0]
    return None


def _resolve_batch_scope(
    fd: Path,
    data: dict[str, Any] | None,
    *,
    batch_id: str | None = None,
    task_id: str | None = None,
) -> tuple[str | None, str]:
    """Resolve which Batch owns the frontend route decision.

    ``activeBatchId`` alone is not a sufficient scope: fixed parallel Code runs
    clear it on every Batch completion and drive execution from the scheduler
    manifest.  An explicit scope, a locally inferred owner Batch, or the single
    unfinished Batch therefore has to be accepted before any visual-source
    requirement may be attributed to the current Task.
    """
    explicit_batch = batch_id.strip() if isinstance(batch_id, str) else ""
    if explicit_batch:
        if _plan_batch_entries(data) and _plan_batch_entry(data, explicit_batch) is None:
            raise FrontendRouteError(f"batch_scope_unknown:{explicit_batch}")
        return explicit_batch, "explicit-batch"

    explicit_task = task_id.strip() if isinstance(task_id, str) else ""
    if explicit_task:
        owner = _task_owner_batch_id(fd, data, explicit_task)
        if owner is None:
            raise FrontendRouteError(f"task_scope_unknown:{explicit_task}")
        return owner, "explicit-task"

    active_batch = data.get("activeBatchId") if isinstance(data, dict) else None
    if isinstance(active_batch, str) and active_batch.strip():
        return active_batch, "activeBatchId"

    unfinished = [
        entry["id"] for entry in _plan_batch_entries(data) if _batch_is_unfinished(entry)
    ]
    started = [
        candidate
        for candidate in _started_task_run_batch_ids(fd)
        if not unfinished or candidate in unfinished
    ]
    if len(started) == 1:
        return started[0], "started-task-run"
    if len(unfinished) == 1:
        return unfinished[0], "single-unfinished-batch"
    return None, "unresolved"


def _plan_ui_scope(
    fd: Path,
    *,
    batch_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Return the UI Task scope for the current frontend route decision."""
    _, _, load_plan = _import_ui_context_helpers()
    scope: dict[str, Any] = {
        "batchId": None,
        "source": "unresolved",
        "tasksKnown": False,
        "tasks": [],
    }
    if load_plan is None:
        return scope

    path = fd / "plan.json"
    data: dict[str, Any] | None = None
    if path.is_file():
        try:
            data = load_plan(path)
        except Exception:
            data = None

    scoped_batch, source = _resolve_batch_scope(
        fd,
        data,
        batch_id=batch_id,
        task_id=task_id,
    )
    scope["batchId"] = scoped_batch
    scope["source"] = source
    if not isinstance(scoped_batch, str):
        return scope

    try:
        batch = load_plan(fd / "plans" / scoped_batch / "plan.json")
    except Exception:
        return scope
    tasks = batch.get("tasks")
    if not isinstance(tasks, list):
        return scope
    scope["tasksKnown"] = True

    result: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict) or task.get("uiRequired") is not True:
            continue
        if task_id and task.get("id") != task_id:
            continue
        ui_refs = task.get("uiRefs")
        if not isinstance(ui_refs, dict):
            continue
        route = ui_refs.get("frontendRoute")
        visual_source_refs = ui_refs.get("visualSourceRefs")
        if (
            isinstance(route, str)
            and route in VALID_ROUTES
            and isinstance(visual_source_refs, list)
            and all(isinstance(item, str) for item in visual_source_refs)
        ):
            result.append({
                "taskId": task.get("id"),
                "route": route,
                "visualSourceRefs": list(visual_source_refs),
            })
    scope["tasks"] = result
    return scope


def _unfinished_plan_visual_source_refs(
    fd: Path,
    visual_sources_by_id: dict[str, dict[str, Any]],
) -> set[str] | None:
    """Visual sources referenced by unfinished Plan Tasks when the owner Batch is unknown.

    ``None`` means the Plan carries no Batch scope at all, so the legacy
    UI_CONTEXT-only behaviour is preserved.  Otherwise only sources that an
    unfinished Task actually references stay in scope: a required source that no
    unfinished Task binds must never block a ``spec-driven-ui`` Task.
    """
    _, _, load_plan = _import_ui_context_helpers()
    if load_plan is None:
        return None
    path = fd / "plan.json"
    if not path.is_file():
        return None
    try:
        data = load_plan(path)
    except Exception:
        return None

    entries = _plan_batch_entries(data)
    if not entries:
        return None

    referenced: set[str] = set()
    for entry in entries:
        if not _batch_is_unfinished(entry):
            continue
        try:
            batch = load_plan(fd / "plans" / entry["id"] / "plan.json")
        except Exception:
            continue
        tasks = batch.get("tasks")
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if not isinstance(task, dict) or task.get("uiRequired") is not True:
                continue
            ui_refs = task.get("uiRefs")
            if not isinstance(ui_refs, dict):
                continue
            values = ui_refs.get("visualSourceRefs")
            if isinstance(values, list):
                referenced.update(str(value) for value in values if isinstance(value, str))
    return {source_id for source_id in referenced if source_id in visual_sources_by_id}


def _active_plan_ui_tasks(
    fd: Path,
    *,
    batch_id: str | None = None,
    task_id: str | None = None,
) -> list[dict[str, Any]]:
    return _plan_ui_scope(fd, batch_id=batch_id, task_id=task_id)["tasks"]


def _plan_ui_routes(
    fd: Path,
    *,
    batch_id: str | None = None,
    task_id: str | None = None,
) -> list[str]:
    return [
        str(item["route"])
        for item in _active_plan_ui_tasks(fd, batch_id=batch_id, task_id=task_id)
    ]


def _route_from_plan(
    fd: Path,
    *,
    batch_id: str | None = None,
    task_id: str | None = None,
) -> tuple[str | None, list[str]]:
    routes = _plan_ui_routes(fd, batch_id=batch_id, task_id=task_id)
    if not routes:
        return None, []
    for route in (ROUTE_MISSING, ROUTE_ABSOLUTE, ROUTE_STANDARD, ROUTE_SPEC_DRIVEN):
        if route in routes:
            return route, [f"plan.json uiRefs frontendRoute={route}"]
    return ROUTE_NONE, ["plan.json UI tasks not found"]


def _with_plan_override_reason(
    route: str,
    route_reasons: list[str],
    plan_route: str | None,
    plan_reasons: list[str],
) -> list[str]:
    if plan_route is None or plan_route == route:
        return route_reasons
    if plan_route in {ROUTE_ABSOLUTE, ROUTE_STANDARD, ROUTE_MISSING, ROUTE_SPEC_DRIVEN}:
        return [
            *route_reasons,
            "plan.json route overridden by HTML/UI_CONTEXT evidence",
            *plan_reasons,
        ]
    return route_reasons


def _ui_context_payload(workspace: Path, feature: str) -> dict[str, Any] | None:
    ui_context_error, load_ui_context, _ = _import_ui_context_helpers()
    if load_ui_context is None:
        return None
    fd = feature_dir(workspace, feature)
    ui_path = fd / "UI_CONTEXT.json"
    if not ui_path.is_file() or ui_path.stat().st_size <= 0:
        return None
    try:
        return load_ui_context(fd)
    except Exception as exc:
        if ui_context_error is not None and isinstance(exc, ui_context_error):
            raise FrontendRouteError(f"invalid UI_CONTEXT.json: {exc}") from exc
        raise


def _collect_frontend_batches(
    fd: Path,
    visual_sources_by_id: dict[str, dict[str, Any]],
    ignored_source_ids: set[str],
) -> list[dict[str, Any]]:
    """Collect all frontend batches with their visual source route declarations."""
    _, _, load_plan = _import_ui_context_helpers()
    if load_plan is None:
        return []

    plans_dir = fd / ".tmp" / "plan_writer" / "draft" / "plans"
    if not plans_dir.is_dir():
        return []

    batches = []
    for batch_dir in sorted(plans_dir.iterdir()):
        if not batch_dir.is_dir():
            continue
        batch_plan_path = batch_dir / "plan.json"
        if not batch_plan_path.is_file():
            continue

        try:
            batch = load_plan(batch_plan_path)
        except Exception:
            continue

        if batch.get("executionLane") != "frontend":
            continue

        batch_id = batch.get("batchId")
        tasks = batch.get("tasks", [])
        if not isinstance(tasks, list):
            continue

        task_ids = []
        visual_source_refs = []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            task_id = task.get("id")
            if task_id:
                task_ids.append(str(task_id))
            ui_refs = task.get("uiRefs")
            if isinstance(ui_refs, dict):
                refs = ui_refs.get("visualSourceRefs", [])
                if isinstance(refs, list):
                    visual_source_refs.extend(str(r) for r in refs if isinstance(r, str))

        visual_source_refs = sorted(set(visual_source_refs) - ignored_source_ids)

        declared_routes = {}
        for vis_id in visual_source_refs:
            if vis_id in visual_sources_by_id:
                vis_source = visual_sources_by_id[vis_id]
                vis_route = vis_source.get("route")
                if isinstance(vis_route, str) and vis_route in VALID_ROUTES:
                    declared_routes[vis_id] = vis_route

        consolidated_route = None
        unique_routes = set(declared_routes.values())
        if len(unique_routes) == 1:
            consolidated_route = next(iter(unique_routes))
        elif ROUTE_ABSOLUTE in unique_routes:
            consolidated_route = ROUTE_ABSOLUTE
        elif ROUTE_STANDARD in unique_routes:
            consolidated_route = ROUTE_STANDARD

        batches.append({
            "batchId": batch_id,
            "executionLane": "frontend",
            "taskIds": task_ids,
            "visualSourceRefs": visual_source_refs,
            "declaredRoutes": declared_routes,
            "consolidatedRoute": consolidated_route,
        })

    return batches


def route_payload_from_ui_context(
    workspace: Path,
    feature: str,
    data: dict[str, Any],
    *,
    html_files: Iterable[str] = (),
    batch_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    fd = feature_dir(workspace, feature)
    cli_html_sources = existing_paths(normalize_path(raw) for raw in html_files if raw.strip())
    raw_visual_sources = [
        source
        for source in data.get("visualSources", [])
        if isinstance(source, dict)
    ] if isinstance(data.get("visualSources"), list) else []
    ignored_source_ids = {
        str(source.get("sourceId"))
        for source in raw_visual_sources
        if source.get("type") == "prototype_link" and isinstance(source.get("sourceId"), str)
    }
    all_visual_sources = [
        source for source in raw_visual_sources if source.get("type") != "prototype_link"
    ]
    scope = _plan_ui_scope(fd, batch_id=batch_id, task_id=task_id)
    active_ui_tasks = scope["tasks"]
    visual_sources_by_id = {
        str(source.get("sourceId")): source
        for source in all_visual_sources
        if isinstance(source.get("sourceId"), str)
    }
    referenced_source_ids = {
        source_id
        for task in active_ui_tasks
        for source_id in task.get("visualSourceRefs", [])
        if isinstance(source_id, str) and source_id not in ignored_source_ids
    }
    ignored_referenced_source_ids = {
        source_id
        for task in active_ui_tasks
        for source_id in task.get("visualSourceRefs", [])
        if isinstance(source_id, str) and source_id in ignored_source_ids
    }
    unknown_source_ids = sorted(referenced_source_ids - set(visual_sources_by_id))
    if unknown_source_ids:
        raise FrontendRouteError("active_task_visual_source_unknown:" + ",".join(unknown_source_ids))
    scope_reasons: list[str] = []
    if active_ui_tasks:
        visual_sources = [
            visual_sources_by_id[source_id] for source_id in sorted(referenced_source_ids)
        ]
    elif isinstance(scope["batchId"], str):
        if scope["tasksKnown"]:
            # The owner Batch is known and binds no visual source.  Another
            # Capability's required VIS must not block this Task.
            visual_sources = []
            scope_reasons.append(
                f"batch {scope['batchId']} scope resolved via {scope['source']}; no bound required visual source"
            )
        else:
            # The owner Batch is known but its Task list is unreadable, so no
            # source can be attributed: keep the legacy global gate.
            visual_sources = all_visual_sources
            scope_reasons.append(
                f"batch {scope['batchId']} plan is unreadable; validating all declared visual sources"
            )
    else:
        unfinished_refs = _unfinished_plan_visual_source_refs(fd, visual_sources_by_id)
        if unfinished_refs is None:
            # No Plan Batch scope exists at all: keep the legacy UI_CONTEXT-only
            # behaviour and validate every declared visual source.
            visual_sources = all_visual_sources
        else:
            visual_sources = [
                visual_sources_by_id[source_id] for source_id in sorted(unfinished_refs)
            ]
            scope_reasons.append(
                "batch scope unresolved; validating only visual sources referenced by unfinished Plan tasks"
            )
    active_routes = {str(task.get("route")) for task in active_ui_tasks}
    if len(active_routes) > 1:
        raise FrontendRouteError("mixed_active_ui_routes:" + ",".join(sorted(active_routes)))
    missing_required_sources = _unreadable_required_visual_sources(workspace, fd, visual_sources)
    ui_required = data.get("uiRequired") is True
    # An unreadable required source also disqualifies a caller-supplied HTML
    # file: the fallback must not be satisfied by a substitute artifact.
    fidelity_required = any(task.get("route") in ROUTE_SKILLS for task in active_ui_tasks) or any(
        source.get("route") in ROUTE_SKILLS or source.get("required") is True
        for source in visual_sources
    )
    fallback_active = ui_required and bool(missing_required_sources)
    effective_cli_html_sources = [] if (active_ui_tasks or fallback_active) else cli_html_sources
    html_sources = existing_paths([
        *effective_cli_html_sources,
        *_existing_visual_source_paths(workspace, fd, visual_sources),
    ])
    missing_html_sources = _missing_declared_html_paths(workspace, fd, visual_sources)
    route_missing_declared = False

    if not ui_required:
        route = ROUTE_NONE
        route_reasons = ["UI_CONTEXT uiRequired=false"]
    else:
        plan_route, plan_reasons = _route_from_plan(fd, batch_id=batch_id, task_id=task_id)
        if plan_route == ROUTE_MISSING and ignored_referenced_source_ids and not visual_sources:
            plan_route = ROUTE_SPEC_DRIVEN
            plan_reasons = [
                *plan_reasons,
                "legacy prototype_link references ignored; using spec-driven-ui",
            ]
        visual_route, visual_reasons = _route_from_visual_sources(visual_sources, html_sources)
        if visual_route in {ROUTE_ABSOLUTE, ROUTE_STANDARD, ROUTE_MISSING}:
            route = visual_route
            route_reasons = _with_plan_override_reason(route, visual_reasons, plan_route, plan_reasons)
        elif plan_route in {ROUTE_ABSOLUTE, ROUTE_STANDARD}:
            route = ROUTE_MISSING
            route_reasons = [*plan_reasons, "plan.json HTML route has no readable HTML source"]
        elif plan_route == ROUTE_MISSING:
            route = ROUTE_MISSING
            route_reasons = plan_reasons
        elif plan_route == ROUTE_SPEC_DRIVEN:
            route = ROUTE_SPEC_DRIVEN
            route_reasons = plan_reasons
        else:
            route = visual_route
            route_reasons = visual_reasons
        if route == ROUTE_MISSING:
            route_missing_declared = True
            route = ROUTE_SPEC_DRIVEN
            route_reasons = [
                *route_reasons,
                "declared HTML visual source is missing; falling back to spec-driven-ui",
            ]

    if fallback_active:
        # A required visual source that cannot be read never stops Code: the
        # route falls back to spec-driven-ui and the gap stays visible in the
        # evidence instead of only in a failure log.
        route_missing_declared = True
        route = ROUTE_SPEC_DRIVEN
        route_reasons = [
            *route_reasons,
            "required visual source is not readable: "
            + ", ".join(
                f"{item['sourceId']}({item['path']})" for item in missing_required_sources
            )
            + "; falling back to spec-driven-ui",
        ]

    frontend_batches = _collect_frontend_batches(fd, visual_sources_by_id, ignored_source_ids)

    payload: dict[str, Any] = {
        "version": 1,
        "feature": feature,
        "uiRequired": ui_required,
        "triggered": ui_required,
        "route": route,
        "source": "UI_CONTEXT.json",
        "fidelityRequired": fidelity_required,
        "visualInputAvailable": bool(html_sources),
        "visualSourceIds": [
            source["sourceId"]
            for source in visual_sources
            if isinstance(source.get("sourceId"), str)
        ],
        "htmlSourcePaths": [str(path) for path in html_sources],
        "reasons": [*route_reasons, *scope_reasons],
        "docPaths": [],
        "batchScope": {
            "batchId": scope["batchId"],
            "source": scope["source"],
        },
        "taskSourceBindings": {
            str(task.get("taskId")): {
                "route": task.get("route"),
                "visualSourceIds": [
                    source_id
                    for source_id in task.get("visualSourceRefs", [])
                    if isinstance(source_id, str) and source_id not in ignored_source_ids
                ],
                "htmlSourcePaths": [
                    str(path)
                    for source_id in task.get("visualSourceRefs", [])
                    if isinstance(source_id, str) and source_id in visual_sources_by_id
                    for path in [
                        _visual_source_candidate_path(
                            workspace,
                            fd,
                            str(visual_sources_by_id[source_id].get("path", "")),
                        )
                    ]
                    if path.is_file()
                ],
            }
            for task in active_ui_tasks
            if isinstance(task.get("taskId"), str)
        },
    }
    if frontend_batches:
        payload["batches"] = frontend_batches
    if fallback_active:
        payload["requiredVisualSourceMissing"] = [dict(item) for item in missing_required_sources]
        payload["requiredVisualSourceFallbackRoute"] = route
    if route_missing_declared or (missing_html_sources and not html_sources):
        payload["htmlSourceMissing"] = True
        payload["missingHtmlSourcePaths"] = missing_html_sources
        payload["htmlRequestMessage"] = _html_request_message(fd, missing_html_sources)
        payload["htmlFallbackRoute"] = route
        if missing_html_sources:
            payload["reasons"] = [
                *payload["reasons"],
                "declared HTML visual source is not readable: " + ", ".join(missing_html_sources),
            ]
    if route in ROUTE_SKILLS:
        payload["routeSkillPath"] = str(ROUTE_SKILLS[route])
        payload["parserPath"] = str(PARSERS[route])
        payload.setdefault("routeSkillRead", False)
        payload.setdefault("routeSkillReadComplete", False)
        payload.setdefault("routeTodosCreated", False)
        payload.setdefault("routeTodosCompleted", False)
        payload.setdefault("parserRead", False)
    return payload


def has_frontend_intent(text: str) -> bool:
    if not text.strip():
        return False
    return bool(HTML_INTENT_RE.search(text) or ("前端" in text and FRONTEND_INTENT_RE.search(text)))


def html_metrics(text: str) -> dict[str, int | bool]:
    lowered = text.lower()
    return {
        "absolute": len(re.findall(r"position\s*:\s*absolute", lowered)),
        "left": len(re.findall(r"\bleft\s*:", lowered)),
        "top": len(re.findall(r"\btop\s*:", lowered)),
        "fixed_size": len(re.findall(r"\b(width|height)\s*:\s*\d+(\.\d+)?px", lowered)),
        "z_index": lowered.count("z-index"),
        "figma_like": bool(re.search(r'\bid=["\']?\d+:\d+', text) or "data-name=" in lowered),
        "semantic": len(re.findall(r"</?(form|table|button|label|input|select|textarea)\b", lowered)),
        "layout": lowered.count("display: flex") + lowered.count("display:flex") + lowered.count("display: grid") + lowered.count("display:grid"),
        "class": len(re.findall(r"\bclass\s*=", lowered)),
    }


def classify_html(paths: Iterable[Path]) -> tuple[str, list[str]]:
    combined = "\n".join(read_text(path) for path in paths)
    metrics = html_metrics(combined)
    reasons: list[str] = []

    classes = re.findall(r"\bclass(?:Name)?=[\"']([^\"']*)[\"']", combined)
    absolute_classes = sum(bool(re.search(r"(?:^|[\s:])absolute(?:\s|$)", value)) for value in classes)
    coordinate_classes = sum(bool(re.search(r"(?:^|[\s:])(?:left|right|top|bottom|inset)(?:-[xy])?-", value)) for value in classes)
    absolute_votes = 0
    if absolute_classes >= 3 and coordinate_classes >= 3:
        absolute_votes += 2
        reasons.append(f"utility absolute/coordinate regions={absolute_classes}/{coordinate_classes}")
    if int(metrics["absolute"]) >= 3:
        absolute_votes += 2
        reasons.append(f"position:absolute count={metrics['absolute']}")
    if int(metrics["left"]) >= 8 and int(metrics["top"]) >= 8:
        absolute_votes += 1
        reasons.append(f"left/top count={metrics['left']}/{metrics['top']}")
    if int(metrics["fixed_size"]) >= 12:
        absolute_votes += 1
        reasons.append(f"fixed px sizes count={metrics['fixed_size']}")
    if int(metrics["z_index"]) >= 5:
        absolute_votes += 1
        reasons.append(f"z-index count={metrics['z_index']}")
    if bool(metrics["figma_like"]):
        absolute_votes += 1
        reasons.append("figma/mastergo-like id or data-name")

    if absolute_votes >= 2:
        return ROUTE_ABSOLUTE, reasons

    standard_reasons: list[str] = []
    if int(metrics["semantic"]):
        standard_reasons.append(f"semantic controls count={metrics['semantic']}")
    if int(metrics["layout"]):
        standard_reasons.append(f"flex/grid count={metrics['layout']}")
    if int(metrics["class"]):
        standard_reasons.append(f"class attributes count={metrics['class']}")
    return ROUTE_STANDARD, standard_reasons or ["html source exists without dominant absolute-position signals"]


def route_payload(
    workspace: Path,
    feature: str,
    *,
    html_files: Iterable[str] = (),
    batch_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    from hooks.code_dialogue_ownership import batch_fix_binding, fix_task_binding, fix_task_ids
    fix = batch_fix_binding.get()
    if fix:
        if feature != fix["feature"] or task_id not in fix_task_ids(fix):
            raise FrontendRouteError("batch_fix_route_task_out_of_scope")
        bound_batch = fix_task_binding(fix, task_id)["batchId"]
        if batch_id not in {None, bound_batch}:
            raise FrontendRouteError("batch_fix_route_task_out_of_scope")
        batch_id = bound_batch
    ui_context = _ui_context_payload(workspace, feature)
    if ui_context is not None:
        return route_payload_from_ui_context(
            workspace,
            feature,
            ui_context,
            html_files=html_files,
            batch_id=batch_id,
            task_id=task_id,
        )

    fd = feature_dir(workspace, feature)
    html_files = tuple(html_files)
    docs_text, docs = collect_doc_texts(fd)
    plan_route, _ = _route_from_plan(fd, batch_id=batch_id, task_id=task_id) if task_id else (None, [])
    # Legacy features without UI_CONTEXT must not borrow another page's HTML.
    html_sources = [] if plan_route == ROUTE_SPEC_DRIVEN and not html_files else collect_html_sources(workspace, feature, html_files)
    triggered = bool(html_sources) or has_frontend_intent(docs_text) or plan_route == ROUTE_SPEC_DRIVEN
    reasons: list[str] = []
    if html_sources:
        reasons.append("html source found")
    if has_frontend_intent(docs_text):
        reasons.append("feature documents contain frontend/html intent")

    if not triggered:
        route = ROUTE_NONE
        route_reasons = ["no frontend/html route trigger found"]
    elif not html_sources:
        route = ROUTE_MISSING
        route_reasons = ["frontend/html task detected but no readable html source found"]
    else:
        route, route_reasons = classify_html(html_sources)

    if not html_sources and task_id:
        plan_route, _ = _route_from_plan(fd, batch_id=batch_id, task_id=task_id)
        if plan_route == ROUTE_SPEC_DRIVEN:
            route = ROUTE_SPEC_DRIVEN
            route_reasons = ["current TASK has no HTML; implementing from specifications"]

    payload: dict[str, Any] = {
        "version": 1,
        "feature": feature,
        "triggered": triggered,
        "route": route,
        "htmlSourcePaths": [str(path) for path in html_sources],
        "reasons": [*reasons, *route_reasons],
        "docPaths": [str(path) for path in docs],
    }
    if route in ROUTE_SKILLS:
        payload["routeSkillPath"] = str(ROUTE_SKILLS[route])
        payload["parserPath"] = str(PARSERS[route])
        payload.setdefault("routeSkillRead", False)
        payload.setdefault("routeSkillReadComplete", False)
        payload.setdefault("routeTodosCreated", False)
        payload.setdefault("routeTodosCompleted", False)
        payload.setdefault("parserRead", False)
    return payload


def merge_existing_flags(payload: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    if existing.get("route") != payload.get("route") or existing.get("htmlSourcePaths") != payload.get("htmlSourcePaths"):
        if payload.get("route") in ROUTE_SKILLS:
            ensure_route_run_id(payload)
        return payload
    for key in (
        "routeSkillRead",
        "routeSkillReadComplete",
        "routeTodosCreated",
        "routeTodosCompleted",
        "parserRead",
        "reviewStatus",
        "routeRunId",
        "reviewRouteRunId",
        "routeSkillReadRanges",
        "frontendPolicyVersion",
    ):
        if key in existing:
            payload[key] = existing[key]
    if payload.get("route") in ROUTE_SKILLS:
        ensure_route_run_id(payload)
    return payload


def resolve_frontend_route(
    workspace: Path,
    feature: str,
    *,
    html_files: Iterable[str] = (),
    write_evidence: bool = False,
    start_route_run: bool = False,
    batch_id: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    payload = route_payload(
        workspace,
        feature,
        html_files=html_files,
        batch_id=batch_id,
        task_id=task_id,
    )
    payload["frontendPolicyPath"] = str(FRONTEND_ROOT / "references" / "frontend-policy.md")
    if start_route_run:
        payload["frontendPolicyVersion"] = FRONTEND_POLICY_VERSION
    if write_evidence:
        path = evidence_path(workspace, feature, task_id)
        previous = existing_evidence_path(workspace, feature, task_id)
        if task_id is not None:
            payload["routeTaskId"] = task_id
        if start_route_run:
            payload = reset_route_run_state(payload)
        else:
            payload = merge_existing_flags(payload, read_json(previous))
        write_route_evidence(workspace, feature, path, payload)
    return payload


def mark_evidence(
    workspace: Path,
    feature: str,
    *,
    mark: str | None = None,
    review_status: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    path = existing_evidence_path(workspace, feature, task_id)
    payload = read_json(path)
    if not payload:
        raise ValueError(f"FRONTEND_ROUTE.json not found: {path}")
    if task_id is None and payload.get("routeTaskId"):
        raise ValueError("task-scoped frontend route evidence requires --task-id")
    if payload.get("route") not in VALID_ROUTES:
        raise ValueError(f"invalid frontend route evidence: {payload.get('route')}")

    if mark == "route-skill-read-complete":
        if payload.get("route") not in ROUTE_SKILLS:
            raise ValueError(f"route-skill-read-complete requires an HTML route, got: {payload.get('route')}")
        ensure_route_run_id(payload)
        payload["routeSkillRead"] = True
        payload["routeSkillReadComplete"] = True
        payload.pop("routeSkillReadRanges", None)
    elif mark == "route-todos-created":
        if payload.get("route") not in ROUTE_SKILLS:
            raise ValueError(f"route-todos-created requires an HTML route, got: {payload.get('route')}")
        ensure_route_run_id(payload)
        payload["routeTodosCreated"] = True
    elif mark == "route-todos-completed":
        if payload.get("route") not in ROUTE_SKILLS:
            raise ValueError(f"route-todos-completed requires an HTML route, got: {payload.get('route')}")
        ensure_route_run_id(payload)
        payload["routeTodosCompleted"] = True
    elif mark == "parser-read":
        if payload.get("route") not in ROUTE_SKILLS:
            raise ValueError(f"parser-read requires an HTML route, got: {payload.get('route')}")
        if payload.get("routeSkillReadComplete") is not True:
            raise ValueError("parser-read requires routeSkillReadComplete=true")
        if payload.get("routeTodosCreated") is not True:
            raise ValueError("parser-read requires routeTodosCreated=true")
        ensure_route_run_id(payload)
        payload["parserRead"] = True
    elif mark is not None:
        raise ValueError(f"unknown mark: {mark}")

    if review_status is not None:
        if review_status not in VALID_REVIEW_STATUSES:
            allowed = ", ".join(sorted(VALID_REVIEW_STATUSES))
            raise ValueError(f"reviewStatus must be one of: {allowed}")
        ensure_route_run_id(payload)
        payload["reviewStatus"] = review_status
        payload["reviewRouteRunId"] = payload["routeRunId"]

    write_route_evidence(workspace, feature, path, payload)
    return payload


def resolve_workspace(raw: str | None) -> Path:
    if raw:
        return Path(raw).expanduser().resolve(strict=False)
    return get_plugin_output_workspace()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve autodev-code frontend HTML route")
    parser.add_argument("--workspace", help="project plugin workspace; defaults to plugin env")
    parser.add_argument("--feature", "-f", help="feature slug; defaults to FEATURE_ID")
    parser.add_argument("--html-file", action="append", default=[], help="HTML source path; may be repeated")
    parser.add_argument(
        "--batch-id",
        help="owning Plan Batch id; required to attribute required VIS in fixed parallel mode",
    )
    parser.add_argument(
        "--task-id",
        help="current TASK id; the resolver derives its owning unfinished Batch from the Plan",
    )
    parser.add_argument("--fix-id")
    parser.add_argument("--write-evidence", action="store_true")
    parser.add_argument("--start-route-run", action="store_true", help="start a fresh frontend route run")
    parser.add_argument(
        "--mark",
        choices=(
            "route-skill-read-complete",
            "route-todos-created",
            "route-todos-completed",
            "parser-read",
        ),
    )
    parser.add_argument("--review-status", choices=tuple(sorted(VALID_REVIEW_STATUSES)))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    try:
        workspace = resolve_workspace(args.workspace)
        feature = args.feature.strip() if args.feature else resolve_env_feature(None, required=True)
        if not feature:
            raise ValueError("feature 不能为空")
        from hooks.batch_fix import bind_fix
        from hooks.code_dialogue_ownership import fix_task_binding

        with bind_fix(workspace, feature, args.fix_id, args.task_id) if args.fix_id else nullcontext() as fix:
            if fix and (not args.task_id or args.batch_id not in {None, fix_task_binding(fix, args.task_id)["batchId"]}):
                raise ValueError("batch_fix_route_task_required")
            if args.mark or args.review_status:
                payload = mark_evidence(
                    workspace,
                    feature,
                    mark=args.mark,
                    review_status=args.review_status,
                    task_id=args.task_id,
                )
            else:
                payload = resolve_frontend_route(
                    workspace,
                    feature,
                    html_files=args.html_file,
                    write_evidence=args.write_evidence or args.start_route_run,
                    start_route_run=args.start_route_run,
                    batch_id=args.batch_id,
                    task_id=args.task_id,
                )
    except (FrontendRouteError, ValueError) as exc:
        print(f"frontend route resolve failed: {exc}", file=sys.stderr)
        if isinstance(exc, FrontendRouteError) and str(exc).startswith(
            ("task_scope_unknown:", "batch_scope_unknown:")
        ):
            print(
                "hint: fixed parallel mode leaves activeBatchId empty; rerun with "
                "--task-id <TASK_ID> or --batch-id <BATCH_ID> to scope the route decision.",
                file=sys.stderr,
            )
        return 1

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"frontendRoute={payload.get('route')} triggered={payload.get('triggered')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
