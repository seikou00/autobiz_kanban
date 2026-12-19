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
from hooks import lite_delivery as lite
from hooks.code_dialogue_ownership import active_batch_fix, read_batch_fix, read_code_dialogues
from hooks.evidence_kernel import FileLock, _atomic_write_bytes
from hooks.json_writer_common import read_object_stdin, resolve_feature, resolve_workspace
from hooks.review_changes import clean, digest
from hooks.review_render import html_page, markdown, TYPES
from hooks.review_sources import lite_view, standard_view

DIRECTORY = "review-guide"
NOTE_KEYS = ("label", "question", "before", "after", "trigger", "impact", "ref", "scene", "from", "to", "relation")


def _note(raw, row, report):
    if raw.get("version") != row["version"]:
        raise ValueError("说明对应的版本已变化，请 refresh 后重新定位")
    side = raw.get("side", "new")
    line = raw.get("line")
    if side not in ("old", "new") or type(line) is not int or line < 1:
        raise ValueError("需要 old/new 和有效的变更行")
    if not any((old if side == "old" else new) == line and not (old and new)
               for hunk in row["hunks"] for old, new, _ in hunk):
        raise ValueError("说明必须定位到当前差异中的增删行")
    note = {k: clean(raw.get(k, ""), 80 if k in ("scene", "from", "to", "label", "relation") else 280)
            for k in NOTE_KEYS}
    if not all(note[k] for k in ("label", "question", "before", "after")):
        raise ValueError("需要标题、问题、旧行为与新行为")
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
        notes = saved.get(row["key"], [])
        if notes:
            items.extend(dict(note, file=idx, source="AI 说明") for note in notes)
        for focus in [row, *row.get("additional", [])]:
            if notes and (focus["level"] > 0 or any(
                    n["level"] == 0 and n["line"] == focus["line"] and n["side"] == focus["side"] for n in notes)):
                continue
            number, side = focus["line"], focus["side"]
            if not number:
                for hunk in row["hunks"]:
                    changed = next(((old, new) for old, new, _ in hunk if not (old and new)), None)
                    if changed:
                        number = changed[1] or changed[0]
                        side = "new" if changed[1] else "old"
                        break
            items.append(dict(file=idx, label=focus["label"], question=focus["question"], line=number,
                              side=side, level=focus["level"], source="规则提示" if focus["level"] < 2 else "待说明",
                              diagram="flow", scene="变更阅读路线", order=idx))
    items.sort(key=lambda i: (i["level"], i["order"], i["file"]))
    for i, item in enumerate(items, 1):
        item["key"] = digest([files[item["file"]]["key"], {k: v for k, v in item.items() if k not in ("file", "order")}])
        item["number"] = i
    report["items"] = items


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
    elif mode == "standard":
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
        page = '<!doctype html><meta charset="utf-8"><pre>' + html.escape(md) + '</pre>'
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "rebuild"))
    parser.add_argument("--notes", action="store_true", help="从 stdin 读取绑定当前差异的 JSON 说明")
    parser.add_argument("--workspace")
    parser.add_argument("--feature")
    args = parser.parse_args(argv)
    try:
        workspace, feature = resolve_workspace(args.workspace), resolve_feature(args.feature)
        payload = read_object_stdin() if args.notes else None
        report = refresh(workspace, feature, payload, rebuild=args.action == "rebuild")
        directory = lite.feature_base(workspace, feature) / DIRECTORY
        result = dict(ok=True, path=str(directory / "index.html"), markdown=str(directory / "INDEX.md"),
                      phase=report["phase"], revision=report["revision"], criteria=report["criteria"],
                      units=report["units"], files=[{k: v for k, v in f.items() if k != "hunks"}
                                                    for f in report["files"]])
    except Exception as exc:
        result = {"ok": False, "error": clean(exc)}
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
