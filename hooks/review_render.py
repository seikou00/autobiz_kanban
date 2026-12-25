"""Render one evidence projection as portable Markdown and an offline drill-down."""
from __future__ import annotations

from collections import defaultdict
import html
import json
from pathlib import Path
import re

from hooks.review_changes import analyzed_hunks
from hooks.review_anchors import effective_behavior
from hooks.review_logic import logic_view
from hooks.review_projection import reading_view

TYPES = {"flow": "流程图", "sequence": "时序图", "state": "状态图", "class": "类图", "er": "实体关系图"}


def _text(value):
    return re.sub(r"([\\`*_\[\]()|#!~])", r"\\\1", html.escape(" ".join(str(value).split()), quote=False))


def _label(value):
    return re.sub(r"[^\w\u4e00-\u9fff .，。、/+-]", " ", value)[:44].strip() or "节点"


def _expression(value):
    # Stripping !, > or < would invert or erase the condition shown in a graph.
    return re.sub(r"[^\w .]", lambda m: f"#{ord(m[0])};", value)


def _diagram(items):
    kind = items[0].get("diagram", "flow")
    explicit = [item for item in items if item.get("from") and item.get("to")]
    lines = [{"flow": "flowchart TD", "sequence": "sequenceDiagram", "state": "stateDiagram-v2",
              "class": "classDiagram", "er": "erDiagram"}[kind]]
    names = list(dict.fromkeys(item[k] for item in explicit for k in ("from", "to")))
    ids = {name: n for n, name in enumerate(names)}
    for name, n in ids.items():
        label = _expression(name) if kind == "flow" else _label(name)
        if kind == "er":
            lines.append(f'    E{n}["{label}"]')
        else:
            lines.append("    " + {"flow": f'N{n}["{label}"]', "sequence": f"participant N{n} as {label}",
                                  "class": f'class N{n}["{label}"]', "state": f'state "{label}" as N{n}'}[kind])
    for item in explicit:
        a, b = ids[item["from"]], ids[item["to"]]
        edge = " · ".join(filter(None, (item.get("branch"), item.get("relation")))) or item["label"]
        label = _expression(edge) if kind == "flow" else _label(edge)
        if kind == "er":
            lines.append(f'    E{a} {item["cardinality"]} E{b} : "{label}"')
        elif kind == "flow":
            lines.append(f'    N{a} -->|"{label}"| N{b}')
        else:
            arrow = {"sequence": "-->>", "state": "-->", "class": "..>"}[kind]
            lines.append(f"    N{a} {arrow} N{b} : {label}")
    return lines


STATUS = {"failed": "失败", "stale": "已过期", "interrupted": "运行中或中断", "missing": "未记录验证",
          "pending": "待验证", "skipped": "按策略跳过编译", "registered": "前端回检已登记", "passed": "命令通过"}
REFS = (("specRefs", "需求依据"), ("designRefs", "设计依据"), ("decisionIds", "决策依据"))


def _view(report):
    """Only direct legacy callers need a projection. Both publishers share the built one."""
    if (not isinstance(report.get("scenes"), list) or not isinstance(report.get("summaryItems"), list)
            or not isinstance(report.get("summaryFlows"), dict)
            or any("unitIds" not in s or s["key"] not in report["summaryFlows"] for s in report["summaryItems"])):
        report = dict(report, files=[dict(f, hunks=analyzed_hunks(f)) for f in report["files"]])
        report.update(logic_view(report))
        report["reading"] = reading_view(report)
    elif not report.get("reading"):
        report = dict(report, reading=reading_view(report))
    return report


def _location(f, item):
    anchor = item.get("anchor") or item.get("resolvedAnchor")
    if anchor:
        side = "旧" if anchor.get("side") == "old" else "新"
        start, end = anchor.get("startLine"), anchor.get("endLine", anchor.get("startLine"))
        span = f"L{int(start)}" if start == end else f"L{int(start)}-L{int(end)}"
        pos = f" · {side} {span}"
        if anchor.get("symbol"):
            pos += " · " + _text(anchor["symbol"])
    else:
        pos = f' · {"旧" if item.get("side") == "old" else "新"} L{int(item["line"])}' if item.get("line") else ""
    name = (f["oldPath"] + " → " if f.get("oldPath") else "") + f["path"]
    reason = " · " + _text(f["reason"]) if f.get("reason") else ""
    return f'{_text(f.get("kind", "变更"))} · {_text(f.get("repo", ""))} / {_text(name)}{pos}{reason}'


