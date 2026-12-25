#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""通过 collect_knowledge 模块恢复 session_context_inject JSON。

批量查询选中单元的 systemPrompt，复用一次知识库扫描。批量查询失败时由
render_session_context 读取清单。单元未匹配或正文不可用时优先查清单，再读本地文件。
--collector-timeout-seconds 指定扫描与所有应用类型请求的共享预算。
宿主执行命令的外层超时需大于收集预算，并留出本地兜底和输出时间。

查询支持的部署单元 ID 列表见独立脚本 ``list_supported_deploy_ids.py``。

清单映射也不可用时仍可回退到 ``<localRepoPath>/AGENTS.md``。除入参 JSON
非法外，外部接口故障不会中断会话。

各阶段的开始、结束和耗时输出到 stderr，stdout 保持原有 JSON 契约。
remote 未命中时按 ``collector.scan`` →
``unit.<id> result`` → ``render.summary`` 的顺序排查。
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import List, Optional, Sequence, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.agents_repo import (  # noqa: E402
    AgentsManifestError,
    DeployUnit,
    MANIFEST_NAME,
    SystemEntry,
    display_path_join,
    get_agents_root,
    index_unit_pairs,
    load_manifest,
)
from hooks.render_session_context import (  # noqa: E402
    WORKSPACE_AGENTS_MD,
    _agent_config,
    _build_workspace_content,
    _compose_prompt,
    _fill_plugin_root,
    _heading_slug,
    _lite_session_note,
    _load_domain_context,
    _norm_path,
    _parse_selected,
    _ref_for,
    _resolve_one,
    _session_runtime_policy,
    _unit_heading_label,
    _unloaded_unit_messages,
    _workspace_binding,
    _workspace_status,
    render as render_legacy,
)
from hooks.collect_knowledge import (  # noqa: E402
    SESSION_TIMEOUT_SECONDS,
    KnowledgeCollectorError,
    collect_session,
    positive_seconds,
)

DIAGNOSTIC_LOG_LIMIT = 2000


