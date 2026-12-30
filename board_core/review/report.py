# -*- coding: utf-8 -*-
"""产物目录里的报告页（HTML）与 Markdown 报告。

**数据都在 feature 目录里**，这个模块只做两件事：把散落的数据收拢成一份，
再渲染成一份能直接看的 HTML。

数据来源：

- ``flow.json`` —— 插件自己的**本地流程记录**（各节点总结 + 关联的检视）。
- ``review/review.json`` —— 插件自己跑的检视结果（规则结果 / 问题清单 / 统计 / 总结）。
- ``summaries/*.json`` —— 各节点总结（插件侧的原始件，即使还没并进流程记录也读得到）。
- ``code-review.json`` —— 框架导出的检视结果（还在用框架那条路时的产物，作为兜底）。

**HTML 是自包含的**：数据在生成时内嵌进页面，双击就能看。
原因很实际：``file://`` 打开的页面，浏览器不允许 ``fetch`` 同目录的 JSON
（origin 是 null，直接被 CORS 拦掉），只有内嵌这一条路能保证"双击就能看"。
页面打开后仍会尝试读一次 ``review/review.json`` 刷新 ——
用 http 方式打开时那才是实时的，失败就静默用内嵌数据。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import time

from .model import (
    SEVERITY_LABEL,
    SEVERITY_ORDER,
    compute_stats,
    read_json,
    to_text,
    write_text,
)
from .dimensions import DIMENSIONS, DIMENSION_NAME, DIMENSION_ORDER
from .acceptance import STATUS_PENDING, STATUS_PENDING_LABEL
from . import delivery
from . import incremental
from . import overview
from . import page

STRING_TYPES = (str,) if str is bytes else (str,)

# 报告页与 Markdown 的文件名
HTML_FILE_NAME = "review.html"
MARKDOWN_FILE_NAME = "CODE_REVIEW.md"
STATE_FILE_NAME = "report-state.json"

#: 报告产物的互斥锁 —— **每个重出报告的入口都要拿这把锁**
#: （``run_review`` / ``refresh_report`` / ``collect_summary`` / ``require_summary``）。
#: 少拿一处，两个进程就会交叉写同一批产物。
REPORT_LOCK_NAME = ".report.lock"


def report_lock(feature_dir):
    """锁住一份报告的「读—算—写」事务（拿不到就抛 ``ValueError``）。"""
    from . import safewrite
    return safewrite.file_lock(os.path.join(feature_dir, "review", REPORT_LOCK_NAME))


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_summaries(feature_dir, errors=None):
    """读插件侧各节点总结（``summaries/*.json``）。"""
    summaries_dir = os.path.join(feature_dir, "summaries")
    if not os.path.isdir(summaries_dir):
        return []
    items = []
    try:
        names = sorted(os.listdir(summaries_dir))
    except OSError:
        return []
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(summaries_dir, name)
        raw = read_json(path)
        if raw is None and errors is not None and os.path.isfile(path):
            errors.append({"path": "summaries/%s" % name,
                           "reason": "文件存在但不是合法 JSON"})
        if not isinstance(raw, dict):
            continue
        body = raw.get("section") if isinstance(raw.get("section"), dict) else raw
        if not isinstance(body, dict):
            continue
        key = to_text(body.get("key") or name[:-5])
        items.append({
            "key": key,
            "label": to_text(body.get("label") or key),
            "headline": to_text(body.get("headline") or ""),
            "markdown": to_text(body.get("markdown") or ""),
            "keyPoints": [to_text(point) for point in (body.get("keyPoints") or [])],
            "artifacts": [to_text(item) for item in (body.get("artifacts") or [])],
        })
    return items


def _sections_from_export(flow):
    """从导出的流程记录里取各节点总结（带 label，顺序就是真实的节点顺序）。"""
    sections = []
    for section in (flow or {}).get("sections") or []:
        if not isinstance(section, dict):
            continue
        sections.append({
            "key": to_text(section.get("key") or ""),
            "label": to_text(section.get("label") or section.get("key") or ""),
            "headline": to_text(section.get("headline") or ""),
            "markdown": to_text(section.get("markdown") or ""),
            "keyPoints": [to_text(point) for point in (section.get("keyPoints") or [])],
            "artifacts": [to_text(item) for item in (section.get("artifacts") or [])],
            # 入库时间与当时的代码版本 —— "这段总结对应哪一版代码"要答得出来
            "storedAt": to_text(section.get("storedAt") or ""),
            "gitHead": to_text(section.get("gitHead") or ""),
        })
    return sections


def _summary_gaps(flow, sections):
    """这次流程该有哪几节总结、实际缺哪几节。

    **缺口要露出来** —— Stop hook 拦两次之后就不再拦了，
    缺口如果只在 hook 里算，读者永远看不到"这次少了哪一节"。
    """
    flow = flow if isinstance(flow, dict) else {}
    required = flow.get("requiredSections") or []
    labels = flow.get("requiredSectionLabels")
    labels = labels if isinstance(labels, dict) else {}
    keys = set(to_text(item.get("key")) for item in (sections or []))
    gaps = []
    for key in required:
        name = to_text(key)
        if not name or name in keys:
            continue
        gaps.append({"key": name, "label": to_text(labels.get(name) or name)})
    return gaps


def _read_core(feature_dir, relative, errors):
    """读一份核心产物 —— **存在但解析不了要留痕**，不能静默当成「没做」。

    ``read_json`` 读不了就返回 ``None``，调用方再 ``or {}`` 兜底 —— 一份坏掉的
    ``review.json`` 于是让整份报告悄悄变成「未做检视」，读者完全不知道。
    """
    path = os.path.join(feature_dir, relative)
    payload = read_json(path)
    if payload is None and os.path.isfile(path):
        errors.append({"path": relative.replace(os.sep, "/"),
                       "reason": "文件存在但不是合法 JSON"})
    return payload if isinstance(payload, dict) else {}


def collect_report_data(feature_dir, section_order=None):
    """把 feature 目录里的数据收拢成一份（页面的唯一数据源）。

    数据来源（按优先级）：

    - ``flow.json`` —— 插件自己的**本地流程记录**（各节点总结 + 关联的检视）；
    - ``review/review.json`` —— 插件自己跑的检视结果（规则结果 / 问题清单 / 统计 / 总结）；
    - ``code-review.json`` —— 框架导出的检视结果（还在用框架那条路时的产物）；
    - ``summaries/*.json`` —— 各节点总结（插件侧的原始件，即使还没并进流程记录也读得到）。

    ``section_order`` 给定时按它排各节点总结（看板节点顺序）；
    没给就用流程记录里的顺序，再没有就按 key 排序。
    """
    feature_dir = os.path.abspath(feature_dir)
    input_errors = []

    local_flow = _read_core(feature_dir, "flow.json", input_errors)
    export = _read_core(feature_dir, "code-review.json", input_errors)
    exported_flow = export.get("flow") if isinstance(export.get("flow"), dict) else {}
    exported_review = export.get("review") if isinstance(export.get("review"), dict) else {}

    # 检视结果：插件自己的优先，没有才用框架导出的。
    local_review = _read_core(feature_dir, os.path.join("review", "review.json"),
                              input_errors)
    review = local_review or exported_review

    # 各节点总结：流程记录里的优先（含 label 与真实顺序），再退到 summaries/*.json。
    sections = _sections_from_export(local_flow)
    if not sections:
        sections = _sections_from_export(exported_flow)
    if not sections:
        sections = _read_summaries(feature_dir, input_errors)
    elif section_order:
        order = [to_text(item) for item in section_order]
        sections.sort(key=lambda item: order.index(item["key"])
                      if item["key"] in order else len(order))

    context = local_flow.get("context") if isinstance(local_flow.get("context"), dict) else {}
    if not context:
        context = exported_flow.get("context") if isinstance(exported_flow.get("context"), dict) else {}
    if review.get("context") and isinstance(review.get("context"), dict):
        for key, value in review["context"].items():
            if value and not context.get(key):
                context[key] = value

    repo_root = to_text(local_flow.get("repoRoot") or exported_flow.get("repoRoot")
                        or review.get("repoRoot") or "")

    data = {
        "generatedAt": _now(),
        "featureDir": feature_dir,
        "featureId": os.path.basename(feature_dir),
        "repoRoot": repo_root,
        "context": {
            "subProduct": to_text(context.get("subProduct") or context.get("sub_product") or ""),
            "deployUnit": to_text(context.get("deployUnit") or context.get("deploy_unit") or ""),
            "workspace": to_text(context.get("workspace") or ""),
        },
        "sections": sections,
        # 总结缺口 —— 这次流程该有几节、缺哪几节
        "summaryGaps": _summary_gaps(local_flow or exported_flow, sections),
        # 核心产物解析失败 —— **存在但读不了**，报告里必须看得见
        "inputErrors": input_errors,
        "review": {
            "runId": to_text(review.get("runId") or ""),
            "startedAt": to_text(review.get("startedAt") or ""),
            "finishedAt": to_text(review.get("finishedAt") or ""),
            # **本次开放的规则范围 + 是怎么定的** —— 页面按它裁规则清单：
            # 检视当时只开了明文密码，页面上就不该列出其它规则；
            # 来源写清楚，读者才知道"全部规则"是配出来的还是兜底来的。
            "ruleScope": to_text(review.get("ruleScope") or
                                 (review.get("stats") or {}).get("ruleScope") or ""),
            "ruleScopeSource": to_text(review.get("ruleScopeSource") or
                                       (review.get("stats") or {}).get("ruleScopeSource") or ""),
            "ruleScopeConfig": to_text(review.get("ruleScopeConfig") or
                                       (review.get("stats") or {}).get("ruleScopeConfig") or ""),
            "ruleScopeNote": to_text(review.get("ruleScopeNote") or
                                     (review.get("stats") or {}).get("ruleScopeNote") or ""),
            "results": [item for item in (review.get("results") or []) if isinstance(item, dict)],
            "stats": review.get("stats") if isinstance(review.get("stats"), dict) else {},
            "summary": review.get("summary") if isinstance(review.get("summary"), dict) else {},
            # 检视当时的 git 状态 —— 版本绑定与"证据是否还对应当前代码"靠它
            "gitState": review.get("gitState") if isinstance(review.get("gitState"), dict) else {},
        } if review else None,
    }
    return data


# ── Markdown ────────────────────────────────────────────────────────────
#
# **内容统一由 ``delivery.py`` 生成** —— 交付总览（``CODE_REVIEW.md``）与
# AI 代码交付报告（``AI_DELIVERY_REPORT.md``）是同一套章节的两个视角，
# 不要在这里另抄一份（抄一份就会漂）。


def build_delivery_model(data):
    """把收拢好的数据变成**交付报告模型**（六个指标 + 六个章节）。"""
    return delivery.build_model(data)


def render_markdown(data, model=None):
    """交付总览的 Markdown（与页面显示的是同一份内容）。"""
    return delivery.render_overview_markdown(
        model if model is not None else build_delivery_model(data))


def render_delivery_markdown(data):
    """AI 代码交付报告的 Markdown。"""
    return delivery.render_delivery_markdown(build_delivery_model(data))


def render_chapters_markdown(data):
    """只渲染六个章节（报告页正文用）。"""
    return delivery.render_chapters_markdown(build_delivery_model(data))


def build_overview_view(data):
    """页面视图模型 —— 交付总览页上的每一块都从这里取数。

    **与 Markdown 同源**：视图模型是 ``delivery.build_model`` 的派生物，
    两者读的是同一份数据（同一批事实），只是呈现形状不同。
    """
    return overview.build_overview(build_delivery_model(data))


# ── HTML ────────────────────────────────────────────────────────────────


def _json_for_script(data):
    """把数据嵌进 ``<script>``：转义 ``<``，避免 ``</script>`` 提前闭合。"""
    text = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _normalize_status_labels(value):
    """状态值统一显示成「手工验证」—— **只换整值，不动句子**。

    以前是对整份 HTML 做字符串替换：「已降级为「待人工确认」」这种句子、
    证据预览里的同词都会被改掉，页面与可下载的 Markdown 就对不上了。
    """
    if isinstance(value, dict):
        return dict((key, _normalize_status_labels(item))
                    for key, item in value.items())
    if isinstance(value, list):
        return [_normalize_status_labels(item) for item in value]
    if isinstance(value, STRING_TYPES) and value.strip() in (STATUS_PENDING, "待业务签字"):
        return STATUS_PENDING_LABEL
    return value


def render_html(data, model=None, fingerprint=None):
    """渲染自包含的报告页（交付总览）。

    **页面是单页滚动 + 左侧常驻目录（四个 section）** —— 形状由视觉原型定，
    实现在 ``page.py``；页面上每个数字都来自视图模型
    （``overview.build_overview``），与落盘的 ``CODE_REVIEW.md`` **同源**
    （同一个交付模型，两种呈现）。

    **HTML 自包含**：数据在生成时就渲染进页面，双击就能看。

    ``model`` / ``fingerprint`` 给定时直接用 —— 一次出报告要把页面、Markdown、
    交付产物都写一遍，模型与指纹各算一次就够（每算一次都要重跑 git 与全仓扫描）。
    """
    data = data or {}
    model = model if model is not None else build_delivery_model(data)
    view = _normalize_status_labels(overview.build_overview(model))
    full_md = delivery.render_overview_markdown(model)
    run_id = to_text((model.get("review") or {}).get("runId") or "")
    feature_dir = to_text(data.get("featureDir") or "")
    if fingerprint is None:
        from . import evidence
        fingerprint = evidence.content_fingerprint(feature_dir)
    return page.render_page(view, to_text(data.get("featureId") or ""), full_md, run_id,
                            fingerprint=fingerprint,
                            generated_at=to_text(data.get("generatedAt") or ""))


def _escape(text):
    """HTML 转义（属性与文本都能用）。"""
    return (to_text(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#39;"))


# ── 落盘 ────────────────────────────────────────────────────────────────


def write_report_html(feature_dir, data=None, model=None):
    """生成报告页（``review.html``）与内容状态文件。"""
    if data is None:
        data = collect_report_data(feature_dir)
    from . import evidence
    # 指纹读的是**输入**（报告自身与派生文件已排除），写页面之前算一次就够，
    # 页面与状态文件共用同一个值。
    fingerprint = evidence.content_fingerprint(os.path.abspath(feature_dir))
    path = os.path.join(feature_dir, HTML_FILE_NAME)
    write_text(path, render_html(data, model, fingerprint))
    write_report_state(feature_dir, data, fingerprint)
    return path


def write_report_state(feature_dir, data=None, fingerprint=None):
    """写内容指纹，供已打开的页面判断自己是不是过期快照。"""
    if data is None:
        data = collect_report_data(feature_dir)
    from . import evidence
    from . import safewrite
    feature_dir = os.path.abspath(feature_dir)
    payload = {
        "featureId": to_text(data.get("featureId") or ""),
        "runId": to_text((data.get("review") or {}).get("runId") or ""),
        "generatedAt": to_text(data.get("generatedAt") or ""),
        "fingerprint": (fingerprint if fingerprint is not None
                        else evidence.content_fingerprint(feature_dir)),
        "sources": evidence.content_sources(feature_dir),
    }
    try:
        return safewrite.atomic_write_json(
            os.path.join(feature_dir, "review", STATE_FILE_NAME), payload)
    except Exception:
        return None


def write_report_markdown(feature_dir, data=None, model=None):
    """生成 Markdown 报告（``CODE_REVIEW.md``）。"""
    if data is None:
        data = collect_report_data(feature_dir)
    path = os.path.join(feature_dir, MARKDOWN_FILE_NAME)
    write_text(path, render_markdown(data, model))
    return path


def write_report(feature_dir, data=None, markdown=False):
    """生成报告页（``review.html``）。

    **默认不写 ``CODE_REVIEW.md``** —— 页面上的「下载 Markdown」按钮能现场生成，
    内容与页面显示的一致，磁盘上不必再存一份。
    插件自己产出检视结果时（``board_core/review/run.py``）会显式写这两个文件。
    """
    if data is None:
        data = collect_report_data(feature_dir)
    written = [write_report_html(feature_dir, data)]
    if markdown:
        written.append(write_report_markdown(feature_dir, data))
    return written


#: 报告刷新标记文件名 —— **事实源在 ``incremental``**（增量模块要排除它，
#: 这里要读写它，两处各写一份字面量迟早会漏）。
REFRESH_MARKER_NAME = incremental.REFRESH_MARKER_NAME

#: 交付模型的缓存文件 —— ``build_delivery_model`` 太贵（6 个 git 子进程 +
#: 全仓 Java 扫描 + 全量证据解析），输入没变就复用上次的。
DELIVERY_CACHE_NAME = incremental.DELIVERY_CACHE_NAME

_REFRESH_OUTPUT_NAMES = frozenset((
    HTML_FILE_NAME, MARKDOWN_FILE_NAME,
    "AI_DELIVERY_REPORT.md", "AI_DELIVERY_REPORT.json",
    REFRESH_MARKER_NAME,
    DELIVERY_CACHE_NAME,
    # **增量状态文件** —— 它每一轮都会被写（指纹命中与否都要记），
    # 不排除的话，报告刷新指纹每轮都变 → 每轮都重渲染一遍。
    ".incremental-state.json",
    # 门禁的防卡死计数 —— 同理，它变了不代表报告的输入变了。
    "summary-gate-state.json",
))


def _refresh_input_fingerprint(feature_dir):
    """报告输入指纹 —— feature 目录下除了报告产物与锁文件之外的文件。

    收口链路（Stop hook / collect_summary / refresh_report）可能被连续
    触发多次；输入没变时直接跳过重算与重渲染。
    """
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(feature_dir):
        dirs[:] = sorted(name for name in dirs if name not in (".git",))
        for name in sorted(files):
            if name in _REFRESH_OUTPUT_NAMES or name.endswith((".tmp", ".lock")):
                continue
            path = os.path.join(root, name)
            relative = os.path.relpath(path, feature_dir).replace("\\", "/")
            try:
                stat = os.stat(path)
            except OSError:
                continue
            digest.update(relative.encode("utf-8", "surrogateescape"))
            digest.update(("%d:%d" % (int(stat.st_size), int(stat.st_mtime_ns))).encode("ascii"))
    return digest.hexdigest()


def _refresh_marker_path(feature_dir):
    return os.path.join(feature_dir, "review", REFRESH_MARKER_NAME)


def _delivery_cache_path(feature_dir):
    return os.path.join(feature_dir, "review", DELIVERY_CACHE_NAME)


def _read_delivery_cache(feature_dir):
    """读交付模型缓存；读不到/坏了返回 ``None``。"""
    try:
        with io.open(_delivery_cache_path(feature_dir), encoding="utf-8") as handle:
            payload = json.load(handle)
    except (IOError, OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_delivery_cache(feature_dir, fingerprint, model):
    """写交付模型缓存（**原子写**；写不出去就当没缓存，下次照常重算）。"""
    try:
        target = _delivery_cache_path(feature_dir)
        temp = target + ".tmp"
        with io.open(temp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"fingerprint": fingerprint, "model": model},
                                    ensure_ascii=False, indent=2,
                                    sort_keys=True, default=str))
        os.replace(temp, target)
    except (IOError, OSError, ValueError, TypeError):
        pass


def _delivery_repo_root(data):
    """这次交付建模看的仓库根（口径与 ``delivery.build_model`` 一致）。"""
    data = data if isinstance(data, dict) else {}
    review = data.get("review") if isinstance(data.get("review"), dict) else {}
    repo_root = data.get("repoRoot") or review.get("repoRoot") or ""
    return to_text(repo_root).strip()


def _delivery_fingerprint(feature_dir, data):
    """交付模型的**输入指纹** —— 特性目录内容 + 仓库状态。

    **判不出输入有没有变时返回空串** —— 调用方看到空串必须重算
    （跳过 = 用旧模型 = 可能漏掉一次改动）。
    """
    try:
        from . import incremental
    except Exception:
        return ""
    feature_part = incremental.delivery_feature_fingerprint(feature_dir)
    if not feature_part:
        return ""
    repo_root = _delivery_repo_root(data)
    if not repo_root:
        # 没有仓库 → 模型里没有仓库相关的内容 → 只有特性目录这一半输入。
        return feature_part
    repo_part = incremental.repo_fingerprint(repo_root)
    if not repo_part:
        # **仓库在、但 git 状态判不出来** → 不缓存（保守：宁可重算）。
        return ""
    return "%s:%s" % (feature_part, repo_part)


def _delivery_model(feature_dir, data):
    """交付模型 —— **输入没变就复用上次的**。

    返回 ``(模型, 是否复用了缓存)``。

    复用条件：输入指纹一致 **且** 缓存文件读得到。指纹为空（判不出输入
    有没有变）时**一律重算**。
    """
    fingerprint = _delivery_fingerprint(feature_dir, data)
    if fingerprint:
        cached = _read_delivery_cache(feature_dir)
        if cached and cached.get("fingerprint") == fingerprint:
            model = cached.get("model")
            if isinstance(model, dict) and model:
                model = dict(model)
                model["reusedFromCache"] = True
                model["sourceFingerprint"] = fingerprint
                return model, True
    model = build_delivery_model(data)
    if fingerprint:
        _write_delivery_cache(feature_dir, fingerprint, model)
    return model, False


def _read_refresh_marker(feature_dir):
    try:
        with io.open(_refresh_marker_path(feature_dir), encoding="utf-8") as handle:
            payload = json.load(handle)
        return payload if isinstance(payload, dict) else None
    except (IOError, OSError, ValueError):
        return None


def _write_refresh_marker(feature_dir, fingerprint, written):
    try:
        target = _refresh_marker_path(feature_dir)
        temp = target + ".tmp"
        with io.open(temp, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "fingerprint": fingerprint,
                "outputs": [path for path in written if path],
                "refreshedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }, ensure_ascii=False))
        os.replace(temp, target)
    except (IOError, OSError, ValueError):
        pass


def refresh_artifacts(feature_dir):
    """**重新生成**报告页与交付产物（输入变了才刷新）。

    **两件事都要做**：

    1. **重算总体结论** —— ``summary.overall``（交付结论 / 待确认清单）本来是
       跑检视那一刻的**快照**，后入库的总结（尤其是收尾的交付总结）
       从不被重算 → 它们的内容进不了页面顶部与「阻断及风险关注问题」。
       这里按流程记录里**当前的**各节总结重算一遍。
    2. **重渲染** —— 报告页是生成那一刻的快照，后来补写的总结不会自己出现。

    没跑过检视就不刷新（那时的页面是"未做检视"的空壳，让脚本自己生成没意义）。

    **幂等** —— 输入指纹与上次刷新后一致、且产物齐全时直接返回 ``[]``，
    不重算也不重写（Stop 兜底连续触发时不会反复烧时间）。

    返回落盘的文件路径列表（没东西可刷新时返回空列表）。
    """
    feature_dir = os.path.abspath(feature_dir)
    review_path = os.path.join(feature_dir, "review", "review.json")
    review = read_json(review_path)
    has_page = os.path.exists(os.path.join(feature_dir, HTML_FILE_NAME))
    if not isinstance(review, dict) and not has_page:
        return []

    before = _refresh_input_fingerprint(feature_dir)
    marker = _read_refresh_marker(feature_dir)
    if marker and marker.get("fingerprint") == before:
        outputs = marker.get("outputs") if isinstance(marker.get("outputs"), list) else []
        if outputs and all(os.path.isfile(path) for path in outputs):
            return []

    recompute_overall(feature_dir, review)

    data = collect_report_data(feature_dir)
    # **模型只建一次** —— 每次 ``build_model`` 都要重跑 git 子进程、全仓 Java
    # 扫描与全量证据解析；页面、Markdown、交付产物三处各建一遍，等于把最贵的
    # 一步做了三遍。
    #
    # **输入没变就复用上次的模型** —— 这一步是 Stop hook 最贵的一段，
    # 而"这一步都跑完了、产物没动"的重复收工非常常见。
    model, reused = _delivery_model(feature_dir, data)
    written = [write_report_html(feature_dir, data, model),
               write_report_markdown(feature_dir, data, model)]
    delivery_files = delivery.write_delivery_artifacts(feature_dir, model)
    written.extend([delivery_files["markdown"], delivery_files["json"]])
    # **刷新后再记指纹** —— recompute_overall 会重写 review.json / flow.json，
    # 记录刷新完成时的输入状态，下次调用才能命中幂等。
    _write_refresh_marker(feature_dir, _refresh_input_fingerprint(feature_dir), written)
    return written


def recompute_overall(feature_dir, review=None):
    """按**当前**的各节总结重算总体结论（``summary.overall``）。

    **为什么要重算**：总体结论是跑检视那一刻的快照。后来补写的总结
    （尤其是收尾的交付总结）如果不重算，它的内容就进不了页面顶部
    的交付结论与「阻断及风险关注问题」—— 白写。

    检视结果（问题、统计）保持不变 —— 重算的只是**结论**这一层，
    agent 自己覆盖过的检视总结（``--summary``）也不会被冲掉。

    返回 ``(是否重算了, 说明)``。
    """
    from . import run as review_run

    if review is None:
        review = read_json(os.path.join(feature_dir, "review", "review.json"))
    if not isinstance(review, dict):
        return False, "没有检视结果"
    results = review.get("results") or []
    stats = review.get("stats") or {}

    flow = read_json(os.path.join(feature_dir, "flow.json"))
    sections = []
    for section in (flow or {}).get("sections") or []:
        if isinstance(section, dict):
            sections.append(section)
    if not sections:
        return False, "流程记录里还没有各节总结"

    summary = review.get("summary") if isinstance(review.get("summary"), dict) else {}
    try:
        overall = review_run.build_overall(sections, results, stats,
                                           files=stats.get("filesInScope") or [])
    except Exception as error:
        return False, "重算失败：%s" % error

    summary["overall"] = overall
    summary["headline"] = overall.get("headline") or summary.get("headline")
    review["summary"] = summary

    # 写回检视结果与流程记录（两处都存着总体结论）。
    write_text(os.path.join(feature_dir, "review", "review.json"),
               json.dumps(review, ensure_ascii=False, indent=2, sort_keys=True))
    if isinstance(flow, dict):
        flow_review = flow.get("review")
        if isinstance(flow_review, dict):
            flow_review["summary"] = summary
            flow["review"] = flow_review
            write_text(os.path.join(feature_dir, "flow.json"),
                       json.dumps(flow, ensure_ascii=False, indent=2, sort_keys=True))
    return True, "已按当前的 %d 节总结重算总体结论" % len(sections)