def _anchor(item):
    return f'<a id="review-{int(item["number"])}"></a>'


def _fold(title, lines):
    return ["", "<details>", f"<summary>{title}</summary>", "", *lines, "", "</details>", ""]


def _short(value, limit=80):
    return _text(value[:limit] + ("…" if len(value) > limit else ""))


def _overview_lines(report):
    info = report["reading"]["overview"]
    counts = [f'{info["fileCount"]} 个文件', *(f'{v["count"]} {_text(v["label"])}' for v in info["breakdown"]),
              f'{info["sceneCount"]} 个业务场景']
    lines = ["# 代码检视 · " + _text(report["feature"]), "",
             " · ".join(filter(None, (_text(report["phase"]), _text(report["mode"]), *counts))), "",
             "[打开本地交互页](index.html) · 静态快照，已看状态保存在交互页。", ""]
    lines.extend("> **注意**　" + _text(w) for w in report.get("warnings", []))
    if info["restricted"]:
        lines.append(f'> **预览受限**　{info["restricted"]} 个文件的差异不完整或定位已过期，详见文件说明。')
    if report.get("goal"):
        lines.extend(["", "**需求目标**　" + _short(report["goal"], 120)])
    return lines


def _highlight_lines(report, reading, by_key):
    lines = ["", "## 先看重点", ""]
    for n, h in enumerate(reading["highlights"], 1):
        i = by_key[h["primaryKey"]]
        behavior = effective_behavior(i, report["files"][i["file"]])
        if behavior == "added":
            summary = "新增行为　" + _short(i.get("after") or "未记录新增行为", 54)
        elif behavior == "removed":
            summary = "移除行为　" + _short(i.get("before") or "未记录移除行为", 54)
        else:
            summary = _short(i.get("before") or "未记录改前行为", 54) + " → " + _short(i.get("after") or "未记录改后行为", 54)
        lines += [f'{n}. **[{_short(i["question"])}](#review-{int(i["number"])})**  ',
                  f'   {summary}', ""]
    if not reading["highlights"]:
        lines.append("暂无可提炼的业务决定。请按验证记录和实际差异检视。")
    if reading["remainingCount"]:
        lines.append(f'另有 [{reading["remainingCount"]} 个问题](#more-questions) 可按场景和文件查看。')
    return lines


def _verification_lines(reading):
    verification = reading["verification"]
    counts, gaps = verification["counts"], verification["gaps"]
    summary = " · ".join(f"{label} {counts[k]}" for k, label in STATUS.items() if counts.get(k))
    lines = ["", "## 验证情况", "", summary or "未记录验证"]
    if gaps:
        tail = f" 等 {len(gaps)} 项" if len(gaps) > 4 else ""
        lines.extend(["", "**待核实**　" + _text("、".join(gaps[:4])) + tail])
    lines += ["", "编译和命令结果仅代表对应检查。计划验证与自审不能证明业务分支已经通过。"]
    return lines


