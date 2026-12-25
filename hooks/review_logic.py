"""Read-only implementation views over already bounded, safe review evidence."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import PurePosixPath
import re

from hooks.review_changes import analysis_for, clean
from hooks.review_anchors import _anchor_index, anchor_needs_range, infer_anchor_range

# Use literal statements only. Never infer a call across files or an else branch.
_ROUTE = re.compile(r'@(Get|Post|Put|Delete|Patch|Request)Mapping\(\s*(?:(?:path|value)\s*=\s*)?"([/\w.{}-]+)"')
_MODIFIERS = {"public", "protected", "private", "static", "final", "async", "export"}
_FUNCTION = re.compile(r'(?:(?:async|export)\s+)*(?:def|function|func)\s+(\w+)\s*\(')
_GUARD = re.compile(r'if\s*\(([^;{}]{1,100})\)\s*\{?\s*(return|throw)\s+([^;{}]{1,100});\s*\}?$')
_SQL = re.compile(r'(create table|alter table|insert into|update|delete from)\s+(?:if not exists\s+)?([\w.]+)\b', re.I)
_TYPES = {"create table": "新建表", "alter table": "调整表", "insert into": "写入", "update": "更新", "delete from": "删除记录"}
_ACTIONS = ("条件分支", "接口", "数据操作", "返回值", "方法")


def _fact(text, suffix):
    if suffix == ".sql":
        if match := _SQL.match(text):
            return "数据操作", _TYPES[match[1].lower()] + " " + match[2], ""
        return None
    if suffix not in {".java", ".kt", ".js", ".ts", ".tsx", ".jsx", ".py", ".go", ".cs"}:
        return None
    if match := _ROUTE.match(text):
        return "接口", (match[1].upper() if match[1] != "Request" else "映射") + " " + match[2], ""
    if suffix == ".py":
        guard = re.fullmatch(r"if\s+([^:;#]{1,100}):\s*(return|raise)\s+([^;#]{1,100})", text)
    elif suffix == ".go":
        guard = re.fullmatch(r"if\s+([^;{}]{1,100}?)\s*\{\s*(return)\s+([^;{}]{1,100}?)\s*\}", text)
    else:
        guard = _GUARD.fullmatch(text)
    if guard:
        return "条件分支", guard[1], ("返回 " if guard[2] == "return" else "抛出 ") + guard[3]
    if match := _FUNCTION.match(text):
        return "方法", match[1] + "()", ""
    prefix, opening, _ = text.partition("(")
    if opening:
        words = prefix.split()
        if (len(words) >= 3 and words[0] in _MODIFIERS and re.fullmatch(r"[\w$]+", words[-1])
                and all(re.fullmatch(r"[\w.<>,?\[\]]+", word) for word in words[1:-1])):
            return "方法", words[-1] + "()", ""
    if match := re.fullmatch(r'return\s+([\w.]+\([^;{}]{0,90}\));?', text):
        return "返回值", match[1], ""
    return None


def _clues(files, indices):
    """Read each requested file once. A context line or hunk gap cannot complete a guard."""
    seen = set()
    buckets = defaultdict(list)
    for idx in dict.fromkeys(indices):
        f = files[idx]
        if f.get("reason") or f.get("stale"):
            continue
        suffix = PurePosixPath(f["path"]).suffix.lower()
        analysis = analysis_for(f)
        lines = analysis.lines
        consumed = -1
        for pos, row in enumerate(lines):
            if not row or pos == consumed:
                continue
            old, new, text = row
            if not text:
                continue
            fact = None
            if text.startswith("if") and pos + 1 < len(lines) and lines[pos + 1]:
                a, b, following = lines[pos + 1]
                if ((a, b) == ((0, new + 1) if new else (old + 1, 0))
                        and re.fullmatch(r"if\s*\([^;{}]{1,100}\)\s*\{?", text)):
                    fact = _fact(text + " " + following, suffix)
                    if fact:
                        consumed = pos + 1
            fact = fact or _fact(text, suffix)
            if not fact:
                continue
            kind, label, result = fact
            side, line = ("new", new) if new else ("old", old)
            identity = (f.get("key", idx), side, line, kind, label, result)
            if identity in seen:
                continue
            seen.add(identity)
            clue = dict(file=idx, side=side, line=line, kind=kind,
                        label=clean(label), result=clean(result))
            anchor = analysis.anchors.get((side, line))
            if anchor is None and anchor_needs_range(text):
                if analysis.anchor_index is None:
                    analysis.anchor_index = _anchor_index(f)
                anchor = infer_anchor_range(f, line, side, indexed=analysis.anchor_index)
                if anchor:
                    analysis.anchors[side, line] = anchor
            if anchor:
                clue["anchor"] = anchor
            buckets[side, kind].append(clue)
    return [c for side in ("new", "old") for kind in _ACTIONS for c in buckets[side, kind]]


_ACTION_NODE = ("校验", "验证", "接受", "拒绝", "保存", "检查", "提交", "返回", "判断", "写入", "删除", "跳转",
                "validate ", "check ", "return ", "accept ", "reject ", "save ")


def _graph_quality(items, diagram=None):
    """Only explicit edges. Largest weak component is a size measure, never a call chain."""
    neighbors = defaultdict(set)
    edges = set()
    duplicates = total = 0
    suspect = False
    for item in items:
        a, b = item.get("from"), item.get("to")
        if not (a and b):
            continue
        total += 1
        if total > 128 or len(neighbors) + int(a not in neighbors) + int(b != a and b not in neighbors) > 64:
            return dict(display="steps", reason="limit", edgeCount=total, nodeCount=len(neighbors),
                        componentCount=None, mainCoverage=None, duplicateEdges=duplicates, suspiciousClass=suspect)
        if (diagram or item.get("diagram")) == "class":
            suspect |= any(n.lower().startswith(_ACTION_NODE) for n in (a, b))
        edge = (a, b, item.get("branch"), item.get("relation"), item.get("cardinality"))
        if edge in edges:
            duplicates += 1
        edges.add(edge)
        neighbors[a].add(b)
        neighbors[b].add(a)
    pending = set(neighbors)
    components = largest = 0
    while pending:
        stack = [pending.pop()]
        components += 1
        size = 0
        while stack:
            node = stack.pop()
            size += 1
            for other in neighbors[node]:
                if other in pending:
                    pending.remove(other)
                    stack.append(other)
        largest = max(size, largest)
    reason = ("unlinked" if not total else "suspicious-class" if suspect else
              "fragmented" if components > 1 else "large" if len(neighbors) > 9 or total > 12 else "")
    return dict(display="steps" if reason else "graph", reason=reason, edgeCount=total,
                nodeCount=len(neighbors), componentCount=components, mainCoverage=largest / max(1, len(neighbors)),
                duplicateEdges=duplicates, suspiciousClass=suspect)


def logic_view(report):
    """Keep projected scenes, evidence and checks out of item identity and revision."""
    files, units = report["files"], report.get("units") or []
    scenes, noted_files = defaultdict(list), set()
    risks = Counter()
    for item in report["items"]:
        idx = item["file"]
        if item.get("source") == "AI 说明":
            scenes[item.get("scene") or "未归组", item.get("diagram", "flow")].append(item)
            noted_files.add(idx)
        elif item["level"] == 0:
            risks[idx] += 1

    def order(item):
        f = files[item["file"]]
        return item.get("order", 10**9), f["repo"], f["path"], item.get("line", 0)

    business = []
    for (title, diagram), members in scenes.items():
        members.sort(key=order)
        quality = _graph_quality(members, diagram)
        business.append(dict(title=title, diagram=diagram, itemKeys=[i["key"] for i in members],
                             linked=bool(quality["edgeCount"]), quality=quality))
    business.sort(key=lambda s: not s["linked"])
    summaries, flows = [], {}
    changed = defaultdict(list)
    for idx, f in enumerate(files):
        for uid in f.get("units", []):
            changed[uid].append(idx)
    if not units and report.get("goal") and not business:
        changed[None] = list(range(len(files)))
        units = [dict(id=None, title=report["goal"])]
    by_id = {u["id"]: u for u in units}
    eligible = set()
    for unit in units:
        uid = unit["id"]
        indices = changed[uid]
        if not indices:
            continue
        noted = noted_files.intersection(indices)
        uncovered_high = any(risks[idx] for idx in indices if idx not in noted_files)
        # A fully explained unit needs no synthetic explanation. If only some
        # files have notes, retain the unnoted files when a high-risk file is
        # still uncovered. This keeps the projection additive and local.
        if noted and not uncovered_high:
            continue
        eligible.update(idx for idx in indices if idx not in noted_files)

    # Partition by membership, not by task. A shared file has exactly one home,
    # even when each task also has its own independent files.
    shared = defaultdict(list)
    for idx, file in enumerate(files):
        if idx in eligible:
            ids = tuple(dict.fromkeys(uid for uid in file.get("units", []) if uid in by_id))
            shared[ids or (None,)].append(idx)
    for ids, summary_indices in shared.items():
        uid = ids[0]
        key = "synthetic:unit:" + uid if uid is not None else "synthetic:goal"
        if len(ids) > 1:
            key = "synthetic:shared:" + str(summary_indices[0])
        owners = [by_id[i] for i in ids]
        title = "、".join(u.get("title") or u["id"] or "组件变更" for u in owners)
        if report.get("mode") == "lite-v1" and uid is not None:
            title = report.get("goal") or ("组件变更" if title == "." else title)
        checks = [(u["id"] + " · " if len(ids) > 1 else "") + " · ".join(u.get("checks") or ["未记录验证"])
                  for u in owners]
        counts = Counter(files[idx]["kind"] for idx in summary_indices)
        scope = "、".join(f"{kind} {n} 个文件" for kind, n in counts.items())
        summaries.append(dict(key=key, unit=uid, unitIds=[i for i in ids if i is not None], files=summary_indices,
                              refs=list(dict.fromkeys(ref for u in owners for ref in u.get("refs", []))),
                              high=sum(risks[idx] for idx in summary_indices),
                              clues=_clues(files, summary_indices)))
        flows[key] = [title, scope, " · ".join(checks)]
    return dict(scenes=business, summaryItems=summaries, summaryFlows=flows)


def guidance(report):
    """Compact feedback for the Code session. Never claim coverage from a rule match."""
    missing = list(dict.fromkeys(uid for s in report["summaryItems"] for uid in s.get("unitIds", [s["unit"]]) if uid))
    scenes = [s["title"] for s in report["scenes"] if s["title"] != "未归组"]
    result = dict(scenes=list(dict.fromkeys(scenes)), missingUnits=missing,
                  linkedScenes=list(dict.fromkeys(s["title"] for s in report["scenes"] if s["linked"])),
                  unlinkedScenes=list(dict.fromkeys(s["title"] for s in report["scenes"] if not s["linked"])))
    if result["unlinkedScenes"] or any(
            s["clues"] or s["high"] for s in report["summaryItems"]) or (
            not scenes and any(i.get("level") == 1 for i in report["items"])):
        result["notice"] = "部分变化仅有静态线索或阅读步骤，未确认运行时调用关系。"
    return result


def changed_ranges(row):
    """CLI locators for note authors, without returning source or re-reading files."""
    return analysis_for(row).ranges
