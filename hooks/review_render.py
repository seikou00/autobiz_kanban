"""Render one evidence projection as portable Markdown and an offline drill-down."""
from __future__ import annotations

import html
import json
from pathlib import Path
import re

TYPES = {"flow": "流程图", "sequence": "时序图", "state": "状态图", "class": "类图", "er": "实体关系图"}


def _text(value):
    return re.sub(r"([\\`*_\[\]()|#!~])", r"\\\1", html.escape(" ".join(str(value).split()), quote=False))


def _label(value):
    return re.sub(r"[^\w\u4e00-\u9fff .，。、/+-]", " ", value)[:44].strip() or "节点"


def _diagram(items):
    kind = items[0]["diagram"]
    explicit = [item for item in items if item.get("from")]
    if not explicit:
        lines = ["flowchart LR"]
        for n, item in enumerate(items):
            lines.append(f'    N{n}["{item["number"]} · {_label(item["label"])}"]')
            if n:
                lines.append(f"    N{n-1} -.-> N{n}")
        return lines
    lines = [{"flow": "flowchart TD", "sequence": "sequenceDiagram", "state": "stateDiagram-v2",
              "class": "classDiagram", "er": "erDiagram"}[kind]]
    names = list(dict.fromkeys(item[k] for item in explicit for k in ("from", "to")))
    for n, name in enumerate(names):
        label = _label(name)
        if kind == "er":
            lines.append(f'    E{n}["{label}"]')
        else:
            lines.append("    " + {"flow": f'N{n}["{label}"]', "sequence": f"participant N{n} as {label}",
                                  "class": f'class N{n}["{label}"]', "state": f'state "{label}" as N{n}'}[kind])
    for item in explicit:
        a, b = names.index(item["from"]), names.index(item["to"])
        label = str(item["number"]) + " " + _label(item.get("relation") or item["label"])
        if kind == "er":
            lines.append(f'    E{a} {item["cardinality"]} E{b} : "{label}"')
        elif kind == "flow":
            lines.append(f'    N{a} -. "{label}" .-> N{b}')
        else:
            arrow = {"sequence": "-->>", "state": "-->", "class": "..>"}[kind]
            lines.append(f"    N{a} {arrow} N{b} : {label}")
    return lines


def _scenes(report):
    groups = {}
    for item in report["items"]:
        groups.setdefault((item.get("scene") or "业务变化", item["diagram"]), []).append(item)
    for (scene, diagram), items in groups.items():
        items.sort(key=lambda item: item["order"])
        for i in range(0, len(items), 7):
            yield scene, diagram, items[i:i+7]


def markdown(report):
    files = report["files"]
    items = report["items"]
    priority = [i for i in items if i["level"] < 2]
    lines = ["# 代码检视 · " + _text(report["feature"]), "",
             f'{report["phase"]} · {_text(report["mode"])} · {len(files)} 个文件 · {len(priority)} 处建议检视',
             "", "[打开本地交互页](index.html)", ""]
    lines.extend(_text(s) for s in report["warnings"])
    if report.get("goal"):
        lines.extend([_text(report["goal"]), ""])
    if priority:
        lines += ["## 建议先看", ""]
        for item in priority[:3]:
            n = item["number"]
            lines.append(f'- [{n} · {_text(item["question"])}](#review-{n})')
        if len(priority) > 3:
            lines.append(f"- 另有 {len(priority)-3} 处，见下方完整清单。")
    for scene, kind, group in _scenes(report):
        explicit = any(i.get("from") for i in group)
        if not explicit and len(group) == 1:
            continue
        lines += ["", f"### {_text(scene)} · {TYPES[kind]}", "",
                  "AI 整理的关系，需对照代码确认。" if explicit else "虚线表示建议阅读顺序，不代表实际调用。", "",
                  "```mermaid", *_diagram(group), "```", ""]
    if items:
        lines += ["", "## 完整检视清单"]
    for item in items:
        f = files[item["file"]]
        pos = f' · {"旧" if item["side"]=="old" else "新"} L{item["line"]}' if item["line"] else ""
        name = (f["oldPath"] + " → " if f.get("oldPath") else "") + f["path"]
        n = item["number"]
        lines += ["", f'<a id="review-{n}"></a>', "",
                  f'### {n} · {_text(item["label"])} · {item["source"]}', "",
                  f'{f["kind"]} · {_text(f["repo"])} / {_text(name)}{pos} · {_text(", ".join(f["units"]))}', "",
                  "**" + _text(item["question"]) + "**", ""]
        if item.get("from"):
            lines.append(f'- {_text(item["from"])} → {_text(item["to"])} · {_text(item["relation"])}')
        for k, label in [("before", "改前"), ("after", "改后"), ("trigger", "触发"), ("impact", "影响"), ("ref", "依据")]:
            if item.get(k):
                lines.append(f"- {label}　{_text(item[k])}")
        if f["reason"]:
            lines.append("- " + _text(f["reason"]))
    lines.extend(["", "## 验收依据与验证记录", ""])
    lines.extend("- " + _text(c) for c in report["criteria"])
    if report.get("review"):
        lines += ["", "自审　" + _text(report["review"])]
    for u in report["units"]:
        lines += ["", f'### {_text(u.get("batch", ""))} {_text(u["id"])} · {_text(u["title"])}', "",
                  f'{_text(u["status"])} · {_text(u["repo"])}', ""]
        for label, key in [("依据", "refs"), ("验证", "checks"), ("计划验证", "tests"), ("依赖", "dependsOn"),
                           ("复用依据", "supporting"), ("复核", "review"), ("记录", "evidence"), ("回执", "receipt")]:
            value = u.get(key)
            if value:
                lines.append(f'- {label}　{_text(" / ".join(value) if isinstance(value, list) else value)}')
    if files:
        lines.extend(["", "命令结果仅说明对应检查的执行情况，未证实的业务分支仍需确认。"])
    return "\n".join(lines) + "\n"


def html_page(report):
    template = Path(__file__).with_name("review_guide.html").read_text(encoding="utf-8")
    data = json.dumps(report, ensure_ascii=True, separators=(",", ":")).replace("<", r"\u003c")
    return template.replace("/*REVIEW_DATA*/", data, 1)
