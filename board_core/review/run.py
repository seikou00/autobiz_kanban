# -*- coding: utf-8 -*-
"""插件自己的检视流程：扫描 → 总结 → 落盘 → 出报告页。

**这一层不依赖 ``crv`` 框架** —— 机器上没装框架也能出结果。
规则是 Python 移植版（``board_core/review/rules/``），
判定口径与框架的脚本规则逐条对齐（同一份代码，两个实现，报同一批问题）。

产物都落在 feature 目录里：

- ``flow.json`` —— **本地流程记录**（各节点总结 + 这次检视）。
  页面与 Stop hook 的对账都读它，不再问外部框架。
- ``review/review.json`` —— 这次检视的原始结果（规则结果 / 问题清单 / 统计 / 总结）。
- ``review/summary.json`` —— 单独的总结文件（宿主 agent 可以覆盖它）。
- ``review.html`` —— **自包含报告页**（数据内嵌，双击就能看，页面上能下载 Markdown）。
- ``CODE_REVIEW.md`` —— 人读的报告（与 PRD.md / plan.md 并列）。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import json
import os
import time

from .model import (
    DELIVERY_ITEM_PREFIX,
    DELIVERY_LEGACY_PREFIX,
    DELIVERY_NEXT_PREFIX,
    DELIVERY_SECTION_ID,
    join_location,
    read_json,
    to_text,
    write_text,
)
from ..summary import delivery_block_headings, parse_delivery_blocks
from .report import (collect_report_data, write_report_html, write_report_markdown)
from .scan import git_state, run_rules
from .dimensions import normalize_dimension
from . import delivery
from . import user_facing

# 严重程度排序（从重到轻）
SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]
SEVERITY_LABEL = {
    "critical": "严重",
    "high": "高",
    "medium": "中",
    "low": "低",
    "info": "提示",
}

# 产物文件名
FLOW_FILE_NAME = "flow.json"
REVIEW_DIR_NAME = "review"
REVIEW_FILE_NAME = "review.json"
SUMMARY_FILE_NAME = "summary.json"


# ── 工具 ────────────────────────────────────────────────────────────────


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def make_run_id(repo_root, started_at=None):
    """本次检视的标识（本地生成，不依赖框架）。"""
    seed = "%s|%s|%s" % (repo_root or "", started_at or _now_iso(), os.getpid())
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:6]
    stamp = time.strftime("%Y%m%dT%H%M%S")
    return "review-%s-%s" % (stamp, digest)


def flow_path(feature_dir):
    """本地流程记录的路径。"""
    return os.path.join(feature_dir, FLOW_FILE_NAME)


def review_dir(feature_dir):
    return os.path.join(feature_dir, REVIEW_DIR_NAME)


def review_path(feature_dir):
    return os.path.join(review_dir(feature_dir), REVIEW_FILE_NAME)


def summary_path(feature_dir):
    return os.path.join(review_dir(feature_dir), SUMMARY_FILE_NAME)


def load_flow(feature_dir):
    """读本地流程记录；没有就返回空壳。"""
    flow = read_json(flow_path(feature_dir))
    if not isinstance(flow, dict):
        flow = {}
    flow.setdefault("sections", [])
    flow.setdefault("context", {})
    return flow


def save_flow(feature_dir, flow):
    """写本地流程记录。"""
    flow = dict(flow or {})
    flow["updatedAt"] = _now_iso()
    write_text(flow_path(feature_dir),
               json.dumps(flow, ensure_ascii=False, indent=2, sort_keys=True))
    return flow_path(feature_dir)


def merge_section(feature_dir, section, context=None, required_sections=None, flow_key=None,
                 required_labels=None):
    """把一节总结并进流程记录（**按 key 覆盖**，不会多出第二条）。

    这是插件侧的"入库"动作 —— 幂等：同样的内容再入一次，结果不变。

    ``flow_key`` 写进记录里：下次拿不到宿主给的项目编码时，
    还能沿着用同一个标识（**别算成另一个**，否则同一次流程会分裂成两条）。

    ``required_labels`` —— "这次流程应该有哪几块"的中文名。
    报告页要按名字说清"缺哪一节"，光有 id 用户看不懂。
    """
    flow = load_flow(feature_dir)
    sections = []
    replaced = False
    for item in flow.get("sections") or []:
        if isinstance(item, dict) and item.get("key") == section.get("key"):
            sections.append(section)
            replaced = True
        else:
            sections.append(item)
    if not replaced:
        sections.append(section)
    flow["sections"] = sections
    if context:
        merged_context = flow.get("context") if isinstance(flow.get("context"), dict) else {}
        for key, value in context.items():
            if value:
                merged_context[key] = value
        flow["context"] = merged_context
    if required_sections:
        # **合并而不是覆盖** —— 只交一节（``--node dev.delivery``）时，
        # 覆盖会把"该有几节"缩成一节，缺口就算错了。
        existing = [item for item in (flow.get("requiredSections") or []) if item]
        merged = list(existing)
        for key in required_sections:
            if key not in merged:
                merged.append(key)
        flow["requiredSections"] = merged
    if required_labels:
        merged_labels = flow.get("requiredSectionLabels")
        merged_labels = merged_labels if isinstance(merged_labels, dict) else {}
        for key, value in required_labels.items():
            if value:
                merged_labels[key] = value
        flow["requiredSectionLabels"] = merged_labels
    if flow_key:
        flow["flowKey"] = flow_key
    save_flow(feature_dir, flow)
    return flow


def merge_review(feature_dir, review, flow_key=None):
    """把这次检视并进流程记录。"""
    flow = load_flow(feature_dir)
    flow["review"] = review
    if review.get("repoRoot"):
        flow["repoRoot"] = review["repoRoot"]
    if flow_key:
        flow["flowKey"] = flow_key
    save_flow(feature_dir, flow)
    return flow


# ── 总结（机器口径） ────────────────────────────────────────────────────


def collect_findings(results):
    """把各条规则的问题摊平成一个列表（按严重程度排序）。"""
    findings = []
    for result in results or []:
        if not isinstance(result, dict):
            continue
        rule_id = result.get("ruleId") or ""
        rule_name = result.get("ruleName") or rule_id
        for finding in result.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            severity = finding.get("severity") or "info"
            if severity not in SEVERITY_ORDER:
                severity = "info"
            findings.append({
                "severity": severity,
                "ruleId": rule_id,
                "ruleName": rule_name,
                "dimension": normalize_dimension(finding.get("dimension")),
                # 问题的短标题放在 title 里（脚本规则都是），
                # message 只有部分规则会填 —— 取不到 title 时才退回 message。
                "title": finding.get("title") or finding.get("message") or "",
                "file": finding.get("path") or finding.get("file") or "",
                "line": finding.get("line") or finding.get("startLine") or "",
            })
    findings.sort(key=lambda item: SEVERITY_ORDER.index(item["severity"]))
    return findings


def location_of(finding):
    """问题位置（给人看的短标注）—— **行号只拼一次**。"""
    return join_location(finding.get("file") or "", finding.get("line"))


def finding_title(finding):
    """问题短标题：取不到标题时退回规则名（总比空串强）。"""
    return finding.get("title") or finding.get("ruleName") or ""


# ── 总体结论（用户视角） ────────────────────────────────────────────────

# 一节总结里"遗留 / 风险 / 待确认 / 下一步"这类小节 —— 总体结论的"待补强"就来自这里。
OPEN_ITEM_HEADINGS = ("遗留", "风险", "待确认", "未完成", "后续", "下一步")

# agent 自己标出来的**用户向**小节 —— 这里的条目一律进文档。
#
# 这是最准的信号：只有 agent 知道哪件事需要**用户**拍板。
# 启发式分类（``user_facing.py``）只是兜底 —— 它按关键词猜，
# 猜错就会漏掉用户该知道的事。
USER_MARKED_HEADINGS = ("待用户确认", "需用户确认", "待用户决策", "需用户决策",
                        "待产品确认", "需产品确认", "待用户拍板")

# **收尾节**（交付总结）—— 整个流程的收尾结论。
#
# 它的条目**直通**，不走关键词筛选：这一节是 agent 明确写给用户看的
# （"还差什么、下一步先做什么"），再用启发式筛一遍就会把关键信息筛掉。
# 常量定义在 ``model.py``（``run`` / ``delivery`` / ``overview`` 都要用）。


def _section_list_items(markdown, wanted_headings):
    """摘出指定小节下的条目。

    **列表项与段落都算** —— 以前只认列表项，agent 把「待用户确认」写成一段话
    时会被静默丢掉（那恰恰是必须让用户知道的信息）。段落按一条收进来。

    只取**标题下面第一层**的内容 —— 更深的子列表不重复收。
    """
    items = []
    collecting = False
    for line in (markdown or "").split("\n"):
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            collecting = any(word in heading for word in wanted_headings)
            continue
        if not collecting or not stripped:
            continue
        if stripped.startswith(("-", "*", "+")):
            text = stripped.lstrip("-*+ ").strip()
            if text and text not in items:
                items.append(text)
        elif not stripped.startswith(">"):
            # 段落形式（不是列表项）→ 也算一条 —— 别把用户该拍板的事丢掉。
            text = stripped.strip()
            if text and text not in items:
                items.append(text[:300])
    return items


def extract_user_marked(section):
    """摘出 agent 明确标为"待用户确认"的条目。

    **首选路径**：agent 自己知道哪件事要用户拍板 —— 它标出来的一律进文档，
    不走关键词启发式。
    """
    return _section_list_items((section or {}).get("markdown") or "",
                               USER_MARKED_HEADINGS)


def extract_open_items(section):
    """从一节总结的 markdown 里摘出"遗留 / 风险 / 待确认"条目。

    只取**标题下面第一层的列表项** —— 那是 agent 自己写下的"还没干完 / 有风险"，
    是总体结论里"哪些地方还需要加强"最直接的依据。
    """
    return _section_list_items((section or {}).get("markdown") or "",
                               OPEN_ITEM_HEADINGS)


def build_narrative(implemented, changed, artifacts, trust, todo,
                    total, scanned, rules_total, scope, scan_blocked=False,
                    files_in_scope=0):
    """把总体结论再合成**一段能直接读懂的话**（用户视角）。

    四个子块是"分"（逐项可查），这段是"总"（一眼看懂）——
    用户看完这一段就该知道：实现了什么、改了什么、可不可信、还要干什么。

    **只写事实**：不写"质量良好""基本完成"这类没有信息量的话；
    查不到就说查不到。
    """
    paragraphs = []

    # 第一段：这次交付了什么
    if implemented:
        # 主句取**收尾总结**（``dev.delivery``）—— 它是整个流程的结论；
        # 没有收尾总结时退到编码节点（``dev.code``）—— 那才是最终落到代码里的成果。
        # 不按顺序取最后一个：只跑到"任务计划"就停下时，最后一个不是编码节点。
        primary = None
        for key in (DELIVERY_SECTION_ID, "dev.code"):
            for item in implemented:
                if item.get("key") == key:
                    primary = item
                    break
            if primary is not None:
                break
        if primary is None:
            primary = implemented[-1]
        is_delivery = primary.get("key") == DELIVERY_SECTION_ID
        headline = to_text(primary.get("headline") or "")
        if is_delivery:
            first = "本次交付结论：%s" % headline
        else:
            first = "本次交付实现了：%s" % headline
        others = [item for item in implemented if item is not primary]
        if others:
            steps = "、".join(to_text(item.get("label") or "") for item in others)
            first += "（前置已完成：%s）" % steps
        paragraphs.append(first)
    else:
        paragraphs.append("本次没有各步总结可据以总结。")

    # 第二段：改了什么 + 可不可信
    parts = []
    if changed:
        parts.append("改动落在 %d 个文件上" % len(changed))
    else:
        parts.append("没有改动文件可列")
    if scan_blocked:
        # **扫了 0 个文件** —— 不能写"未检出问题"。
        parts.append("静态规则定了 %d 个文件，但**一个都没真正扫到**，"
                     "未检出不代表没问题" % files_in_scope)
    elif scope == "unavailable":
        parts.append("本次检视范围定不下来，没有真正查过任何文件")
    elif scope == "clean":
        parts.append("工作区没有未提交改动，没有可检视的内容")
    elif total == 0:
        parts.append("静态规则扫了 %d 个文件、%d 条规则，未检出问题" % (scanned, rules_total))
    else:
        parts.append("静态规则扫了 %d 个文件、%d 条规则，检出 %d 个问题" % (
            scanned, rules_total, total))
    paragraphs.append("；".join(parts) + "。")

    # 第三段：可信度 + 还要干什么
    #
    # **不复读完整版可信度文本** —— 第二段已经给了事实（扫了多少、检出多少），
    # 这一段只补**判断**（"检出问题就还不能说可信"）+ 还要干什么。
    # 完整版在可信度子块里（``trust.text``）。
    tail = to_text((trust or {}).get("judgment")
                   or (trust or {}).get("brief") or (trust or {}).get("text") or "")
    if todo:
        tail += "另有 %d 项需要修改或加强（见下）。" % len(todo)
    paragraphs.append(tail)

    return paragraphs


def _rule_scope_origin(stats):
    """规则范围是**怎么定出来的** —— 一句话，写进总结。

    **只说"只开了一条"不够** —— 读者得知道去哪儿改回来，
    以及"开全部"是配置出来的还是配置坏了兜底兜出来的。
    """
    stats = stats or {}
    source = to_text(stats.get("ruleScopeSource") or "")
    path = to_text(stats.get("ruleScopeConfig") or
                   "board_core/review/review_config.json")
    # 报告里写相对路径 —— 绝对路径又长又暴露本机目录。
    try:
        from . import rules as rule_packages
        rel = os.path.relpath(path, rule_packages.plugin_root())
        if rel and not rel.startswith("..") and not os.path.isabs(rel):
            path = rel.replace("\\", "/")
    except Exception:
        pass
    if source == "explicit":
        return "本次调用显式指定"
    if source in ("config", "config-default"):
        return "配置项 `%s` 的 `rules.allRules`" % path
    if source in ("config-invalid", "config-error"):
        return to_text(stats.get("ruleScopeNote") or "配置读不出来，按默认开全部")
    if source == "missing":
        return "没有找到配置文件，按默认开全部"
    return ""


def _not_covered_note(stats):
    """「哪些东西这轮规则查不到」—— 按**本轮开放的规则范围**说话。

    开全部规则时是那句老话（业务逻辑、并发、安全不在覆盖范围内）；
    只开放了一部分规则时**不能说"安全没查"** —— 明文密码本身就是安全规则。
    换成"其它规则没开"，读者才知道该补什么。
    """
    stats = stats or {}
    scope = to_text(stats.get("ruleScope") or "all")
    if scope != "all":
        from . import rules as rule_packages
        summary = rule_packages.scope_open_summary(scope)
        return ("%s —— 业务逻辑、并发与其它安全风险没有规则覆盖"
                % (summary or "本轮只开放了部分规则"))
    return "业务逻辑、并发、安全不在规则覆盖范围内"


def build_overall(sections, results, stats, files=None):
    """总体结论：把各步结论 + 检视结果重新组织成**给用户看**的一段话。

    回答四件事：

    1. **实现了什么功能** —— 各步总结的结论（agent 自己写的）；
    2. **改了哪些文件** —— 本次改动落在哪些文件上，产物在哪；
    3. **现在这份代码是否完全可信** —— 检视覆盖了多少、查出了什么、
       **哪些东西静态规则查不了**；
    4. **哪些地方还需要修改或加强** —— 检视问题的建议 + 各步自述的遗留项。

    **只写事实**：查不到就说查不到，不写"质量良好"这类没有信息量的话。
    """
    stats = stats or {}
    sections = sections or []
    findings = collect_findings(results)
    severity_counts = stats.get("findingsBySeverity") or {}
    scope = stats.get("scope") or "changed"
    scanned = stats.get("scannedFiles") or 0
    rules_total = stats.get("rulesTotal") or 0
    total = len(findings)

    # ① 实现了什么功能
    implemented = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        implemented.append({
            "key": to_text(section.get("key") or ""),
            "label": to_text(section.get("label") or section.get("key") or ""),
            "headline": to_text(section.get("headline") or ""),
            "keyPoints": [to_text(item) for item in (section.get("keyPoints") or [])],
        })

    # ② 改了哪些文件
    changed = [to_text(item) for item in (files or []) if item]
    artifacts = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        for item in section.get("artifacts") or []:
            text = to_text(item)
            if text and text not in artifacts:
                artifacts.append(text)

    # ③ 是否完全可信
    #
    # **三份文本，别混**：
    # - ``text``      —— 完整版（子块里给读者看的那段）；
    # - ``brief``     —— 一句话版（列表页、摘要用）；
    # - ``judgment``  —— **判断**（"检出问题就还不能说可信"）——
    #   总体结论第三段只说事实（第二段已经说过）+ 判断，不复读完整版。
    #
    # **规则范围也要进这段** —— 只开了明文密码检测时，"未检出问题"
    # 只代表这一条规则没命中；照抄"业务逻辑、并发、安全不在覆盖范围内"
    # 会自相矛盾（这条规则本身就是安全类）。
    not_covered = _not_covered_note(stats)
    scan_blocked = bool(stats.get("scanBlocked"))
    files_in_scope = int(stats.get("filesInScopeCount") or 0)
    if scan_blocked:
        # **范围定出了文件，但一个都没真扫到** —— 这是"没查成"，
        # 不是"查过了没问题"。**绝不能写成"未检出问题"**。
        blocked_note = to_text(stats.get("scanBlockedNote") or
                               "本次改动定出了文件，但一个都没真正扫到。")
        level = "unknown"
        trust_brief = "本次改动一个文件都没真正扫到。"
        judgment = ("本次改动定出了 %d 个文件，但**一个都没真正扫到** —— "
                    "规则全部空转，未检出不代表没问题。"
                    % files_in_scope)
        trust = ("%s "
                 "这次**没有真正检视任何文件**，代码是否可信无法由本次检视证明。"
                 % blocked_note)
    elif scope == "unavailable":
        level = "unknown"
        trust_brief = "本次检视范围定不下来，没有真正查过任何文件。"
        judgment = ("本次检视范围定不下来，没有真正查过任何文件 —— "
                    "代码是否可信无法由本次检视证明。")
        trust = ("检视范围没能确定（不是 git 仓库，或 git 不可用）—— "
                 "这次**没有真正检视任何文件**，代码是否可信无法由本次检视证明。")
    elif scope == "clean":
        level = "unknown"
        trust_brief = "工作区没有未提交改动，没有可检视的内容。"
        judgment = ("工作区没有未提交改动，没有可检视的内容 —— "
                    "本次检视没有对代码做出任何判断。")
        trust = ("工作区没有未提交改动，没有可检视的内容 —— "
                 "本次检视**没有对代码做出任何判断**，可信度未被证明。")
    elif total == 0:
        level = "partial"
        trust_brief = "未检出问题。"
        judgment = ("未检出问题，但这只说明机械形态上没有明显缺陷；"
                    "%s，需要人工确认。" % not_covered)
        trust = ("静态规则扫了 %d 个文件、%d 条规则，未检出问题。"
                 "这只说明机械形态（格式、命名、常见缺陷模式）上没有明显缺陷；"
                 "%s，需要人工确认或补测试。" % (scanned, rules_total, not_covered))
    else:
        level = "low"
        trust_brief = "检出 %d 个问题。" % total
        judgment = ("检出 %d 个问题 —— 修完之前不能说可信；"
                    "%s，仍需人工确认。" % (total, not_covered))
        trust = ("静态规则扫了 %d 个文件、%d 条规则，检出 %d 个问题"
                 "（高 %d、中 %d、低 %d）。这些问题修完之前不能说可信；"
                 "%s，仍需人工确认。"
                 % (scanned, rules_total, total,
                    severity_counts.get("high") or 0,
                    severity_counts.get("medium") or 0,
                    severity_counts.get("low") or 0,
                    not_covered))

    # ④ 还需要修改或加强
    #    分两路：
    #    - **检视问题** —— 真缺陷，带文件行号，用户能定位 → 全部保留；
    #    - **各步遗留条目** —— 一半是"需要用户决定的事"，一半是纯工程内部细节
    #      （内部编号 QQ-007、框架机制 Mapper/PageHelper、仓库现状 src/test）→
    #      只留前者进文档，后者原样留在记录里（``todoHidden``），信息不丢。
    todo = []
    for finding in findings[:8]:
        location = location_of(finding)
        text = finding_title(finding)
        if location:
            text = "%s（%s）" % (text, location)
        if text not in todo:
            todo.append(text)

    # **首选**：agent 自己标了"待用户确认"的条目 —— 那是它的判断，一律进文档。
    #
    # **收尾总结先收** —— 它是"到收工时仍未拍板的"那一份，口径最权威；
    # 其他阶段写过的同一件事不再重复列一遍（13.1 是**按条目列**的，
    # 同一件事出现两次，读者会以为有两件事要拍板）。
    marked = []
    open_items = []
    delivery_bodies = set()

    def _add_delivery(prefix, item):
        text = "%s%s" % (prefix, item)
        if text not in marked:
            marked.append(text)
        delivery_bodies.add(item)

    delivery_sections = []
    other_sections = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        if to_text(section.get("key") or "") == DELIVERY_SECTION_ID:
            delivery_sections.append(section)
        else:
            other_sections.append(section)

    for section in delivery_sections:
        # 收尾总结**按块分流** —— 契约层（``board_core/summary.py``）说的
        # 四块与报告一一对应：结论 → 0.1 / 风险与遗留 → 12.3 /
        # 待用户确认 → 13.1 / 下一步 → 12.4。
        #
        # **不能靠关键词摘**（实测踩过）：「下一步」也会被"待确认/遗留"
        # 那套关键词摘走，于是下一步被塞进 13.1「待用户确认事项」——
        # 13.1 说"待确认"、13.3 说"没有未答复"，同一件事两种口径。
        markdown = to_text(section.get("markdown") or "")
        if delivery_block_headings(markdown):
            blocks = parse_delivery_blocks(markdown)
            for item in blocks["pending"]["items"]:
                _add_delivery(DELIVERY_ITEM_PREFIX, item)
            for item in blocks["legacy"]["items"]:
                _add_delivery(DELIVERY_LEGACY_PREFIX, item)
            for item in blocks["next"]["items"]:
                _add_delivery(DELIVERY_NEXT_PREFIX, item)
        else:
            # **没按四块写的（旧格式）** —— 退回关键词摘取，
            # 免得它整段掉在报告外面（形状问题由体检提醒，不在这里丢内容）。
            for item in extract_user_marked(section):
                _add_delivery(DELIVERY_ITEM_PREFIX, item)
            for item in extract_open_items(section):
                _add_delivery(DELIVERY_ITEM_PREFIX, item)

    for section in other_sections:
        label = to_text(section.get("label") or "")
        for item in extract_user_marked(section):
            if item in delivery_bodies:
                continue
            text = "[%s] %s" % (label, item)
            if text not in marked:
                marked.append(text)
        for item in extract_open_items(section):
            if item in delivery_bodies:
                continue
            text = "[%s] %s" % (label, item)
            if text in marked or text in open_items:
                continue
            open_items.append(text)

    readable, hidden = user_facing.split_user_facing(open_items)
    # agent 标过的优先（它可能标了启发式会误判成技术的那条）
    for text in marked:
        cleaned = user_facing.strip_internal_refs(text)
        if cleaned and cleaned not in todo:
            todo.append(cleaned)
    for text in readable:
        if text not in todo:
            todo.append(text)

    if not todo:
        scope = to_text(stats.get("ruleScope") or "all")
        if scope != "all":
            from . import rules as rule_packages
            summary = rule_packages.scope_open_summary(scope)
            todo.append("%s；"
                        "业务逻辑、并发与其它安全风险还没有规则覆盖，需要人工确认。"
                        % (summary or "本轮只开放了部分规则"))
        else:
            todo.append("业务逻辑、并发安全与异常边界不在静态规则覆盖范围内，需要人工确认。")

    if scan_blocked:
        headline = ("完成 %d 个节点的产出；改动 %d 个文件；静态检视**一个文件都没真正扫到**"
                    % (len(implemented), len(changed)))
    else:
        headline = "完成 %d 个节点的产出；改动 %d 个文件；静态检视%s" % (
            len(implemented), len(changed),
            "未检出问题" if total == 0 else "检出 %d 个问题" % total)

    trust_info = {"level": level, "text": trust, "brief": trust_brief,
                  "judgment": judgment}

    return {
        "headline": headline,
        "narrative": build_narrative(implemented, changed, artifacts, trust_info,
                                     todo, total, scanned, rules_total, scope,
                                     scan_blocked=scan_blocked,
                                     files_in_scope=files_in_scope),
        "implemented": implemented,
        "files": {
            "changed": changed,
            "artifacts": artifacts,
            "scanned": scanned,
        },
        "trust": trust_info,
        "todo": todo,
        # 被筛掉的纯工程内部细节与同话题重复项：**不进文档，但原样留在记录里** ——
        # 机器随时能查，用户看文档时不用被内部编号淹没。
        "todoHidden": hidden,
    }


def build_summary(results, stats, sections=None, files=None):
    """基于检视结果机械生成一份总结（结论先行、有主次、只留要点）。

    总结**内容**只有宿主 agent 知道（它这轮判断了什么）——
    这份是**机器口径**：问题数量、严重程度分布、最严重的几条。
    agent 可以用自己的总结覆盖它。

    **范围定不下来时不能说"没问题"**：不是 git 仓库、或者工作区压根没有改动，
    都报成 ``unknown`` —— 那是"没查过"，不是"查过没问题"。
    """
    stats = stats or {}
    findings = collect_findings(results)
    severity_counts = stats.get("findingsBySeverity") or {}
    total = len(findings)
    scanned = stats.get("scannedFiles") or 0
    rules_total = stats.get("rulesTotal") or 0
    rules_failed = stats.get("rulesFailed") or 0
    scope = stats.get("scope") or "changed"
    overall = build_overall(sections, results, stats, files=files)

    if stats.get("scanBlocked"):
        # **扫了 0 个文件** —— 判定为"无法判定"，不是"通过"。
        verdict = "unknown"
        headline = ("本次改动定了 %d 个文件，但**一个都没真正扫到** —— "
                    "这次**没有真正查过**，不能当作「没问题」"
                    % int(stats.get("filesInScopeCount") or 0))
    elif scope == "unavailable":
        verdict = "unknown"
        headline = ("没能确定检视范围（不是 git 仓库，或 git 不可用）—— "
                    "这次**没有真正查过**，不能当作「没问题」")
    elif scope == "clean":
        verdict = "unknown"
        headline = ("工作区没有未提交改动，没有可检视的内容")
    elif total == 0 and rules_failed:
        # **规则自己没跑成，不能算通过** —— 不再是"跑完了没检出问题"，
        # 而是"有的规则压根没执行完"，结论只能落在"没查成"。
        verdict = "unknown"
        headline = ("本次改动未检出问题，但有 **%d 条规则执行失败** —— "
                    "这些维度**没有真正查过**，不能当作「没问题」" % rules_failed)
    elif total == 0:
        verdict = "pass"
        headline = "本次改动未检出问题（扫了 %d 个文件，跑了 %d 条规则）" % (scanned, rules_total)
    elif severity_counts.get("critical"):
        verdict = "blocking"
        headline = "检出 %d 个问题，其中严重 %d 个（扫了 %d 个文件）" % (
            total, severity_counts.get("critical"), scanned)
    else:
        verdict = "issues_found"
        headline = "检出 %d 个问题（高 %d、中 %d、低 %d，扫了 %d 个文件）" % (
            total,
            severity_counts.get("high") or 0,
            severity_counts.get("medium") or 0,
            severity_counts.get("low") or 0,
            scanned,
        )

    # 要点与行动项按「问题标题」分组：
    # 同一条规则在多个文件/多行重复报同一个问题时，列出 5 条一模一样的要点没有意义。
    # 分组后一条要点代表一个问题，涉及的文件汇总到行动项的 paths 里。
    groups = []
    by_title = {}
    for finding in findings:
        title = finding_title(finding)
        group = by_title.get(title)
        if group is None:
            group = {"finding": finding, "title": title, "files": [], "count": 0}
            by_title[title] = group
            groups.append(group)
        group["count"] += 1
        path = finding.get("file") or ""
        if path and path not in group["files"]:
            group["files"].append(path)
    top = groups[:5]

    key_points = []
    for group in top:
        finding = group["finding"]
        label = SEVERITY_LABEL.get(finding["severity"], finding["severity"])
        location = location_of(finding)
        text = "[%s] %s" % (label, group["title"])
        if location:
            text = "%s（%s）" % (text, location)
        if group["count"] > 1:
            text = "%s（共 %d 处）" % (text, group["count"])
        key_points.append(text)

    action_items = []
    for group in top:
        finding = group["finding"]
        action_items.append({
            "priority": finding["severity"],
            "title": group["title"][:120],
            "detail": "规则「%s」检出%s" % (
                finding["ruleName"],
                "，共 %d 处" % group["count"] if group["count"] > 1 else ""),
            "paths": group["files"],
        })

    # ── 最终报告（Markdown） ──────────────────────────────────────────
    lines = []
    lines.append("## 结论\n")
    lines.append("%s\n" % headline)
    if total:
        lines.append("严重程度分布：%s\n" % "、".join(
            "%s %d" % (SEVERITY_LABEL.get(key, key), value)
            for key, value in sorted(severity_counts.items())
            if isinstance(value, int) and value > 0))
    lines.append("## 问题清单\n")
    if not findings:
        lines.append("没有检出问题。\n")
    else:
        by_rule = {}
        for finding in findings:
            by_rule.setdefault(finding["ruleName"], []).append(finding)
        for rule_name, items in by_rule.items():
            lines.append("### %s（%d 个）\n" % (rule_name, len(items)))
            for finding in items[:20]:
                label = SEVERITY_LABEL.get(finding["severity"], finding["severity"])
                location = location_of(finding)
                suffix = "（%s）" % location if location else ""
                lines.append("- [%s] %s%s\n" % (label, finding_title(finding), suffix))
            if len(items) > 20:
                lines.append("- …… 另有 %d 个同类问题见页面\n" % (len(items) - 20))
            lines.append("\n")
    lines.append("## 覆盖说明\n")
    if stats.get("scanBlocked"):
        lines.append("- 检视范围：本次改动定了 %d 个文件，但**一个都没真正扫到**"
                     "（文件读不出内容，规则全部空转）—— "
                     "**未检出不代表没问题**，需要真的扫过才能下结论\n"
                     % int(stats.get("filesInScopeCount") or 0))
    elif scope == "unavailable":
        lines.append("- 检视范围：**定不下来**（不是 git 仓库，或 git 不可用）—— "
                     "这次没有真正查过任何文件\n")
    elif scope == "clean":
        lines.append("- 检视范围：工作区**没有未提交改动**，没有可检视的内容\n")
    else:
        lines.append("- 检视范围：工作区未提交改动（%d 个文件参与检视）\n" % scanned)
    lines.append("- 规则：共 %d 条，失败 %d 条\n" % (rules_total, rules_failed))
    if to_text(stats.get("ruleScope") or "all") != "all":
        from . import rules as rule_packages
        scope_value = stats.get("ruleScope")
        summary = rule_packages.scope_open_summary(scope_value)
        rest = rule_packages.scope_rest_clause(scope_value)
        lines.append("- 规则范围：**%s**（%s）—— %s，不代表没有问题\n"
                     % (summary or "只开放了部分规则",
                        _rule_scope_origin(stats) or "规则范围已收紧",
                        rest or "覆盖范围以清单为准"))
    lines.append("- 这份总结是机器按检视结果汇总的；宿主 agent 可以用自己的判断覆盖它。\n")

    if stats.get("scanBlocked"):
        overview = ("这次**没有真正检视任何文件**（改动定了 %d 个文件，"
                    "但一个都没扫到）。" % int(stats.get("filesInScopeCount") or 0))
    elif scope in ("clean", "unavailable"):
        overview = "这次**没有真正检视任何文件**（%s）。" % (
            "代码仓库不是 git 仓库，或 git 不可用" if scope == "unavailable"
            else "工作区没有未提交改动")
    else:
        overview = "检视了 %d 个文件、%d 条规则，检出 %d 个问题。" % (scanned, rules_total, total)

    return {
        "verdict": verdict,
        "headline": headline,
        "overview": overview,
        "keyPoints": key_points,
        "actionItems": action_items,
        "markdown": "\n".join(lines),
        # **总体结论**（用户视角）：页面的第一屏就是它。
        # agent 可以用自己的总结覆盖（``--summary`` 里带 ``overall``）。
        "overall": overall,
    }


def apply_agent_summary(summary, agent_summary):
    """把宿主 agent 自己写的总结并进机器总结。

    - agent 给的字段覆盖机器字段（``headline`` / ``keyPoints`` / ``markdown`` …）；
    - agent 的 ``overall`` 与机器的 ``overall`` **按字段合并** —— agent 没写的
      子块（实现了什么 / 改了哪些文件 / 可不可信 / 还要干什么）保留机器口径；
    - agent 的 ``headline`` 是**它自己的结论**，不能丢：并进总体结论的叙述段最前面
      （页面上不再挂判定徽标，叙述段是唯一出口）。
    """
    if not agent_summary:
        return summary
    summary = dict(summary)
    machine_overall = summary.get("overall") or {}
    agent_overall = agent_summary.get("overall") or {}
    headline = to_text(agent_summary.get("headline") or "")

    summary.update(agent_summary)

    if agent_overall:
        merged = dict(machine_overall)
        merged.update(agent_overall)
        summary["overall"] = merged

    if headline:
        overall = summary.get("overall") or {}
        narrative = list(overall.get("narrative") or [])
        if not narrative or to_text(narrative[0]) != headline:
            narrative.insert(0, headline)
            overall["narrative"] = narrative
        summary["overall"] = overall
        summary["headlineSource"] = "agent"

    return summary


# ── 跑一次检视 ──────────────────────────────────────────────────────────


def run_review(repo_root, feature_dir=None, context=None, rule_ids=None, files=None,
               rule_scope=None):
    """跑一次检视，返回 ``{"runId", "results", "stats", "legacyIssues", ...}``。

    ``rule_scope`` 是规则范围（``all`` / ``plaintext-password``）；
    不传就读 ``board_core/review/review_config.json`` 的 ``rules.allRules``，
    并把**实际用的范围与来源**带进结果 —— 报告页重渲染时照它算，
    页面与这次扫描才不会各说各话。
    """
    repo_root = os.path.abspath(repo_root)
    started_at = _now_iso()
    results, stats, legacy = run_rules(repo_root, rule_ids=rule_ids, files=files,
                                       scope=rule_scope)
    finished_at = _now_iso()
    return {
        "runId": make_run_id(repo_root, started_at),
        "repoRoot": repo_root,
        "startedAt": started_at,
        "finishedAt": finished_at,
        "ruleScope": stats.get("ruleScope") or "",
        # 范围是怎么定的（配置文件 / 显式参数 / 默认）—— 报告里要说清
        "ruleScopeSource": stats.get("ruleScopeSource") or "",
        "ruleScopeConfig": stats.get("ruleScopeConfig") or "",
        "ruleScopeNote": stats.get("ruleScopeNote") or "",
        "results": results,
        "stats": stats,
        "legacyIssues": legacy,
        "context": context or {},
        # 检视当时的 git 状态 —— 交付报告靠它说清"证据对应哪个版本"
        "gitState": git_state(repo_root),
    }


def write_review_artifacts(feature_dir, run, summary=None, section_order=None, flow_key=None):
    """把这次检视的产物落盘。

    返回 ``{"review": 路径, "summary": 路径, "html": 路径, "markdown": 路径,
    "deliveryMarkdown": 路径, "deliveryJson": 路径, "flow": 路径}``。
    """
    if summary is None:
        summary = build_summary(run.get("results"), run.get("stats"))

    review = {
        "runId": run.get("runId") or "",
        "repoRoot": run.get("repoRoot") or "",
        "startedAt": run.get("startedAt") or "",
        "finishedAt": run.get("finishedAt") or "",
        "context": run.get("context") or {},
        # **本次开放了哪些规则 / 范围是怎么定的** —— 报告页按它裁规则清单，
        # 不再看配置文件当时的取值。
        "ruleScope": run.get("ruleScope") or (run.get("stats") or {}).get("ruleScope") or "",
        "ruleScopeSource": (run.get("ruleScopeSource")
                            or (run.get("stats") or {}).get("ruleScopeSource") or ""),
        "ruleScopeConfig": (run.get("ruleScopeConfig")
                            or (run.get("stats") or {}).get("ruleScopeConfig") or ""),
        "ruleScopeNote": (run.get("ruleScopeNote")
                          or (run.get("stats") or {}).get("ruleScopeNote") or ""),
        "results": run.get("results") or [],
        "stats": run.get("stats") or {},
        "summary": summary,
        "legacyIssues": run.get("legacyIssues") or 0,
        "gitState": run.get("gitState") or {},
    }

    # 原始结果（给程序看）
    directory = review_dir(feature_dir)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    review_file = write_text(
        review_path(feature_dir),
        json.dumps(review, ensure_ascii=False, indent=2, sort_keys=True))
    summary_file = write_text(
        summary_path(feature_dir),
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))

    # 流程记录（给页面与对账看）
    merge_review(feature_dir, review, flow_key=flow_key)

    # 报告页 + Markdown
    # **走 ``write_report_html``** —— 它是唯一会写 ``review/report-state.json``
    # 的入口；直接 ``write_text(render_html(...))`` 会让状态文件停在上一轮的指纹，
    # 已打开的页面永远判自己过期。模型也只建一次，三处产物共用。
    data = collect_report_data(feature_dir, section_order=section_order)
    model = delivery.build_model(data)
    html_file = write_report_html(feature_dir, data, model)
    markdown_file = write_report_markdown(feature_dir, data, model)

    # AI 代码交付报告（独立产物：人读的 Markdown + 机器读的 JSON）
    delivery_files = delivery.write_delivery_artifacts(feature_dir, model)

    return {
        "review": review_file,
        "summary": summary_file,
        "html": html_file,
        "markdown": markdown_file,
        "deliveryMarkdown": delivery_files["markdown"],
        "deliveryJson": delivery_files["json"],
        "flow": flow_path(feature_dir),
    }
