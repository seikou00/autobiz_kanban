#!/usr/bin/env python3
"""Rebuildable review projections. Never a delivery or verification authority."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from board_core.state_store import load_state_json_records_result
from board_core.workflow_compiler import workflow_template_uses_main_chain
from hooks import lite_delivery as lite
from hooks.code_dialogue_ownership import active_batch_fix, read_batch_fix, read_code_dialogues
from hooks.evidence_kernel import FileLock, _atomic_write_bytes
from hooks.json_writer_common import read_object_stdin, resolve_feature, resolve_workspace
from hooks.review_changes import analysis_for, anchor_candidates_for, clean, digest, rule_hits
from hooks.review_anchors import (BEHAVIOR_TYPES, _anchor_index, covered_locations, effective_behavior,
                                  infer_anchor_range, normalize_anchor, validate_anchor)
from hooks.review_logic import changed_ranges, guidance, logic_view
from hooks.review_projection import reading_view
from hooks.review_render import html_page, markdown, TYPES
from hooks.review_sources import lite_view, standard_view

DIRECTORY = "review-guide"
NOTE_KEYS = ("label", "question", "before", "after", "context", "trigger", "impact", "ref", "scene", "branch",
             "from", "to", "relation", "behaviorType", "anchor", "relatedAnchors")
GROUP_KEYS = ("scene", "diagram", "label", "question", "branch", "source", "level", "from", "to", "relation",
              "before", "after", "context", "behaviorType", "anchor", "relatedAnchors", "trigger", "impact", "ref")
LOCATOR_KEYS = ("repo", "path", "version")
FOCUS_KEYS = ("level", "label", "question", "line", "side")
FILE_KEYS = LOCATOR_KEYS + FOCUS_KEYS + ("units", "kind", "reason", "oldPath", "stale", "key", "fixChange")
UNIT_KEYS = ("id", "title", "status", "refs", "checks", "repo", "head", "evidence", "batch", "dependsOn",
             "review", "receipt", "fix", "tests", "run", "supporting")


def _hunk_rows(row):
    return [part for hunk in row.get("hunks", []) for part in hunk if part]


def _note(raw, row, report):
    if raw.get("version") != row["version"]:
        raise ValueError("说明对应的版本已变化，请 refresh 后重新定位")
    info = analysis_for(row)
    raw_anchor = raw.get("anchor")
    fallback_side = raw.get("side", "new")
    fallback_line = raw.get("line")
    if raw_anchor is None and (fallback_side not in ("old", "new") or type(fallback_line) is not int):
        raise ValueError("需要 old/new 和有效的变更行")
    primary = normalize_anchor(raw_anchor, side=fallback_side, line=fallback_line)
    primary = validate_anchor(primary, info.locations, _hunk_rows(row))
    side = raw.get("side", primary["side"])
    line = raw.get("line", primary["startLine"])
    if side != primary["side"] or type(line) is not int or line < 1:
        raise ValueError("主定位的 side/line 与 anchor 不一致")
    if (side, line) not in info.locations and (side, line) not in covered_locations({"anchor": primary}, info):
        raise ValueError("说明必须定位到当前差异中的增删行")
    optional = {"context", "behaviorType", "anchor", "relatedAnchors"}
    note = {k: clean(raw.get(k, ""), 80 if k in ("scene", "from", "to", "label", "relation") else 280)
            for k in NOTE_KEYS
            if k not in optional or (k in raw and k not in {"anchor", "relatedAnchors"})}
    explicit_behavior = raw.get("behaviorType")
    if explicit_behavior is not None and explicit_behavior not in BEHAVIOR_TYPES:
        raise ValueError("behaviorType 只能是 added、changed 或 removed")
    if explicit_behavior:
        note["behaviorType"] = explicit_behavior
    behavior = effective_behavior(note, row)
    if not note["label"] or not note["question"]:
        raise ValueError("需要标题和问题")
    if behavior == "added" and not note["after"]:
        raise ValueError("added 说明需要改后行为")
    if behavior == "changed" and not all(note[k] for k in ("before", "after")):
        raise ValueError("changed 说明需要旧行为与新行为")
    if behavior == "removed" and not note["before"]:
        raise ValueError("removed 说明需要改前行为")
    if raw_anchor is not None:
        note["anchor"] = primary
    if "relatedAnchors" in raw:
        related = []
        for raw_related in raw.get("relatedAnchors") or []:
            try:
                related.append(validate_anchor(raw_related, info.locations, _hunk_rows(row)))
            except ValueError:
                continue
        note["relatedAnchors"] = related
    if note["ref"]:
        refs = report["criteria"] + [ref for u in report["units"] if u["id"] in row["units"]
                                     for ref in [u["title"], *u["refs"]]]
        if note["ref"] not in refs:
            raise ValueError("验收引用未在当前规格或任务中找到")
    diagram = raw.get("diagram", "flow")
    if diagram not in TYPES or bool(note["from"]) != bool(note["to"]):
        raise ValueError("图类型或起点、终点无效")
    if diagram != "flow" and not note["from"]:
        raise ValueError("该图需要起点和终点")
    level = raw.get("level", 1)
    order = raw.get("order", 0)
    if type(level) is not int or level not in range(3) or type(order) is not int:
        raise ValueError("优先级应为 0、1、2，阅读顺序应为整数")
    if diagram == "er":
        if raw.get("cardinality") not in {"||--||", "||--o{", "||--|{", "||--o|", "}o--o{"}:
            raise ValueError("ER 图需要已核实的 cardinality")
        note["cardinality"] = raw["cardinality"]
    return dict(note, line=line, side=side, diagram=diagram, order=order, level=level)


def _rule_coverage(row, notes):
    if not notes:
        return [row, *row.get("additional", [])]
    covered = set()
    info = analysis_for(row)
    for note in notes:
        covered.update(covered_locations(note, info))
    return [hit for hit in rule_hits(analysis_for(row), covered) if hit["level"] == 0]


def _items(report, cache, payload, allowed=None):
    files = report["files"]
    lookup = {(f["repo"], f["path"]): f for f in files}
    saved = cache.setdefault("notes", {})
    if payload is not None:
        if payload.get("revision") != report["revision"]:
            raise ValueError("报告版本已变化，请刷新后再提交")
        if not isinstance(payload.get("notes"), list) or len(payload["notes"]) > 100:
            raise ValueError("每次提交最多 100 条 notes")
        grouped = {}
        for raw in payload["notes"]:
            row = lookup.get((raw.get("repo"), raw.get("path")))
            if not row:
                raise ValueError("说明没有对应的变更文件")
            if allowed is not None and not allowed.intersection(row["units"]):
                raise ValueError("当前对话未持有该文件所属任务")
            note = _note(raw, row, report)
            if note not in grouped.setdefault(row["key"], []):
                grouped[row["key"]].append(note)
        saved.update(grouped)
    items = []
    for idx, row in enumerate(files):
        info = analysis_for(row)
        notes = []
        for original in saved.get(row["key"], []):
            note = dict(original)
            try:
                primary = normalize_anchor(note.get("anchor"), side=note.get("side"), line=note.get("line"))
                primary = validate_anchor(primary, info.locations, _hunk_rows(row))
            except (TypeError, ValueError):
                continue
            if "anchor" in note:
                note["anchor"] = primary
            if "relatedAnchors" in note:
                related = []
                for related_raw in note.get("relatedAnchors") or []:
                    try:
                        related.append(validate_anchor(related_raw, info.locations, _hunk_rows(row)))
                    except ValueError:
                        continue
                note["relatedAnchors"] = related
            notes.append(note)
        if notes:
            items.extend(dict(note, file=idx, source="AI 说明") for note in notes)
        for focus in _rule_coverage(row, notes):
            number, side = focus["line"], focus["side"]
            if not number:
                changed = next((r for r in info.lines if r), None)
                if changed:
                    number = changed[1] or changed[0]
                    side = "new" if changed[1] else "old"
            items.append(dict(file=idx, label=focus["label"], question=focus["question"], line=number,
                              side=side, level=focus["level"], source="规则提示" if focus["level"] < 2 else "待说明",
                              diagram="flow", scene="变更阅读路线", order=idx))
    items.sort(key=lambda i: (i["level"], i["order"], i["file"]))
    for i, item in enumerate(items, 1):
        item["key"] = digest([files[item["file"]]["key"], {k: v for k, v in item.items() if k not in ("file", "order")}])
        item["number"] = i
    for item in items:
        if "anchor" not in item:
            source = files[item["file"]]
            info = analysis_for(source)
            if info.anchor_index is None:
                info.anchor_index = _anchor_index(source)
            inferred = infer_anchor_range(source, item.get("line", 0), item.get("side", "new"),
                                         indexed=info.anchor_index)
            if inferred:
                item["resolvedAnchor"] = inferred
    report["items"] = items
    report["groups"] = _groups(report)
    report.update(logic_view(report))
    report["reading"] = reading_view(report)


def _groups(report):
    """Build a read-only business view while preserving every original item key."""
    files = report["files"]
    grouped = {}
    seen_locations = set()
    for item in report["items"]:
        scene = item.get("scene") or "未归组"
        values = [scene if key == "scene" else item.get(key, "") for key in GROUP_KEYS]
        key = digest(values)
        group = grouped.setdefault(key, {
            "key": key, "scene": scene, "diagram": item.get("diagram", "flow"),
            "label": item.get("label", "业务变化"), "question": item.get("question", ""),
            "branch": item.get("branch", ""),
            "itemKeys": [], "itemNumbers": [], "files": [], "order": item.get("order", 10**9),
            "unexplainedHighRisk": False, "explicit": False,
        })
        group["itemKeys"].append(item["key"])
        group["itemNumbers"].append(item["number"])
        group["order"] = min(group["order"], item.get("order", 10**9))
        group["unexplainedHighRisk"] |= item.get("level") == 0 and item.get("source") != "AI 说明"
        group["explicit"] |= bool(item.get("from"))
        file = files[item["file"]]
        location = {
            "repo": file.get("repo", ""), "path": file.get("path", ""),
            "line": item.get("line", 0), "side": item.get("side", "new"),
            "units": file.get("units", []),
        }
        anchor = item.get("anchor") or item.get("resolvedAnchor")
        if anchor:
            location.update(startLine=anchor["startLine"], endLine=anchor["endLine"])
            if anchor.get("symbol"):
                location["symbol"] = anchor["symbol"]
        identity = (key, item["file"], location["side"], location["line"])
        if identity not in seen_locations:
            seen_locations.add(identity)
            group["files"].append(location)
    groups = list(grouped.values())
    for group in groups:
        group["priority"] = 0 if group["unexplainedHighRisk"] else 1
        group["covered"] = not group["unexplainedHighRisk"]
        group["files"].sort(key=lambda value: (value["repo"], value["path"], value["line"]))
    groups.sort(key=lambda value: (value["priority"], value["order"], value["scene"], value["label"],
                                   value["files"][0]["repo"] if value["files"] else "",
                                   value["files"][0]["path"] if value["files"] else ""))
    for index, group in enumerate(groups, 1):
        group["number"] = index
    return groups


def _record(workspace, feature):
    state = load_state_json_records_result(workspace)
    if feature not in state.records:
        raise ValueError("未找到有效 Feature")
    return state.records[feature]


def _stamp(base):
    # Avoid publishing a render if another dialog delivered, reset or took over meanwhile.
    paths = [base.parent.parent / "state.json", base / "plan.json", base / lite.RUNTIME,
             base / lite.SPEC, base / ".task-runs/code-dialogues.json", base / "evidence/EVIDENCE.jsonl"]
    paths.extend((base / ".task-runs").glob("T*/*.json"))
    return {p: p.stat().st_mtime_ns for p in paths if p.is_file()}


def _build(workspace, base, cache, payload):
    record = _record(workspace, base.name)
    mode = record["workflowTemplate"]
    if active_batch_fix(base, hydrate=False):
        raise ValueError("修复进行中，暂保留上次交付版本")
    report = dict(feature=base.name, mode=mode, phase="进行中", checkpoint=record["checkpoint"],
                  files=[], units=[], criteria=[], warnings=[])
    allowed = None
    if mode == "lite-v1":
        if record["checkpoint"] not in {"lite_code_in_progress", "lite_code_done", "cicd_in_progress", "cicd_done"}:
            raise ValueError("精简版尚未进入编码阶段")
        lite_view(base, record, report)
    elif workflow_template_uses_main_chain(mode):
        ledger = read_code_dialogues(base)
        if cache.get("session") != ledger.get("id"):
            cache.clear()
        standard_view(base, record, report, cache.setdefault("heads", {}))
        thread = os.environ.get("SESSION_ID")
        if payload is not None and thread:
            allowed = set()
            for u in report["units"]:
                entry = ledger["batches"][u["batch"]]
                if u["fix"]:
                    fix = read_batch_fix(base, u["fix"])
                    if fix.get("threadId") == thread and fix.get("status") == "completed":
                        allowed.add(u["id"])
                elif entry.get("threadId") == thread:
                    allowed.add(u["id"])
    else:
        raise ValueError("当前模板没有可用的检视适配器")
    report["scope"] = digest([str(base), mode, report["session"]])
    if cache.get("session") != report["session"]:
        cache.pop("notes", None)
    cache["session"] = report["session"]
    for row in report["files"]:
        row["key"] = digest([report["basis"], row["repo"], row["path"], row["version"],
                             row["kind"], row.get("oldPath"), row["reason"]])
    report["revision"] = digest([report["scope"], report["basis"], report["units"],
                                 [f["key"] for f in report["files"]]])
    _items(report, cache, payload, allowed)
    return report


def _write(directory, name, data):
    path = lite._safe_path(directory, name)
    content = data.encode("utf-8")
    if not path.exists() or path.read_bytes() != content:
        _atomic_write_bytes(path, content)


def _publish(directory, report):
    md = markdown(report)
    try:
        page = html_page(report)
    except Exception:
        import html
        page = ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
                'content="default-src \'none\'; base-uri \'none\'; form-action \'none\'"><pre>' + html.escape(md) + '</pre>')
        print("检视图渲染失败，已保留文字路线", file=sys.stderr)
    _write(directory, "INDEX.md", md)
    _write(directory, "index.html", page)


def refresh(workspace, feature, payload=None, *, invalidate=False, rebuild=False):
    base = lite.feature_base(workspace, feature)
    if not base.is_dir():
        raise ValueError("Feature 目录不存在")
    directory = lite._safe_path(base, DIRECTORY)
    if invalidate and not directory.exists():
        return {}
    directory.mkdir(exist_ok=True)
    with FileLock(lite._safe_path(directory, ".lock"), timeout=3):
        cache_path = lite._safe_path(directory, ".inputs.json")
        if invalidate:
            _write(directory, ".inputs.json", "{}")
            _publish(directory, dict(feature=feature, mode="", phase="已回退", files=[], items=[], units=[],
                                     criteria=[], warnings=["旧版检视已失效，重新开工后更新。"], scope="", revision=""))
            return {}
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.is_file() else {}
            if not isinstance(cache, dict):
                raise ValueError("检视缓存格式不正确")
        except ValueError:
            if not rebuild:
                raise
            cache = {}
        stamp = _stamp(base)
        try:
            report = _build(workspace, base, cache, payload)
        except lite.LiteError as exc:
            if not payload and stamp == _stamp(base):
                _publish(directory, dict(feature=feature, mode="lite-v1", phase="比较失效", files=[],
                                         items=[], units=[], criteria=[], warnings=[clean(exc)], scope="", revision=""))
            raise
        if stamp != _stamp(base) or active_batch_fix(base, hydrate=False):
            raise ValueError("执行版本已变化，放弃过期更新")
        _write(directory, ".inputs.json", json.dumps(cache, ensure_ascii=False, sort_keys=True))
        _publish(directory, report)
        return report


def _fields(value, keys):
    return {key: value[key] for key in keys if key in value}


def _cli_result(report, directory, compact=False, targets=(), payload=None, anchors=False):
    result = dict(ok=True, path=str(directory / "index.html"), phase=report["phase"], revision=report["revision"])
    if compact and payload is not None:
        result["accepted"] = len(payload["notes"])
        if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) >= 1023:
            # Keep the acknowledgement bounded even on deeply nested workspaces.
            result["path"] = DIRECTORY + "/index.html"
        return result
    if compact:
        result["scenes"] = list(dict.fromkeys(s["title"] for s in report["scenes"] if s["title"] != "未归组"))
    else:
        result.update(markdown=str(directory / "INDEX.md"), criteria=report["criteria"], logic=guidance(report),
                      units=[_fields(u, UNIT_KEYS) for u in report["units"]])
    selected = set(targets)
    result["files"] = []
    for f in report["files"]:
        if compact and selected and f["path"] not in selected and f["repo"] + ":" + f["path"] not in selected:
            continue
        row = _fields(f, LOCATOR_KEYS if compact else FILE_KEYS)
        if not compact and "additional" in f:
            row["additional"] = [_fields(hit, FOCUS_KEYS) for hit in f["additional"]]
        row["changedLines"] = changed_ranges(f)
        if compact and anchors:
            row["anchorCandidates"] = [
                {key: value for key, value in candidate.items()
                 if key in ("side", "startLine", "endLine", "symbol", "role")}
                for candidate in anchor_candidates_for(f, 24)
            ]
        result["files"].append(row)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "rebuild"))
    parser.add_argument("--notes", action="store_true", help="从 stdin 读取绑定当前差异的 JSON 说明")
    parser.add_argument("--compact", action="store_true", help="仅返回说明定位或提交回执")
    parser.add_argument("--anchors", action="store_true", help="精简定位中附带有限的锚点候选元数据")
    parser.add_argument("--target", action="append", default=[], help="精简定位只返回相对路径或 仓库:相对路径，可重复")
    parser.add_argument("--workspace")
    parser.add_argument("--feature")
    args = parser.parse_args(argv)
    try:
        if args.target and not args.compact:
            raise ValueError("--target 需要 --compact")
        workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
        payload = read_object_stdin() if args.notes else None
        report = refresh(workspace, feature, payload, rebuild=args.action == "rebuild")
        directory = lite.feature_base(workspace, feature) / DIRECTORY
        result = _cli_result(report, directory, args.compact, args.target, payload, args.anchors)
    except Exception as exc:
        result = {"ok": False, "error": clean(exc)}
    print(json.dumps(result, ensure_ascii=not args.compact, separators=(",", ":")))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