def _decision_lines(report, item, *, elevated=False):
    file = report["files"][item["file"]]
    behavior = effective_behavior(item, file)
    before, after = item.get("before") or "未记录改前行为", item.get("after") or "未记录改后行为"
    priority = "优先核对 · " if elevated else ""
    question = _text(item.get("question") or item["label"])
    lines = ["", f'{_anchor(item)}**{int(item["number"]):02d}　{priority}{question}**  ']
    if behavior == "added":
        if item.get("context") or item.get("before"):
            lines.append(("背景　" if item.get("context") else "原有缺口　") +
                         _text(item.get("context") or item.get("before")) + "  ")
            lines.append("新增实现　" + _text(item.get("after") or "未记录新增行为") + "  ")
        else:
            lines.append("新增行为　" + _text(item.get("after") or "未记录新增行为") + "  ")
    elif behavior == "removed":
        lines.append("移除行为　" + _text(item.get("before") or "未记录移除行为") + "  ")
    else:
        lines.append(f'改前　{_text(before)} → **改后**　{_text(after)}  ')
    if item.get("impact"):
        lines.append("影响　" + _text(item["impact"]) + "  ")
    lines.append(_location(file, item))
    extra = [f'- {label}　{_text(item[k])}' for k, label in
             (("trigger", "触发"), ("branch", "分支"), ("ref", "依据")) if item.get(k)]
    if item.get("from") and item.get("to"):
        extra.append("- 说明中的关系　" + _text(item["from"]) + " → " + _text(item["to"]) +
                     (" · " + _text(item["relation"]) if item.get("relation") else ""))
    if anchor := (item.get("anchor") or item.get("resolvedAnchor")):
        side_index = 0 if anchor.get("side") == "old" else 1
        rows = [row for hunk in file.get("hunks", []) for row in hunk
                if row and row[side_index] and anchor["startLine"] <= row[side_index] <= anchor["endLine"]]
        if rows:
            source_lines = [str(row[2]) for row in rows[:16]]
            longest_fence = max((len(run) for text in source_lines for run in re.findall(r"`+", text)), default=2)
            fence = "`" * max(3, longest_fence + 1)
            snippet = ["代码上下文", fence + "text"]
            for row, source in zip(rows[:16], source_lines):
                snippet.append(f'{row[side_index]:>5} | {source}')
            if len(rows) > 16:
                snippet.append("…")
            snippet.append(fence)
            extra.extend(snippet)
    if extra:
        lines += _fold(_text(item["label"]) + " · 展开说明与依据", extra)
    return lines


def _scene_lines(report, by_key, emitted):
    reading = report["reading"]
    lines = []
    core = set(reading["coreFiles"])
    highlights = {h["primaryKey"] for h in reading["highlights"]}
    elevated = {idx for group in reading["fileGroups"] for idx in group["elevatedFiles"]}
    for scene in reading["sceneGroups"]:
        if not lines:
            lines += ["", "## 业务变化", ""]
        lines += ["", "### " + _text(scene["title"]), ""]
        primary = scene["primaryView"]
        for index in [primary, *(i for i in range(len(scene["views"])) if i != primary)]:
            view = scene["views"][index]
            members = [by_key[k] for k in view["itemKeys"] if k in by_key]
            if not members:
                continue
            if view["display"] == "graph":
                block = [f'**{TYPES[view["diagram"]]}** · 按实现说明整理，未证明运行时顺序', "",
                         "```mermaid", *_diagram(members), "```", ""]
            else:
                block = ["**阅读步骤** · 关系不完整或不适合绘图，以下顺序不代表调用关系。", ""]
                if not any(i["file"] in core for i in members):
                    block.append(f'本组 {len(members)} 处说明见[配套改动](#review-{int(members[0]["number"])})。')
            decisions = [i for i in members if i["file"] in core and i["number"] not in emitted]
            # An entire scene can be authored at level 0. Reserve space for real
            # priorities even when they occur late or in a secondary diagram.
            visible = {i["key"] for i in decisions if i["key"] in highlights or i["file"] in elevated}
            if index == primary:
                lines.extend(block)
                block = []
                for i in decisions:
                    if len(visible) >= 3:
                        break
                    visible.add(i["key"])
            for i in decisions:
                target = lines if i["key"] in visible else block
                target.extend(_decision_lines(report, i, elevated=i["file"] in elevated))
                emitted.add(i["number"])
            if block:
                title = (f"其余 {len(decisions) - len(visible)} 个检视点" if index == primary
                         else "补充说明 · " + TYPES[view["diagram"]])
                lines.extend(_fold(title, block))
    return lines


def _supporting_lines(report, by_file, emitted):
    lines = []
    for group in report["reading"]["fileGroups"]:
        if not lines:
            lines += ["", "## 配套改动", ""]
        title = f'{_text(group["title"])} · {len(group["files"])} 个文件'
        for idx in group["elevatedFiles"]:
            if any(i.get("source") == "AI 说明" and i["number"] in emitted for i in by_file[idx]):
                continue
            first = next(iter(by_file[idx]), None)
            name = _text(report["files"][idx]["path"])
            link = f'[{name}](#review-{int(first["number"])})' if first else name
            lines.append(f'- **优先核对**　{link} · {_text(report["files"][idx].get("reason") or group["title"])}')
        body = []
        for part, indices in group.get("parts", {"": group["files"]}).items():
            if part:
                body += ["", f'**{_text(part)}** · {len(indices)} 个文件', ""]
            for idx in indices:
                f = report["files"][idx]
                members = [i for i in by_file[idx] if i["number"] not in emitted]
                if not members:
                    first = next(iter(by_file[idx]), None)
                    location = _location(f, {})
                    body.append(f'- [{location}](#review-{int(first["number"])})' if first else "- " + location)
                for i in members:
                    emitted.add(i["number"])
                    if i.get("source") == "AI 说明":
                        body.extend(_decision_lines(report, i))
                    else:
                        body.append(f'- {_anchor(i)}{_location(f, i)} · {_text(i["label"])}')
        directory = group["directory"]
        location = group["repo"] if directory == "." else group["repo"] + "/" + directory
        lines += _fold(title + " · " + _text(location), body)
    return lines


