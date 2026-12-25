"""Read-only navigation over already bounded changes. All links refer to original items."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import PurePosixPath
import re

from hooks.review_changes import analysis_for, analyzed_hunks
from hooks.review_anchors import effective_behavior
from hooks.review_logic import _graph_quality, logic_view

_DIALECTS = {"h2", "mysql", "postgres", "postgresql", "mariadb", "oracle", "sqlite", "sqlserver"}
_MESSAGES = re.compile(r"messages(?:[_-][\w-]+)?\.properties", re.I)
_IMPACT = re.compile(r"权限|租户|鉴权|持久化|序列化|兼容性?|接口契约|约束|配置开关|数据丢失|JPA\s*映射|@Enumerated|"
                     r"\b(?:api|permission|rbac|ordinal|serialization|migration)\b", re.I)
_NEGATED = ("不参与", "不做", "无需", "不涉及", "非", "不改变", "不影响", "不使用")
_GAPS = {"failed", "stale", "pending", "interrupted", "missing"}


def _has_impact(text):
    # Negation applies only to the adjacent occurrence, never to the whole note
    # or to independent evidence from code, rules and stale file guards.
    for match in _IMPACT.finditer(text):
        pos = match.start()
        if not text[max(0, pos - 12):pos].rstrip().endswith(_NEGATED):
            return True
    return False


def _overview(files, scenes):
    counts = Counter()
    for f in files:
        path = PurePosixPath(f["path"])
        label = {"java": "Java", "html": "页面", "htm": "页面", "sql": "SQL"}.get(path.suffix[1:].lower(), "其他")
        counts["国际化" if _MESSAGES.fullmatch(path.name) else label] += 1
    return dict(fileCount=len(files), sceneCount=len(scenes),
                breakdown=[dict(label=k, count=n) for k, n in counts.items()],
                restricted=sum(bool(f.get("reason") or f.get("stale")) for f in files))


def _legacy_check(text):
    # Only recognize the adapter's literal labels. Free text is not a passing receipt.
    if text.startswith("生产编译通过"):
        return dict(kind="compile", status="passed")
    if text.startswith("按策略跳过编译"):
        return dict(kind="compile", status="skipped")
    if text == "前端回检已登记":
        return dict(kind="frontend", status="registered")
    if text.startswith("已过期"):
        return dict(kind="task", status="stale")
    if text == "待验证":
        return dict(kind="task", status="pending")
    command = text.rsplit(" · ", 2)
    status = {"通过": "passed", "失败": "failed", "运行中或中断": "interrupted",
              "已过期": "stale"}.get(command[-1], "missing") if len(command) == 3 else "missing"
    return dict(kind="command", status=status)


def _verification(report):
    details = report.get("sourceDetails", {}).get("units", {})
    by_unit, gaps, counts = {}, [], Counter()
    for unit in report.get("units") or []:
        uid = unit["id"]
        checks = details.get(uid, {}).get("verification")
        if not checks:
            checks = [_legacy_check(text) for text in unit.get("checks") or ["未记录验证"]]
        by_unit[uid] = checks
        statuses = [c["status"] for c in checks]
        counts.update(statuses)
        if any(s in _GAPS for s in statuses):
            gaps.append(uid)
    return dict(byUnit=by_unit, counts=dict(counts), gaps=gaps)


def _scene_groups(scenes, by_key):
    grouped = {}
    for scene in scenes:
        title = scene["title"]
        group = grouped.setdefault(title, dict(title=title, itemKeys=[], views=[]))
        keys = [k for k in scene["itemKeys"] if k in by_key]
        group["itemKeys"].extend(keys)
        diagram = scene.get("diagram", "flow")
        quality = scene.get("quality") or _graph_quality((by_key[k] for k in keys), diagram)
        group["views"].append(dict(diagram=diagram, itemKeys=keys, **quality))
    for group in grouped.values():
        # A structural diagram is secondary to a usable behavioral view.
        group["primaryView"] = min(range(len(group["views"])), key=lambda i: (
            group["views"][i]["display"] != "graph",
            group["views"][i]["diagram"] in {"class", "er"}, group["views"][i]["diagram"] != "flow"))
    return list(grouped.values())


def _file_groups(files, by_file):
    groups = {}
    for idx, f in enumerate(files):
        path = PurePosixPath(f["path"])
        parent, name = path.parent, path.name.lower()
        if name in {"schema.sql", "data.sql"} and parent.name.lower() in _DIALECTS:
            kind, title, root = "sql", "数据库结构与初始化数据", parent.parent
        elif _MESSAGES.fullmatch(name):
            kind, title, root = "i18n", "国际化文案", parent
        elif path.suffix.lower() in {".java", ".kt", ".cs", ".ts"}:
            kind, title, root = "enum", "枚举类型", parent
        else:
            continue
        info = analysis_for(f)
        if kind == "enum" and not info.enum:
            continue
        repo = f.get("repo", "")
        group = groups.setdefault((repo, str(root), kind), dict(
            kind=kind, title=title, repo=repo, directory=str(root), files=[], elevatedFiles=[]))
        group["files"].append(idx)
        if kind == "sql":
            group.setdefault("parts", {}).setdefault(name, []).append(idx)
        # An explanation covering a dangerous line doesn't make it mechanical.
        elevated = bool(f.get("stale") or f.get("reason") or f.get("kind") == "删除" or info.contract
                        or (kind == "enum" and info.complex_enum) or f.get("level") == 0)
        for item in by_file.get(idx, ()):
            if item.get("source") != "AI 说明":
                elevated |= bool(item.get("level") == 0)
            elif any(_has_impact(item.get(k) or "") for k in ("label", "question", "impact", "before", "after")):
                elevated = True
        if elevated:
            group["elevatedFiles"].append(idx)
    return list(groups.values())


def _select_highlights(items, files, routine, gaps, families):
    """Group equal questions, keeping a stable three-element shortlist without a global sort."""
    candidates = {}
    for item in items:
        if item.get("source") != "AI 说明" or item.get("level", 1) > 1:
            continue
        idx = item["file"]
        question = " ".join((item.get("question") or "").split())
        behavior = effective_behavior(item, files[idx])
        has_behavior = ((behavior == "added" and bool(item.get("after"))) or
                        (behavior == "removed" and bool(item.get("before"))) or
                        (behavior == "changed" and bool(item.get("before")) and bool(item.get("after"))
                         and item["before"] != item["after"]))
        if files[idx].get("stale") or not question or not has_behavior:
            continue
        entry = candidates.setdefault(question, dict(itemKeys=[], tier="decision"))
        entry["itemKeys"].append(item["key"])
        reasons = [name for name, present in (("explicitImpact", item.get("impact")),
                   ("branch", item.get("branch")), ("verificationGap", idx in gaps)) if present]
        score = (idx not in routine, item.get("level") == 0, len(reasons), bool(item.get("impact")),
                 -item.get("order", 10**9), -idx)
        if "score" not in entry or score > entry["score"]:
            entry.update(score=score, primaryKey=item["key"], reasons=reasons,
                         bucket=families.get(idx, item["key"]))
    # Even a set of individually important SQL variants gets one front-page slot.
    # The other decisions remain addressable from the full list.
    shortlist = {}
    for candidate in candidates.values():
        if not candidate["score"][0]:
            continue
        bucket = candidate["bucket"]
        if bucket not in shortlist or candidate["score"] > shortlist[bucket]["score"]:
            shortlist[bucket] = candidate
    top = []
    for candidate in shortlist.values():
        top.append(candidate)
        top.sort(key=lambda c: c["score"], reverse=True)
        del top[3:]
    chosen = {c["primaryKey"] for c in top}
    remaining = []
    for candidate in candidates.values():
        candidate.pop("score")
        candidate.pop("bucket")
        if candidate["primaryKey"] not in chosen:
            remaining.append(candidate["primaryKey"])
    return dict(highlights=top, remainingCount=len(remaining), remainingKeys=remaining)


def _rule_groups(items):
    groups = {}
    for item in items:
        if item.get("source") == "AI 说明":
            continue
        key = (item["level"], item.get("label", ""), item.get("question", ""))
        group = groups.setdefault(key, dict(level=key[0], label=key[1], itemKeys=[],
                                            unexplainedHighRisk=key[0] == 0))
        group["itemKeys"].append(item["key"])
    return list(groups.values())


def _auto_summaries(summaries):
    # The original summary owns the clues. Navigation only needs an index into it.
    return [dict(key=s["key"], unitIds=s.get("unitIds", [s["unit"]] if s.get("unit") else []),
                 files=s["files"], clueCount=len(s["clues"])) for s in summaries]


def reading_view(report):
    """Build once after item identity is frozen. Legacy reports can request this on demand."""
    if not all(isinstance(report.get(k), list) for k in ("scenes", "summaryItems")) or any(
            "unitIds" not in s for s in report["summaryItems"]):
        report = dict(report, files=[dict(f, hunks=analyzed_hunks(f)) for f in report["files"]])
        report.update(logic_view(report))
    files, items = report["files"], report["items"]
    by_file = defaultdict(list)
    for item in items:
        by_file[item["file"]].append(item)
    scenes = _scene_groups(report["scenes"], {i["key"]: i for i in items})
    groups = _file_groups(files, by_file)
    families = {idx: n for n, group in enumerate(groups) for idx in group["files"]}
    routine = set()
    for group in groups:
        routine.update(group["files"])
        routine.difference_update(group["elevatedFiles"])
    verification = _verification(report)
    gap_units = set(verification["gaps"])
    gaps = {idx for idx, f in enumerate(files) if not gap_units.isdisjoint(f.get("units", []))}
    return dict(version=1, overview=_overview(files, scenes), sceneGroups=scenes, fileGroups=groups,
                coreFiles=[i for i in range(len(files)) if i not in routine],
                ruleGroups=_rule_groups(items), autoSummaries=_auto_summaries(report["summaryItems"]),
                verification=verification, **_select_highlights(items, files, routine, gaps, families))