def short_error(text: str, limit: int = 500) -> str:
    compact = " ".join((text or "").strip().split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def timing_log(stage, event, detail="", limit=500):
    print(
        "[session-context] {} pid={} {} {} {}".format(
            time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            os.getpid(), stage, event, short_error(detail, limit),
        ).rstrip(),
        file=sys.stderr,
        flush=True,
    )


def timed_call(stage, function, *args, **kwargs):
    started = time.perf_counter()
    timing_log(stage, "start")
    try:
        result = function(*args, **kwargs)
    except Exception as exc:
        timing_log(stage, "error", "elapsed={:.3f}s {}: {}".format(
            time.perf_counter() - started, type(exc).__name__, exc,
        ))
        raise
    detail = "elapsed={:.3f}s".format(time.perf_counter() - started)
    if isinstance(result, str):
        detail += " chars={}".format(len(result))
    timing_log(stage, "end", detail)
    return result


def _deploy_unit_prompt(results: dict, deploy_unit_id: str) -> str:
    result = results.get(deploy_unit_id, {})
    if "error" in result:
        raise KnowledgeCollectorError(short_error(result["error"]))
    prompt = result.get("systemPrompt", "")
    if not prompt.strip():
        raise KnowledgeCollectorError(f"deployUnit {deploy_unit_id} 缺少非空 systemPrompt")
    timing_log(f"unit.{deploy_unit_id}", "remote_hit", f"prompt_chars={len(prompt)}")
    return prompt


def _legacy_result(
    selected: List[dict],
    reason: str,
    *,
    plugin_root: Optional[Path],
    session_workspace_path: Optional[str],
    platform: Optional[str],
    node_id: Optional[str],
    plugin_workspace: Optional[str],
    project: Optional[str],
    feature: Optional[str],
    board_config_path: Optional[Path],
    knowledge_path: str,
) -> dict:
    timing_log("legacy.render", "fallback", reason)
    result = timed_call(
        "legacy.render", render_legacy,
        selected,
        plugin_root=plugin_root,
        session_workspace_path=session_workspace_path,
        platform=platform,
        node_id=node_id,
        plugin_workspace=plugin_workspace,
        project=project,
        feature=feature,
        board_config_path=board_config_path,
        knowledge_root=Path(knowledge_path),
    )
    old_message = str(result.get("message", "") or "")
    prefix = f"collector 不可用，已回退旧逻辑（知识目录 {knowledge_path}）: {short_error(reason)}"
    result["message"] = f"{prefix}；{old_message}" if old_message else prefix
    return result


def _similar_units(uid: str, candidates: Set[str]) -> List[str]:
    """忽略大小写找相近 ID，定位 deployUnitId 拼写或大小写不一致。"""
    lowered = {candidate.lower(): candidate for candidate in candidates}
    matches = difflib.get_close_matches(uid.lower(), list(lowered), n=3, cutoff=0.8)
    return [lowered[match] for match in matches]


def _resolve_unit(
    selected: dict,
    *,
    supported_units: Set[str],
    results: dict,
    knowledge_path: str,
    platform: Optional[str],
    manifest_pair: Optional[Tuple[SystemEntry, DeployUnit]] = None,
    manifest_issue: str = "",
) -> Tuple[dict, Optional[Path], Optional[str], Optional[dict], Optional[Tuple[str, str]]]:
    uid = selected["deployUnitId"]
    collector_error = ""
    if uid not in supported_units:
        similar = _similar_units(uid, supported_units)
        collector_error = "collector 文档头未匹配 deployUnit: {}（列表共 {} 个{}）".format(
            uid, len(supported_units),
            "，相近: " + ", ".join(similar) if similar else "",
        )
    else:
        try:
            prompt = _deploy_unit_prompt(results, uid)
        except KnowledgeCollectorError as exc:
            collector_error = str(exc)
        else:
            return (
                {
                    "deployUnitId": uid,
                    "path": display_path_join(knowledge_path, platform=platform),
                    "loaded": True,
                    "source": "remote",
                    "message": "",
                },
                None,
                prompt,
                None,
                None,
            )

    # collector 的 header 覆盖集合并非发布单元全集；清单映射是独立的知识来源。
    system_section = None
    system_error = None
    if manifest_pair is not None:
        system, unit = manifest_pair
        root = Path(knowledge_path)
        timing_log("unit.{}".format(uid), "manifest_fallback", collector_error)
        system_status, system_path, system_content = _resolve_one(
            uid, system.agents_relpath(), "",
            plugin_root=None, platform=platform, allow_local_fallback=False,
            knowledge_root=root,
        )
        if system_content is None:
            system_error = system.system_id, system_status["message"]
        else:
            title = system.system_id
            if system.system_name:
                title += f"（{system.system_name}）"
            system_section = {
                "systemId": system.system_id,
                "title": title,
                "path": system_path,
                "content": _fill_plugin_root(
                    system_content, plugin_root=None, platform=platform, knowledge_root=root,
                ),
            }
        if unit.agents_rel:
            status, unit_path, content = _resolve_one(
                uid, unit.agents_rel, "",
                plugin_root=None, platform=platform, allow_local_fallback=False,
                knowledge_root=root,
            )
            if content is not None:
                content = _fill_plugin_root(
                    content, plugin_root=None, platform=platform, knowledge_root=root,
                )
        else:
            # 没有独立单元文档时，所属系统知识即为该单元的清单加载结果。
            status, unit_path, content = system_status, None, None
        if status["loaded"]:
            status["message"] = f"已回退 agents.manifest.json: {collector_error}"
            return status, unit_path, content, system_section, system_error
        if unit.agents_rel:
            collector_error += f"；单元知识未加载（{status['message']}）"
        else:
            collector_error += "；清单未配置独立单元知识文件"
    elif manifest_issue:
        collector_error += f"；{manifest_issue}"

    timing_log("unit.{}".format(uid), "local_fallback", collector_error)
    status, local_path, local_content = _resolve_one(
        uid, "", selected.get("localRepoPath", ""), plugin_root=None, platform=platform,
    )
    timing_log("unit.{}".format(uid), "local_agents", "path={} found={}".format(
        status["path"] or "<未配置 localRepoPath>", status["loaded"],
    ))
    if status["loaded"]:
        status["message"] = f"已回退本地 AGENTS.md（{collector_error}）"
    else:
        status["message"] = f"{collector_error}；{status['message']}"
        status["path"] = status["path"] or display_path_join(knowledge_path, platform=platform)
    return status, local_path, local_content, system_section, system_error


def render(
    selected: List[dict],
    *,
    plugin_root: Optional[Path] = None,
    session_workspace_path: Optional[str] = None,
    platform: Optional[str] = None,
    node_id: Optional[str] = None,
    plugin_workspace: Optional[str] = None,
    project: Optional[str] = None,
    feature: Optional[str] = None,
    board_config_path: Optional[Path] = None,
    knowledge_path: Optional[str] = None,
    collector_timeout_seconds: float = SESSION_TIMEOUT_SECONDS,
) -> dict:
    """collector 优先；未命中的单元按清单映射加载，最后回退本地。"""
    if not selected:
        return timed_call(
            "legacy.render(empty_selection)", render_legacy,
            selected,
            plugin_root=plugin_root,
            session_workspace_path=session_workspace_path,
            platform=platform,
            node_id=node_id,
            plugin_workspace=plugin_workspace,
            project=project,
            feature=feature,
            board_config_path=board_config_path,
        )

    resolved_knowledge_path = (knowledge_path or "").strip() or str(
        get_agents_root(plugin_root).resolve()
    )
    timing_log("render.input", "info", "knowledge_path={}({}) units={}".format(
        resolved_knowledge_path,
        "arg" if (knowledge_path or "").strip() else "default",
        json.dumps(
            [
                {"deployUnitId": item["deployUnitId"],
                 "localRepoPath": item.get("localRepoPath", "")}
                for item in selected
            ],
            ensure_ascii=False,
        ),
    ), limit=DIAGNOSTIC_LOG_LIMIT)
    duplicate_unit_ids: set[str] = set()
    manifest_path = Path(resolved_knowledge_path) / MANIFEST_NAME
    manifest_display = display_path_join(manifest_path, platform=platform)
    manifest_issue = f"知识清单未登记该部署单元（{manifest_display}）"
    pairs = {}
    try:
        manifest = load_manifest(
            duplicate_unit_ids=duplicate_unit_ids,
            manifest_path=manifest_path,
        )
        pairs = index_unit_pairs(manifest)
        for uid in duplicate_unit_ids:
            pairs.pop(uid, None)
    except (AgentsManifestError, OSError, UnicodeError) as exc:
        duplicate_unit_ids.clear()
        manifest_issue = f"无法加载知识清单（{manifest_display}，{exc}）"
        timing_log("manifest.load", "warning", str(exc))

    selected_ids = list(dict.fromkeys(
        item["deployUnitId"] for item in selected if item["deployUnitId"] not in duplicate_unit_ids
    ))
    try:
        ids, results = timed_call(
            "collector.scan", collect_session, selected_ids,
            knowledge_path=resolved_knowledge_path, timeout=collector_timeout_seconds,
        )
        supported_units = set(ids)
        timing_log("collector.listDeployUnits", "result", "count={} ids={}".format(
            len(ids), json.dumps(ids, ensure_ascii=False),
        ), limit=DIAGNOSTIC_LOG_LIMIT)
    except KnowledgeCollectorError as exc:
        return _legacy_result(
            selected,
            str(exc),
            plugin_root=plugin_root,
            session_workspace_path=session_workspace_path,
            platform=platform,
            node_id=node_id,
            plugin_workspace=plugin_workspace,
            project=project,
            feature=feature,
            board_config_path=board_config_path,
            knowledge_path=resolved_knowledge_path,
        )

    agent_config = _agent_config(
        timed_call(
            "runtime.policy", _session_runtime_policy,
            node_id,
            plugin_workspace=plugin_workspace,
            project=project,
            feature=feature,
            board_config_path=board_config_path,
        ),
        plugin_root=plugin_root,
        platform=platform,
    )
    workspace_content, workspace_error = timed_call(
        "workspace.agents", _build_workspace_content, session_workspace_path, platform=platform,
    )
    load_status: List[dict] = []
    system_sections: List[dict] = []
    system_errors: dict[str, str] = {}
    system_loaded: Set[str] = set()
    unit_sections: List[dict] = []
    unit_has_section: Set[str] = set()
    seen_paths: Set[Path] = set()

    for item in selected:
        if item["deployUnitId"] in duplicate_unit_ids:
            status = {
                "deployUnitId": item["deployUnitId"],
                "path": manifest_display,
                "loaded": False,
                "source": "remote",
                "message": f"清单中 deployUnitId 重复（{manifest_display}）",
            }
            load_status.append(status)
            timing_log("unit.{}".format(item["deployUnitId"]), "result", status["message"])
            continue
        status, content_path, content, system_section, system_error = timed_call(
            "unit.{}.resolve".format(item["deployUnitId"]), _resolve_unit,
            item,
            supported_units=supported_units,
            results=results,
            knowledge_path=resolved_knowledge_path,
            platform=platform,
            manifest_pair=pairs.get(item["deployUnitId"]),
            manifest_issue=manifest_issue,
        )
        load_status.append(status)
        if system_error is not None:
            system_id, reason = system_error
            system_errors[system_id] = reason
        timing_log("unit.{}".format(item["deployUnitId"]), "result",
                    "source={} loaded={} path={} {}".format(
                        status["source"], status["loaded"], status["path"], status["message"],
                    ), limit=DIAGNOSTIC_LOG_LIMIT)
        if system_section is not None:
            key = _norm_path(system_section["path"])
            if system_section["systemId"] not in system_loaded and key not in seen_paths:
                system_sections.append(system_section)
                system_loaded.add(system_section["systemId"])
                seen_paths.add(key)
        if content is None:
            continue
        if content_path is not None:
            key = _norm_path(content_path)
            if key in seen_paths:
                continue
            seen_paths.add(key)
        uid = item["deployUnitId"]
        unit_sections.append(
            {
                "deployUnitId": uid,
                "ref": _ref_for(pairs.get(uid), item),
                "content": content,
            }
        )
        unit_has_section.add(uid)

    if workspace_content is not None:
        workspace_path = Path((session_workspace_path or "").strip()) / WORKSPACE_AGENTS_MD
        if _norm_path(workspace_path) in seen_paths:
            workspace_content = None

    bindings: List[dict] = []
    if workspace_content is not None:
        bindings.append(_workspace_binding(session_workspace_path))
    for item in selected:
        uid = item["deployUnitId"]
        pair = pairs.get(uid)
        ref = _ref_for(pair, item)
        if uid in unit_has_section:
            anchor = _heading_slug(_unit_heading_label(uid, ref))
        elif pair is not None and pair[0].system_id in system_loaded:
            anchor = f"sys-{pair[0].system_id}"
        else:
            anchor = ""
        bindings.append(
            {
                "deployUnitId": uid,
                "ref": ref,
                "localRepoPath": item.get("localRepoPath", ""),
                "anchor": anchor,
            }
        )

    domain_context, domain_status, domain_message = None, None, ""
    if not system_sections and not unit_sections:
        domain_context, domain_status, domain_message = timed_call(
            "project.domain", _load_domain_context, plugin_workspace, project, platform=platform,
        )
    prompt = timed_call(
        "context.compose", _compose_prompt,
        bindings,
        system_sections,
        workspace_content,
        unit_sections,
        domain_context,
    )
    lite_note = _lite_session_note(plugin_workspace, project, feature, session_workspace_path)
    if lite_note:
        prompt += "\n\n" + lite_note
    units_by_source = {"remote": [], "local": [], "miss": []}
    for status in load_status:
        key = status["source"] if status["loaded"] else "miss"
        units_by_source[key].append(status["deployUnitId"])
    remote_n, local_n, miss_n = (len(units_by_source[key]) for key in ("remote", "local", "miss"))
    details = [f"remote {remote_n} / local {local_n} / 缺 {miss_n}"]
    details.extend(_unloaded_unit_messages(load_status))
    details.extend(
        f"部署单元 {status['deployUnitId']} {status['message']}"
        for status in load_status if status["loaded"] and status["message"]
    )
    details.extend(
        f"系统 {system_id} 未加载（{reason}）"
        for system_id, reason in system_errors.items() if system_id not in system_loaded
    )
    if not any((system_sections, unit_sections, domain_context, workspace_content)):
        details.extend(("未注入任何知识正文", workspace_error))
    details.append(domain_message)
    timing_log("render.summary", "done", "remote={} local={} miss={}".format(
        json.dumps(units_by_source["remote"], ensure_ascii=False),
        json.dumps(units_by_source["local"], ensure_ascii=False),
        json.dumps(units_by_source["miss"], ensure_ascii=False),
    ), limit=DIAGNOSTIC_LOG_LIMIT)

    session_entries: List[dict] = []
    if workspace_content is not None:
        session_entries.append(_workspace_status(session_workspace_path, platform=platform))
    if domain_status is not None:
        session_entries.append(domain_status)
    return {
        "ok": True,
        "message": "；".join(filter(None, details)),
        "sessionContext": prompt,
        "agentmdLoadStatus": [*session_entries, *load_status],
        "agentConfig": agent_config,
    }


UNEXPANDED_PLACEHOLDER_RE = re.compile(r"\$\{[^}]*\}")


def _expand_knowledge_option(option: str, raw: str) -> List[str]:
    """把一个知识库参数展开为候选目录列表。

    宿主替换 ``${knowledgePath}`` 后可能得到 JSON 数组 ``[{"name":..,"path":..}]``，取每项 ``path``，
    只剔除仍含未替换占位符的项；普通值按单个目录处理，含未替换的宿主占位符时记日志并视同未传。
    """
    value = (raw or "").strip()
    if not value:
        return []
    if value.startswith("["):
        try:
            entries = json.loads(value)
        except ValueError:
            entries = None
        if isinstance(entries, list):
            paths: List[str] = []
            for entry in entries:
                if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                    item = entry["path"].strip()
                    if UNEXPANDED_PLACEHOLDER_RE.search(item):
                        timing_log("knowledge.path", "ignored",
                                    "{} 数组项含未替换的宿主占位符: {}".format(option, item))
                    elif item:
                        paths.append(item)
            return paths
    if UNEXPANDED_PLACEHOLDER_RE.search(value):
        timing_log("knowledge.path", "ignored",
                    "{} 含未替换的宿主占位符: {}".format(option, value))
        return []
    return [value]


def _manifest_indexes_any(root: str, deploy_unit_ids: Sequence[str]) -> bool:
    """候选目录的清单里是否登记了任一选中的部署单元。清单缺失/非法 → False。"""
    if not deploy_unit_ids:
        return False
    try:
        duplicate_unit_ids: set[str] = set()
        manifest = load_manifest(
            manifest_path=Path(root) / MANIFEST_NAME, duplicate_unit_ids=duplicate_unit_ids,
        )
    except (AgentsManifestError, OSError, UnicodeError):
        return False
    indexed = index_unit_pairs(manifest)
    return any(uid in indexed and uid not in duplicate_unit_ids for uid in deploy_unit_ids)


def _resolve_knowledge_path(
    knowledge_path: str,
    knowledge_path_platform: str,
    deploy_unit_ids: Sequence[str] = (),
) -> str:
    """平台知识库路径优先，为空时回退 ``--knowledge-path``；都没有时返回空串，由 render 取 sys 默认目录。

    平台参数可为目录或 JSON 数组（取各项 ``path``）。多个候选时优先选清单中登记了选中部署单元的目录，
    否则取第一个候选。宿主未替换的 ``${...}`` 占位符视同未传，否则会被当成相对路径，collector 与清单兜底都读不到知识。
    """
    candidates: List[str] = []
    for option, raw in (
        ("--knowledge-path-platform", knowledge_path_platform),
        ("--knowledge-path", knowledge_path),
    ):
        candidates.extend(_expand_knowledge_option(option, raw))
    if not candidates:
        return ""
    for root in candidates:
        if _manifest_indexes_any(root, deploy_unit_ids):
            return root
    return candidates[0]


def _main(argv: Optional[List[str]] = None) -> int:
    started = time.perf_counter()
    parser = argparse.ArgumentParser(
        description="收集知识并生成 sessionContext JSON",
        allow_abbrev=False,
    )
    parser.add_argument("--platform", default=None)
    parser.add_argument("--selected-deployUnit", dest="selected", default="")
    parser.add_argument("--node-id", dest="node_id", default="")
    parser.add_argument("--plugin-workspace", dest="plugin_workspace", default="")
    parser.add_argument("--project", default="")
    parser.add_argument("--feature", default="")
    parser.add_argument("--session-workspace-path", dest="session_workspace_path", default="")
    parser.add_argument(
        "--knowledge-path",
        "--knowledgePath",
        dest="knowledge_path",
        default="",
    )
    parser.add_argument("--knowledge-path-platform", default="")
    parser.add_argument(
        "--collector-timeout-seconds", type=positive_seconds,
        default=SESSION_TIMEOUT_SECONDS,
        help="知识收集总预算（秒），包含扫描和所有选中单元，默认 %(default)s 秒",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))

    try:
        selected = _parse_selected(args.selected)
    except ValueError as exc:
        result = {
            "ok": False,
            "message": str(exc),
            "sessionContext": "",
            "agentmdLoadStatus": [],
            "agentConfig": _agent_config(
                _session_runtime_policy(
                    args.node_id,
                    plugin_workspace=args.plugin_workspace,
                    project=args.project,
                    feature=args.feature,
                ),
                platform=args.platform,
            ),
        }
    else:
        result = timed_call(
            "context.render(units={})".format(len(selected)), render,
            selected,
            session_workspace_path=args.session_workspace_path,
            platform=args.platform,
            node_id=args.node_id,
            plugin_workspace=args.plugin_workspace,
            project=args.project,
            feature=args.feature,
            knowledge_path=_resolve_knowledge_path(
                args.knowledge_path,
                args.knowledge_path_platform,
                [str(unit.get("deployUnitId", "")) for unit in selected],
            ),
            collector_timeout_seconds=args.collector_timeout_seconds,
        )

    elapsed = time.perf_counter() - started
    message = str(result.get("message", "") or "")
    result["message"] = "[加载耗时 {:.3f}s]{}".format(elapsed, " " + message if message else "")
    timing_log("session.result", "ready", "ok={} context_chars={} message={}".format(
        result.get("ok"), len(result.get("sessionContext", "")), result.get("message", ""),
    ), limit=DIAGNOSTIC_LOG_LIMIT)
    timed_call("output.json", json.dump, result, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    return timed_call("session.total", _main, argv)


if __name__ == "__main__":
    raise SystemExit(main())