def _rule_lines(report, by_key, emitted, high):
    lines, rest = [], []
    for group in report["reading"]["ruleGroups"]:
        if group["unexplainedHighRisk"] != high:
            continue
        members = [by_key[k] for k in group["itemKeys"] if k in by_key and by_key[k]["number"] not in emitted]
        if not members:
            continue
        first = members[0]
        title = f'{_text(group["label"])} · {len(members)} 处'
        locations = []
        for i in members:
            emitted.add(i["number"])
            scene = i.get("scene")
            suffix = " · 场景 " + _text(scene) if scene and scene != "变更阅读路线" else ""
            locations.append(f'- {_anchor(i)}{_location(report["files"][i["file"]], i)}{suffix}')
        if high:
            if not lines:
                lines += ["", "## 规则待核对", "", "关键词命中仅用于定位，尚未确认存在缺陷。"]
            lines += ["", f'**[{title}](#review-{int(first["number"])})**　{_text(first["question"])}', "", locations[0]]
            if len(locations) > 1:
                rest += _fold(f'{_text(group["label"])} · 其余 {len(locations)-1} 处', locations[1:])
        else:
            lines += _fold(title, [_text(first.get("question", "")), "", *locations])
    return lines + rest


def _summary_lines(report, summary):
    ids = "、".join(summary["unitIds"])
    goal, scope, checks = report["summaryFlows"][summary["key"]]
    lines = ["", "### " + (_text(ids) + " · " if ids else "") + "实现线索 · 自动摘要（非运行时调用链）", "",
             f'{_short(goal)} · {_text(scope)}', "", "验证　" + _short(checks, 120), ""]
    clues = summary["clues"]
    for n, c in enumerate(clues):
        if n == 4:
            lines += ["", "<details>", f"<summary>其余 {len(clues)-4} 条线索</summary>", ""]
        # Use a Markdown-safe numeric entity for negation, including removed conditions.
        condition = _text(c["label"]).replace(r"\!", "&#33;")
        result = " → " + _text(c["result"]) if c["result"] else ""
        lines.append(f'- {"移除" if c["side"] == "old" else "新增"}{_text(c["kind"])} · '
                     f'{condition}{result} · {_location(report["files"][c["file"]], c)}')
    if len(clues) > 4:
        lines.extend(["", "</details>", ""])
    return lines


def _evidence_lines(report):
    details = report.get("sourceDetails", {})
    body = ["- " + _text(c) for c in report.get("criteria", [])]
    if report.get("goal"):
        body += ["", "需求目标　" + _text(report["goal"])]
    if report.get("fix"):
        body += ["", "修复记录　" + _text(report["fix"])]
    seen = set()
    for unit in report.get("units") or []:
        info = details.get("units", {}).get(unit["id"], {})
        body += ["", "### " + " · ".join(_text(unit[k]) for k in ("batch", "id", "title") if unit.get(k)),
                 "", " · ".join(_text(unit[k]) for k in ("status", "repo") if unit.get(k)), ""]
        refs = info.get("refs")
        for key, label in REFS if refs else (("refs", "依据"),):
            values = (refs or unit).get(key, [])
            for offset in range(0, len(values), 4):
                body.append(f'- {label}　{_text("、".join(values[offset:offset+4]))}')
        for key, label in (("checks", "验证"), ("tests", "计划验证"), ("dependsOn", "依赖"), ("supporting", "复用依据"),
                           ("evidence", "记录"), ("receipt", "回执"), ("head", "比较起点")):
            value = unit.get(key) or ("未记录验证" if key == "checks" else "")
            if value:
                body.append(f'- {label}　{_text(" / ".join(value) if isinstance(value, list) else value)}')
        if not info.get("reviewKey") and unit.get("review") and unit["review"] not in seen:
            body.append("- 复核　" + _text(unit["review"]))
            seen.add(unit["review"])
    for key, review in details.get("reviews", {}).items():
        text, preview = review["text"], review["preview"]
        title = "交付自审 · " + _text(key) + "　" + _text(preview)
        body += _fold(title, [_text(text)]) if text != preview else ["", title]
    if report.get("review") and not details.get("reviews"):
        body += ["", "交付自审　" + _text(report["review"])]
    return ["", "## 验收依据与验证记录", *_fold("展开验证回执与任务证据", body)]


def markdown(report):
    report = _view(report)
    reading = report["reading"]
    by_key = {i["key"]: i for i in report["items"]}
    by_file, emitted = defaultdict(list), set()
    for i in report["items"]:
        by_file[i["file"]].append(i)
    lines = [*_overview_lines(report), *_highlight_lines(report, reading, by_key), *_verification_lines(reading),
             *_rule_lines(report, by_key, emitted, True)]
    if reading["remainingKeys"]:
        links = [f'- [{_text(i["question"])}](#review-{int(i["number"])})'
                 for i in (by_key[k] for k in reading["remainingKeys"])]
        lines += ["", '<a id="more-questions"></a>', *_fold("其余问题与定位", links)]
    lines += _scene_lines(report, by_key, emitted)
    lines += _supporting_lines(report, by_file, emitted)
    auto = []
    for summary in report["summaryItems"]:
        auto += _summary_lines(report, summary)
    auto += _rule_lines(report, by_key, emitted, False)
    for i in report["items"]:
        if i["number"] not in emitted:
            auto += _decision_lines(report, i)
    for idx, f in enumerate(report["files"]):
        if idx not in by_file:
            auto.append("- " + _location(f, {}))
    if auto:
        lines += ["", "## 自动检查与实现线索", *auto]
    lines += _evidence_lines(report)
    return "\n".join(line for n, line in enumerate(lines) if line or (n and lines[n-1])) + "\n"


def _html_payload(report):
    """One copy of each source row, note, receipt and review. Navigation carries references."""
    report = _view(report)
    reading = report["reading"]
    source = report.get("sourceDetails", {})
    reviews = dict(source.get("reviews", {}))
    details, units = {}, []
    for original in report.get("units") or []:
        u = dict(original)
        info = {k: v for k, v in source.get("units", {}).get(u["id"], {}).items() if k != "verification"}
        if info.get("refs"):
            u.pop("refs", None)
        review = u.pop("review", "")
        if review and not info.get("reviewKey"):
            key = "legacy:" + str(u.get("fix") or u.get("batch") or u["id"])
            if key in reviews and reviews[key]["text"] != review:
                key += ":" + u["id"]
            reviews[key] = dict(text=review, preview=review[:120])
            info["reviewKey"] = key
        if info:
            details[u["id"]] = info
        units.append(u)
    data = {k: report[k] for k in ("feature", "mode", "phase", "scope", "revision", "goal", "fix",
                                  "criteria", "warnings", "items") if k in report}
    if report.get("review") and not source.get("reviews"):
        data["review"] = report["review"]
    fields = ("repo", "path", "oldPath", "key", "version", "kind", "units", "reason", "stale", "fixChange", "hunks")
    data["files"] = [{k: f[k] for k in fields if k in f} for f in report["files"]]
    data["units"] = units
    data["sourceDetails"] = dict(reviews=reviews, units=details)
    data["reading"] = {k: v for k, v in reading.items() if k != "autoSummaries"}
    data["summaryItems"] = [dict(key=s["key"], unitIds=s["unitIds"], files=s["files"], clues=s["clues"],
                                 scope=report["summaryFlows"][s["key"]][1]) for s in report["summaryItems"]]
    return data


def html_page(report):
    template = Path(__file__).with_name("review_guide.html").read_text(encoding="utf-8")
    data = json.dumps(_html_payload(report), ensure_ascii=True, separators=(",", ":")).replace("<", r"\u003c")
    return template.replace("/*REVIEW_DATA*/{}", data, 1)
