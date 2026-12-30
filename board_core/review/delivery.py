# -*- coding: utf-8 -*-
"""AI 代码交付报告 —— 交付总览的新结构。

**这份报告回答五个问题**：本次改了什么、需求是否落实、过程是否受控、
验证证据是否充分、哪些地方需要人重点看。

**三条硬规矩**（改之前先想清楚）：

1. **只写事实** —— 查不到就说查不到（"未提供""无法判定"），
   不写"质量良好""基本完成"这类没有信息量的话；
2. **不替验收下结论** —— 报告不改变 verify 裁定，也不代表人工批准合入；
3. **不编造证据** —— 插件拿不到的证据（验收裁定、独立评审、单测/E2E）
   一律写成**占位章节**，等人补（见 ``review/delivery.json``）。

**结构**：首页交付摘要（结论 + 关键事实 + 重要问题）＋ 六个专项章节。
不用一个"可信度 98 分"代替这些指标 —— **明确检查范围、结果和证据，
比综合评分更有助于可信验收**。

**数据来源**（都在 feature 目录里）：

- ``flow.json`` —— 各节点总结（需求/规格/计划/编码）；
- ``review/review.json`` —— 检视结果（规则、问题、统计、检视时的 git 状态）；
- ``PRD.md`` —— 验收标准清单（从 ``FR`` 小节里抽）；
- ``review/delivery.json`` —— **宿主 agent 补写的证据**（可选）；
- git 状态 —— 版本绑定与"证据是否还对应当前代码"。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re

from .model import (
    DELIVERY_ITEM_PREFIX,
    DELIVERY_LEGACY_PREFIX,
    DELIVERY_NEXT_PREFIX,
    DELIVERY_PRIORITY,
    DELIVERY_SECTION_ID,
    SEVERITY_LABEL,
    head_of,
    join_location,
    read_json,
    same_commit,
    to_text,
    write_text,
)
# **契约层的常量**：review 层消费它（方向是 review → contract，不是反过来）；
# 契约层不依赖 review 层（体检已经搬到 ``review/lint.py``）。
from ..summary import MAX_KEY_POINTS, parse_delivery_blocks
from . import entrypoints
from .acceptance import STATUS_PENDING, STATUS_PENDING_LABEL, display_status
# **章节结构的唯一真源** —— 目录文档与生成器共用这一份定义。
from . import outline
from .dimensions import (
    DIMENSION_NAME,
    dimension_name,
    dimension_summary,
    is_blocking,
    normalize_dimension,
)

STRING_TYPES = (str,)

# 报告模型版本（结构变了就 +1，方便下游判断）
MODEL_VERSION = 2

# 产物文件名
DELIVERY_MARKDOWN_NAME = "AI_DELIVERY_REPORT.md"
DELIVERY_JSON_NAME = "AI_DELIVERY_REPORT.json"
# 宿主 agent 补写证据的地方（占位章节的填写通道）
DELIVERY_OVERRIDE_NAME = "delivery.json"

# ── 六个交付指标（数据层保留，不再作为独立章节展示） ─────────────────────
# (键, 展示名) —— 顺序即展示顺序，别随手换。
METRICS = [
    ("requirement", "需求落实"),
    ("scope", "变更范围"),
    ("process", "过程受控"),
    ("verification", "验证充分性"),
    ("risk", "遗留风险"),
    ("evidence", "证据有效性"),
]

# ── 章节结构 ─────────────────────────────────────────────────────────────
#
# **结构定义在 ``outline.py``** —— 那里是唯一真源，目录文档与本模块共用它。
# 这里只留一份 ``(章号, 章名)`` 的简表给老调用方看。
#
# 报告分四篇：**AI代码可信检测报告 → 功能性验证 → 非功能性验证 → 证据与差异**。
CHAPTERS = [(item["no"], item["title"]) for item in outline.CHAPTERS]

# 「重要」的口径 —— 严重 + 高。页面上只把这一档提到前面，
# 中 / 低的问题留在「详情」tab 的完整清单里，不占正文的篇幅。
IMPORTANT_SEVERITIES = ("critical", "high")

# ── 需要用户关注的内容：页面上用红色字体标出来 ───────────────────────────
#
# 标记写在 Markdown 里，**只在报告页上生效**（``report.py`` 把它渲染成红色字）；
# 落盘的 Markdown 是纯文本、没有颜色，出库前统一剥掉（见 ``_strip_red``）。
#
# 口径：严重 / 高问题、架构红线（违反即不得合入）、本次阻断项、风险清单里的
# 「重点 / 待确认」行 —— 这些是**要人拿主意或马上动手**的内容。
RED_MARK = "{{red}}"
RED_END = "{{/red}}"


def _red(text):
    """把一段文字标成"需要用户关注"（页面上显示为红色）。"""
    return "%s%s%s" % (RED_MARK, to_text(text), RED_END)


def _strip_red(text):
    """落盘前剥掉红色标记 —— Markdown 没颜色，标记留着只是噪声。"""
    return re.sub(r"\{\{/?red\}\}", "", text or "")


def _strip_jumps(text):
    """落盘前剥掉跳转链接 —— 那边没有页面可跳，写成链接是坏链。"""
    return re.sub(r"\[([^\]]+)\]\(jump:[^)]*\)", r"\1", text or "")

# 未提供证据时统一用这个说法 —— 全篇一致，别一会儿"缺"一会儿"无"
NOT_PROVIDED = "未提供"

# 场景状态：**未执行** —— 这一条优先于一切（截图再漂亮也不算数）
CASE_STATUS_NOT_RUN = "未执行"

# 严重程度 → 审查优先级（首页按风险排序，不让人在大量通过项里找风险）
PRIORITY_BY_SEVERITY = {
    "critical": "重点",
    "high": "重点",
    "medium": "一般",
    "low": "提示",
    "info": "提示",
}

# ── 验收标准抽取（从 PRD.md） ────────────────────────────────────────────
#
# PRD 里验收标准挂在 ``##### FR1: 名称`` 下的 ``###### 验收标准`` 小节里，
# 逐条列出来。这里把它们抽成"编号 + 原文"，**只抽不判** ——
# 逐条是否落实由人（或补写的证据）来定，插件不猜。

_FR_HEADING = re.compile(r"^#{2,6}\s*(FR[0-9A-Za-z._-]*)\s*[:：]?\s*(.*)$")
_AC_HEADING = re.compile(r"^#{2,6}\s*(.*验收标准.*)\s*$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
_TABLE_SEP = re.compile(r"^\s*\|[\s:|-]+\|\s*$")

# **验收标准表格里「哪一列是验收标准」** —— 按表头认列，别按位置猜。
# 表头里出现这些词的那一列才是验收标准本身（``| 编号 | 验收标准 | 说明 |``
# 的验收标准在第 2 列，不是最后一列）。
_AC_COLUMN_HINTS = ("验收标准", "验收项", "验收条件", "验收要求", "验收点",
                     "判定标准", "判定条件", "验收")


def _acceptance_column(header):
    """表头 → 验收标准所在的列号；认不出来返回 ``-1``（退回用最后一列）。"""
    for index, cell in enumerate(header or []):
        if any(hint in cell for hint in _AC_COLUMN_HINTS):
            return index
    return -1

# ── PRD 的「需求 / 功能」骨架 ───────────────────────────────────────────
#
# 项目信息要展示特性名称（主标题）与需求编号、需求名称、主要实现的功能 ——
# 这些都来自 PRD 的标题与功能清单，**只抽不判**：抽到就写，抽不到就空着。
#
# **口径要对着插件自己的 PRD 模板**（``skills/autobiz-prd/references/prd_module.md``）：
# 模板里写的是「# 需求摘要」「## 1.需求概述」「## 2.6. 功能清单（必填）」，
# 而不是「需求：XXX」「功能清单」—— 早先的精确匹配按模板写就永远抽不到，
# 页面上「需求名称 / 主要实现的功能」恒为「未提供」。
_REQ_HEADING = re.compile(r"^(?:需求|Requirement)\s*[:：]\s*(.+?)\s*$")
# 「需求摘要 / 需求概述 / 需求说明」这类标题（**允许带章节编号**，
# 也允许带「【核心】」这种注记 —— 注记不提供信息量，认标题时要去掉）
_REQ_SUMMARY_HEADING = re.compile(
    r"^(?:\d+(?:\.\d+)*[.、]?\s*)?(?:需求摘要|需求概述|需求说明|需求背景|需求目标)"
    r"\s*(?:[【\[（(][^】\]）)]*[】\]）)])?\s*$")
# 「功能清单」标题（允许「2.6. 功能清单（必填）」这种带编号与后缀的形状）
_FEATURE_LIST_HEADING = re.compile(
    r"^(?:\d+(?:\.\d+)*[.、]?\s*)?功能清单(?:\s*[（(][^）)]*[）)])?\s*$")
_OVERVIEW_HEADING = re.compile(r"^(?:\d+(?:\.\d+)*[.、]?\s*)?功能概述\s*$")
_QUOTE_LINE = re.compile(r"^\s*>\s?(.*\S)\s*$")

# **没有信息量的标题** —— 它们不能当「需求名称」（"需求摘要"不是需求名）
_EMPTY_TITLES = ("需求摘要", "需求概述", "需求说明", "需求文档", "PRD", "prd", "需求")


def _is_empty_title(title):
    """这个标题有没有信息量 —— 「需求摘要【核心】」这类**没有**。

    「【核心】」这类注记只是标注，不提供需求名称 —— 认标题前先去掉它，
    否则需求名称会退化成一句没意义的标题。
    """
    text = (title or "").strip()
    if not text:
        return True
    text = re.sub(r"[【\[（(][^】\]）)]*[】\]）)]", "", text).strip()
    return text in _EMPTY_TITLES


def _clean_cell(text):
    return (text or "").strip().strip("*").strip()


def _strip_list_marker(text):
    """去掉引用块里那层列表标记（``> - 某某`` → ``某某``）。"""
    value = (text or "").strip()
    match = _LIST_ITEM.match(value)
    if match:
        return match.group(1).strip()
    return value


def extract_acceptance_criteria(prd_text):
    """从 PRD 文本里抽出验收标准条目。

    返回 ``[{"id", "text", "source"}]``；抽不到就返回空列表。

    **只抽不判**：抽出来的是"需求方要求了什么"，不是"做没做到"。
    """
    if not prd_text:
        return []
    items = []
    #: **不在「验收标准」小节里的引用块** —— 只在「一条都没抽到」时兜底用
    #: （实测踩过：PRD 没有验收标准小节，验收标准直接写成 ``>`` 引用列表，
    #:  结果整份验收标准被当成「不存在」，追溯核对整段静默跳过）。
    quote_items = []
    current_fr = ""
    in_ac = False
    # 当前表格里「验收标准」所在的列（-1 = 认不出来，用最后一列）
    table_column = -1
    lines = (prd_text or "").split("\n")
    index = 0
    total = len(lines)
    while index < total:
        line = lines[index].rstrip()
        stripped = line.strip()
        index += 1
        if stripped.startswith("#"):
            match = _FR_HEADING.match(stripped)
            if match:
                current_fr = match.group(1).strip()
                in_ac = False
                continue
            if _AC_HEADING.match(stripped):
                in_ac = True
                continue
            # 任何别的标题 → 验收标准小节结束
            in_ac = False
            continue
        if not in_ac:
            # **引用块**：不在验收标准小节里 → 先攒着当兜底候选。
            quote = _QUOTE_LINE.match(line)
            if quote:
                text = _strip_list_marker(quote.group(1).strip())
                if text:
                    quote_items.append({"id": "", "text": text, "source": current_fr})
            continue
        if _TABLE_SEP.match(line):
            continue
        table = _TABLE_ROW.match(line)
        if table:
            cells = [_clean_cell(cell) for cell in table.group(1).split("|")]
            cells = [cell for cell in cells if cell]
            if not cells:
                continue
            # **表头不算一条验收标准** —— Markdown 表格的表头后面一定
            # 跟着一行分隔行（``| --- | --- |``），用它认出表头。
            # 以前表头被当成一条验收标准，编号整体错位一格。
            if index < total and _TABLE_SEP.match(lines[index].rstrip()):
                table_column = _acceptance_column(cells)
                index += 1
                continue
            column = table_column
            if column is not None and 0 <= column < len(cells):
                text = cells[column]
            else:
                text = cells[-1] if len(cells) > 1 else cells[0]
            items.append({"id": "", "text": text, "source": current_fr})
            continue
        table_column = -1
        bullet = _LIST_ITEM.match(line)
        if bullet:
            text = bullet.group(1).strip()
            if text:
                items.append({"id": "", "text": text, "source": current_fr})
            continue
        # **验收标准小节里的引用块**（``> 某某``）也算一条验收标准。
        quote = _QUOTE_LINE.match(line)
        if quote:
            text = _strip_list_marker(quote.group(1).strip())
            if text:
                items.append({"id": "", "text": text, "source": current_fr})
    # **一条都没抽到 → 用引用块兜底**（PRD 没写验收标准小节的情形）。
    if not items and quote_items:
        items = quote_items
    # 编号：FR1-1 / FR1-2；没有 FR 小节时用 AC-1
    counters = {}
    for item in items:
        key = item["source"] or ""
        counters[key] = counters.get(key, 0) + 1
        item["id"] = ("%s-%d" % (key, counters[key])) if key else ("AC-%d" % counters[key])
    return items


def parse_prd_features(prd_text):
    """PRD 里的**需求编号 / 需求名称 / 主要实现的功能**。

    返回 ``{"requirementName", "requirementNos", "featureNames", "featureDetails"}``。

    **只抽不判** —— 抽出来的是"要做什么"，不是"做没做到"；
    抽不到就留空，页面显示「未提供」，不拿别处的话凑数。

    **需求名称的三条取法**（按可靠性排序）：

    1. 「需求：XXX」整行 —— 有人这么写就用它；
    2. 文档的一级标题（``# 需求摘要`` 这类**没有信息量**的标题不算）；
    3. 「需求概述」小节里的第一段话 —— 模板里最常见的形状。
    """
    result = {"requirementName": "", "requirementNos": [], "featureNames": [],
              "featureDetails": []}
    if not prd_text:
        return result
    in_list = False
    in_overview = False
    current = -1
    doc_title = ""
    overview_text = ""
    in_summary = False
    for raw in (prd_text or "").split("\n"):
        line = raw.rstrip()
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            # **一级标题** —— 需求名称的候选之一
            if stripped.startswith("# ") and not doc_title:
                doc_title = heading
            match = _REQ_HEADING.match(heading)
            if match:
                result["requirementName"] = match.group(1).strip()
                in_list = False
                in_overview = False
                in_summary = False
                continue
            if _REQ_SUMMARY_HEADING.match(heading):
                in_summary = True
                in_list = False
                in_overview = False
                continue
            if _FEATURE_LIST_HEADING.match(heading):
                in_list = True
                in_overview = False
                in_summary = False
                continue
            fr = _FR_HEADING.match(stripped)
            if fr:
                no = fr.group(1).strip()
                name = (fr.group(2) or "").strip()
                if no not in result["requirementNos"]:
                    result["requirementNos"].append(no)
                result["featureDetails"].append({"no": no, "name": name, "summary": ""})
                current = len(result["featureDetails"]) - 1
                in_list = False
                in_overview = False
                in_summary = False
                continue
            in_overview = bool(_OVERVIEW_HEADING.match(heading))
            in_list = False
            in_summary = False
            continue
        if in_list:
            if _TABLE_SEP.match(line):
                continue
            table = _TABLE_ROW.match(line)
            if table:
                cells = [_clean_cell(cell) for cell in table.group(1).split("|")]
                cells = [cell for cell in cells if cell]
                if len(cells) >= 2 and cells[0] not in ("类型", "分类", "序号"):
                    name = cells[1]
                    if name and name not in result["featureNames"]:
                        result["featureNames"].append(name)
                continue
            in_list = False
        if in_overview and current >= 0:
            quote = _QUOTE_LINE.match(line)
            if quote:
                summary = result["featureDetails"][current]["summary"]
                result["featureDetails"][current]["summary"] = (
                    (summary + " " + quote.group(1)).strip() if summary else quote.group(1))
                continue
            in_overview = False
        if in_summary and not overview_text:
            quote = _QUOTE_LINE.match(line)
            text = quote.group(1) if quote else stripped
            if text and not text.startswith("|"):
                overview_text = text
    # 功能清单里没有列功能 → 退到 FR 小节的标题（那也是"主要实现的功能"）。
    if not result["featureNames"]:
        for item in result["featureDetails"]:
            if item.get("name") and item["name"] not in result["featureNames"]:
                result["featureNames"].append(item["name"])
    # 需求名称：还没拿到就按「一级标题 → 需求概述首段」回退。
    if not result["requirementName"]:
        title = (doc_title or "").strip()
        if title and not _is_empty_title(title):
            result["requirementName"] = title
    if not result["requirementName"] and overview_text:
        result["requirementName"] = overview_text.strip()
    return result


def read_text_file(path):
    """按 UTF-8 读文本；读不到返回空串。"""
    if not path:
        return ""
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


# ── 证据引用：只认真实存在的文件 ─────────────────────────────────────────
#
# **报告里出现的每个文件名都必须真的存在** —— 杜撰一个
# ``E2E_REPORT.md`` 挂在证据位上，读者会当成真跑过。
# 找不到就把这段引用去掉（没有就是没有），不拿"应该有"糊弄过去。

_EVIDENCE_FILE_RE = re.compile(
    r"[0-9A-Za-z_.\-/\\]*[0-9A-Za-z_]\.(?:md|markdown|log|json|txt|xml|yaml|yml|csv|tsv|"
    r"html?|png|jpe?g|gif|svg|webp|pdf|docx?|xlsx?|pptx?|zip|tar|gz|har|sql|sh|bat|"
    r"java|kt|ts|tsx|js|jsx|vue|py|go|rs|jar|class|properties|conf|ini)")


def _evidence_file_exists(token, feature_dir="", repo_root=""):
    """一个文件引用在项目里是否真的存在。"""
    name = to_text(token).strip().strip(u"\"'（）()[]")
    if not name:
        return False
    if os.path.isabs(name):
        return os.path.exists(name)
    bases = []
    if feature_dir:
        bases.append(feature_dir)
        # **约定证据目录** —— 证据产物就落在这儿（见 ``review/evidence.py``）。
        bases.append(os.path.join(feature_dir, "review", "evidence"))
        parent = os.path.dirname(feature_dir)
        if parent:
            bases.append(parent)
    if repo_root:
        bases.append(repo_root)
    for base in bases:
        try:
            if os.path.exists(os.path.join(base, name)):
                return True
        except Exception:
            continue
    return os.path.exists(name)


def real_evidence(text, feature_dir="", repo_root=""):
    """证据文字里**不存在的文件引用**去掉，其余原样保留。

    ``"UNIT_TEST_REPORT.md · UT-01"`` —— 文件不在项目里就只剩 ``"UT-01"``；
    说明性文字（不是文件名）**不动**。
    """
    value = to_text(text)
    if not value.strip():
        return ""

    def _replace(match):
        token = match.group(0)
        if _evidence_file_exists(token, feature_dir, repo_root):
            return token
        return u""

    result = _EVIDENCE_FILE_RE.sub(_replace, value)
    # 删掉文件后残留的孤立分隔符（"· UT-01" → "UT-01"）
    result = re.sub(u"[·・]\\s*(?=[，,；;、]|$)", u"", result)
    result = re.sub(u"^[·・、，,；;\\s]+", u"", result)
    result = re.sub(u"\\s*[·・]+$", u"", result)
    result = re.sub(u"\\s*[、，,；;]\\s*$", u"", result)
    result = re.sub(u"([、，,；;])\\s*([、，,；;])", u"\\2", result)
    return result.strip()


def _sanitize_evidence(override, feature_dir="", repo_root=""):
    """把补写通道里的证据引用过一遍 —— 不存在的文件不当证据。"""
    if not override:
        return override
    result = dict(override)
    for key, value in override.items():
        if isinstance(value, dict):
            if "evidence" in value:
                item = dict(value)
                item["evidence"] = real_evidence(to_text(item.get("evidence")),
                                                 feature_dir, repo_root)
                result[key] = item
        elif isinstance(value, list):
            items = []
            for entry in value:
                if isinstance(entry, dict) and "evidence" in entry:
                    entry = dict(entry)
                    entry["evidence"] = real_evidence(to_text(entry.get("evidence")),
                                                     feature_dir, repo_root)
                items.append(entry)
            result[key] = items
    return result


# ── 小的取数工具 ─────────────────────────────────────────────────────────


def _rule_runs(results):
    """每条规则的执行台账 —— 6.2 规则级表靠它判"真的扫到没有"。

    只留判定要用的字段（状态 / 扫了几个文件 / 检查项命中数），不重复带问题正文。
    """
    runs = []
    for result in results or []:
        if not isinstance(result, dict):
            continue
        runs.append({
            "ruleId": to_text(result.get("ruleId") or ""),
            "ruleName": to_text(result.get("ruleName") or ""),
            "dimension": normalize_dimension(result.get("dimension")),
            "status": to_text(result.get("status") or ""),
            "message": to_text(result.get("message") or ""),
            "filesScanned": int((result.get("stats") or {}).get("filesScanned") or 0),
            "checks": [item for item in (result.get("checks") or [])
                       if isinstance(item, dict)],
        })
    return runs


def _findings_of(results):
    """摊平各条规则的问题（带规则名）。"""
    flattened = []
    for result in results or []:
        if not isinstance(result, dict):
            continue
        rule_name = to_text(result.get("ruleName") or result.get("ruleId") or "")
        for finding in result.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            severity = finding.get("severity") or "info"
            flattened.append({
                "severity": severity,
                "severityLabel": SEVERITY_LABEL.get(severity, severity),
                "ruleId": to_text(result.get("ruleId") or ""),
                "ruleName": rule_name,
                "dimension": normalize_dimension(finding.get("dimension")),
                "dimensionName": dimension_name(finding.get("dimension")),
                "title": to_text(finding.get("title") or finding.get("message") or ""),
                "path": to_text(finding.get("path") or ""),
                "line": finding.get("line") or "",
                "detail": to_text(finding.get("detail") or ""),
                "evidence": to_text(finding.get("evidence") or ""),
                "suggestion": to_text(finding.get("suggestion") or ""),
                "checkId": to_text(finding.get("checkId") or ""),
            })
    order = ["critical", "high", "medium", "low", "info"]
    flattened.sort(key=lambda item: order.index(item["severity"])
                   if item["severity"] in order else len(order))
    return flattened


def _table(headers, rows):
    """Markdown 表格。"""
    lines = ["| " + " | ".join(headers) + " |",
             "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        cells = []
        for cell in row:
            text = to_text(cell).replace("|", "\\|").replace("\r", " ").replace("\n", " ")
            cells.append(text)
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def _load_override(feature_dir):
    """读宿主 agent 补写的证据（``review/delivery.json``）；没有就返回空壳。"""
    if not feature_dir:
        return {}
    path = os.path.join(feature_dir, "review", DELIVERY_OVERRIDE_NAME)
    raw = read_json(path)
    return raw if isinstance(raw, dict) else {}


def load_override(feature_dir):
    """公开口：读人工补写的证据（``review/delivery.json``）。"""
    return _load_override(feature_dir)


def merge_override(auto, human):
    """合并「自动收编的证据」与「人工写的证据」。

    **人工优先** —— 人在 ``review/delivery.json`` 里写了就以它为准；
    人工没写的类别用自动收编的结果补上；两边都没有的类别**不出现**
    （报告里仍然是「未提供」，口径不变）。

    列表类（``acceptance`` / ``scenarios`` / ``traceability``）按整体取舍：
    人工写了非空列表就整份用人工的，不做逐条拼接 ——
    半人工半自动的清单看着像真的，其实更难核对。
    """
    auto = auto if isinstance(auto, dict) else {}
    human = human if isinstance(human, dict) else {}
    merged = dict(auto)
    for key, value in human.items():
        if key == HIDDEN_EVIDENCE_KEY:
            continue
        if isinstance(value, (list, dict)) and not value:
            # 人工写了空壳 —— 不覆盖自动收编到的结果。
            continue
        merged[key] = value
    # 「本项目不适用」的类别 —— 人工声明的 + 约定目录里声明的，取并集。
    hidden = list(hidden_evidence_keys(human))
    for key in hidden_evidence_keys(auto):
        if key not in hidden:
            hidden.append(key)
    merged[HIDDEN_EVIDENCE_KEY] = hidden
    return merged


def _override_section(override, key):
    """取补写文件里的某一段（字典或列表）；没有就返回 None。"""
    value = override.get(key)
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return value
    return {"text": to_text(value)}


# ── 「本项目不适用」的证据类别 ───────────────────────────────────────────
#
# 有些类别的证据**本项目压根不会有**（没有独立评审环节、目标工程没有前端，
# 联调无从谈起）。这类东西默认显示成「未提供」是在**制造噪音**：
# 读者会以为漏干了活。因此允许补写文件在顶层声明 ``hiddenEvidence``：
#
#     {"hiddenEvidence": ["integration", "independentReview"], ...}
#
# 声明了的类别**整类不出现** —— 验证卡片、指标卡计数、验证表格、
# 「后续验证事项」都不带它。它**不是**"已通过"，只是"本项目不适用"，
# 所以报告不会因此多说一句"某项已验证"。
HIDDEN_EVIDENCE_KEY = "hiddenEvidence"

# 这七类才是**证据类别** —— ``hiddenEvidence`` 只对它们生效。
# 覆盖率与性能是"跑了没有、跑了多少"，单列在覆盖率进度条里，
# 不属于"证据给了没有"，所以不在这个名单里。
#
# **``browserTest``**（浏览器端到端）也在名单里：目标工程没有 UI 的项目
# 可以整类声明不适用，0.4 那行就不出现 —— 而不是常年挂一行"未执行"。
#
# **``acceptance``**（验收判定）也在名单里：项目压根没有 PRD / 没有验收标准时，
# 可以整类声明不适用 —— **但有验收标准却不判定，插件照样点名**
# （门禁与前置检查看的是「有没有逐条给结论」，不是「有没有这一类」）。
EVIDENCE_CLASS_KEYS = (
    "static", "compile", "unitTest", "e2eTest",
    "integration", "independentReview", "browserTest",
    "acceptance", "qualityFloor", "freshVerification",
    "testEffectiveness", "runtimeCheck", "autoRun", "integration",
    "performanceBaseline", "securityScan", "boundaryTestPlan", "copyFiles",
    "releaseRecord", "observabilityCheck", "nextActions",
)


def hidden_evidence_keys(override):
    """本项目声明为「不适用」的证据类别（键名集合）。

    没声明、或声明写得不对（不是数组、元素不是字符串），都按"没声明"处理 ——
    **宁可多显示一张卡片，也不要凭空少一类证据**。
    """
    override = override or {}
    raw = override.get(HIDDEN_EVIDENCE_KEY)
    if isinstance(raw, STRING_TYPES):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return set()
    keys = set()
    for item in raw:
        if not isinstance(item, STRING_TYPES):
            continue
        text = to_text(item).strip()
        if text in EVIDENCE_CLASS_KEYS:
            keys.add(text)
    return keys


def evidence_hidden(override, key):
    """这一类证据在本项目是不是「不适用」（不出现）。"""
    return key in hidden_evidence_keys(override)


def visible_evidence_classes(override, classes):
    """按本项目声明过滤证据类别列表。

    ``classes`` 是 ``(key, label)`` 序列；返回**顺序不变**的子列表。
    """
    hidden = hidden_evidence_keys(override)
    return [item for item in classes if item[0] not in hidden]


# **对外的三个取数口** —— 页面视图层（``overview.py``）也要用同一份口径，
# 别在那里另抄一遍"补写文件里哪一段算证据"。
def override_section(override, key):
    """取补写文件里的某一段；没有就返回 None（公开口，内部走 ``_override_section``）。"""
    return _override_section(override or {}, key)


def status_of(section, default=NOT_PROVIDED):
    """取补写段里的"结果"字段（公开口）。"""
    return _status_of(section, default)


# **明确表示「这一类本轮没做」的状态词** —— 写了它**不算**证据已提供。
#
# 只按**整词**或前缀判断，不做包含匹配：``"24 通过 / 0 失败 / 0 跳过"``
# 这种统计口径里也出现「失败」「跳过」，按包含判断会被误判成「没提供」。
_STATUS_NOT_PROVIDED = (
    "未执行", "未提供", "未覆盖", "未验证", "未通过", "不适用",
    "待人工确认", "待确认", "失败", "跳过", "无",
)


def status_provided(section):
    """补写段里的状态**是否代表这一类证据真的拿到了**。

    返回状态文本（代表「提供了」）或空串（代表「本轮没做 / 没提供」）。

    **为什么单独一个口** —— 门禁与后续动作要区分两件事：
    「这一类有证据」与「这一类本轮没做，但已经如实说明了」。
    前者算通过，后者只算**已说明**（门禁不逼人编证据，报告如实显示
    「未执行」，但不能当成证据到手了）。
    """
    text = _status_of(section, "")
    if not text:
        return ""
    stripped = text.strip()
    if stripped in _STATUS_NOT_PROVIDED:
        return ""
    if stripped.startswith(u"未") or stripped.startswith(u"待人工"):
        return ""
    return stripped


def test_plan_section(model):
    """**测试方案**（``review/test-plan.md``）—— 公开口（页面共用）。"""
    return _test_plan_section(model)


def skipped_tests_section(override):
    """**未执行用例** —— 公开口（页面共用）。"""
    return _skipped_tests_section(override)


def evidence_of(section, default=NOT_PROVIDED):
    """取补写段里的"证据"字段（公开口）。"""
    return _evidence_of(section, default)


def _evidence_of(section, default=NOT_PROVIDED):
    """从补写段里取"证据"字段；没有就返回默认说法。"""
    if isinstance(section, dict):
        for key in ("evidence", "source", "ref"):
            value = section.get(key)
            if isinstance(value, STRING_TYPES) and value.strip():
                return value.strip()
    return default


def _status_of(section, default=NOT_PROVIDED):
    """从补写段里取"结果"字段。

    **注意**：``json.loads`` 出来的是 ``str`` —— 用 ``isinstance(v, str)``
    判断才能把补写的内容认出来。
    """
    if isinstance(section, dict):
        for key in ("status", "result", "conclusion"):
            value = section.get(key)
            if isinstance(value, STRING_TYPES) and value.strip():
                return value.strip()
    return default


# ── 模型构建 ─────────────────────────────────────────────────────────────


def build_model(data, feature_dir=None, repo_root=None, current_git=None):
    """把 feature 目录里的数据收拢成**一份**交付报告模型。

    ``data`` 是 ``report.collect_report_data`` 的结果（节点总结 + 检视结果）。
    ``current_git`` 给定时直接当作"现在的 git 状态"（测试与复用场景）。
    """
    data = data or {}
    feature_dir = feature_dir or to_text(data.get("featureDir") or "")
    review = data.get("review") or {}
    stats = review.get("stats") or {}
    summary = review.get("summary") or {}
    overall = summary.get("overall") or {}
    sections = data.get("sections") or []
    context = data.get("context") or {}

    repo_root = repo_root or to_text(data.get("repoRoot") or review.get("repoRoot") or "")
    # **证据的三个来源**（合并后只有一个口径）：
    #   ① 自动收编 —— 约定目录 ``review/evidence/`` + 仓库里的标准测试报告；
    #   ② 人工补写 —— ``review/delivery.json``（**优先**）；
    #   ③ 都没写   —— 报告里仍然是「未提供」。
    try:
        from . import evidence as review_evidence
        auto_override, evidence_trace = review_evidence.collect_evidence(
            feature_dir, repo_root)
    except Exception:
        auto_override, evidence_trace = {}, {"sources": [], "failures": [],
                                             "notApplicable": {}}
    human_override = _sanitize_evidence(_load_override(feature_dir),
                                        feature_dir, repo_root)
    override = merge_override(auto_override, human_override)
    # **端到端场景并进第 3 章** ——
    # 浏览器跑出来的用例**就是业务场景**（走哪个页面、点哪些按钮、预期什么、
    # 实际怎样、有没有截图）。它不该只躺在 0.6 那个小节里，
    # 而该是第 3 章「业务场景验证」的场景来源。
    #
    # **人工写的场景是骨架**（人定的清单优先），端到端补上实际结果与截图；
    # 端到端多出来的场景追加在后面。
    try:
        from . import evidence as review_evidence
        browser_scenarios = review_evidence.browser_scenarios(feature_dir)
    except Exception:
        browser_scenarios = []
    if browser_scenarios:
        override["scenarios"] = _merge_scenarios(
            _override_section(override, "scenarios") or [], browser_scenarios)
    # **测试范围**（``review/test-scope.json``）—— 按代码改动算出的「该测什么」。
    # 读不到就是没算过 —— **不编范围**，报告里如实写「未提供」。
    try:
        from . import testscope as review_testscope
        test_scope = review_testscope.read_scope(feature_dir)
    except Exception:
        test_scope = {}
    # **测试前置条件**（启动方式 / 权限控制 / 认证信息 / 浏览器测试 / 环境资源）——
    # 技能交互时问用户后落在 ``review/test-targets.json``；没问过就是没有。
    try:
        from . import testscope as review_testscope
        test_conditions = review_testscope.read_conditions(feature_dir)
    except Exception:
        test_conditions = {}
    # **「本项目不适用」的声明**（``review/evidence/not-applicable.json``）——
    # 整类不出现，但原因要留在报告里（11.3 证据索引会写）。
    not_applicable = evidence_trace.get("notApplicable") or {}
    if not_applicable.get("classes"):
        hidden = list(hidden_evidence_keys(override))
        for name in not_applicable.get("classes") or []:
            if name not in hidden:
                hidden.append(name)
        override[HIDDEN_EVIDENCE_KEY] = hidden

    findings = _findings_of(review.get("results"))
    severity_counts = stats.get("findingsBySeverity") or {}
    dimension_counts = stats.get("findingsByDimension") or {}
    scope = to_text(stats.get("scope") or "changed")
    scanned = stats.get("scannedFiles") or 0
    rules_total = stats.get("rulesTotal") or 0
    rules_failed = stats.get("rulesFailed") or 0
    changed_files = list(overall.get("files", {}).get("changed") or [])
    file_list = stats.get("fileList") or []
    artifacts = list(overall.get("files", {}).get("artifacts") or [])

    # ── git：检视当时的版本 + 现在的版本 ──────────────────────────────
    recorded_git = review.get("gitState") or {}
    current_git = current_git or {}
    if not current_git and repo_root:
        try:
            from .scan import git_state
            current_git = git_state(repo_root)
        except Exception:
            current_git = {}

    # ── 验收标准（从 PRD 抽） ─────────────────────────────────────────
    prd_path = os.path.join(feature_dir, "PRD.md") if feature_dir else ""
    prd_text = read_text_file(prd_path)
    criteria = extract_acceptance_criteria(prd_text)
    acceptance_override = _override_section(override, "acceptance") or []
    # **机器判定的事实** —— 脚本算：每条验收标准关联到哪些用例、过没过。
    # 与「谁写的结论」无关：结论是人 / 模型写的，事实永远是脚本算的。
    try:
        from . import acceptance as review_acceptance
        acceptance_facts = review_acceptance.build_facts(
            feature_dir, repo_root, criteria,
            list(file_list) + list(changed_files))
    except Exception:
        acceptance_facts = {"criteria": [], "changedFiles": [], "orphanCases": []}
    # **结论出处** —— 人工补写（delivery.json）优先于自动收编（acceptance.json）。
    human_acceptance = _override_section(human_override, "acceptance") or []
    if isinstance(human_acceptance, (list, tuple)) and human_acceptance:
        verdict_source = "delivery.json"
    elif acceptance_override:
        verdict_source = "acceptance.json"
    else:
        verdict_source = ""
    criteria = _merge_acceptance(criteria, acceptance_override)
    # **接口 / E2E 的「输入 / 预期 / 实际」兜底** —— 人工 / 模型写的优先，
    # 没写的那几格从 ``review/evidence/e2e-data.json`` 补上（报告 2.2 用）。
    try:
        e2e_data = review_acceptance.e2e_data_by_criterion(feature_dir)
    except Exception:
        e2e_data = {}
    criteria = review_acceptance.merge_verdicts(
        criteria, acceptance_override, acceptance_facts, verdict_source, e2e_data)
    # **PRD 的需求 / 功能骨架** —— 项目信息的需求编号 / 需求名称 / 主要实现的功能从这里来。
    prd_features = parse_prd_features(prd_text)
    # 验收证据里的文件名也要是真的 —— 否则"通过"是假的。
    for item in criteria:
        if item.get("evidence"):
            item["evidence"] = real_evidence(to_text(item.get("evidence")),
                                              feature_dir, repo_root)

    # ── 本地已有的数据（报告以前没读的那几份） ─────────────────────────
    #
    # **Hook 事件流水**（``hooks.ndjson``）—— 看板状态每次推进都追加一条，
    # 「过程受控」这个指标以前只能写「未提供」。
    try:
        from . import process as review_process
        hook_summary = review_process.summarize(feature_dir)
    except Exception:
        hook_summary = {"available": False, "count": 0, "nodes": [], "sessions": [],
                        "first": "", "last": "", "transitions": []}
    # **实施计划里的文件清单**（``plan.md``）—— 「变更范围」以前写「未提供计划文件清单」。
    try:
        from . import plan as review_plan
        planned = review_plan.planned_files(feature_dir)
    except Exception:
        planned = []
    # **删除与迁移的文件**（git 状态里本来就有）
    removed_files = list(stats.get("removedFiles") or [])

    model = {
        "version": MODEL_VERSION,
        "generatedAt": to_text(data.get("generatedAt") or ""),
        "featureId": to_text(data.get("featureId") or ""),
        "repoRoot": repo_root,
        "featureDir": feature_dir,
        "context": {
            "subProduct": to_text(context.get("subProduct") or ""),
            "deployUnit": to_text(context.get("deployUnit") or ""),
            "workspace": to_text(context.get("workspace") or ""),
        },
        "review": {
            "runId": to_text(review.get("runId") or ""),
            "startedAt": to_text(review.get("startedAt") or ""),
            "finishedAt": to_text(review.get("finishedAt") or ""),
            "scope": scope,
            # **本次开放的规则范围 + 来源** —— 页面与正文都按它裁规则清单。
            "ruleScope": to_text(review.get("ruleScope") or
                                 stats.get("ruleScope") or ""),
            "ruleScopeOnly": bool(stats.get("ruleScopeOnly")) or
                             to_text(review.get("ruleScope") or "") not in ("", "all"),
            "ruleScopeSource": to_text(review.get("ruleScopeSource") or
                                       stats.get("ruleScopeSource") or ""),
            "ruleScopeConfig": to_text(review.get("ruleScopeConfig") or
                                       stats.get("ruleScopeConfig") or ""),
            "ruleScopeNote": to_text(review.get("ruleScopeNote") or
                                     stats.get("ruleScopeNote") or ""),
            # **本轮开放的规则 id 清单** —— 报告正文要说清"开放了哪些"，
            # 只写"只开放了部分规则"读者不知道漏了什么。
            "ruleScopeRuleIds": list(review.get("ruleScopeRuleIds") or
                                     stats.get("ruleScopeRuleIds") or []),
            "scannedFiles": scanned,
            "rulesTotal": rules_total,
            "rulesFailed": rules_failed,
            # **扫了 0 个文件** —— 报告各处据此写「未真正检视」，
            # 而不是「未检出问题」（0 个文件 ≠ 没问题）。
            "scanBlocked": bool(stats.get("scanBlocked")),
            "scanBlockedNote": to_text(stats.get("scanBlockedNote") or ""),
            "scannedFileCount": int(stats.get("scannedFileCount") or 0),
            "filesInScopeCount": int(stats.get("filesInScopeCount") or 0),
            "severityCounts": severity_counts,
            "dimensionCounts": dimension_counts,
            "rules": _rule_runs(review.get("results")),
            "totalFindings": len(findings),
        },
        "git": {
            "recorded": recorded_git,
            "current": current_git,
        },
        "changeScale": stats.get("changeScale") or {},
        "changedFiles": changed_files,
        "fileList": file_list,
        "filesInScope": list(stats.get("filesInScope") or []),
        "findings": findings,
        "criteria": criteria,
        "prdFeatures": prd_features,
        # **验收事实** —— 机器判定的依据（候选用例、结果、改动文件）。
        "acceptanceFacts": acceptance_facts,
        # **PRD 在不在** —— 2.1 的归因要分「没有 PRD」与「有 PRD 但抽不出条目」两种，
        # 这两件事的补齐路径完全不同，不能写成同一句。
        "prdPresent": bool(prd_text),
        # **本地已有的数据**（线1 自动采集）
        "hookEvents": hook_summary,
        "plannedFiles": planned,
        "removedFiles": removed_files,
        "sections": sections,
        # **总结缺口** —— 这次流程该有哪几节、实际缺哪几节。
        # 以前这个信息只在 hook 里算，报告页看不见。
        "summaryGaps": list(data.get("summaryGaps") or []),
        # **核心产物解析失败** —— 文件在、但读不了；报告必须看得见，
        # 否则一份坏掉的 review.json 会让整份报告悄悄变成「未做检视」。
        "inputErrors": list(data.get("inputErrors") or []),
        "artifacts": artifacts,
        "override": override,
        # **收编留痕** —— 收编到了什么、从哪个文件来的、哪里解析失败。
        "evidenceTrace": evidence_trace,
        # **测试范围** —— 按代码改动算出来的「这次该测什么」
        # （``review/test-scope.json``，由 ``hooks/test_scope.py`` 落盘）。
        # 没有就是没算过 —— **不编范围**。
        "testScope": test_scope,
        # **测试前置条件** —— 启动方式 / 权限控制 / 认证信息 / 浏览器测试 / 环境资源。
        "testConditions": test_conditions,
        # **本项目不适用的类别与原因**
        "notApplicable": not_applicable,
        # 本项目声明为「不适用」的证据类别 —— 页面与正文都按它过滤。
        "hiddenEvidence": sorted(hidden_evidence_keys(override)),
        # 四个维度的覆盖情况 —— 空维度也占一行（见 ``dimensions.py``）
        "dimensions": dimension_summary(dimension_counts),
        "narrative": list(overall.get("narrative") or []),
        "todo": list(overall.get("todo") or []),
        "todoHidden": list(overall.get("todoHidden") or []),
        "trust": overall.get("trust") or {},
    }
    model["metrics"] = _build_metrics(model)
    model["entryPoints"] = _detect_entry_points(model)
    model["callGraph"] = _analyze_call_graph(model)
    model["chapters"] = _build_chapters(model)
    # **截图证据的版本** —— 宿主记的拍摄时 git head 与核对结果。
    # 放进模型是为了让 JSON 产物也能看到「这批截图对应哪一版代码」。
    # **必须在 model 建好之后算** —— 比对要用 ``git.current`` / ``git.recorded``。
    model["shotVersion"] = _shot_version_info(feature_dir, model)
    # **篇 → 章 → 小节 的树** —— 页面导航与 JSON 产物共用这一份。
    model["outline"] = _build_outline(model)
    return model


def _analyze_call_graph(model):
    """反向调用链：改动文件之外的、被链路波及的入口。"""
    repo_root = model.get("repoRoot") or ""
    java_files = []
    for item in model.get("fileList") or []:
        path = to_text(item.get("path") or "") if isinstance(item, dict) else to_text(item)
        if path.lower().endswith(".java"):
            java_files.append(item if isinstance(item, dict) else {"path": path})
    if not repo_root or not java_files:
        return {"entries": [], "changedMethods": [], "stats": {}}
    try:
        from . import callgraph
        return callgraph.analyze(repo_root, java_files)
    except Exception:
        # 调用链分析是**加分项** —— 出问题不能拖垮整份报告
        return {"entries": [], "changedMethods": [], "stats": {}}


def _detect_entry_points(model):
    """改动文件里声明的入口方法（HTTP / MQ / 定时任务 / RPC）。

    拿不到仓库或文件清单就返回空列表 —— **不猜**。
    """
    repo_root = model.get("repoRoot") or ""
    paths = []
    for item in model.get("fileList") or []:
        path = to_text(item.get("path") or "")
        if path:
            paths.append(path)
    if not paths:
        paths = list(model.get("filesInScope") or [])
    if not repo_root or not paths:
        return []
    try:
        return entrypoints.detect(repo_root, paths)
    except Exception:
        return []


def _merge_acceptance(criteria, override_items):
    """把补写的"验收结论"并进抽出来的验收标准清单。

    补写里给了 id 就对上号；对不上就单列，不覆盖原文。
    """
    if not override_items:
        for item in criteria:
            item.setdefault("status", "待人工确认")
            item.setdefault("evidence", NOT_PROVIDED)
            item.setdefault("reason", "")
        return criteria
    if not isinstance(override_items, list):
        override_items = [override_items]
    by_id = {}
    for item in override_items:
        if isinstance(item, dict):
            key = to_text(item.get("id") or "").strip()
            if key:
                by_id[key] = item
    for item in criteria:
        extra = by_id.get(item["id"]) or {}
        item["status"] = to_text(extra.get("status") or extra.get("result") or "待人工确认")
        item["evidence"] = to_text(extra.get("evidence") or NOT_PROVIDED)
        # **可选的未覆盖原因** —— 3.5 那张表逐条用它（没有就写「未安排端到端覆盖」）。
        item["reason"] = to_text(extra.get("reason") or "").strip()
    # 补了清单里没有的 id → 追加（让人能补 PRD 没写全的项）
    known = set(item["id"] for item in criteria)
    for key, extra in by_id.items():
        if key in known:
            continue
        criteria.append({
            "id": key,
            "text": to_text(extra.get("text") or extra.get("criterion") or "（补写的验收标准，原文未登记）"),
            "source": to_text(extra.get("source") or "补写"),
            "status": to_text(extra.get("status") or extra.get("result") or "待人工确认"),
            "evidence": to_text(extra.get("evidence") or NOT_PROVIDED),
            "reason": to_text(extra.get("reason") or "").strip(),
            # **不是 PRD 登记的条目** —— 一致性核对不针对它（没有事实依据可比）。
            "extraCriterion": True,
        })
    return criteria


def rule_scope_only(review):
    """本轮是不是**只开放了部分规则**（``review_config.json`` 收窄了范围）。

    报告里有几处"规则覆盖不到业务逻辑、并发与安全"的固定文案 ——
    只开放部分规则时那句话要换口径，否则会自相矛盾
    （明文密码本身就是安全规则）。
    """
    review = review if isinstance(review, dict) else {}
    if review.get("ruleScopeOnly"):
        return True
    return to_text(review.get("ruleScope") or "") not in ("", "all")


def rule_scope_rule_ids(review):
    """本轮开放的规则 id 清单 —— 报告正文要写清"开放了哪些"。"""
    review = review if isinstance(review, dict) else {}
    ids = review.get("ruleScopeRuleIds") or []
    return [to_text(item) for item in ids if to_text(item)]


def rule_scope_rule_names(review):
    """本轮开放的规则 id → 规则名（从规则注册表取，取不到就退回 id）。"""
    from . import rules as rule_packages
    ids = rule_scope_rule_ids(review)
    if not ids:
        return []
    names = {}
    try:
        for rule in rule_packages.load_rule(scope="all"):
            names[rule["id"]] = rule["name"]
    except Exception:
        pass
    return ["%s（%s）" % (names.get(rule_id, rule_id), rule_id) for rule_id in ids]


def rule_scope_open_summary(review):
    """本轮开放范围的表述 —— 「开放了全部 N 条」还是「只开放了 N 条」。"""
    from . import rules as rule_packages
    review = review if isinstance(review, dict) else {}
    scope = to_text(review.get("ruleScope") or "")
    if not scope:
        return ""
    return rule_packages.scope_open_summary(scope)


def rule_scope_covers_all(review):
    """本轮开放的是不是**全部已注册规则**。

    **全开时"某项检查没跑"是另一回事** —— 那说明规则清单里根本没有这一项
    （规则被删了、或这一类一直没人写），不是"被收窄了没跑"。
    两种原因写同一句话，读者会去改错地方。
    """
    from . import rules as rule_packages
    review = review if isinstance(review, dict) else {}
    scope = to_text(review.get("ruleScope") or "")
    if not scope or scope == "all":
        return True
    entries = rule_packages.scope_rule_entries(scope)
    total = len(rule_packages.scope_rule_entries("all"))
    return bool(entries) and len(entries) >= total


def _config_display_path(path):
    """配置路径尽量写成相对插件根。

    ``C:\\Users\\...\\plugins\\...\\review_config.json`` 又长又暴露本机目录，
    报告里写 ``board_core/review/review_config.json`` 就够读者找到它了。
    """
    text = to_text(path)
    if not text:
        return ""
    try:
        from . import rules as rule_packages
        rel = os.path.relpath(text, rule_packages.plugin_root())
        if rel and not rel.startswith("..") and not os.path.isabs(rel):
            return rel.replace("\\", "/")
    except Exception:
        pass
    return text


def rule_scope_origin(review):
    """规则范围是从哪儿定出来的 —— 报告里要写出**改回去的位置**。

    只说"本轮只开放了一部分"不够：读者得知道去改哪个文件，
    以及"开全部"是配置出来的还是配置写坏了兜底兜出来的。
    """
    review = review if isinstance(review, dict) else {}
    source = to_text(review.get("ruleScopeSource") or "")
    path = _config_display_path(review.get("ruleScopeConfig")
                                or "board_core/review/review_config.json")
    scope = to_text(review.get("ruleScope") or "")
    key = "rules.enabled" if scope.startswith("custom") else "rules.allRules"
    if source == "explicit":
        return "本次调用显式指定"
    if source in ("config", "config-default"):
        return "配置项 `%s` 的 `%s`" % (path, key)
    if source in ("config-invalid", "config-error"):
        return to_text(review.get("ruleScopeNote") or "配置读不出来，按默认开全部")
    if source == "missing":
        return "没有找到配置文件，按默认开全部"
    return ""


def rule_coverage_note(review):
    """「本轮哪些东西规则查不到」—— 按开放范围说话。"""
    if rule_scope_only(review):
        origin = rule_scope_origin(review)
        summary = rule_scope_open_summary(review) or "本轮只开放了部分规则"
        return ("%s%s —— 业务逻辑、并发与其它安全风险没有规则覆盖"
                % (summary, ("（%s）" % origin) if origin else ""))
    return "规则覆盖不到业务逻辑、并发与安全"


def _build_metrics(model):
    """六个交付指标（顺序固定，见 ``METRICS``）。

    **每个指标都要有结果和说明** —— 查不到就说"未提供/无法判定"，
    不给"可信度 98 分"这种综合分。
    """
    return _metric_list(model)


def _metric_list(model):
    """按 ``METRICS`` 顺序生成六个交付指标。"""
    review = model["review"]
    findings = model["findings"]
    criteria = model["criteria"]
    override = model["override"]
    severity_counts = review["severityCounts"]

    # ① 需求落实
    if criteria:
        passed = len([item for item in criteria if item.get("status") == "通过"])
        failed = len([item for item in criteria if item.get("status") == "未通过"])
        pending = len(criteria) - passed - failed
        if passed or failed:
            requirement = ("已核对", "验收标准 %d 项：通过 %d、未通过 %d、待人工确认 %d"
                           % (len(criteria), passed, failed, pending))
        else:
            requirement = ("待人工确认",
                           "PRD 登记 %d 项验收标准；本次报告只列出清单，"
                           "逐条落实情况未自动判定（需人工核对或补写验证证据）" % len(criteria))
    elif model.get("prdPresent"):
        # **PRD 在，但没抽出条目** —— 与「没有 PRD」是两回事，补齐路径也不同。
        requirement = ("无法判定",
                       "PRD.md 在，但没能从里面抽出验收标准条目"
                       "（验收标准要写成「列表项」或「表格行」）—— "
                       "本次不判定需求落实情况")
    else:
        requirement = ("无法判定", "未找到 PRD.md —— 拿不到验收标准清单，本次不判定需求落实情况")

    # ② 变更范围
    changed_count = len(model.get("changedFiles") or [])
    # 被规则扫到的**文件数**（去重后的清单）—— 不能用 stats.scannedFiles：
    # 那个数是"规则 × 文件"的累加，多条规则扫同一个文件会重复计数。
    scanned_count = len(model.get("filesInScope") or []) or review["scannedFiles"]
    planned = model.get("plannedFiles") or []
    removed = model.get("removedFiles") or []
    if review.get("scanBlocked"):
        # **定了文件却一个都没扫到** —— 范围有，检视没发生。
        scope = ("无法判定",
                 "本次改动定了 %d 个文件，但**一个都没真正扫到**"
                 "（文件读不出内容，规则全部空转）—— 未检出不代表没问题"
                 % int(review.get("filesInScopeCount") or 0))
    elif review["scope"] == "unavailable":
        scope = ("无法判定",
                 "检视范围定不下来（不是 git 仓库，或 git 不可用）—— 本次没有真正查过任何文件")
    elif review["scope"] == "clean":
        scope = ("无法判定", "工作区没有未提交改动，没有可检视的内容")
    else:
        detail = "改动落在 %d 个文件，其中 %d 个被规则扫描到" % (changed_count, scanned_count)
        if removed:
            detail += "；另有 %d 个文件被删除或迁移（清单见 5.4）" % len(removed)
        if planned:
            # **计划文件清单抽到了** —— 能说清「哪些改动不在计划里」。
            planned_paths = set(to_text(item.get("path") or "") for item in planned)
            actual = set(model.get("filesInScope") or []) | set(model.get("changedFiles") or [])
            outside = sorted(path for path in actual if path not in planned_paths)
            detail += "；计划里写了 %d 个文件，%d 个不在计划内" % (len(planned), len(outside))
            if outside:
                detail += "（%s）" % "、".join(outside[:5])
        else:
            detail += ("；未找到计划文件清单（feature 目录里没有 plan.md，"
                       "或其中没有「Files likely touched」段），"
                       "无法自动判定是否存在计划外改动")
        scope = ("已列出", detail)

    # ③ 过程受控
    section_count = len(model["sections"])
    hooks = model.get("hookEvents") or {}
    hook_count = int(hooks.get("count") or 0)
    if hook_count:
        nodes = "、".join(hooks.get("nodes") or [])
        process = ("有记录",
                   "已记录 %d 个节点的总结与本次检视结果；"
                   "Hook 事件流水 %d 条（涉及 %s）—— 覆盖的是状态推进，"
                   "不覆盖运行时门禁本身" % (section_count, hook_count, nodes or "未标注节点"))
    else:
        process = ("有记录缺口",
                   "已记录 %d 个节点的总结与本次检视结果；未提供 Hook 事件流水，"
                   "不能据此断言运行时门禁均未被绕过" % section_count)

    # ④ 验证充分性
    # 声明「不适用」的类别**整类不出现** —— 报告里既不报"未提供"也不报"未执行"。
    hidden_keys = hidden_evidence_keys(override)
    extra_checks = []
    for key, label in (("compile", "编译"), ("unitTest", "单元测试"),
                       ("e2eTest", "E2E 测试"), ("coverage", "变更行覆盖率"),
                       ("performance", "性能与压力测试")):
        if key in hidden_keys:
            continue
        section = _override_section(override, key)
        if section:
            extra_checks.append("%s %s" % (label, _status_of(section)))
    if review.get("scanBlocked"):
        verification = ("未真正验证",
                        "本次改动定了 %d 个文件，但**一个都没真正扫到**"
                        "（文件读不出内容，规则全部空转）—— 未检出不代表没问题"
                        % int(review.get("filesInScopeCount") or 0))
    elif review["scope"] in ("clean", "unavailable"):
        verification = ("未真正验证", "本次检视没有对代码做出任何判断（%s）" % (
            "工作区没有未提交改动" if review["scope"] == "clean"
            else "不是 git 仓库，或 git 不可用"))
    elif extra_checks:
        verification = ("部分已验证",
                        "静态规则 %d 条 / %d 个文件；另有 %s；%s"
                        % (review["rulesTotal"], review["scannedFiles"],
                           "、".join(extra_checks), rule_coverage_note(review)))
    else:
        # **口径**：编译 / 单测 / E2E / 覆盖率是「该有而没拿到」→ 未提供；
        # 性能压测 / 真实环境联调是「这次没做」→ 未执行。两者不是一回事。
        missing_provided = [label for key, label in
                            (("compile", "编译"), ("unitTest", "单测"),
                             ("e2eTest", "E2E"), ("coverage", "变更行覆盖率"))
                            if key not in hidden_keys]
        not_executed = [label for key, label in
                        (("performance", "性能压测"), ("integration", "真实环境联调"))
                        if key not in hidden_keys]
        parts = ["静态规则 %d 条 / %d 个文件，检出 %d 个问题" % (
            review["rulesTotal"], review["scannedFiles"], len(findings))]
        if missing_provided:
            parts.append("%s的证据未提供" % "、".join(missing_provided))
        if not_executed:
            parts.append("%s未执行" % "与".join(not_executed))
        verification = ("部分已验证", "；".join(parts) + "。")

    # ⑤ 遗留风险
    blocking = severity_counts.get("critical") or 0
    high = severity_counts.get("high") or 0
    pending_user = len(_pending_items(model))
    risk = ("%d 项阻断 / %d 项重点 / %d 项待确认" % (blocking, high, pending_user),
            "静态检视检出 %d 个问题（严重 %d、高 %d）；需求与流程侧另有 %d 项待确认事项"
            % (len(findings), blocking, high, pending_user))

    # ⑥ 证据有效性
    recorded = model["git"].get("recorded") or {}
    current = model["git"].get("current") or {}
    recorded_head = to_text(recorded.get("head") or "")
    current_head = to_text(current.get("head") or "")
    head = to_text(recorded.get("shortHead") or current.get("shortHead") or "")
    if not recorded_head and not current_head:
        evidence = ("无法判定",
                    "没有记录代码版本（检视时未采到 git 状态）—— 证据是否对应当前代码无法核对")
    elif not recorded_head:
        evidence = ("无法判定",
                    "当前仓库版本为 %s，但这次检视没有记录版本 —— "
                    "证据对应哪个版本无法核对" % to_text(current.get("shortHead") or ""))
    elif not current_head:
        evidence = ("无法核对",
                    "证据对应版本 %s；未取到当前仓库状态，"
                    "无法核对检视之后是否又有改动" % head)
    elif recorded_head != current_head:
        evidence = ("可能失效",
                    "证据对应版本 %s；当前仓库 HEAD 为 %s —— 代码在检视之后动过，"
                    "受影响证据需要重新判定" % (head, to_text(current.get("shortHead") or "")))
    elif current.get("dirtyFiles"):
        evidence = ("对应但有未提交改动",
                    "证据对应版本 %s；工作区仍有 %d 个未提交文件，文件内容与检视时可能已不同"
                    % (head, current.get("dirtyFiles") or 0))
    else:
        evidence = ("对应", "证据对应版本 %s，检视后未发现版本变动" % head)

    values = {
        "requirement": requirement,
        "scope": scope,
        "process": process,
        "verification": verification,
        "risk": risk,
        "evidence": evidence,
    }
    metrics = []
    for key, name in METRICS:
        status, detail = values.get(key, (NOT_PROVIDED, ""))
        metrics.append({"key": key, "name": name, "status": status, "detail": detail})
    return metrics


# ── 章节内容 ─────────────────────────────────────────────────────────────


# ── 章节内容（按 outline 逐节渲染） ───────────────────────────────────────
#
# **每个小节要么有事实，要么有边界声明** —— 不留"空着但不说明"的小节。
#
# 没有采集能力的小节走 ``_gap_lines``：写「本轮未覆盖」并说清缺什么，
# **不写「未检出问题」** —— 两者在读者眼里是同一件事，但事实完全不同。

# 小节号 → 「为什么没覆盖」的一句话（说清缺什么，别只说"没覆盖"）
_GAP_NOTE = {
    "3.1": "本轮没有场景清单 —— 原因与补齐路径见 3.5。",
    "3.2": "操作步骤与预期结果要随场景采集通道一起产出，本轮拿不到。",
    "3.3": "截图证据依赖 UI 自动化采集通道，本轮没有采集到任何截图。",
    "4.1": "没有生成需求→代码候选映射；可运行 post_verify.py 生成，候选仍需人工确认。",
    # **4.2 / 4.3 / 4.4 是三件不同的事，只是同因** —— 措辞各说各缺什么，
    # 共同原因（缺 4.1 的映射）指回 4.1，不在这里复读三遍。
    "4.2": "要算需求覆盖度，得先有需求条目到代码位置的对应关系（见 4.1）。",
    "4.3": "要挑出需求外的代码，同样得先有那份对应关系（见 4.1）。",
    "4.4": "要串起需求 → 实现 → 证据，同样得先有那份对应关系（见 4.1）。",
    "5.3": "没有运行复制候选检测；post_verify.py 会生成 copy-files.json。",
    # **5.4 不再是 gap** —— git 状态里的删除与重命名现在会被保留下来
    # （见 ``scan.collect_files``），这一节自己能出清单。
    #
    # **6.6 / 7.4 / 8.1 / 8.3 / 9.4 的旧文案已删** —— 那几条写着
    # 「没有规则覆盖」，但规则包都已存在（见 ``rules/__init__.py`` 的
    # ``RULE_MODULES``），留着会让人以为这些维度没人查。**验没验由
    # ``_rule_section`` 按规则台账判**，不再靠这里的静态文案。
    #
    # **9.5 保留** —— 依赖清单与漏洞判定确实都没有采集通道
    # （插件没有网络，不接 SCA），这两半句是真的。
    "9.5": "新增依赖的**已知漏洞**没有采集通道 —— 插件没有网络，"
           "不查漏洞库、不接 SCA；依赖清单核对本轮也没有规则覆盖。",
}


def _gap_lines(no, label="本轮未覆盖", model=None):
    """没有采集能力的小节 —— 写清缺什么，不写「无问题」。

    ``model`` 用来把**只开放部分规则**这件事带进来：9.5 里原本写着
    「依赖清单与来源核对有规则覆盖」，规则范围收紧后这句话就不成立了。
    """
    note = _GAP_NOTE.get(no, "")
    if note and no == "9.5" and rule_scope_only((model or {}).get("review")):
        note = ("新增依赖的**已知漏洞**没有采集通道 —— 插件没有网络，"
                "不查漏洞库、不接 SCA；依赖清单核对本轮也没有规则覆盖。")
    lines = ["**%s。**" % label]
    if note:
        lines.append("")
        lines.append(note)
    lines.append("")
    return lines


def _finding_location(finding):
    """问题位置 —— ``路径:行号``（没有行号就只有路径）。

    **行号只拼一次** —— 有些规则给的 ``path`` 里已经带了 ``:57``，
    再拼一遍就成了 ``Foo.java:57:57``。
    """
    return join_location(finding.get("path"), finding.get("line"))


def _finding_dimension(finding):
    """问题所属维度名。"""
    dimension_id = normalize_dimension(finding.get("dimension"))
    return to_text(finding.get("dimensionName") or dimension_name(dimension_id))


def _check_ids_enabled(model, check_ids):
    """这些检查项本轮**有没有规则在跑**（``review_config.json`` 的规则范围）。

    **不能只看"有没有命中"** —— 只开放了部分规则时，命名 / 异常 / 死代码
    这类检查根本没跑；写成「本轮未检出」等于说"查过、没问题"。
    """
    review = model.get("review") or {}
    if not rule_scope_only(review):
        return True
    from . import rules as rule_packages
    try:
        loaded = rule_packages.load_rule(scope=review.get("ruleScope") or
                                         rule_packages.SCOPE_PLAINTEXT_PASSWORD)
    except Exception:
        return False
    enabled = set()
    for rule in loaded:
        enabled.add(to_text(rule.get("id")))
        for check in rule.get("checks") or []:
            enabled.add(to_text(check.get("id")))
    return bool(enabled & set(to_text(item) for item in (check_ids or [])))


def _rule_group_lines(model, check_ids, title, empty_note):
    """按规则类别挑出命中的问题 —— **没命中也要写清"不等于没问题"**。

    **命中清单走表格** —— 一行一条问题，位置与维度各占一列，
    比项目符号堆在一行里更容易核对。

    没命中时分两种：**规则跑了没命中**写「本轮未检出」；
    **本轮压根没开放这类规则**写「本轮未开放」—— 后者不能说成查过了。
    """
    findings = model.get("findings") or []
    ids = set(check_ids)
    hits = [item for item in findings if to_text(item.get("checkId") or "") in ids]
    lines = []
    if not hits:
        if not _check_ids_enabled(model, check_ids):
            lines.append("**%s：本轮未开放。**" % title)
            lines.append("")
            origin = rule_scope_origin(model.get("review") or {})
            summary = rule_scope_open_summary(model.get("review") or {}) \
                or "本轮只开放了部分规则"
            if rule_scope_covers_all(model.get("review") or {}):
                lines.append("**这类检查本轮没有对应的规则** —— "
                             "规则清单里没有这一项（不是被收窄了没跑）。"
                             "**未检出不代表没问题**，需要补规则才能查。")
            else:
                lines.append("%s（%s）—— "
                             "这类检查没有跑，**未检出不代表没问题**。"
                             % (summary, origin or "规则范围已收紧"))
            lines.append("")
            return lines
        lines.append("**%s：本轮未检出。**" % title)
        lines.append("")
        lines.append(empty_note)
        lines.append("")
        return lines
    lines.append("**%s：检出 %d 个。**" % (title, len(hits)))
    lines.append("")
    rows = []
    for finding in hits:
        text = to_text(finding.get("title") or "")
        rows.append([
            _issue_link(model, finding, text),
            _finding_dimension(finding),
            _finding_location(finding) or "—",
        ])
    lines.extend(_table(["问题", "维度", "位置"], rows))
    lines.append("")
    return lines


# ── 收尾总结（`dev.delivery`）的分流 ─────────────────────────────────────
#
# 收尾总结的正文按**四块**分流到报告（口径在契约层 ``board_core/summary.py``）：
#
# | 块 | 落到报告的哪一节 |
# |---|---|
# | 结论 | 0.1 项目信息 |
# | 风险与遗留 | 12.3 遗留项 |
# | 待用户确认 | 13.1 待用户确认事项 |
# | 下一步 | 12.4 后续动作 |
#
# **条目带出处标记**（``交付总结：`` / ``交付总结·遗留：`` / ``交付总结·下一步：``），
# 所以清单里能一眼看出它是哪一块来的 —— 报告按标记分流，不按关键词猜。

# 收尾总结里"这次没问题 / 可以合入"的说法 —— 与检视结果矛盾时必须点出来。
_DELIVERY_CLAIM_RE = re.compile(
    r"可以合入|可以收尾|可以交付|可以上线|可以发布|验收通过|测试通过|"
    r"已通过|没有问题|无问题|全部通过|质量良好|基本完成|直接合入")


def _delivery_section(model):
    """收尾总结那一节（没有就返回 None）。"""
    for section in model.get("sections") or []:
        if not isinstance(section, dict):
            continue
        if to_text(section.get("key")) == DELIVERY_SECTION_ID:
            return section
    return None


def _delivery_items(model, prefix):
    """收尾总结某一类条目（**去掉出处前缀**）。"""
    items = []
    for raw in model.get("todo") or []:
        text = to_text(raw).strip()
        if not text.startswith(prefix):
            continue
        value = text[len(prefix):].strip()
        if value and value not in items:
            items.append(value)
    return items


def delivery_pending_items(model):
    """收尾总结「待用户确认」块的条目 —— 13.1 / 13.3 的口径。"""
    return _delivery_items(model, DELIVERY_ITEM_PREFIX)


def _pending_text(item):
    """待确认条目的**正文**（去掉出处标记）—— 13.1 与 13.3 用同一份文本。"""
    text = to_text(item or "").strip()
    for prefix in (DELIVERY_ITEM_PREFIX, DELIVERY_LEGACY_PREFIX,
                   DELIVERY_NEXT_PREFIX):
        if text.startswith(prefix):
            return text[len(prefix):].strip()
    return text


def delivery_legacy_items(model):
    """收尾总结「风险与遗留」块的条目 —— 12.3 的落点。"""
    return _delivery_items(model, DELIVERY_LEGACY_PREFIX)


def delivery_next_items(model):
    """收尾总结「下一步」块的条目 —— 12.4 的落点。"""
    return _delivery_items(model, DELIVERY_NEXT_PREFIX)


def delivery_structure(model):
    """收尾总结的**结构化**内容（给 JSON 产物与下游消费）。

    ``AI_DELIVERY_REPORT.json`` 里以前只有 Markdown 文本，
    下游要拿到"还差什么、先做什么"只能自己猜 —— 这里给成结构化字段。
    """
    section = _delivery_section(model)
    blocks = {}
    if section:
        blocks = parse_delivery_blocks(to_text(section.get("markdown") or ""))
    conclusion = ""
    if blocks:
        conclusion = blocks.get("conclusion", {}).get("text") or ""
    return {
        "present": bool(section),
        "headline": to_text(section.get("headline") or "") if section else "",
        "conclusion": conclusion,
        "legacy": delivery_legacy_items(model),
        "pending": delivery_pending_items(model),
        "next": delivery_next_items(model),
    }


# ── 0. 交付速览 ───────────────────────────────────────────────────────────


def _sec_delivery_conclusion(model):
    """0.1 项目信息 —— 结论先行，但不替业务判验收。

    **收尾总结的原话与它的"下一步"都在这里露头** —— 这一节是全文最重的结论，
    不能只让读者翻到 11.4「开发过程记录」才看见（以前就是这么藏着的）。
    """
    lines = []
    for paragraph in model.get("narrative") or []:
        text = to_text(paragraph)
        if text:
            lines.append(text)
            lines.append("")
    review = model.get("review") or {}
    counts = review.get("severityCounts") or {}
    critical = int(counts.get("critical") or 0)
    scope = to_text(review.get("scope") or "changed")
    if review.get("scanBlocked"):
        lines.append(_red("**交付结论：** 本次没有对代码做出判断 —— "
                          "改动定了 %d 个文件，但**一个都没真正扫到**"
                          "（未检视不代表没问题）。"
                          % int(review.get("filesInScopeCount") or 0)))
    elif scope in ("clean", "unavailable"):
        lines.append(_red("**交付结论：** 本次没有对代码做出判断 —— %s。"
                          % ("工作区没有未提交改动" if scope == "clean"
                             else "不是 git 仓库，或 git 不可用")))
    elif critical:
        lines.append(_red("**交付结论：** 检出 %d 个严重问题，修复并复验前不应推进。"
                          % critical))
    else:
        lines.append("**交付结论：** 未检出阻断问题 —— 验收结论仍待业务判定，"
                     "报告不代表人工批准合入。")
    lines.append("")

    # **口径冲突要当场点出来** —— 收尾总结写"可以合入"，检视却检出严重问题，
    # 两句话同时印在 0.1 里，读者只会记住前面那句（实测踩过）。
    delivery = _delivery_section(model)
    if delivery:
        headline = to_text(delivery.get("headline") or "")
        if headline and _DELIVERY_CLAIM_RE.search(headline) and critical:
            lines.append(_red("**口径冲突：** 收尾总结写的是「%s」，"
                              "但本轮检出 %d 个严重问题 —— 两者不能同时成立，"
                              "以检视结果为准（问题清单见 6.3）。" % (headline, critical)))
            lines.append("")

    # **下一步先做什么** —— 首页最该说的事之一（明细见 12.4）。
    next_steps = delivery_next_items(model)
    if next_steps:
        lines.append("**下一步先做什么：** %s —— 明细见 12.4。"
                     % "；".join(next_steps[:3]))
        lines.append("")
    legacy = delivery_legacy_items(model)
    if legacy:
        lines.append("**这次交付还差什么：** %s —— 明细见 12.3。"
                     % "；".join(legacy[:3]))
        lines.append("")
    return lines


def _sec_metrics(model):
    """0.2 变更及验证概览 —— 分项结论，不是综合评分。"""
    metrics = model.get("metrics") or []
    rows = []
    for item in metrics:
        status = display_status(item.get("status"))
        detail = to_text(item.get("detail") or "").replace(STATUS_PENDING, STATUS_PENDING_LABEL)
        detail = detail.replace("待业务签字", STATUS_PENDING_LABEL)
        rows.append([item.get("name") or "", status or NOT_PROVIDED, detail])
    lines = _table(["指标", "结果", "说明"], rows)
    lines.append("")
    lines.append("**口径：** 指标是**分项结论**，不给「可信度 98 分」这种综合分。")
    lines.append("")
    return lines


def _sec_attention(model):
    """0.3 阻断及风险关注问题 —— 严重 / 高 + 待确认 + 总结缺口。

    **这里只做"索引"** —— 问题明细与改法在 6.3，待确认事项的明细在 13.1；
    同一件事的明细不在总览里再抄一遍。
    """
    lines = []
    rows = []
    for finding in _important_findings(model):
        location = join_location(finding.get("path"), finding.get("line"))
        rows.append([_red(to_text(finding.get("title") or "")), location or "—"])
    if rows:
        lines.append("**检视出的重要问题（严重 / 高 / 架构红线）：**")
        lines.append("")
        lines.extend(_table(["问题", "位置"], rows))
        lines.append("")
        lines.append("重要问题的明细与改法见 6.3 问题清单。")
        lines.append("")
    else:
        lines.append("**检视出的重要问题（严重 / 高 / 架构红线）：本轮未检出。**")
        if rule_scope_only(model.get("review") or {}):
            summary = rule_scope_open_summary(model.get("review") or {}) \
                or "本轮只开放了部分规则"
            lines.append("")
            lines.append("（%s —— "
                         "规则没覆盖到的地方仍未检出，不代表没有问题。）" % summary)
        lines.append("")
    pending = _pending_items(model)
    if pending:
        lines.append("**待确认事项（各阶段自述）：** %d 条 —— 明细见 13.1。"
                     % len(pending))
        lines.append("")
    else:
        lines.append("**待确认事项（各阶段自述）：本轮没有记录到。**")
        lines.append("")
    # **首页最该说的事** —— 收尾总结写明的遗留与下一步（以前只藏在 11.4 与 12.4）。
    legacy = delivery_legacy_items(model)
    next_steps = delivery_next_items(model)
    if legacy or next_steps:
        parts = []
        if legacy:
            parts.append("写明 %d 项遗留（见 12.3）" % len(legacy))
        if next_steps:
            parts.append("下一步 %d 项（见 12.4）" % len(next_steps))
        lines.append("**收尾总结：** %s。" % "、".join(parts))
        lines.append("")
    gaps = model.get("summaryGaps") or []
    if gaps:
        names = "、".join(to_text(item.get("label") or item.get("key") or "")
                          for item in gaps)
        lines.append(_red("**总结缺口：** 缺少 %d 节阶段总结（%s）—— "
                          "报告里关于这些节点的判断不完整。" % (len(gaps), names)))
        lines.append("")
    return lines


def _test_scope_result(scope):
    """测试范围的结果栏 —— 「有哪几个模块、几个对应测试」。"""
    parts = []
    for key, caption in (("backend", "后端"), ("frontend", "前端")):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        modules = part.get("modules") or []
        if not modules:
            continue
        text = "%s %d 个模块" % (caption, len(modules))
        tests = part.get("suggestedTests") or []
        if tests:
            text += " / %d 个对应测试" % len(tests)
        parts.append(text)
    if not parts:
        return NOT_PROVIDED
    return "；".join(parts)


def _test_scope_note(scope):
    """测试范围的边界栏 —— 前/后端路径、没测到的改动、建议命令。"""
    lines = []
    targets = scope.get("targets") or {}
    if isinstance(targets, dict):
        for key, caption in (("backend", "后端"), ("frontend", "前端")):
            target = targets.get(key)
            if not isinstance(target, dict):
                continue
            path = target.get("path")
            if isinstance(path, STRING_TYPES) and path.strip():
                lines.append("%s项目：%s" % (caption, path.strip()))
    commands = []
    for key in ("backend", "frontend"):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        untested = part.get("untested") or []
        if untested:
            shown = "、".join(to_text(item) for item in untested[:5])
            if len(untested) > 5:
                shown += "……"
            lines.append("有 %d 处改动**没有对应测试文件**：%s"
                         % (len(untested), shown))
        for command in part.get("commands") or []:
            if command not in commands:
                commands.append(command)
    # **要不要扩大回归范围** —— 静态看不全依赖图，所以只是提示（由人判断）。
    for key in ("backend", "frontend"):
        part = scope.get(key)
        if not isinstance(part, dict):
            continue
        for hint in part.get("regressionHints") or []:
            if not isinstance(hint, dict):
                continue
            lines.append("%s 建议扩大回归 —— %s"
                         % (to_text(hint.get("module") or "") or "(仓库根)",
                            to_text(hint.get("reason") or "")))
    if commands:
        lines.append("建议命令：`%s`" % "`、`".join(to_text(item)
                                                  for item in commands[:4]))
    if not lines:
        return "没有算过测试范围"
    return "；".join(lines)


def _test_plan_section(model):
    """**测试方案**（``review/test-plan.md``）—— 有就返回，没有就返回 ``None``。

    返回 ``{"path": ..., "headings": [...]}``；``headings`` 是方案里的小节标题
    —— 读者一眼能看到「这份方案定了什么」，不用打开文件。
    """
    feature_dir = to_text(model.get("featureDir") or "")
    if not feature_dir:
        return None
    path = os.path.join(feature_dir, "review", "test-plan.md")
    if not os.path.isfile(path):
        return None
    headings = []
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
    except Exception:
        return None
    try:
        for line in handle:
            text = line.strip()
            if not text.startswith("#"):
                continue
            title = text.lstrip("#").strip()
            if title:
                headings.append(title)
    except Exception:
        return None
    finally:
        handle.close()
    return {"path": path, "headings": headings[:8]}


def _skipped_tests_section(override):
    """**未执行用例**（``review/evidence/skipped-tests.json``）—— 没有就 ``None``。"""
    section = _override_section(override, "skippedTests")
    if not isinstance(section, dict):
        return None
    cases = section.get("cases") or []
    blocked = section.get("blockedClasses") or {}
    if not cases and not blocked:
        return None
    return {"cases": cases, "blockedClasses": blocked,
            "evidence": _evidence_of(section)}


def _skipped_tests_note(section):
    """未执行用例的边界栏 —— 几条、什么原因。"""
    cases = section.get("cases") or []
    blocked = section.get("blockedClasses") or {}
    reasons = []
    for item in cases:
        reason = to_text(item.get("reason") or "").strip()
        if reason and reason not in reasons:
            reasons.append(reason)
    for value in blocked.values():
        if not isinstance(value, dict):
            continue
        reason = to_text(value.get("reason") or "").strip()
        if reason and reason not in reasons:
            reasons.append(reason)
    text = "%d 条未执行" % len(cases)
    if blocked:
        text += "，%d 类证据整类未跑" % len(blocked)
    if reasons:
        text += "（%s）" % "；".join(reasons[:3])
    return text


def _verification_table_lines(model):
    """类别 × 检查类型 × 结果 × 边界 —— 0.4「验证覆盖一览」与页面共用这一份。

    **分组口径**：功能性 = 对具体实现的功能的验证（代码层面 + 前端层面，
    先需求再代码）；非功能性 = 对代码问题的判断（静态规则 / 独立评审 / 性能）。
    """
    review = model["review"]
    override = model.get("override") or {}
    findings = model.get("findings") or []
    functional = []
    nonfunctional = []

    # ── 功能性：代码实现验证在前，需求与前端验证在后 ──────────────────
    # **顺序 = 口径** —— 需求 → 代码 → 前端（见下面表前面的口径句）。
    # 编译 / 单测 / 覆盖率验证的是「具体实现的功能对不对」，归功能性。
    for key, label in (("compile", "编译"), ("unitTest", "单元测试"),
                       ("coverage", "变更行覆盖率")):
        if evidence_hidden(override, key):
            continue
        section = _override_section(override, key)
        functional.append([label,
                           _status_of(section) if section else NOT_PROVIDED,
                           _shot_markdown(model, _evidence_of(section))
                           if section else "本次流程没有提供该项证据"])

    # 代码生成后的可信验证：有产物才展示，避免给未接入的项目制造噪音。
    for key, label in (("qualityFloor", "质量底线（防降标）"),
                       ("freshVerification", "完成前新鲜验证"),
                       ("testEffectiveness", "测试有效性抽查"),
                       ("runtimeCheck", "运行时与安全检查"),
                       ("autoRun", "自动编译/测试"),
                       ("performanceBaseline", "轻量性能基线"),
                       ("securityScan", "依赖/密钥安全扫描"),
                       ("observabilityCheck", "可观测性静态检查")):
        if evidence_hidden(override, key):
            continue
        section = _override_section(override, key)
        if not section:
            continue
        functional.append([label, _status_of(section),
                           _shot_markdown(model, _evidence_of(section))])

    section = _override_section(override, "e2eTest")
    if not evidence_hidden(override, "e2eTest"):
        functional.append(["E2E 测试",
                           _status_of(section) if section else NOT_PROVIDED,
                           _shot_markdown(model, _evidence_of(section))
                           if section else "本次流程没有提供该项证据"])

    # **浏览器端到端测试** —— 宿主 agent 用内置浏览器跑的那一轮。
    # **不是所有项目都有 UI** —— 没有产物就如实写没跑，不当成缺证据。
    if not evidence_hidden(override, "browserTest"):
        browser = _override_section(override, "browserTest")
        conditions = model.get("testConditions") or {}
        browser_note = ""
        browser_conditions = conditions.get("browser") or {}
        if browser_conditions.get("note"):
            browser_note = browser_conditions["note"]
        if browser:
            manual = [to_text(item) for item in (browser.get("manualSteps") or [])
                      if to_text(item).strip()]
            functional.append(["浏览器端到端测试", _status_of(browser),
                               ("；用户手动完成的步骤：%s" % "、".join(manual))
                               if manual else "用宿主内置浏览器跑的端到端流程"])
        else:
            functional.append(["浏览器端到端测试", "未执行",
                               browser_note or
                               "本次没有浏览器端到端产物（项目没有 UI，或这一轮没跑）"])
        # **逐条明细在 0.6** —— 这里只给「跑没跑」，页面与截图在那儿。
        functional.append(["浏览器端到端用例清单",
                           "见 0.6",
                           "逐条：要完成的页面 / 截图 / 结论"])

    section = _override_section(override, "integration")
    if not evidence_hidden(override, "integration"):
        functional.append(["真实环境联调",
                           _status_of(section) if section else "未执行",
                           _shot_markdown(model, _evidence_of(section))
                           if section else "本次没有执行，不对生产吞吐与容量作结论"])

    # **测试范围** —— 这一行说的是「该测什么、测到什么程度」，
    # 不是「测了没有」：范围由 ``review/test-scope.json`` 按代码改动算出来，
    # 没算过就是没算过（**不编范围**）。
    scope = model.get("testScope") or {}
    if scope:
        scope_result = _test_scope_result(scope)
        functional.append(["测试范围（按代码改动）", scope_result,
                           _test_scope_note(scope)])
    else:
        functional.append(["测试范围（按代码改动）", NOT_PROVIDED,
                           "没有算过测试范围 —— 跑 `hooks/test_scope.py` "
                           "按本次改动算出该测哪些模块与测试"])

    # **测试前置条件** —— 启动方式 / 权限控制 / 认证信息 / 环境资源。
    conditions = model.get("testConditions") or {}
    condition_text = ""
    pending_resources = []
    try:
        from . import testscope as review_testscope
        condition_text = review_testscope.conditions_summary(conditions)
        pending_resources = review_testscope.env_resources_pending(conditions)
    except Exception:
        condition_text = ""
    if condition_text:
        result = "资源未就绪" if pending_resources else "已提供"
        functional.append(["测试前置条件", result, condition_text])
    else:
        functional.append(["测试前置条件", NOT_PROVIDED,
                           "没有记录启动方式 / 权限控制 / 认证信息 / 环境资源 —— "
                           "测试节点开始前问一次用户并写进 `review/test-targets.json`"])

    # **测试方案** —— 跑之前定下的「测什么、怎么算通过、哪些不测」。
    # 有方案就指路；没有就如实写没写（**不编**）。
    plan = _test_plan_section(model)
    if plan:
        headings = "、".join(plan.get("headings") or [])
        functional.append(["测试方案", "已提供",
                           "`review/test-plan.md`%s" % ("：%s" % headings
                                                        if headings else "")])
    else:
        functional.append(["测试方案", NOT_PROVIDED,
                           "没有 `review/test-plan.md` —— 测试节点开始前把"
                           "「测什么 / 判定标准 / 排除项 / 回归范围 / 阻塞项」写下来"])

    # **未执行用例** —— 因资源没建好等原因没跑的用例，**逐条有原因**。
    skipped = _skipped_tests_section(override)
    if skipped:
        functional.append(["未执行用例", "%d 条" % len(skipped.get("cases") or []),
                           _skipped_tests_note(skipped)])

    # ── 非功能性：对代码问题的判断 ──────────────────────────────────
    if review.get("scanBlocked"):
        static_result = "未真正检视"
        static_note = ("本次改动定了 %d 个文件，但**一个都没真正扫到**"
                       "（文件读不出内容，规则全部空转）—— 未检出不代表没问题"
                       % int(review.get("filesInScopeCount") or 0))
    elif review["scope"] in ("clean", "unavailable"):
        static_result = "未真正检视"
        static_note = ("工作区没有未提交改动" if review["scope"] == "clean"
                       else "不是 git 仓库，或 git 不可用")
    else:
        static_result = ("未检出问题" if not findings
                         else _red("检出 %d 个问题" % len(findings)))
        static_note = ("静态规则 %d 条，扫了 %d 个文件；%s"
                       % (review["rulesTotal"], review["scannedFiles"],
                          rule_coverage_note(review)))
    if not evidence_hidden(override, "static"):
        nonfunctional.append(["静态规则检查", static_result, static_note])

    independent = _override_section(override, "independentReview")
    if not evidence_hidden(override, "independentReview"):
        nonfunctional.append(["独立代码评审",
                              _status_of(independent) if independent else NOT_PROVIDED,
                              _shot_markdown(model, _evidence_of(independent))
                              if independent else "本次流程没有独立评审环节"])

    section = _override_section(override, "performance")
    if not evidence_hidden(override, "performance"):
        nonfunctional.append(["性能与压力测试",
                              _status_of(section) if section else "未执行",
                              _shot_markdown(model, _evidence_of(section))
                              if section else "本次没有执行，不对生产吞吐与容量作结论"])

    rows = []
    for label, items in (("功能性", functional), ("非功能性", nonfunctional)):
        for row in items:
            rows.append([label] + row)
    # **口径写在表前面** —— 分类口径是给读者看的，不放在注释里。
    # **不点名具体检查项** —— 有些检查项可以被声明为不展示，
    # 口径句里点了名，那一项就等于又被提了一次。
    lines = ["**口径：** 功能性 = 对本次交付的**具体功能实现**做验证"
             "（需求 → 代码 → 前端；证据既来自代码，也来自前端）；"
             "非功能性 = 对**代码本身**的判断（代码问题检查）。"
             "两者的结论不能互相替代。",
             ""]
    lines.extend(_table(["类别", "检查类型", "结果", "证据及边界"], rows))
    lines.append("")
    return lines


def _consistency_note(model):
    """代码与证据的一致性 —— 0.5、1.3、11.2 共用同一句话。

    口径与页面 0.1、截图版本判定**共用** ``model.head_of`` / ``model.same_commit``。
    **取不到当前 HEAD 时必须写「无法核对」** —— 以前这里落到「本次报告适用于
    版本 X」，等于在没法核对的时候声称可适用，与同一页的 0.1 结论相反。
    """
    recorded = model["git"].get("recorded") or {}
    current = model["git"].get("current") or {}
    recorded_head = head_of(recorded)
    current_head = head_of(current)
    head = to_text(recorded.get("shortHead") or current.get("shortHead") or "")
    if not recorded_head:
        return ("**代码与证据一致性：** 这次检视没有记录代码版本 —— "
                "本次无法证明证据对应当前代码。")
    if not current_head:
        return ("**代码与证据一致性：** 检视时对应版本 `%s`，但取不到当前仓库状态 —— "
                "检视之后是否又有改动无法核对。" % head)
    if not same_commit(recorded_head, current_head):
        return ("**代码与证据一致性：** 检视时对应版本 `%s`，"
                "当前仓库 HEAD 为 `%s` —— 代码在检视之后动过，"
                "受影响证据需要重新判定。"
                % (head, to_text(current.get("shortHead") or "")))
    return ("**代码与证据一致性：** 本次报告适用于版本 `%s`；"
            "后续代码变化后，应重新判定受影响证据是否有效。" % head)


def _sec_coverage_overview(model):
    """0.4 验证覆盖一览 —— 每类检查：结果 + 边界。

    **这里只列"验没验"** —— 版本一致性那句话在 0.5 与 11.2 各出现一次，
    这里不再重复（同一件事在报告里只出现一次）。

    **未执行用例逐条列在表后面** —— 0.4 那行只给条数，明细在这里。
    """
    lines = _verification_table_lines(model)
    lines.extend(_skipped_tests_detail(model))
    lines.append("")
    return lines


def _skipped_tests_detail(model):
    """未执行用例的逐条明细 —— 用例 / 原因 / 阻塞资源。

    **只有真写了 ``skipped-tests.json`` 才有明细** —— 没写就是「没记」，
    这里**不替 agent 编**未执行的用例。
    """
    override = model.get("override") or {}
    skipped = _skipped_tests_section(override)
    if not skipped:
        return []
    cases = skipped.get("cases") or []
    lines = []
    if cases:
        lines.append("**未执行用例（逐条）**")
        lines.append("")
        rows = []
        for item in cases:
            if not isinstance(item, dict):
                continue
            blocked = item.get("blockedBy") or []
            rows.append([
                to_text(item.get("name") or "") or "—",
                to_text(item.get("reason") or "") or "未写原因",
                "、".join(to_text(value) for value in blocked) or "—",
            ])
        lines.extend(_table(["用例", "未执行原因", "阻塞资源"], rows))
        lines.append("")
    blocked_classes = skipped.get("blockedClasses") or {}
    if blocked_classes:
        lines.append("**整类未跑的证据类别**")
        lines.append("")
        lines.append("（资源未就绪、代码缺口、依赖节点失败或超出本轮预算）")
        lines.append("")
        rows = []
        for key in sorted(blocked_classes.keys()):
            value = blocked_classes.get(key) or {}
            if not isinstance(value, dict):
                continue
            rows.append([
                to_text(key),
                to_text(value.get("reason") or "") or "未写原因",
                "、".join(to_text(item) for item in (value.get("blockedBy") or []))
                or "—",
            ])
        lines.extend(_table(["证据类别", "未执行原因", "阻塞资源"], rows))
        lines.append("")
    return lines


def _sec_version(model):
    """0.5 本次报告对应的代码版本 —— 只报"对应哪一版"。"""
    git = model.get("git") or {}
    recorded = git.get("recorded") or {}
    current = git.get("current") or {}
    head = to_text(recorded.get("shortHead") or current.get("shortHead") or "")
    branch = to_text(recorded.get("branch") or current.get("branch") or "")
    lines = []
    if head:
        lines.append("**本次报告对应版本：** `%s`%s"
                     % (head, ("（%s）" % branch) if branch else ""))
    else:
        lines.append("**本次报告对应版本：** %s —— 本次没有采到代码版本，"
                     "证据对应当前代码这件事无法核对。" % NOT_PROVIDED)
    lines.append("")
    lines.append(_consistency_note(model))
    lines.append("")
    lines.append("**版本怎么管** 在 11.2；这里只报本次对应哪一版。")
    lines.append("")
    return lines


# ── 0.6 浏览器端到端用例清单 ─────────────────────────────────────────────
#
# **0.4 只说「跑没跑」，这儿说「跑了什么」** —— 逐条列：
# 要完成的页面 / 内联截图 / 结论。
#
# **遮挡不进报告** —— 「画面别被挡住」是**宿主 agent 截图时就该避开的**
# （提示词里写清楚了，见技能文档）。插件没有视觉能力，判不出遮挡，
# 所以这里既不收遮挡声明、也不出「遮挡」这一栏 —— 免得摆一栏没依据的内容。


def _browser_cases(model):
    """浏览器端到端的逐条用例（结构化）—— 没有就返回空列表。"""
    override = model.get("override") or {}
    if evidence_hidden(override, "browserTest"):
        return []
    browser = _override_section(override, "browserTest")
    if not isinstance(browser, dict):
        return []
    cases = browser.get("caseList")
    return cases if isinstance(cases, list) else []


def browser_cases(model):
    """浏览器端到端的逐条用例（公开口）—— 页面组件与正文共用这一份。"""
    return _browser_cases(model)


def scenario_covered(item):
    """一条场景算不算「验过了」（公开口）—— 页面与正文共用这一份口径。

    **「未执行」不算验过** —— 空白页的截图不是证据（见 3.5）。
    """
    row = _scenario_row(item)
    if not row:
        return False
    return _scenario_is_covered(row)


def _browser_case_lines(model):
    """逐条用例 → 报告行（页面 / 截图 / 结论）。"""
    lines = []
    for index, case in enumerate(_browser_cases(model), 1):
        if not isinstance(case, dict):
            continue
        name = to_text(case.get("name") or "").strip()
        page = to_text(case.get("page") or "").strip()
        status = to_text(case.get("status") or "").strip()
        shot = to_text(case.get("shot") or "").strip()

        title = name or ("用例 %d" % index)
        lines.append("**%d. %s**" % (index, title))
        lines.append("")
        rows = []
        # **要完成的页面** —— 读者要知道这张截图拍的是哪一页。
        rows.append(["要完成的页面", page if page else "宿主未写明页面"])
        # **结论** —— 这一条过没过。
        rows.append(["结论", status if status else "宿主未写结论"])
        # **未执行原因** —— 只给状态词「未执行」，读者等于什么都没读到。
        if status == CASE_STATUS_NOT_RUN:
            reason = to_text(case.get("reason") or "").strip()
            rows.append(["未执行原因", reason if reason else "未写原因"])
        # **截图** —— 内联出来，读者直接看图。
        if shot:
            rows.append(["截图", _shot_markdown(model, shot)])
        else:
            rows.append(["截图", "未附截图"])
        lines.extend(_table(["项", "内容"], rows))
        lines.append("")
    return lines


def _browser_mode_line(feature_dir):
    """端到端用了哪种模式、**脚本产物在不在** —— 报告里要看得见。

    **只读文件、只说事实** —— 不判断「该不该走脚本模式」，那是前置检查的事；
    这里让读者不打开目录就知道：这次到底走没走脚本模式、留没留脚本。

    - ``review/evidence/browser-mode.json`` —— 探测结论（mode / recordingTools）；
    - ``review/browser-script.spec.ts`` —— 脚本权威副本（留档）；
    - ``review/browser-script.json`` —— 注册记录（注册过才有）。
    """
    if not feature_dir:
        return []
    review = os.path.join(feature_dir, "review")
    mode_payload = read_json(os.path.join(review, "evidence", "browser-mode.json"))
    if not isinstance(mode_payload, dict):
        return []
    mode = to_text(mode_payload.get("mode") or "").strip()
    tools = mode_payload.get("recordingTools")
    has_spec = os.path.isfile(os.path.join(review, "browser-script.spec.ts"))
    has_register = read_json(os.path.join(review, "browser-script.json")) is not None
    if mode not in ("script", "stepwise"):
        return []

    artifacts = []
    artifacts.append(u"权威副本 `%s`%s"
                    % (os.path.join("review", "browser-script.spec.ts"),
                       u"有" if has_spec else u"**没有**"))
    artifacts.append(u"注册记录 `%s`%s"
                    % (os.path.join("review", "browser-script.json"),
                       u"有" if has_register else u"**没有**"))

    if mode == "script":
        if not has_spec and not has_register:
            return [u"**端到端模式：记录写着「脚本模式」，但一份脚本产物都没有**"
                    u"（%s）—— 实际是逐步操作宿主浏览器硬跑，记录与事实不符；"
                    u"前置检查会点名，收工会被拦住。"
                    % u"、".join(artifacts), u""]
        return [u"**端到端模式：** 脚本模式（%s）" % u"、".join(artifacts), u""]

    # 逐步模式 —— 有回放工具却回退，得看有没有脚本痕迹。
    if tools is True and not has_spec and not has_register:
        return [u"**端到端模式：** 逐步模式（回退）—— 但**没有脚本产物**"
                u"（%s）：宿主有脚本回放工具，回退理由应以「生成过脚本」为前提；"
                u"前置检查会点名。" % u"、".join(artifacts), u""]
    return [u"**端到端模式：** 逐步模式（%s）" % u"、".join(artifacts), u""]


def _sec_browser_case_list(model):
    """0.6 浏览器端到端用例清单 —— 逐条：页面 / 截图 / 结论 / 可用性。

    **没有产物就如实写没跑** —— 不当成缺证据（浏览器端到端不是门禁必需类）。
    """
    override = model.get("override") or {}
    if evidence_hidden(override, "browserTest"):
        return ["**本项目未做浏览器端到端测试** —— 已在 `hiddenEvidence` "
                "里整类声明为不适用。", ""]

    browser = _override_section(override, "browserTest")
    cases = _browser_cases(model)
    mode_lines = _browser_mode_line(to_text(model.get("featureDir") or ""))
    lines = []
    if not cases:
        reason = ""
        if isinstance(browser, dict):
            reason = to_text(browser.get("reason") or "").strip()
        if not browser:
            lines.append("**本次没有浏览器端到端产物** —— 没有 "
                         "`review/evidence/browser-test.json`。")
            lines.append("")
            lines.append("**没跑 / 跑不起来不是缺证据** —— 浏览器端到端不是门禁"
                         "必需类；目标工程没有 UI 时在 `hiddenEvidence` 里整类声明"
                         "不适用即可。")
        else:
            lines.append("**本次没有逐条用例记录** —— 浏览器端到端产物在，"
                         "但 `cases` 是空的%s。"
                         % ("（%s）" % reason if reason else ""))
        lines.append("")
        lines.extend(mode_lines)
        return lines

    lines.extend(mode_lines)
    # 顶部一行总览 —— 0.4 那格里的结论，这里给明细。
    if isinstance(browser, dict):
        status = to_text(browser.get("status") or "").strip()
        if status:
            lines.append("**总体结论：** %s" % status)
            lines.append("")
    manual = []
    if isinstance(browser, dict):
        manual = [to_text(item) for item in (browser.get("manualSteps") or [])
                  if to_text(item).strip()]
    if manual:
        lines.append("**用户手动完成的步骤：** %s" % "、".join(manual))
        lines.append("")
    lines.extend(_browser_case_lines(model))
    lines.append("")
    return lines


def _sec_test_node_execution(model):
    """0.7 Test 节点执行情况 —— 五个 Test 节点逐个：口径与实况分开说。

    Test 阶段拆成 5 个看板节点后，读者要能一眼看出**这一轮跑了哪些、跳过了哪些**。
    「各阶段总结」（11.4）只列真的跑了并交了总结的节点 ——
    少了哪几个、为什么少，这一节说。

    **不替 agent 编结论** —— 没交总结就写没交，缺哪些产物按磁盘实况列。
    """
    from . import testnodes
    feature_dir = to_text(model.get("featureDir") or "")
    rows = testnodes.node_rows(feature_dir, model.get("sections") or [])
    if not rows:
        return ["**没有可列的 Test 节点** —— 本次流程没有记录到节点选择。", ""]
    lines = [to_text(testnodes.summary_line(rows))]
    lines.append("")
    table_rows = []
    for row in rows:
        execution = row.get("execution") or {}
        decision = to_text(row.get("decision") or "")
        if decision == u"跳过":
            decision = u"跳过"
        elif row.get("policy"):
            decision = u"启用（%s）" % to_text(row.get("policy"))
        # **说明列**：节点结论 → 跳过原因 → 缺哪些产物。
        detail = to_text(execution.get("headline") or "")
        if not detail and decision == u"跳过":
            detail = to_text(row.get("skipReason") or "")
        if not detail and execution.get("missingEvidence"):
            detail = u"缺产物：%s" % u"、".join(
                to_text(item) for item in execution.get("missingEvidence"))
        table_rows.append([
            to_text(row.get("label") or ""),
            decision or "—",
            to_text(execution.get("label") or "") or "—",
            detail or "—",
        ])
    lines.extend(_table(["节点", "本轮口径", "实际执行", "结论与说明"], table_rows))
    lines.append("")
    lines.append("**读法：** 「本轮口径」是这一轮打算做哪些节点；"
                 "「实际执行」按磁盘上真实留下的总结与产物判定 —— "
                 "选了启用但什么都没留下的节点会显示为未执行。")
    lines.append("")
    return lines


# **需求与设计侧的输入文档** —— 1.1 已整节删除，这张清单并进 11.3 证据索引。
_INPUT_DOCUMENTS = (
    ("PRD.md", "需求与验收标准"),
    ("proposal.md", "变更提案"),
    ("specs/*/spec.md", "行为规格"),
    ("design.md", "技术设计"),
    ("plan.md", "实施计划与任务依赖"),
)
_INPUT_DOCUMENT_NAMES = tuple(item[0] for item in _INPUT_DOCUMENTS)


# ── 2. 需求落实与正确性验证 ───────────────────────────────────────────────


def _machine_label(item):
    """机器判定 → 报告里显示的说法。"""
    verdict = to_text(item.get("machineVerdict") or "").strip()
    if verdict == "通过":
        return "通过"
    if verdict == "未通过":
        return "未通过"
    return "无证据"


def _final_label(item):
    """最终结论 —— 永远是三态里的一个。"""
    return display_status(item.get("status")) or STATUS_PENDING_LABEL


def _verdict_source_label(item):
    """结论出处 —— 读者要知道这个结论是谁给的。"""
    source = to_text(item.get("verdictSource") or "").strip()
    if source == "delivery.json":
        return "人工补写"
    if source == "acceptance.json":
        return "验收判定产物"
    return "未提供"


def _sec_acceptance_list(model):
    """2.1 验收标准清单 —— 机器判定与最终结论分列。

    **原文只在这里出现一次** —— 每条的验证证据与结论在 2.3，
    未落实的统计在 2.4。
    """
    criteria = model.get("criteria") or []
    if not criteria:
        if model.get("prdPresent"):
            # **PRD 在，但没抽出条目** —— 与「没有 PRD」是两回事。
            return ["**未提供验收标准清单** —— feature 目录里**有** `PRD.md`，"
                    "但没能从里面抽出验收标准条目。", "",
                    "验收标准要写成**列表项**（`- 条件` / `1. 条件`）或**表格行**，"
                    "并在 `###### 验收标准` 小节下 —— 散文说明抽不出条目。", "",
                    "补齐后重跑（`hooks/refresh_report.py`），这一节会自动填上。", ""]
        return ["**未提供验收标准清单** —— feature 目录里没有 `PRD.md`，"
                "本次无法列出需求落实情况。", "",
                "补上 `PRD.md`（或在 `review/delivery.json` 里写 `acceptance`）后重跑，"
                "这一节会自动填上。", ""]
    rows = []
    for item in criteria:
        source = item.get("source") or ""
        rows.append([
            item.get("id") or "",
            item.get("text") or "",
            ("PRD.md · %s" % source) if source else "PRD.md",
            _machine_label(item),
            _final_label(item),
            _evidence_cell(item),
        ])
    lines = _table(["编号", "验收标准", "来源", "机器判定", "最终结论", "证据"], rows)
    lines.append("")
    lines.append("**读法：** 「机器判定」是插件按测试产物算出来的 —— "
                 "关联到的用例全过就是通过、有失败就是未通过、没有用例关联就是无证据；"
                 "「最终结论」是模型 / 人工确认的结论。**两者都不是业务验收签字。**")
    lines.append("")
    lines.append("每条的证据明细见 2.3，未落实统计见 2.4。")
    lines.append("")
    return lines


def _evidence_cell(item):
    """证据格 —— 人工 / 模型写的证据引用（带出处）。"""
    evidence = to_text(item.get("evidence") or "").strip()
    if not evidence or evidence == NOT_PROVIDED:
        return NOT_PROVIDED
    source = _verdict_source_label(item)
    if source and source != "未提供":
        return "%s（%s）" % (evidence, source)
    return evidence


def _sec_data_flow(model):
    """2.2 数据处理逻辑验证 —— 逐条「输入 → 预期 → 实际 → 结论」。

    **数据来自两处**（人工写的优先，插件兜底）：

    1. ``review/evidence/acceptance.json`` 的 ``input`` / ``expected`` / ``actual``；
    2. ``review/evidence/e2e-data.json`` —— 接口 / E2E 用例的入参、断言与实测结果。

    没有这三项就如实写「未提供」，不拿别的内容凑。
    """
    criteria = model.get("criteria") or []
    if not criteria:
        return ["**没有可逐条验证的验收标准** —— 本次没拿到验收标准清单（见 2.1）。", ""]
    rows = []
    covered = 0
    from_auto = 0
    required_missing = []
    for item in criteria:
        input_text = to_text(item.get("input") or "").strip()
        expected = to_text(item.get("expected") or "").strip()
        actual = to_text(item.get("actual") or "").strip()
        if input_text or expected or actual:
            covered += 1
        if item.get("dataFlowSource") == "e2e-data.json":
            from_auto += 1
        # **接口 / E2E 类必填三格** —— UI 类不强制（浏览器用例的
        # 「输入 / 预期 / 实际」本来就在用例清单与截图核对里，不重复要求）。
        if item.get("kind") == "e2e" and not (input_text and expected and actual):
            required_missing.append(item.get("id") or "")
        rows.append([
            item.get("id") or "",
            input_text or "未提供",
            expected or "未提供",
            actual or "未提供",
            _final_label(item),
        ])
    lines = ["**逐条的数据处理验证记录**（验收标准原文见 2.1）：", ""]
    lines.extend(_table(["编号", "输入", "预期", "实际", "结论"], rows))
    lines.append("")
    if covered:
        lines.append("**其中 %d 条写了输入 / 预期 / 实际** —— "
                     "剩下 %d 条只登记了验收标准原文，没有可核对的处理过程记录。"
                     % (covered, len(criteria) - covered))
        lines.append("")
        if from_auto:
            lines.append("**其中 %d 条的三格来自 `review/evidence/e2e-data.json`** —— "
                         "接口 / E2E 用例的入参、断言与实测结果；"
                         "人工写进 `acceptance.json` 的优先。" % from_auto)
            lines.append("")
    else:
        lines.append("**本轮没有可自动呈现的数据处理验证记录** —— "
                     "验收标准清单拿到了（%d 条），但没有一条写了输入 / 预期 / 实际。"
                     % len(criteria))
        lines.append("")
    if required_missing:
        lines.append("**接口 / E2E 类的 %d 条缺输入 / 预期 / 实际**（%s）—— "
                     "这类验收标准必须有可核对的数据处理过程记录。"
                     % (len(required_missing), "、".join(required_missing)))
        lines.append("")
    lines.append("**补齐通道：** 接口 / E2E 类把入参、断言与实测结果写进 "
                 "`review/evidence/e2e-data.json`（`criteria` 写验收标准编号），"
                 "或在 `review/evidence/acceptance.json` 的对应条目里补 "
                 "`input` / `expected` / `actual` 三个字段，"
                 "重跑 `hooks/refresh_report.py` 即并入本节。")
    lines.append("")
    return lines


def _shot_markdown(model, text):
    """证据文字里的**图片引用** → Markdown 图片语法。

    **落盘的 Markdown 也要能看图** —— 报告拿到了截图，
    Markdown 读者不该只能看到一行路径。
    """
    value = to_text(text)
    if not value.strip():
        return value
    try:
        from . import shots
        return shots.markdown_shots(value, model.get("featureDir") or "")
    except Exception:
        return value


def _sec_correctness_record(model):
    """2.3 正确性验证详细记录 —— 逐条：候选证据 / 机器判定 / 最终结论 / 待确认。

    **只列证据与结论** —— 验收标准原文在 2.1，这里不复读。
    """
    criteria = model.get("criteria") or []
    if not criteria:
        return ["**没有可逐条记录的内容** —— 本次没有拿到验收标准清单。", ""]
    rows = []
    for item in criteria:
        candidates = item.get("candidates") or []
        summary = item.get("candidateSummary") or ""
        parts = []
        written = to_text(item.get("evidence") or "").strip()
        if written and written != NOT_PROVIDED:
            parts.append(_shot_markdown(model, written))
        if summary:
            parts.append(summary)
        evidence = "；".join(part for part in parts if part) or NOT_PROVIDED
        status = _final_label(item)
        pending = ""
        if status == STATUS_PENDING_LABEL:
            pending = item.get("downgradedReason") or ""
            if not pending:
                reason = to_text(item.get("reason") or "").strip()
                pending = reason or ("这条还没有可引用的验证证据，报告不代判"
                                     if not candidates else
                                     "有测试证据，但还没有人确认这条结论")
        rows.append([
            item.get("id") or "",
            evidence,
            _machine_label(item),
            status,
            pending or "—",
        ])
    lines = ["**逐条记录**（验收标准原文见 2.1）：", ""]
    lines.extend(_table(["编号", "验证证据", "机器判定", "最终结论", "待确认"], rows))
    lines.append("")
    lines.append("**读法：** 「验证证据」列的是**显式关联到这条验收标准的测试用例**"
                 "（用例名 · 结果 · 来源文件）；「机器判定」是插件按这些用例算的；"
                 "「最终结论」是模型 / 人工确认的。")
    lines.append("")
    return lines


def _sec_unmet(model):
    """2.4 未落实与未验证项 —— 按三类统计，不抄明细。

    **三类**：已确认未通过 / 机器判定通过但未确认 / 无任何证据。
    """
    criteria = model.get("criteria") or []
    failed = [item for item in criteria if _final_label(item) == "未通过"]
    machine_pass_pending = [item for item in criteria
                            if _machine_label(item) == "通过"
                            and _final_label(item) != "通过"]
    no_evidence = [item for item in criteria
                   if _machine_label(item) == "无证据"
                   and _final_label(item) == STATUS_PENDING_LABEL]
    lines = []
    if failed or machine_pass_pending or no_evidence:
        rows = []
        if failed:
            rows.append([
                "已判定未通过",
                str(len(failed)),
                "、".join(to_text(item.get("id") or "") for item in failed) or "—",
                "有结论，结论是「未通过」",
            ])
        if machine_pass_pending:
            rows.append([
                "机器判定通过但未确认",
                str(len(machine_pass_pending)),
                "、".join(to_text(item.get("id") or "")
                          for item in machine_pass_pending) or "—",
                "测试都过了，但还没有人确认这条验收标准成立",
            ])
        if no_evidence:
            rows.append([
                "无任何证据",
                str(len(no_evidence)),
                "、".join(to_text(item.get("id") or "") for item in no_evidence) or "—",
                "没有用例显式关联到这条，报告不代判",
            ])
        lines.append("**未落实与未验证项（按验收标准统计）：**")
        lines.append("")
        lines.extend(_table(["类别", "条数", "编号", "说明"], rows))
        lines.append("")
        lines.append("**读法：** 条数与编号在此统计，清单原文见 2.1，逐条证据见 2.3。")
        lines.append("")
        return lines
    if criteria:
        lines.append("**无未落实项** —— 验收标准均已给出结论。")
    else:
        # **没有验收标准 ≠ 全部落实** —— 拿不到清单时写"无法判定"，
        # 不能报"无未落实项"，否则与 2.1 自相矛盾。
        # **原因只在这里说一次**（缺验收标准清单），12.1 讲的是另一件事。
        lines.append("**无法判定是否还有未落实项** —— 验收标准清单本轮没拿到"
                     "（见 2.1）；清单缺失不等于需求全部落实。")
    lines.append("")
    return lines


# ── 3. 业务场景验证 ───────────────────────────────────────────────────────
#
# **补写通道：``review/delivery.json`` 的 ``scenarios``** ——
# 插件没有 UI 自动化采集通道（3.1–3.3 标「未覆盖」），
# 宿主 agent 手工补进来的场景会填进这几节；没写就不影响别的章节。


def _override_items(model, key):
    """补写文件里的一个列表段（不是列表就当没有）。"""
    value = _override_section(model.get("override") or {}, key)
    if isinstance(value, (list, tuple)):
        return [item for item in value if item]
    return []


def _scenario_row(item):
    """一条场景（人工写的 / 端到端收编的）→ 统一形状。

    **字段有就填，没有就空** —— 不猜、不补默认文案。
    """
    if not isinstance(item, dict):
        return None
    return {
        "id": to_text(item.get("id") or "").strip(),
        "name": to_text(item.get("name") or item.get("title") or "（未命名场景）"),
        "steps": to_text(item.get("steps") or ""),
        "expected": to_text(item.get("expected") or ""),
        "actual": to_text(item.get("actual") or ""),
        "evidence": to_text(item.get("evidence") or ""),
        "status": to_text(item.get("status") or "").strip(),
        "reason": to_text(item.get("reason") or "").strip(),
        "page": to_text(item.get("page") or "").strip(),
        "menu": to_text(item.get("menu") or "").strip(),
        "criteria": _criteria_list(item.get("criteria")),
    }


def _criteria_list(value):
    """场景对应的验收标准 id（可选）—— 列表或单个 id 都收。"""
    if isinstance(value, (list, tuple)):
        items = [to_text(item).strip() for item in value]
        return [item for item in items if item]
    text = to_text(value or "").strip()
    return [text] if text else []


def _merge_scenarios(rows, extra):
    """人工场景（骨架）+ 端到端场景（补实际结果与截图）。

    **人工写的不被覆盖** —— 端到端只填空缺的那几项（实际结果、截图、状态）；
    端到端多出来的场景追加在后面（它确实跑了，不该被丢掉）。
    """
    result = []
    index = {}

    def _remember(row):
        if row.get("id"):
            index[("#id", row["id"])] = row
        if row.get("name"):
            index[("#name", row["name"])] = row

    for item in (rows or []):
        row = _scenario_row(item)
        if not row:
            continue
        result.append(row)
        _remember(row)
    for item in (extra or []):
        row = _scenario_row(item)
        if not row:
            continue
        hit = index.get(("#id", row["id"])) if row.get("id") else None
        if hit is None and row.get("name"):
            hit = index.get(("#name", row["name"]))
        if hit is None:
            result.append(row)
            _remember(row)
            continue
        for field in ("steps", "expected", "actual", "evidence",
                      "status", "reason", "page", "menu"):
            if not hit.get(field) and row.get(field):
                hit[field] = row[field]
        if not hit.get("criteria") and row.get("criteria"):
            hit["criteria"] = row["criteria"]
    return result


def _scenario_rows(model):
    """业务场景 —— 人工写的 + 端到端收编的。

    **不含人工确认字段** —— 3.4「业务方确认记录」整节删除后，
    确认人 / 确认时间在报告里没有落点了；留着就是"收了不显示"，
    会让人以为报告记下了确认。
    """
    rows = []
    for item in _override_items(model, "scenarios"):
        row = _scenario_row(item)
        if row:
            rows.append(row)
    return rows


def _scenario_is_covered(row):
    """这个场景算不算「验过了」—— 有实际结果 **且** 有截图。

    **「未执行」优先于一切** —— 状态写着「未执行」的用例，无论有没有截图、
    ``actual`` 有没有值，都**不算验过**：空白页截图不是证据。
    「未通过」仍算验过（验过了，结论是不通过）。

    **状态口径放宽** —— 端到端产物的状态是 agent 写的（「通过」「未通过」
    「成功」都算跑过了），只有明确写着「未执行」才算没跑；
    人工写的场景没写状态但填了实际结果，也算跑过了。
    """
    status = row.get("status") or ""
    if status == CASE_STATUS_NOT_RUN:
        return False
    executed = (bool(status) and status != CASE_STATUS_NOT_RUN) \
        or bool(row.get("actual"))
    return bool(row.get("evidence")) and executed


def _sec_scenarios_list(model):
    """3.1 业务场景清单 —— 有场景就列清单，没有就写清缺什么。"""
    rows = _scenario_rows(model)
    if not rows:
        return _gap_lines("3.1")
    covered = len([row for row in rows if _scenario_is_covered(row)])
    lines = ["**业务场景清单：** %d 个场景（其中 %d 个有截图证据）。" % (len(rows), covered), ""]
    lines.extend(_table(["场景", "预期结果", "实际结果", "证据"],
                        [[row["name"], row["expected"] or "—",
                          row["actual"] or (row["status"] or "—"),
                          _shot_markdown(model, row["evidence"] or "—")]
                         for row in rows]))
    lines.append("")
    lines.extend(_shot_version_lines(model))
    return lines


def _shot_version_info(feature_dir, model=None):
    """截图证据的版本核对结果 —— ``{"state", "detail", "gitHead", ...}``。

    **宿主记版本，插件只核对** —— 截图是宿主 agent 拍的，它在写浏览器
    产物时记下当时的 git head 最准；插件不猜、不补。
    """
    from . import shots as review_shots
    try:
        status = review_shots.shot_version_status(
            review_shots.load_shot_version(feature_dir or ""), model or {})
    except Exception:
        return {"state": review_shots.SHOT_VERSION_UNKNOWN,
                "detail": u"截图版本信息不可用。"}
    return status


def _shot_version_lines(model):
    """截图版本一致性 —— 截图比当前代码旧时，边界声明要写出来。

    **截图是某个时刻拍的** —— 拍完之后代码又改了，那张截图证明的就不是
    当前代码的行为。宿主在写浏览器产物时记下当时的 git head，这里拿它
    与当前 HEAD 比一比。

    **没记版本 / 取不到 HEAD → 不标过期** —— 那是「不能判定」，不是
    「一致」，更不是「已过期」。
    """
    status = model.get("shotVersion") or _shot_version_info(
        model.get("featureDir") or "", model)
    state = status.get("state")
    if state == "match":
        # **一致** —— 不用在正文里喊一句，读者不需要知道「没过期」。
        return []
    detail = to_text(status.get("detail") or "").strip()
    if not detail:
        return []
    lines = ["**截图证据的版本：** %s" % detail, ""]
    if state == "stale":
        lines.append("**读法：** 这一节的截图证据与当前代码不是同一版 —— "
                     "**不能直接当成当前代码的行为**，需要重新截图或人工确认。")
        lines.append("")
    return lines


def _sec_scenario_steps(model):
    """3.2 操作步骤与预期结果。"""
    rows = [row for row in _scenario_rows(model) if row["steps"] or row["expected"]]
    if not rows:
        return _gap_lines("3.2")
    lines = ["**操作步骤与预期结果：**", ""]
    lines.extend(_table(["场景", "操作步骤", "预期结果"],
                        [[row["name"],
                          row["steps"].replace("\n", "；") if row["steps"] else "—",
                          row["expected"] or "—"] for row in rows]))
    lines.append("")
    return lines


def _sec_scenario_actual(model):
    """3.3 实际结果与截图证据。

    **截图直接内联** —— 读者在报告里就能看到，不必去翻目录；
    报告页上点一下还能放大。

    **带一列「原因」** —— 未执行的用例在这里也有一行；
    光给一个状态词「未执行」，读者等于什么都没读到。
    """
    rows = [row for row in _scenario_rows(model)
            if row["actual"] or row["evidence"] or row["status"]]
    if not rows:
        return _gap_lines("3.3")
    lines = ["**实际结果与截图证据：**", ""]
    lines.extend(_table(["场景", "实际结果", "证据", "原因"],
                        [[row["name"], row["actual"] or (row["status"] or "—"),
                          _shot_markdown(model, row["evidence"] or "—"),
                          _reason_cell(row)]
                         for row in rows]))
    lines.append("")
    lines.extend(_shot_version_lines(model))
    return lines


def _reason_cell(row):
    """原因格 —— **没写就说没写**，不替 agent 编。"""
    reason = to_text(row.get("reason") or "").strip()
    if reason:
        return reason
    if (row.get("status") or "") == CASE_STATUS_NOT_RUN:
        return "未写原因（前置检查会点名）"
    return "—"


def _sec_scenarios_notdone(model):
    """3.5 未做场景与原因。

    **这里列的是「本轮没覆盖到的地方」** —— 有场景但没截图、或者状态是
    未执行的，都算没覆盖到；一条都不能少（读者要靠它知道边界在哪）。

    **每条都要带原因** —— 状态词「未执行」不是原因；
    没写原因就如实写「未写原因」，别让读者以为验过了。
    """
    criteria = model.get("criteria") or []
    rows = _scenario_rows(model)
    uncovered = [row for row in rows if not _scenario_is_covered(row)]

    if rows:
        lines = ["**本次业务场景验证：共 %d 个场景，其中 %d 个有截图证据**（清单见 3.1）。"
                 % (len(rows), len(rows) - len(uncovered)), ""]
        lines.append("**口径：** 状态写着「未执行」的用例不算验过 —— "
                     "空白页的截图不算证据。")
        lines.append("")
        if uncovered:
            lines.append("**未覆盖的场景（%d 个）：**" % len(uncovered))
            lines.append("")
            lines.extend(_table(
                ["场景", "状态", "原因"],
                [[row["name"], row["status"] or CASE_STATUS_NOT_RUN,
                  _reason_cell(row)]
                 for row in uncovered]))
            lines.append("")
        else:
            lines.append("**本轮没有未覆盖的场景。**")
            lines.append("")
        if criteria:
            lines.append("**仍需业务操作确认的验收标准：** 下列 %d 条本轮没有场景证据 —— "
                         "报告只列清单，不代业务判定：" % len(criteria))
            lines.append("")
            lines.extend(_table(
                ["编号", "验收标准", "本轮未覆盖原因", "需要什么才能确认"],
                _criteria_rows(criteria, rows, uncovered)))
            lines.append("")
        return lines

    lines = ["**业务场景验证本轮整体未执行。**", ""]
    lines.append("**原因：** 场景与截图依赖浏览器端到端采集通道"
                 "（`review/evidence/browser-test.json`），本轮没有这份产物。")
    lines.append("")
    if criteria:
        lines.append("**受影响的验收标准：** 下列 %d 条的验收标准需要业务实际操作才能确认，"
                     "本轮一律记为「未执行」：" % len(criteria))
        lines.append("")
        lines.extend(_table(
            ["编号", "验收标准", "本轮未覆盖原因", "需要什么才能确认"],
            _criteria_rows(criteria, rows, uncovered)))
        lines.append("")
    # **补齐路径只写一条** —— 3.1–3.3 各节不再重复讲这条通道。
    lines.append("**补齐路径：** 跑一次浏览器端到端（用例清单写进 "
                 "`review/browser-cases.json`、产物落 `review/evidence/browser-test.json`），"
                 "或让目标业务仓库用 UI 自动化跑一遍流程"
                 "（截图与场景索引归档到 `review/evidence/screenshots/`），"
                 "重跑检视即并入本章。")
    lines.append("")
    return lines


def _criteria_rows(criteria, rows, uncovered):
    """验收标准 → 3.5 那张表的一行（**逐条给未覆盖原因**）。

    **原因取自关联到的未覆盖场景** —— 场景知道自己为什么没验成；
    场景没关联上就看补写文件里写的 ``reason``；都没有就说
    「本轮未安排端到端覆盖」（**不编原因**）。
    """
    result = []
    for item in criteria:
        item_id = to_text(item.get("id") or "").strip()
        matched = _criteria_scenarios(item_id, uncovered)
        reason = ""
        need = "业务实际操作 + 截图证据"
        if matched:
            reason = _reason_cell(matched[0])
            names = "、".join(row.get("name") or "" for row in matched)
            need = "补跑场景《%s》并附截图证据" % names
        else:
            reason = to_text(item.get("reason") or "").strip()
            if not reason:
                reason = "本轮未安排端到端覆盖"
        result.append([item_id, to_text(item.get("text") or ""),
                       reason, need])
    return result


def _criteria_scenarios(item_id, uncovered):
    """这条验收标准关联到哪些未覆盖场景。

    **显式优先** —— 场景清单里的 ``criteria`` 字段列了它就是关联；
    没有就按「场景 id / 名称里出现该验收标准 id」兜底匹配。
    """
    if not item_id:
        return []
    matched = []
    for row in uncovered:
        criteria = row.get("criteria") or []
        if item_id in criteria:
            matched.append(row)
            continue
        haystack = "%s %s" % (to_text(row.get("id") or ""),
                              to_text(row.get("name") or ""))
        if item_id.lower() in haystack.lower():
            matched.append(row)
    return matched


# ── 4. 需求与代码双向追溯 ─────────────────────────────────────────────────
#
# **补写通道：``review/delivery.json`` 的 ``traceability``**，
# 以及**自动收编通道：``review/evidence/traceability.json``** ——
# 两者都是「需求条目 → 代码位置」的映射，插件会把代码路径**核对一遍**
# （路径必须真的在仓库里存在），对不上的剔除并点名。

def _trace_rows(model):
    """需求 → 代码位置的映射（**路径已校验**）。

    返回 ``[{"requirement", "code", "evidence", "note", "valid"}]``；
    ``valid`` 为 ``False`` 的行表示**代码路径在仓库里不存在**（已剔除，
    不进表，只在 4.1 下方点名）。
    """
    raw = []
    for item in _override_items(model, "traceability"):
        if not isinstance(item, dict):
            continue
        raw.append({
            "requirement": to_text(item.get("requirement") or item.get("id") or ""),
            "code": to_text(item.get("code") or item.get("path") or ""),
            "evidence": to_text(item.get("evidence") or ""),
            "note": to_text(item.get("note") or ""),
        })
    repo_root = model.get("repoRoot") or ""
    try:
        from . import acceptance as review_acceptance
        checked, problems = review_acceptance.verify_traceability(raw, repo_root)
    except Exception:
        checked, problems = raw, []
    result = []
    for row in checked:
        item = dict(row)
        item.setdefault("valid", True)
        result.append(item)
    return result


def _trace_valid_rows(model):
    """只留路径真实存在的映射行。"""
    return [row for row in _trace_rows(model) if row.get("valid")]


def _sec_trace_map(model):
    """4.1 需求条目 → 代码位置映射。"""
    rows = _trace_rows(model)
    valid = [row for row in rows if row.get("valid")]
    invalid = [row for row in rows if not row.get("valid")]
    if not rows:
        return _gap_lines("4.1")
    lines = ["**需求条目 → 代码位置映射：** %d 条（路径已逐条核对）。" % len(valid), ""]
    if valid:
        lines.extend(_table(["需求条目", "代码位置", "验证证据", "备注"],
                            [[row["requirement"] or "—", row["code"] or "—",
                              row["evidence"] or "—", row["note"] or "—"]
                             for row in valid]))
        lines.append("")
    if invalid:
        lines.append("**已剔除 %d 条** —— 代码路径在仓库里不存在，不当追溯证据：" % len(invalid))
        lines.append("")
        lines.extend(_table(["需求条目", "代码位置", "原因"],
                            [[row["requirement"] or "—", row["code"] or "—",
                              "路径不存在"] for row in invalid]))
        lines.append("")
    lines.append("**补齐通道：** 需求 → 代码位置的映射写进 "
                 "`review/evidence/traceability.json`（字段：`requirement` / `code` / "
                 "`evidence` / `note`），重跑 `hooks/refresh_report.py` 即并入本章。")
    lines.append("")
    return lines


def _sec_trace_coverage(model):
    """4.2 需求覆盖度 —— 有映射才算得出分母。"""
    rows = _trace_valid_rows(model)
    criteria = model.get("criteria") or []
    if not rows:
        return _gap_lines("4.2")
    mapped = set(row["requirement"] for row in rows if row["requirement"])
    total = len(criteria)
    known = set(to_text(item.get("id") or "") for item in criteria)
    extra = len([row for row in rows if row["requirement"] not in known])
    covered = len([item for item in criteria
                   if to_text(item.get("id") or "") in mapped])
    table_rows = [["验收标准总数", str(total), "清单见 2.1"]]
    table_rows.append(["映射表条目数", str(len(rows)), "核对过路径的映射行数"])
    if total:
        percent = int(round(100.0 * covered / total))
        table_rows.append(["其中能对上代码位置", "%d 条（%d%%）" % (covered, percent),
                           "验收标准编号出现在映射表里"])
    else:
        table_rows.append(["其中能对上代码位置", "—",
                           "本次没有验收标准清单（见 2.1），算不出覆盖率分母"])
    table_rows.append(["映射表里对不上验收标准的条目", "%d 条" % extra,
                       "见 4.3"])
    lines = ["**需求覆盖度（按需求 → 代码位置的映射统计）：**", ""]
    lines.extend(_table(["指标", "数值", "说明"], table_rows))
    lines.append("")
    lines.append("**读法：** 这个比例来自**需求到代码位置的映射表**"
                 "（路径已逐条核对存在性），不是代码改动量的自动比对。")
    lines.append("")
    return lines


def _sec_trace_outofscope(model):
    """4.3 需求外内容检查 —— **自动口径**：改了但没被任何需求映射覆盖的文件。

    这是**脚本算的**：本次改动清单减去映射覆盖到的文件 =
    没有对应验收标准的改动。映射表里对不上验收标准的条目作为补充列出。
    """
    rows = _trace_valid_rows(model)
    criteria = model.get("criteria") or []
    known = set(to_text(item.get("id") or "") for item in criteria)
    extra = [row for row in rows if row["requirement"] and row["requirement"] not in known]
    facts = model.get("acceptanceFacts") or {}
    changed = facts.get("changedFiles") or []
    uncovered = []
    try:
        from . import acceptance as review_acceptance
        uncovered = review_acceptance.covered_files(rows, changed)
    except Exception:
        uncovered = []

    lines = ["**需求外内容检查：**", ""]
    if not rows and not changed:
        lines.append("**本轮没有可核对的改动清单** —— 既没有需求到代码位置的映射，"
                     "也没有本次改动的文件清单，这一节算不出需求外内容。")
        lines.append("")
        return lines
    if uncovered:
        lines.append("**改了但没有被任何需求映射覆盖的文件：%d 个** —— "
                     "这些改动在需求侧找不到对应，需要确认是不是需求外的内容：" % len(uncovered))
        lines.append("")
        lines.extend(_table(["文件"], [[path] for path in uncovered]))
        lines.append("")
    else:
        lines.append("**本次改动的文件都能在需求到代码位置的映射里找到对应。**")
        lines.append("")
    if extra:
        lines.append("**另有 %d 条映射对不上验收标准清单** —— 需要确认是不是需求外的内容："
                     % len(extra))
        lines.append("")
        lines.extend(_table(["需求条目", "代码位置", "备注"],
                            [[row["requirement"], row["code"] or "—",
                              row["note"] or "—"] for row in extra]))
        lines.append("")
    if not uncovered and not extra:
        lines.append("**读法：** 这只代表**映射表与改动清单里没看到**需求外内容，"
                     "不代表代码里一定没有。")
        lines.append("")
    return lines


def _sec_trace_chain(model):
    """4.4 需求 → 实现 → 验证证据 追溯链。"""
    rows = _trace_valid_rows(model)
    if not rows:
        return _gap_lines("4.4")
    criteria = model.get("criteria") or []
    by_id = {}
    for item in criteria:
        criterion_id = to_text(item.get("id") or "").strip()
        if criterion_id:
            by_id[criterion_id] = item
    lines = ["**需求 → 实现 → 验证证据追溯链：**", ""]
    table_rows = []
    missing = 0
    for row in rows:
        criterion = by_id.get(to_text(row["requirement"] or "").strip())
        evidence = row["evidence"] or "—"
        if criterion:
            summary = to_text(criterion.get("candidateSummary") or "").strip()
            machine = to_text(criterion.get("machineVerdict") or "").strip()
            final = to_text(criterion.get("status") or "").strip()
            evidence = "；".join(part for part in [
                evidence if evidence != "—" else "",
                summary,
                ("机器判定：%s" % machine) if machine else "",
                ("最终结论：%s" % final) if final else "",
            ] if part) or "—"
        if evidence == "—":
            missing += 1
        table_rows.append([row["requirement"] or "—", row["code"] or "—", evidence])
    lines.extend(_table(["需求条目", "实现位置", "验证证据"], table_rows))
    lines.append("")
    if missing:
        lines.append("**其中 %d 条没有可引用的验证证据** —— 这一段链条是断的，"
                     "报告不替它补结论。" % missing)
        lines.append("")
    return lines


# ── 5. 代码改动清单 ───────────────────────────────────────────────────────


def _file_rows(model, status_filter):
    file_list = model.get("fileList") or []
    rows = []
    for item in file_list:
        path = to_text(item.get("path") or "")
        if not path:
            continue
        status = to_text(item.get("status") or "")
        if status_filter == "added" and status != "added":
            continue
        if status_filter == "modified" and status != "modified":
            continue
        if status_filter == "removed" and status not in ("deleted", "renamed"):
            continue
        added = item.get("added")
        deleted = item.get("deleted")
        change = ""
        if added is not None or deleted is not None:
            change = "+%s / −%s" % (added or 0, deleted or 0)
        label = {"added": "新增", "modified": "修改",
                 "deleted": "删除", "renamed": "迁移"}.get(status, status)
        rows.append([path, label, change or "—"])
    return rows


def _sec_added_files(model):
    """5.1 新增文件清单。"""
    rows = _file_rows(model, "added")
    if not rows:
        return ["**本次没有新增文件。**", ""]
    lines = _table(["路径", "类型", "增删行"], rows)
    lines.append("")
    lines.append("**备注：** 复制候选由 `copy-files.json` 单列（见 5.3）；"
                 "没有候选时也不能据此断言没有复制。")
    lines.append("")
    return lines


def _sec_copy_files(model):
    """5.3 复制文件候选 —— git -C -M + 内容相似度。"""
    section = _override_section(model.get("override") or {}, "copyFiles")
    items = section.get("items") if isinstance(section, dict) else []
    items = items if isinstance(items, list) else []
    if not items:
        return ["**没有发现复制候选。**", "",
                "检测使用 `git diff -C -M` 与文本相似度；移动、模板生成和巧合相似"
                "可能需要人工判断，没有候选不等于不存在复制。", ""]
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        similarity = item.get("similarity")
        rows.append([to_text(item.get("source") or "—"),
                     to_text(item.get("target") or "—"),
                     ("%.1f%%" % (float(similarity) * 100)) if similarity is not None else "—",
                     to_text(item.get("method") or "—")])
    lines = ["**复制文件候选：%d 个。**" % len(rows), ""]
    lines.extend(_table(["来源", "目标", "相似度", "检测方式"], rows))
    lines.append("")
    lines.append("**读法：** 候选需人工确认，不自动改文件、也不作为需求追溯证据。")
    lines.append("")
    return lines


def _sec_modified_files(model):
    """5.2 修改文件清单。"""
    rows = _file_rows(model, "modified")
    if not rows:
        return ["**本次没有修改文件。**", ""]
    lines = _table(["路径", "类型", "增删行"], rows)
    lines.append("")
    return lines


def _sec_removed_files(model):
    """5.4 删除与迁移文件清单。

    **这一节以前整节写「未覆盖」，理由是「git 状态只给出新增与修改」** ——
    那个理由是错的：同一次 ``git status --porcelain`` 里就有删除与重命名，
    以前是扫描器把它们丢掉了（``scan.collect_files`` 里直接 ``continue``）。
    现在保留下来了，这一节就有内容了。
    """
    rows = _file_rows(model, "removed")
    if not rows:
        return ["**本次没有删除或迁移的文件。**", ""]
    lines = ["**删除与迁移的文件（来自 git 工作区状态）：**", ""]
    lines.extend(_table(["路径", "类型", "增删行"], rows))
    lines.append("")
    lines.append("**读法：** 删除的文件没有内容，**不参与规则扫描**；"
                 "迁移（重命名）的新路径参与扫描，但旧路径不会出现在清单里。")
    lines.append("")
    return lines


def _sec_entry_points(model):
    """5.5 改动波及的入口 —— 直接受影响 + 间接受影响。

    **边界声明并在这一节里说清**（原 5.6「影响边界说明」已删除）——
    单独成节反而把一句话的边界撑成一堆表格；
    事实不能丢：这套分析认不出什么，读者必须知道清单是**下界**。
    """
    lines = ["**① 直接受影响：改动文件里声明的入口**", ""]
    lines.extend(_entry_point_lines(model))
    lines.append("")
    lines.append("**② 间接受影响：调用链上的入口**（改的是链路中间的方法时）")
    lines.append("")
    lines.extend(_chain_entry_lines(model))
    lines.append("")
    stats = (model.get("callGraph") or {}).get("stats") or {}
    lines.append("**边界：** 这套影响分析按方法名匹配、没有类型解析 —— "
                 "反射调用、动态代理、事件总线、跨仓库调用与配置式路由认不出来；"
                 "追溯深度上限 %s 层。入口清单是「改动波及范围的**下界**」，"
                 "不是全部受影响面。"
                 % (stats.get("maxDepth") or 3))
    lines.append("")
    return lines


# ── 6. 代码质量与一致性 ───────────────────────────────────────────────────


def _sec_rules_overview(model):
    """6.1 云应用架构转型问题 —— 扫了多少、命中多少。"""
    review = model.get("review") or {}
    counts = review.get("severityCounts") or {}
    findings = model.get("findings") or []
    scope = to_text(review.get("scope") or "changed")
    lines = []
    # **主动跳过 vs 压根没扫到** —— 两件事要说清区别：
    # 跳过是节点决策（有人决定的），没扫到是客观事实。
    # 以前一律渲染成「本次没有真正检视 —— 工作区没有未提交改动」，
    # 读者会误判成流程出错。
    feature_dir = to_text(model.get("featureDir") or "")
    if feature_dir:
        try:
            from . import testselection
            if testselection.is_node_skipped(feature_dir, "test.review"):
                reason = (testselection.node_skip_reason_of(feature_dir, "test.review")
                          or "test.review 节点被跳过")
                lines.append("**本轮按节点决策未做代码检视** —— %s。"
                             % reason.rstrip(u"。.；; "))
                lines.append("")
                return lines
        except Exception:
            pass
    if review.get("scanBlocked"):
        lines.append("**本次没有真正检视** —— 改动定了 %d 个文件，"
                     "但**一个都没真正扫到**（未检视不代表没问题）。"
                     % int(review.get("filesInScopeCount") or 0))
        lines.append("")
        return lines
    if scope in ("clean", "unavailable"):
        lines.append("**本次没有真正检视** —— %s。"
                     % ("工作区没有未提交改动" if scope == "clean"
                        else "不是 git 仓库，或 git 不可用"))
        lines.append("")
        return lines
    lines.append("**云应用架构转型问题：**")
    lines.append("")
    lines.extend(_table(
        ["项", "值"],
        [["规则条数", str(review.get("rulesTotal") or 0)],
         ["扫描文件数", str(review.get("scannedFiles") or 0)],
         ["命中问题数", str(len(findings))]]))
    lines.append("")
    order = ["critical", "high", "medium", "low", "info"]
    rows = []
    for key in order:
        value = int(counts.get(key) or 0)
        if value:
            percent = int(round(100.0 * value / len(findings))) if findings else 0
            rows.append([SEVERITY_LABEL.get(key, key), str(value), "%d%%" % percent])
    if rows:
        lines.extend(_table(["严重程度", "数量", "占比"], rows))
        lines.append("")
    else:
        lines.append("**按严重程度分布：** 本轮没有命中。")
        lines.append("")
    if rule_scope_only(review):
        summary = rule_scope_open_summary(review) or "本轮只开放了部分规则"
        lines.append("**读法：** %s —— "
                     "只覆盖这些规则判的形态；规则查不到的（业务逻辑、并发、"
                     "大部分安全风险）**不在覆盖范围内**，不代表没有问题。"
                     % summary)
    else:
        lines.append("**读法：** 规则只覆盖写法与结构 —— **业务逻辑、并发与大部分安全风险"
                     "不在覆盖范围内**（见 7.6）。")
    lines.append("")
    return lines


def dimension_coverage_lines(model):
    """检视维度覆盖 —— **口径说明**（页面放在「详情」tab 的覆盖说明里）。

    **只有一份**：报告页的「详情」tab 与落盘的 Markdown 覆盖说明都用它，
    免得两处各写一份、口径漂移。

    四个维度都列出来 —— **0 个问题不等于没问题**：维度行不能凭空消失
    （消失了会被读成"查过、干净"），写明"问题数为 0 不代表没有问题"。
    """
    lines = []
    rows = []
    # **只开放了部分规则时**，先把这个前提说清，再列表；
    # 否则"未检出"会被读成"四个维度都查过"。
    review_model = model.get("review") or {}
    if rule_scope_only(review_model):
        origin = rule_scope_origin(review_model)
        summary = rule_scope_open_summary(review_model) or "本轮只开放了部分规则"
        lines.append("**规则范围：** %s%s —— 开放这些规则所属的维度"
                     "本轮才有规则在跑；没开放的维度本轮**没有规则在跑**，"
                     "下表里的「未检出」只对有规则在跑的维度有意义。"
                     % (summary, ("；来自 %s" % origin) if origin else ""))
        lines.append("")
    for item in model.get("dimensions") or []:
        count = int(item.get("count") or 0)
        rows.append([
            to_text(item.get("name") or ""),
            ("检出 %d 个" % count) if count else "未检出",
            # 架构红线是"违反即不得合入" —— 这一格必须显眼。
            _red("违反即不得合入") if item.get("blocking") else "不阻断合入",
            to_text(item.get("desc") or ""),
        ])
    if not rows:
        return lines
    lines.append("**检视维度覆盖：**")
    lines.append("")
    lines.extend(_table(["维度", "本次结果", "性质", "口径"], rows))
    lines.append("")
    uncovered = [item for item in (model.get("dimensions") or []) if not item.get("count")]
    if uncovered:
        names = "、".join(to_text(item.get("name") or "") for item in uncovered)
        lines.append("**覆盖边界：** %s 本次没有检出问题；"
                     "问题数为 0 不代表没有问题。" % names)
        lines.append("")
    # **本次不适用的规则**（本次改动没触发它的触发条件）——
    # 说清楚"这条规则这次没跑"，别让读者以为它查过。
    skipped = [item for item in (model.get("review", {}).get("rules") or [])
               if to_text(item.get("status") or "") == "skip"]
    if skipped:
        lines.append("**本次不适用的规则：**")
        lines.append("")
        rows = []
        for item in skipped:
            message = to_text(item.get("message") or "")
            reason = message.split("——")[0].strip() if "——" in message else message
            rows.append([to_text(item.get("ruleName") or item.get("ruleId") or ""),
                         reason or "本次改动未触发"])
        lines.extend(_table(["规则", "原因"], rows))
        lines.append("")
        lines.append("**口径：** 「本次不适用」= 本次改动里没有这条规则的触发条件，"
                     "**不等于该维度已验证**。")
        lines.append("")
    return lines


def _sec_dimension_coverage(model):
    """6.2 检视维度覆盖说明 —— 四个维度逐个说。

    **"0 个问题不等于没问题"只说一次** —— 上面的「覆盖边界」已经讲清，
    这里不再换一句话重复。
    """
    lines = dimension_coverage_lines(model)
    lines.append("")
    return lines


def _sec_issue_list(model):
    """6.3 问题清单 —— 全部命中，按严重度分组，带说明与建议。"""
    findings = model.get("findings") or []
    review = model.get("review") or {}
    counts = review.get("severityCounts") or {}
    if not findings:
        return ["**本轮未检出规则命中。**", "",
                "这只说明当前 %d 条规则范围内没有命中 —— **不等于这一类没问题**。"
                % (review.get("rulesTotal") or 0), ""]
    order = ["critical", "high", "medium", "low", "info"]
    summary = "、".join("%s %d" % (SEVERITY_LABEL.get(key, key), counts.get(key) or 0)
                        for key in order if (counts.get(key) or 0))
    lines = ["**检出 %d 个问题**（%s）。" % (len(findings), summary), ""]
    rows = []
    for severity in order:
        items = [item for item in findings
                 if to_text(item.get("severity") or "").lower() == severity]
        for finding in items:
            text = to_text(finding.get("title") or "")
            rows.append([
                SEVERITY_LABEL.get(severity, severity),
                _finding_dimension(finding),
                _finding_location(finding) or "—",
                _issue_link(model, finding, text),
                to_text(finding.get("detail") or "") or "—",
                to_text(finding.get("suggestion") or "") or "—",
            ])
    lines.extend(_table(["严重度", "维度", "位置", "问题", "说明", "建议"], rows))
    lines.append("")
    lines.append("**读法：** 说明与建议两列来自规则本身；"
                 "「未检出」不等于没问题（见 6.2）。")
    lines.append("")
    return lines


def _sec_naming_consistency(model):
    """6.5 命名一致性 —— API 规范规则能给出结论。"""
    return _rule_group_lines(
        model,
        ["api-a1", "api-a2", "api-a6"],
        "命名一致性（API 规范：路径小写 / 短横线、响应字段驼峰）",
        "命名类规则本轮没有命中 —— 只说明这些规则覆盖到的写法没有偏离约定。")


# ── 7. 完备性 ─────────────────────────────────────────────────────────────


def _sec_coverage_check(model):
    """7.1 代码覆盖检查 —— 变更行覆盖率是唯一可引用的数字。"""
    override = model.get("override") or {}
    section = _override_section(override, "coverage")
    lines = []
    if section:
        lines.append("**变更行覆盖率：** %s（证据：%s）"
                     % (_status_of(section), _evidence_of(section)))
    else:
        lines.append("**变更行覆盖率：** %s —— 本次没有提供覆盖率数据，"
                     "**不对覆盖率作任何判断**。" % NOT_PROVIDED)
    lines.append("")
    lines.append("**验证是否覆盖到变更：** 没有覆盖率数据时，只能靠验收标准逐条对照"
                 "（见 2.1 / 2.3）与问题清单（见 6.3）推断，**不能给出覆盖率数字**。")
    lines.append("")
    return lines


def _sec_boundary_conditions(model):
    """7.2 边界条件处理 —— 没有专门规则，写清边界。

    **属性测试与差分测试的证据也落在这里** —— 边界条件（空值 / 缺省 /
    非法值 / 越界）正是属性测试擅长的部分。
    """
    lines = ["**本轮没有针对边界条件的专门规则**（空值、缺省、非法值、越界）。", ""]
    lines.append("**间接相关的命中：** 不可达语句与 switch 缺 break —— 它们会落在"
                 "异常或分支写错上，但不等于边界处理到位。")
    lines.append("")
    override = model.get("override") or {}
    boundary_plan = _override_section(override, "boundaryTestPlan")
    if boundary_plan:
        cases = boundary_plan.get("cases") if isinstance(boundary_plan, dict) else []
        lines.append("**边界/属性测试计划：** %s（%d 条建议，未执行；证据：%s）"
                     % (_status_of(boundary_plan), len(cases or []),
                        _evidence_of(boundary_plan)))
        lines.append("")
    property_test = _override_section(override, "propertyTest")
    if property_test:
        lines.append("**属性测试：** %s（证据：%s）"
                     % (_status_of(property_test), _evidence_of(property_test)))
        lines.append("")
    else:
        lines.append("**没验的：** 空值 / 缺省 / 非法值 / 越界的实际处理，需人工评审"
                     "（补齐路径：属性测试产物落 `review/evidence/property-test.json`）。")
        lines.append("")
    return lines


def _sec_error_paths(model):
    """7.3 异常与错误路径 —— 日志规范规则覆盖其中一条。"""
    return _rule_group_lines(
        model,
        ["log-l1", "log-l2"],
        "异常与错误路径（日志规范：异常堆栈不得直接打到标准输出、"
        "不得打印未实现 toString 的对象）",
        "异常处理类规则本轮没有命中 —— 只说明这些规则覆盖到的写法没有问题。")


def _sec_dead_code(model):
    """7.5 死代码与未使用声明 —— 本轮没有规则覆盖。"""
    return _rule_group_lines(
        model,
        ["unused-import", "unused-private-method", "unused-local-variable"],
        "死代码与未使用声明",
        "死代码与未使用声明本轮**没有规则覆盖** —— "
        "未检出不代表没有，只是这轮没有对应的检查规则。")


def _sec_known_gaps(model):
    """7.6 已知未覆盖边界 —— 把报告里所有「未覆盖」集中列一遍。"""
    lines = ["**本报告里明确标为「未覆盖」的检查项：**", ""]
    rows = []
    for chapter in outline.CHAPTERS:
        if chapter["status"] == "new":
            rows.append([chapter["no"], chapter["title"], "整章没有采集通道"])
            continue
        for item in chapter.get("sections") or []:
            if item[2] == "gap":
                rows.append([item[0], item[1], _GAP_NOTE.get(item[0], "本轮无采集通道")])
    if rows:
        lines.extend(_table(["位置", "检查项", "为什么没覆盖"], rows))
        lines.append("")
    lines.append("**读法：** 出现「未覆盖」只说明本轮没有对应规则或采集通道，"
                 "**不等于没有问题**。")
    lines.append("")
    return lines


# ── 8. 并发与性能 ─────────────────────────────────────────────────────────


def _sec_async_concurrency(model):
    """8.2 异步与并发执行 —— 并发维度只有 2 条规则。"""
    return _rule_group_lines(
        model,
        ["sequential-await-in-loop", "deep-callback-nesting"],
        "异步与并发执行",
        "并发相关的规则本轮没有命中 —— 但规则只有这 2 条，"
        "**线程安全、共享状态、锁与事务仍未验证**（见 8.1、8.3）。")


def _sec_perf_boundary(model):
    """8.4 性能结论边界 —— 没有压测证据就写「未执行」。"""
    override = model.get("override") or {}
    section = _override_section(override, "performance")
    baseline = _override_section(override, "performanceBaseline")
    lines = []
    if baseline:
        lines.append("**轻量性能基线：** %s（证据：%s；不是压测结论）"
                     % (_status_of(baseline), _evidence_of(baseline)))
        lines.append("")
    if section:
        lines.append("**性能与压力测试：** %s（证据：%s）"
                     % (_status_of(section), _evidence_of(section)))
    else:
        lines.append("**性能与压力测试：** 未执行 —— 本次没有压测证据，"
                     "**不对吞吐、响应时间与容量作任何结论**。")
    lines.append("")
    lines.append("**结论边界：** 没有压测数据时，报告只能写「未执行」；"
                 "任何「性能没问题」的说法都不成立。")
    lines.append("")
    return lines


def _sec_perf_notdone(model):
    """8.5 本次未做的性能验证。

    **状态不重复 0.4** —— 那里是验证覆盖表（每项的结果与边界），
    这里只说"没做哪些、为什么没做"。
    """
    override = model.get("override") or {}
    items = []
    for key, label, reason in (
            ("performance", "性能与压力测试", "本次没有压测证据"),
            ("integration", "真实环境联调", "本次没有联调证据")):
        if evidence_hidden(override, key):
            continue
        if not _override_section(override, key):
            items.append([label, reason])
    if not items:
        return ["**上述性能验证均已提供证据。**", ""]
    lines = ["**本次未做的性能相关验证：**", ""]
    lines.extend(_table(["验证项", "未做原因"], items))
    lines.append("")
    lines.append("**未做的原因：** 本次流程没有执行这些验证；报告不据此推断性能结论。"
                 "各项状态与边界见 0.4。")
    lines.append("")
    return lines


# ── 9. 安全性 ─────────────────────────────────────────────────────────────


def _sec_sensitive_data(model):
    """9.1 敏感信息处理 —— 明文密码有规则。"""
    return _rule_group_lines(
        model,
        ["plaintext-added", "plaintext-existing", "hardcode-general",
         "hardcode-redis", "hardcode-kafka", "hardcode-zookeeper"],
        "敏感信息处理",
        "敏感信息处理本轮没有命中 —— 明文密码（配置文件）与硬编码密钥（代码）"
        "两条规则都没有命中；**其它敏感项（令牌、个人信息等）本轮没有规则覆盖**。")


def _sec_code_security(model):
    """9.2 代码安全 —— 危险动态执行 / 注入类本轮没有规则覆盖。"""
    lines = _rule_group_lines(
        model,
        ["eval-usage"],
        "代码安全（危险动态执行）",
        "危险动态执行检测本轮没有命中。")
    lines.extend(_rule_section(
        model,
        ["api-spec", "system-architecture-redline"],
        "注入类检查（命令注入 / SQL 拼接 / 反序列化 / 表达式注入）",
        "注入类检查本轮没有命中 —— **命令注入、SQL 拼接、反序列化这类形态"
        "本轮没有专门规则覆盖**，只说明现有规范规则（API 规范、架构红线）"
        "没有命中，不等于不存在注入风险。"))
    lines.append("**口径：** 这一节是**脚本规则**判形态（拼接、动态执行、"
                 "反序列化这类写法），语义层面的可利用性仍需人工确认。")
    lines.append("")
    return lines


# ── 按规则 id 取命中（新增规则包的稳定口径） ─────────────────────────────
#
# **用规则 id 而不是检查项 id** —— 检查项会随规则包演进增删，
# 规则 id 是稳定的；按 id 取，规则包改了检查项，报告这一节不会空掉。


def _findings_by_rules(model, rule_ids):
    """按规则 id 取本次命中的问题。"""
    wanted = set(rule_ids or [])
    rows = []
    for finding in model.get("findings") or []:
        if to_text(finding.get("ruleId") or "") in wanted:
            rows.append(finding)
    return rows


def _rule_exec_state(model, rule_ids):
    """这些规则本轮**真的跑没跑** —— ``ran`` / ``not_ran`` / ``failed`` / ``absent``
    / ``not_enabled`` / ``unknown``。

    **为什么要有这个判定**：文档
    ``docs/AI代码交付可信报告-章节清单.md`` 明确要求「没有规则覆盖的检查项要
    单独成行，**不许合并成'无问题'**」。

    - ``ran``         —— 有台账，且执行成功（扫到了文件）；
    - ``not_ran``     —— 有台账，但一个文件都没扫到；
    - ``failed``      —— 有台账，但执行失败（台账里有错误信息）；
    - ``absent``      —— 台账里根本没有这条规则（压根没执行）；
    - ``not_enabled`` —— **本轮规则范围里没有它**（只开放了部分规则）——
      这不是"没扫到"，是"没开放"，两种原因不能写成一句。

    **台账缺失不等于没执行** —— 检视产物没落盘时一律降级成 ``unknown``，
    由调用方当作「不能判定」处理，**不写「未覆盖」**。
    """
    wanted = set(rule_ids or [])
    if not wanted:
        return "absent"
    runs = (model.get("review") or {}).get("rules") or []
    by_rule = {}
    for run in runs:
        if not isinstance(run, dict):
            continue
        rule_id = to_text(run.get("ruleId") or "")
        if rule_id in wanted:
            by_rule[rule_id] = run
    if not by_rule:
        # **台账里一条都没有** —— 分三种情况，不能混：
        #
        # - 台账**整体是空的**（一条规则都没跑）→ 检视产物可能压根没落盘，
        #   也可能是真没跑；**区分不了就当「不能判定」**，不硬说「未覆盖」；
        # - 本轮**只开了别的规则**（``review_config.json`` 收紧了范围）→ 这几条是"没开放"，
        #   不是"没扫到"；
        # - 台账里**有别的规则、只是缺这几条** → 这几条确实没执行，
        #   写「本轮未覆盖」。
        if not runs:
            return "unknown"
        if rule_scope_only(model.get("review")):
            return "not_enabled"
        return "absent"

    states = []
    for run in by_rule.values():
        status = to_text(run.get("status") or "").strip().lower()
        message = to_text(run.get("message") or "").strip()
        if status in ("skip", "skipped", "not_applicable", "not-applicable"):
            # **本次不适用** —— 规则声明了触发条件，这次改动没触发。
            # 这既不是「执行失败」，也不是「未覆盖」——
            # 是「这条规则这次不适用」，与「扫了没命中」是两回事。
            states.append("skipped")
            continue
        if status and status not in ("ok", "pass", "passed", "success", "done",
                                     "completed"):
            # **执行失败 / 出错** —— 台账里通常带一句说明。
            states.append("failed")
            continue
        if message and not status:
            states.append("failed")
            continue
        if int(run.get("filesScanned") or 0) <= 0:
            states.append("not_ran")
            continue
        states.append("ran")
    if not states:
        return "unknown"
    if "failed" in states:
        return "failed"
    # **「不适用」优先于「未检出」** —— 规则声明了触发条件，这次改动没触发，
    # 它本次**不参与判断**；哪怕确实扫了文件（``scan.py`` 里 skip 时
    # ``scanned > 0``），说的也不是「扫过没问题」。
    if "skipped" in states and "ran" not in states:
        return "skipped"
    if "ran" in states:
        return "ran"
    if "not_ran" in states:
        return "not_ran"
    if "skipped" in states:
        return "skipped"
    return "unknown"


def _rule_section(model, rule_ids, title, empty_note, extra_lines=None):
    """一条规则的命中清单 —— 没命中也要写清「不等于没问题」。

    **「未检出」与「未覆盖」是两件事** —— 规则本轮没真正扫到代码，
    说成「未检出」会把「没查」说成「查了没有」。所以先看规则跑没跑：

    - 跑了、没命中   → 「本轮未检出」（口径正确）；
    - 没跑 / 没扫到 → 「本轮**未覆盖**」；
    - 执行失败       → 「本轮**执行失败**」+ 台账里的说明；
    - 本次不适用     → 「本次**不适用**」+ 台账里的说明（规则声明了触发
      条件，这次改动没触发 —— 既不是失败，也不是没覆盖）；
    - 本轮没开放     → 「本轮**未开放**」+ 规则范围说明（开放了哪些规则）；
    - 说不清         → 「本轮**无法判定**」—— 台账缺失时**既不写
      「未检出」也不写「未覆盖」**，因为两者都是结论，不能靠猜。
    """
    hits = _findings_by_rules(model, rule_ids)
    lines = []
    if not hits:
        state = _rule_exec_state(model, rule_ids)
        if state == "not_enabled":
            origin = rule_scope_origin(model.get("review") or {})
            lines.append("**%s：本轮未开放。**" % title)
            lines.append("")
            summary = rule_scope_open_summary(model.get("review") or {}) \
                or "本轮只开放了部分规则"
            if rule_scope_covers_all(model.get("review") or {}):
                lines.append("**这条规则本轮没有对应的检查项** —— "
                             "规则清单里没有它（不是被收窄了没跑）。"
                             "**不代表这类没有问题**，需要补规则才能查。")
            else:
                lines.append("%s（%s），"
                             "这条规则没有跑 —— **不代表这类没有问题**，"
                             "要查得把它配进来。"
                             % (summary, origin or "规则范围已收紧"))
            lines.append("")
        elif state == "failed":
            lines.append("**%s：本轮执行失败。**" % title)
            lines.append("")
            lines.append(_rule_failure_note(model, rule_ids))
            lines.append("")
        elif state == "skipped":
            lines.append("**%s：本次不适用。**" % title)
            lines.append("")
            lines.append(_rule_skip_note(model, rule_ids))
            lines.append("")
        elif state in ("not_ran", "absent"):
            lines.append("**%s：本轮未覆盖。**" % title)
            lines.append("")
            lines.append("这条规则本轮**没有真正扫到代码** —— "
                         "未检出不代表没问题，需要真的扫过才能下结论。")
            lines.append("")
        elif state == "unknown":
            lines.append("**%s：本轮无法判定。**" % title)
            lines.append("")
            lines.append("检视产物里没有这条规则的执行记录 —— "
                         "既不能说「未检出」，也不能说「未覆盖」。")
            lines.append("")
        else:
            lines.append("**%s：本轮未检出。**" % title)
            lines.append("")
            lines.append(empty_note)
            lines.append("")
    else:
        lines.append("**%s：检出 %d 个。**" % (title, len(hits)))
        lines.append("")
        rows = []
        for finding in hits:
            rows.append([
                _issue_link(model, finding, to_text(finding.get("title") or "")),
                _finding_dimension(finding),
                _finding_location(finding) or "—",
            ])
        lines.extend(_table(["问题", "维度", "位置"], rows))
        lines.append("")
        lines.append("**口径：** 脚本规则判的是**形态**（写法上有没有这个坑），"
                     "语义层面的正确性仍需人工确认。")
        lines.append("")
    if extra_lines:
        lines.extend(extra_lines)
    return lines


def _rule_failure_note(model, rule_ids):
    """规则执行失败时的说明 —— 把台账里的错误信息带出来。"""
    wanted = set(rule_ids or [])
    messages = []
    for run in (model.get("review") or {}).get("rules") or []:
        if not isinstance(run, dict):
            continue
        if to_text(run.get("ruleId") or "") not in wanted:
            continue
        message = to_text(run.get("message") or "").strip()
        if message:
            messages.append(message)
    if messages:
        return "规则执行失败：%s" % "；".join(messages)
    return "规则执行失败 —— 台账里没有更具体的说明。"


def _rule_skip_note(model, rule_ids):
    """规则「本次不适用」时的说明 —— 台账里带了原因。

    **「不适用」不是「没查」** —— 规则声明了触发条件（这次改动里出现什么
    才相关），这次没触发，所以这条规则本次不参与判断。
    """
    wanted = set(rule_ids or [])
    messages = []
    for run in (model.get("review") or {}).get("rules") or []:
        if not isinstance(run, dict):
            continue
        if to_text(run.get("ruleId") or "") not in wanted:
            continue
        message = to_text(run.get("message") or "").strip()
        if message:
            messages.append(message)
    if messages:
        return "；".join(messages)
    return "这条规则声明了触发条件，本次改动没触发 —— 它本次不参与判断。"


def _evidence_line(model, key, title):
    """一条补写/收编证据的结论行 —— 没有就写「未提供」。"""
    override = model.get("override") or {}
    section = _override_section(override, key)
    if not section:
        return []
    return ["**%s：** %s（证据：%s）"
            % (title, _status_of(section), _evidence_of(section)), ""]


def _sec_idempotency(model):
    """7.4 幂等与重复提交 —— 消息 key 唯一性规则 + 属性测试证据/计划。"""
    extra = _evidence_line(model, "propertyTest", "属性测试（幂等性不变量）")
    plan = _evidence_line(model, "boundaryTestPlan", "边界/属性测试计划（未执行）")
    lines = _rule_section(
        model,
        ["kafka-spec"],
        "幂等与重复提交（消息 key 唯一性）",
        "幂等相关形态本轮没有命中 —— 重要消息必须带唯一 key，"
        "否则消费端无法去重；这不等于业务上一定幂等。",
        extra + plan)
    if not extra and not plan:
        lines.append("**属性测试证据：** %s —— 幂等性属于「不变量」，"
                     "静态规则只能看形态，真正的证明要靠属性测试"
                     "（落 `review/evidence/property-test.json`）。" % NOT_PROVIDED)
        lines.append("")
    return lines


def _sec_shared_state(model):
    """8.1 共享可变状态与线程安全 —— 本轮没有规则覆盖。"""
    return _rule_section(
        model,
        ["frontend-performance"],
        "共享可变状态与线程安全（前端副作用清理）",
        "并发相关形态本轮没有命中 —— 前端资源与副作用的清理"
        "（定时器、事件监听、WebSocket）没有出现这些形态，"
        "不等于不存在竞态。")


def _sec_transaction(model):
    """8.3 数据库事务与锁 —— 架构红线规则覆盖事务边界。"""
    return _rule_section(
        model,
        ["system-architecture-redline"],
        "数据库事务与锁（事务边界：事务内不做外部调用）",
        "事务与锁相关形态本轮没有命中 —— 事务边界、自调用失效、"
        "异常被吞这些形态没出现，不等于事务语义就正确。")


def _sec_authz(model):
    """9.4 鉴权与越权 —— 本轮没有规则覆盖。"""
    return _rule_section(
        model,
        ["api-spec"],
        "鉴权与越权",
        "鉴权相关形态本轮没有命中 —— API 规范只覆盖入参形态与校验注解，"
        "**鉴权与越权本轮没有专门规则覆盖**，不等于越权风险为零。")


def _sec_config_consistency(model):
    """6.6 配置一致性 —— SQL / 连接池 / 数据源配置规则覆盖。"""
    return _rule_section(
        model,
        ["tdsql-mysql-spec", "system-architecture-redline"],
        "配置一致性（连接串必配参数、连接池探活、数据源连接规范）",
        "配置一致性检查本轮没有命中 —— 连接串必配参数、连接池探活参数、"
        "数据源连接规范这些形态没出现，不等于配置就是对的。")


def _sec_dependency_inventory(model):
    """9.5 依赖与供应链 —— **本轮没有依赖清单规则，也不判漏洞**。"""
    lines = [
        "**新增 / 变更依赖核对：本轮未覆盖。**",
        "",
        "本轮**没有依赖清单规则**（不做版本锁定、来源核对这类检查），"
        "也**不判漏洞** —— 插件没有网络，不接 SCA。",
        "",
    ]
    lines.append("**边界：** 依赖清单与漏洞判定本轮都**没有规则覆盖**；"
                 "只有在显式执行 `--security` 且本机有对应工具时，"
                 "才会另有依赖/密钥扫描证据。工具未覆盖的漏洞不能据此排除。")
    lines.append("")
    security = _evidence_line(model, "securityScan", "依赖/密钥安全扫描")
    if security:
        lines.extend(security)
    else:
        lines.append("**依赖/密钥安全扫描：** %s —— 本机工具未执行或没有产物。"
                     % NOT_PROVIDED)
        lines.append("")
    observability = _evidence_line(model, "observabilityCheck", "可观测性静态检查")
    lines.extend(observability)
    lines.append("")
    return lines


def _sec_architecture_redline(model):
    """9.6 架构红线核对 —— 违反即不得合入。"""
    findings = model.get("findings") or []
    rows = []
    for finding in findings:
        dimension_id = normalize_dimension(finding.get("dimension"))
        if not is_blocking(dimension_id):
            continue
        text = to_text(finding.get("title") or "")
        rows.append([
            _issue_link(model, finding, text),
            _finding_dimension(finding),
            _finding_location(finding) or "—",
        ])
    if not rows:
        return ["**本轮未检出违反架构红线的问题。**", "",
                "这只说明本轮规则范围内没有命中 —— 架构红线是**违反即不得合入**的维度。", ""]
    lines = [_red("**检出 %d 个违反架构红线的问题 —— 修复并复验前不得合入：**"
                  % len(rows)), ""]
    lines.extend(_table(["问题", "维度", "位置"], rows))
    lines.append("")
    return lines


# ── 10. 风险与阻断控制 ───────────────────────────────────────────────────


def _sec_risk_control(model):
    """10.1 风险控制与阻断项 —— **阻断结论只在 0.1 说一次**，这里指路。"""
    review = model.get("review") or {}
    counts = review.get("severityCounts") or {}
    findings = model.get("findings") or []
    lines = []
    critical = int(counts.get("critical") or 0)
    high = int(counts.get("high") or 0)
    if critical:
        lines.append(_red("**本次阻断项：** 有未解决阻断项 —— 结论与处理要求见 0.1（项目信息）。"))
    else:
        lines.append("**本次阻断项：** 当前检视范围内无未解决阻断项 —— 结论见 0.1（项目信息）。")
    lines.append("")
    lines.append("**风险分布：**")
    lines.append("")
    rows = [
        ["严重", str(critical),
         "见 0.1（项目信息）" if critical else "本轮没有阻断项"],
        ["高", str(high), "见 6.3 问题清单 —— 合入前必须处理"],
        ["其余", str(len(findings) - critical - high), "见 6.3 问题清单"],
    ]
    lines.extend(_table(["等级", "数量", "处理要求"], rows))
    lines.append("")
    # **要人拿主意的条目只在别处列一次** —— 问题明细与改法见 6.3，
    # 待确认事项见 13.1；这里只报阻断项，避免同一张表在报告里出现三遍。
    lines.append("**要人拿主意的条目：** 重点问题见 6.3，待确认事项见 13.1。")
    lines.append("")
    return lines


# ── 11. 可审计性与证据索引 ────────────────────────────────────────────────


def _sec_code_trace(model):
    """11.1 代码溯源 —— 这次改动落在哪个版本、哪些文件。"""
    review = model.get("review") or {}
    git = model.get("git") or {}
    recorded = git.get("recorded") or {}
    current = git.get("current") or {}
    changed = model.get("changedFiles") or []
    # **这些值是插件自己采的** —— 空值说明「这次没跑检视 / 采不到版本」，
    # 不是「宿主没交证据」；写「未提供」会把两件事混成一件事。
    not_reviewed = "本次未检视"
    lines = []
    rows = [
        ["检视运行 ID", to_text(review.get("runId") or "") or not_reviewed],
        ["检视开始时间", to_text(review.get("startedAt") or "") or not_reviewed],
        ["检视结束时间", to_text(review.get("finishedAt") or "") or not_reviewed],
        ["检视时版本", to_text(recorded.get("shortHead") or "") or not_reviewed],
        ["检视时分支", to_text(recorded.get("branch") or "") or not_reviewed],
        ["当前 HEAD", to_text(current.get("shortHead") or "") or not_reviewed],
        ["变更文件数", str(len(changed))],
    ]
    lines.extend(_table(["项", "值"], rows))
    lines.append("")
    return lines


def _sec_version_mgmt(model):
    """11.2 版本管理 —— 版本怎么管的这一节。

    **版本对比只出现在 11.1**（检视时版本 / 当前 HEAD）——
    这里只留"版本怎么管"的管理项，重复列一遍会让人以为有两套口径。
    """
    override = model.get("override") or {}
    git = model.get("git") or {}
    current = git.get("current") or {}
    lines = []
    lines.append("**版本口径：** 证据必须绑定到具体版本 —— 检视时的版本与当前 HEAD "
                 "不一致时，受影响的证据标「可能失效」。")
    lines.append("")
    rows = [
        ["当前分支", to_text(current.get("branch") or "") or NOT_PROVIDED],
        ["工作区未提交文件数", str(current.get("dirtyFiles") or 0)],
    ]
    lines.extend(_table(["项", "值"], rows))
    lines.append("")
    lines.append("**检视时版本与当前 HEAD 的对比见 11.1**（结论口径见 0.5）。")
    lines.append("")
    version = _override_section(override, "version")
    release = _override_section(override, "releaseRecord")
    if release:
        lines.append("**版本记录：** %s（分支 %s；HEAD %s；tag %s；证据：%s）"
                     % (_status_of(release), to_text(release.get("branch") or "—"),
                        to_text(release.get("shortHead") or "—"),
                        "、".join(to_text(item) for item in (release.get("tags") or [])) or "—",
                        _evidence_of(release)))
        lines.append("")
        lines.append("**发布冻结 / CI：** %s / %s —— 没有接入发布平台时保持 unknown。"
                     % (to_text(release.get("freezeStatus") or "unknown"),
                        to_text(release.get("ciStatus") or "unknown")))
    elif version:
        lines.append("**版本记录：** %s（证据：%s）"
                     % (_status_of(version), _evidence_of(version)))
    else:
        lines.append("**版本记录与发布冻结：** %s —— 本次没有采集到发布与冻结记录。" % NOT_PROVIDED)
    lines.append("")
    return lines


def _sec_evidence_index(model):
    """11.3 证据索引 —— 流程与检视侧的文件 → 内容 → 有没有。"""
    rows = _evidence_rows(model)
    lines = _table(["产物", "内容", "状态"], rows)
    lines.append("")
    lines.append("**读法：** 状态为「缺失」的产物，对应结论在报告里只能写到"
                 "「未提供」或「未覆盖」。")
    lines.append("")
    return lines


def _sec_process_record(model):
    """11.4 开发过程记录 —— 各阶段结论。"""
    sections = model.get("sections") or []
    lines = []
    if not sections:
        lines.append("**没有各节点总结** —— 本次流程没有记录到阶段产物。")
        lines.append("")
        return lines
    rows = []
    for section in sections:
        points = section.get("keyPoints") or []
        detail = "；".join(to_text(point) for point in points[:MAX_KEY_POINTS])
        rows.append([
            to_text(section.get("label") or section.get("key") or ""),
            to_text(section.get("headline") or ""),
            detail or "—",
        ])
    lines.extend(_table(["阶段", "关键事件", "处理与结果"], rows))
    lines.append("")
    lines.append("**各阶段总结正文：**")
    lines.append("")
    for section in sections:
        lines.extend(_stage_body_lines(section))
    gaps = model.get("summaryGaps") or []
    if gaps:
        names = "、".join(to_text(item.get("label") or item.get("key") or "")
                          for item in gaps)
        lines.append("**本次流程缺少 %d 节总结：** %s —— "
                     "这些节点的结论没有记录下来，报告里关于它们的判断不完整。"
                     % (len(gaps), names))
        lines.append("")
    errors = model.get("inputErrors") or []
    if errors:
        names = "、".join(to_text(item.get("path") or "") for item in errors)
        lines.append("**有 %d 份核心产物解析失败：** %s —— 这些文件存在但不是合法 JSON，"
                     "报告里对应的内容按「未提供」处理，先修文件再重出报告。"
                     % (len(errors), names))
        lines.append("")
    # **Hook 事件流水** —— 状态推进的客观记录（``hooks.ndjson``）。
    # 以前这一节只有「各阶段总结」，看不出流程实际走过哪些状态。
    hooks = model.get("hookEvents") or {}
    if hooks.get("available"):
        lines.append("**Hook 事件流水（状态推进记录）：** %d 条。" % int(hooks.get("count") or 0))
        lines.append("")
        rows = []
        for from_state, to_state in (hooks.get("transitions") or []):
            rows.append([from_state or "—", to_state or "—"])
        if rows:
            lines.extend(_table(["从", "到"], rows))
            lines.append("")
        lines.append("**读法：** 流水覆盖的是**看板状态推进**，"
                     "不是运行时门禁本身 —— 它能说明流程走到了哪一步，"
                     "不能替这次交付的验证结果背书。")
        lines.append("")
    else:
        lines.append("**Hook 事件流水：未提供** —— feature 目录里没有 `hooks.ndjson`，"
                     "本次没有状态推进流水可查。")
        lines.append("")
    return lines


# ── 12. 差异清单与遗留 ────────────────────────────────────────────────────


def _sec_requirement_diff(model):
    """12.1 需求与实现的差异。"""
    criteria = model.get("criteria") or []
    pending = [item for item in criteria
               if to_text(item.get("status") or "") not in ("通过", "未通过")]
    lines = []
    if not criteria:
        # **这里讲的是"差异"，不是"未落实项"**（那是 2.4）——
        # 同一个原因，明说同源，不重述一遍。
        lines.append("**无差异清单可比对** —— 与 2.4 同一个原因："
                     "验收标准清单本轮没拿到（见 2.1）。")
        lines.append("")
        return lines
    if pending:
        lines.append("**需求与实现的差异（按验收标准统计）：**")
        lines.append("")
        # **编号清单只出现在 2.4** —— 这里给条数与去处，不重复列一遍。
        lines.extend(_table(
            ["差异类别", "条数", "详见"],
            [["需求里有、实现状态未确认", "%d 条" % len(pending), "2.4（逐条证据见 2.3）"]]))
        lines.append("")
        lines.append("**读法：** 未落实与未验证项的统计在 2.4，清单原文见 2.1。")
        lines.append("")
    else:
        lines.append("**验收标准均已给出结论** —— 需求与实现的差异为 0 条。")
        lines.append("")
    lines.append("**需求外内容检查**（代码里有、需求里没有的）本轮没有覆盖"
                 "—— 依赖 4.1 的映射结果（见 4.3）。")
    lines.append("")
    return lines


def _sec_existing_diff(model):
    """12.2 与既有实现的差异 —— 波及面。"""
    entries = model.get("entryPoints") or []
    chain = (model.get("callGraph") or {}).get("entries") or []
    lines = []
    lines.append("**波及面：**")
    lines.append("")
    lines.extend(_table(
        ["范围", "入口数", "清单"],
        [["改动文件里声明的入口", str(len(entries)), "见 5.5"],
         ["调用链上间接波及的入口", str(len(chain)), "见 5.5"]]))
    lines.append("")
    lines.append("**既有实现的影响判定：** 按方法名匹配、没有类型解析 —— "
                 "反射、动态代理、事件总线与跨仓库调用认不出来（边界见 5.5）。")
    lines.append("")
    override = model.get("override") or {}
    differential = _override_section(override, "differentialTest")
    if differential:
        lines.append("**差分测试（旧实现 vs 新实现）：** %s（证据：%s）"
                     % (_status_of(differential), _evidence_of(differential)))
        lines.append("")
        comparisons = differential.get("comparisons")
        if isinstance(comparisons, list) and comparisons:
            lines.extend(_ab_comparison_lines(differential, comparisons))
            lines.append("")
        reason = to_text(differential.get("reason") or "").strip()
        outcome = to_text(differential.get("outcome") or "").strip()
        if outcome and outcome != "完成":
            lines.append("**本轮版本回归测试未完成：** %s"
                         % (reason or u"产物没写原因（reason）"))
            lines.append("")
    else:
        lines.append("**差分测试：** %s —— 本次没有做「旧实现 vs 新实现」的逐条比对，"
                     "这一节的结论只到「波及面」为止。" % NOT_PROVIDED)
        lines.append("")
    return lines


def _ab_comparison_lines(differential, comparisons):
    """12.2 的逐接口对比表 + 耗时回退点名（版本回归测试产物专有）。"""
    lines = []
    baseline = differential.get("baseline")
    baseline = baseline if isinstance(baseline, dict) else {}
    current = differential.get("current")
    current = current if isinstance(current, dict) else {}
    ref = to_text(baseline.get("ref") or "HEAD").strip()
    commit = to_text(baseline.get("commit") or "").strip()
    old_port = to_text(current.get("oldPort") or "").strip()
    new_port = to_text(current.get("newPort") or current.get("port") or "").strip()
    ref_text = u"`%s`" % ref + (u" / `%s`" % commit if commit else "")
    port_text = (u"，端口 %s / %s" % (old_port, new_port)) if old_port and new_port else ""
    lines.append(u"**逐接口对比**（旧 = 基线 %s；新 = 当前工作区%s）："
                 % (ref_text, port_text))
    lines.append("")

    rows = []
    for item in comparisons:
        if not isinstance(item, dict):
            continue
        endpoint = (u"%s %s" % (to_text(item.get("method") or "").strip(),
                                to_text(item.get("path") or "").strip())).strip()
        status = u"%s → %s" % (to_text(item.get("oldStatus") or 0),
                               to_text(item.get("newStatus") or 0))
        if item.get("bodyEqual"):
            body = u"一致"
        else:
            fields = item.get("bodyDiffFields") or []
            if fields:
                shown = u"、".join(to_text(field) for field in fields[:2])
                if len(fields) > 2:
                    shown += u" 等 %d 处" % len(fields)
                body = u"不一致（字段 %s）" % shown
            else:
                errors = []
                if item.get("oldError"):
                    errors.append(u"旧请求出错")
                if item.get("newError"):
                    errors.append(u"新请求出错")
                body = u"；".join(errors) if errors else u"不一致"
        old_ms = to_text(item.get("oldMedianMs") or 0)
        new_ms = to_text(item.get("newMedianMs") or 0)
        delta = item.get("deltaPct")
        try:
            delta_text = u"%+.1f%%" % float(delta)
        except (TypeError, ValueError):
            delta_text = NOT_PROVIDED
        rows.append([endpoint, status, body, u"%s ms" % old_ms,
                     u"%s ms" % new_ms, delta_text])
    lines.extend(_table(["接口", "状态码 旧→新", "响应体", "旧耗时（中位数）",
                         "新耗时（中位数）", "Δ%"], rows))

    timing = differential.get("timing")
    timing = timing if isinstance(timing, dict) else {}
    slower = timing.get("slower")
    slower = slower if isinstance(slower, list) else []
    if slower:
        threshold = timing.get("thresholdPct", 20)
        parts = []
        for item in slower:
            if not isinstance(item, dict):
                continue
            try:
                change = u"%+.1f%%" % float(item.get("deltaPct") or 0)
            except (TypeError, ValueError):
                change = NOT_PROVIDED
            line = u"「%s」%s ms → %s ms（%s）" % (
                to_text(item.get("name") or ""),
                to_text(item.get("oldMedianMs") or 0),
                to_text(item.get("newMedianMs") or 0), change)
            case_threshold = item.get("thresholdPct")
            try:
                overridden = (case_threshold is not None
                              and float(case_threshold) != float(threshold))
            except (TypeError, ValueError):
                overridden = False
            if overridden:
                line += u"〔用例阈值 %s%%〕" % to_text(case_threshold)
            parts.append(line)
        if parts:
            lines.append("")
            lines.append(u"**耗时回退点名**（超过 %s%% 阈值）：%s。"
                         % (to_text(threshold), u"；".join(parts)))
    lines.append("")
    lines.append(u"**口径边界**：耗时是同一次调用窗口内的新旧相对比较"
                 u"（各重复若干次取中位数），**不是性能压测结论**；"
                 u"压测与基准见 8.4 / 8.5。")
    return lines


def _missing_evidence_labels(model):
    """哪些证据类别**该有而没拿到**（人工没写、自动也没收编到）。

    与页面口径一致（``overview._missing_checks`` 的前半段）：
    编译 / 单测 / E2E / 覆盖率是「该有而没拿到」，
    性能压测与真实环境联调是「这次没做」—— 两者不混。
    """
    override = model.get("override") or {}
    missing = []
    for key, label in (("compile", "编译"), ("unitTest", "单元测试"),
                       ("e2eTest", "E2E 测试"), ("coverage", "变更行覆盖率")):
        if evidence_hidden(override, key):
            continue
        if not _override_section(override, key):
            missing.append(label)
    return missing


def _gap_section_numbers():
    """本轮**没有规则或采集能力**的小节号（整章缺能力的章不算）。"""
    numbers = []
    for chapter in outline.CHAPTERS:
        if chapter.get("whole"):
            continue
        for item in chapter.get("sections") or []:
            if item[2] == "gap":
                numbers.append(item[0])
    return numbers


def _sec_legacy_items(model):
    """12.3 遗留项 —— 本次没做完的、分别在哪看。

    **收尾总结的「风险与遗留」落在这里**（契约层承诺过的那一节）——
    以前这一节写死两行模板，收尾总结一条都没进来。

    **这里只指路，不抄明细** —— 验证类的覆盖状态在 0.4、
    未覆盖的检查项在 7.6、待确认事项在 13.1（首页 0.3 已报条数）；
    同一件事不在报告里出现两遍。

    **两行模板按事实出现** —— 证据都齐了就别写「验证类证据未提供」，
    没有未覆盖项就别写「明确未覆盖的检查项」：
    写死的遗留会让读者以为还欠着东西。
    """
    legacy = delivery_legacy_items(model)
    rows = []
    missing = _missing_evidence_labels(model)
    if missing:
        rows.append(["验证类证据未提供（%s）" % "、".join(missing), "0.4、12.4",
                     "覆盖状态在 0.4，补齐动作在 12.4"])
    gaps = _gap_section_numbers()
    if gaps:
        rows.append(["明确未覆盖的检查项（%s）" % "、".join(gaps), "7.6",
                     "本轮没有规则或采集通道，同样是遗留"])
    for item in legacy:
        rows.append(["收尾结论写明的遗留", "本节", item])
    if not rows:
        return ["**本轮没有工具判定的遗留项** —— 证据齐了，没有规则或采集通道"
                "的检查项也没有。收尾总结写明的风险若有，会列在下面。", ""]
    lines = ["**本轮遗留（这次交付没做完的部分）：**", ""]
    lines.extend(_table(["遗留类别", "在哪看", "说明"], rows))
    lines.append("")
    if legacy:
        lines.append("**读法：** 最后一类来自收尾总结（`dev.delivery` 的「风险与遗留」）—— "
                     "是**检视之外**的风险；前两类是工具判定的证据缺口。")
        lines.append("")
    return lines


def _sec_next_actions(model):
    """12.4 后续动作 —— 先做什么。

    **收尾总结的「下一步」落在这里**（契约层承诺过的那一节）——
    它带着"谁来做"，比"补齐证据"这种模板行有用得多，所以排在最前面。
    """
    criteria = model.get("criteria") or []
    pending = [item for item in criteria
               if to_text(item.get("status") or "") not in ("通过", "未通过")]
    override = model.get("override") or {}
    actions = []
    for item in delivery_next_items(model):
        actions.append(["收尾结论给出的下一步", item,
                        "先做这件事 —— 谁来做由收尾总结指明"])
    structured = _override_section(override, "nextActions")
    if structured:
        for item in structured.get("actions") or []:
            if not isinstance(item, dict):
                continue
            owner = to_text(item.get("owner")).strip()
            blocked = "、".join(to_text(value) for value in (item.get("blockedBy") or []))
            detail = to_text(item.get("detail") or "")
            if owner:
                detail += "；责任人：%s" % owner
            if blocked:
                detail += "；阻塞：%s" % blocked
            if item.get("command"):
                detail += "；命令：`%s`" % item.get("command")
            actions.append([to_text(item.get("action") or "后续动作"),
                            to_text(item.get("object") or "—"), detail or "—"])
    if pending:
        actions.append(["核对验收标准", "%d 项" % len(pending),
                        "清单见 2.1 —— 验收结论由业务判定"])
    for key, label in (("compile", "编译"), ("unitTest", "单元测试"),
                       ("e2eTest", "E2E 测试"), ("coverage", "变更行覆盖率"),
                       ("performance", "性能与压力测试"), ("integration", "真实环境联调")):
        if evidence_hidden(override, key):
            continue
        if not _override_section(override, key):
            actions.append(["补齐证据", label,
                            "本次流程没有提供该项证据（未提供 ≠ 没做）；"
                            "责任人未指派 —— 收尾总结的「下一步」写了谁做就按它执行"])
    lines = []
    if actions:
        lines.append("**后续动作：**")
        lines.append("")
        lines.extend(_table(["动作", "对象", "说明"], actions))
        lines.append("")
    else:
        lines.append("**后续动作：** 验收结论已给出、所列验证项均已提供证据。")
        lines.append("")
    return lines


# ── 13. 用户澄清与确认记录 ────────────────────────────────────────────────


def _sec_pending_user(model):
    """13.1 待用户确认事项。

    **收尾总结的「待用户确认」在这里出明细** —— 它们是整个流程最重的一节，
    不能只活在页面的关注面板里；Markdown 与页面都得看得到。

    **口径与 13.3 完全一致**（都用 ``_pending_items``）——
    收尾总结的「风险与遗留」「下一步」不在这里（它们在 12.3 / 12.4）。
    """
    pending = _pending_items(model)
    if not pending:
        return ["**本轮没有待用户确认事项。**", ""]
    delivery_items = [item for item in pending
                      if item.startswith(DELIVERY_ITEM_PREFIX)]
    others = [item for item in pending
              if not item.startswith(DELIVERY_ITEM_PREFIX)]
    rows = []
    for item in delivery_items:
        rows.append(["收尾结论（收尾总结给出的待办）",
                     item[len(DELIVERY_ITEM_PREFIX):].strip()])
    for item in others:
        rows.append(["其他阶段自述", item])
    lines = ["**待用户确认事项：**", ""]
    lines.extend(_table(["来源", "事项"], rows))
    lines.append("")
    lines.append("**读法：** 收尾总结给出的待办直通，不走关键词筛选；"
                 "其余条目由各阶段自述。收尾总结的「风险与遗留」「下一步」"
                 "分别在 12.3 与 12.4，不在这里重复。")
    lines.append("")
    return lines


def _sec_clarifications(model):
    """13.2 澄清记录 —— 问了什么、答复是什么。"""
    sections = model.get("sections") or []
    lines = []
    rows = []
    for section in sections:
        markdown = to_text(section.get("markdown") or "")
        if not markdown:
            continue
        block = []
        capture = False
        for raw in markdown.split("\n"):
            if raw.startswith("#"):
                capture = "澄清" in raw
                continue
            if capture and raw.strip().startswith("-"):
                block.append(raw.strip().lstrip("-").strip())
        if block:
            label = to_text(section.get("label") or section.get("key") or "")
            for item in block:
                rows.append([label, item])
    if rows:
        lines.extend(_table(["阶段", "澄清事项"], rows))
        lines.append("")
        return lines
    lines.append("**本轮没有记录到澄清事项。**")
    lines.append("")
    return lines


def _sec_unanswered(model):
    """13.3 未答复事项及影响。

    **口径与 13.1 完全一致**（同一份 ``_pending_items``、同一套文本）——
    以前这里把收尾总结的条目排除掉了，于是 13.1 说"有待确认"、
    13.3 说"没有未答复"，同一件事两种说法。
    """
    pending = _pending_items(model)
    if not pending:
        return ["**没有未答复事项。**", ""]
    rows = [[_pending_text(item),
             "这条没有答复，相关结论在报告里只能写到「待确认」"]
            for item in pending]
    lines = ["**未答复事项及影响：**", ""]
    lines.extend(_table(["事项", "影响"], rows))
    lines.append("")
    lines.append("**读法：** 与 13.1 是同一份清单 —— 那里列「有哪几条要拍板」，"
                 "这里说明「没答复会怎样」。")
    lines.append("")
    return lines


# ── 章节组装 ─────────────────────────────────────────────────────────────

# 小节来源键 → 渲染函数
_SECTION_RENDERERS = {
    "delivery_conclusion": _sec_delivery_conclusion,
    "metrics": _sec_metrics,
    "attention": _sec_attention,
    "coverage_overview": _sec_coverage_overview,
    "version": _sec_version,
    "browser_case_list": _sec_browser_case_list,
    "test_node_execution": _sec_test_node_execution,
    "acceptance_list": _sec_acceptance_list,
    "data_flow": _sec_data_flow,
    "correctness_record": _sec_correctness_record,
    "unmet": _sec_unmet,
    "scenarios_list": _sec_scenarios_list,
    "scenario_steps": _sec_scenario_steps,
    "scenario_actual": _sec_scenario_actual,
    "scenarios_notdone": _sec_scenarios_notdone,
    "trace_map": _sec_trace_map,
    "trace_coverage": _sec_trace_coverage,
    "trace_outofscope": _sec_trace_outofscope,
    "trace_chain": _sec_trace_chain,
    "added_files": _sec_added_files,
    "modified_files": _sec_modified_files,
    "copy_files": _sec_copy_files,
    "removed_files": _sec_removed_files,
    "entry_points": _sec_entry_points,
    "rules_overview": _sec_rules_overview,
    "dimension_coverage": _sec_dimension_coverage,
    "issue_list": _sec_issue_list,
    "naming_consistency": _sec_naming_consistency,
    "config_consistency": _sec_config_consistency,
    "coverage_check": _sec_coverage_check,
    "boundary_conditions": _sec_boundary_conditions,
    "error_paths": _sec_error_paths,
    "idempotency": _sec_idempotency,
    "dead_code": _sec_dead_code,
    "known_gaps": _sec_known_gaps,
    "shared_state": _sec_shared_state,
    "async_concurrency": _sec_async_concurrency,
    "transaction": _sec_transaction,
    "perf_boundary": _sec_perf_boundary,
    "perf_notdone": _sec_perf_notdone,
    "sensitive_data": _sec_sensitive_data,
    "code_security": _sec_code_security,
    "authz": _sec_authz,
    "dependency_inventory": _sec_dependency_inventory,
    "architecture_redline": _sec_architecture_redline,
    "risk_control": _sec_risk_control,
    "code_trace": _sec_code_trace,
    "version_mgmt": _sec_version_mgmt,
    "evidence_index": _sec_evidence_index,
    "process_record": _sec_process_record,
    "requirement_diff": _sec_requirement_diff,
    "existing_diff": _sec_existing_diff,
    "legacy_items": _sec_legacy_items,
    "next_actions": _sec_next_actions,
    "pending_user": _sec_pending_user,
    "clarifications": _sec_clarifications,
    "unanswered": _sec_unanswered,
}


def _render_section(model, number, title, state, source):
    """一个小节的正文 —— 有来源就渲染，没来源就写边界声明。"""
    if source:
        handler = _SECTION_RENDERERS.get(source)
        if handler:
            return handler(model)
    if state == "gap":
        return _gap_lines(number, model=model)
    if state == "partial":
        return _gap_lines(number, "本轮无法单列", model=model)
    return ["**%s** —— 本节本轮没有产出内容。" % title, ""]


def _is_gap_body(lines):
    """这段正文是不是「本轮未覆盖 / 无法单列」的边界声明。

    **按正文判定，不按章节的静态标记** —— 有些小节有补写通道
    （3.1–3.3 的 ``scenarios``、4.1–4.4 的 ``traceability``）：
    宿主补写了就不再是「未覆盖」，标记要跟着内容走。
    """
    for line in (lines or []):
        text = to_text(line).strip()
        if not text:
            continue
        return text in ("**本轮未覆盖。**", "**本轮无法单列。**")
    return False


_LABEL_BOLD = re.compile(r"^\*\*(?:[^\s：:]{0,6})?(?:口径|读法|说明|注释|提示)[：:]?\*\*")
_LABEL_PLAIN = re.compile(r"^(?:[^\s：:]{0,6})?(?:口径|读法|说明|注释|提示)[：:]")
# **半截的 Markdown 链接** —— 截断时可能切在 `[5.1](...)` 中间。
_PARTIAL_LINK = re.compile(r"\[[^\]]{0,40}\]\([^)]*$")


def _trim(text, limit=200):
    """截一句结论 —— **不许把话截半截**。

    截在标点处；切在 Markdown 链接中间时把残缺链接去掉。
    """
    text = to_text(text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for mark in ("。", "；", "，", "、", " "):
        pos = cut.rfind(mark)
        if pos > limit * 0.5:
            cut = cut[:pos + 1]
            break
    cut = _PARTIAL_LINK.sub("", cut).rstrip()
    return cut


def _is_guide_line(text):
    """这是**引导行**还是**结论行**？

    「**口径：** …」「读法：…」讲的是怎么读这一节，
    「检视出的重要问题（严重 / 高）：」是引出下面的清单 —— 都不是结论。
    """
    stripped = to_text(text).strip()
    if not stripped:
        return True
    if _LABEL_BOLD.match(stripped) or _LABEL_PLAIN.match(stripped):
        return True
    # 粗体包着的引导行：「**检视出的重要问题（严重 / 高）：**」
    bare = stripped.rstrip("*").strip()
    return bare.endswith("：") or bare.endswith(":")


def _section_headline(lines):
    """一个小节的**结论句** —— 篇级总览用它。

    取正文里第一句加粗的话（「**检出 5 个问题**（严重 1、高 2」），
    没有加粗句就取第一行非表格文字。**只抽不编**。

    **「口径：」「读法：」这类标签行不算结论** —— 那是讲怎么读这一节，
    不是这一节的结论；有正文行就跳过它们，实在没有才拿标签行顶上。
    """
    for line in lines or []:
        text = to_text(line).strip()
        if not text or text.startswith("|"):
            continue
        if _is_guide_line(text):
            continue
        if text.startswith("**"):
            # 「**xxx**（补充）」→ 保留到第一个右括号或结尾
            end = text.find("**", 2)
            if end > 0:
                head = text[2:end]
                rest = text[end + 2:].strip()
                if rest:
                    head = "%s %s" % (head, rest)
                return _trim(head)
            return _trim(text.strip("*"))
        return _trim(text)
    # 全是引导行（只有口径行 / 只有引出清单的那句）→ 宁可没有结论，也不拿引导行冒充。
    return ""


def _section_label(lines):
    """一个小节的**清单标题** —— 整节只有表格时用它兜底。

    「**待用户确认事项：**」这种引出清单的标题不是结论，
    但它确实说了这一节在讲什么 —— 全章都是清单型小节时，拿它当章级一句话。
    """
    for line in lines or []:
        text = to_text(line).strip()
        if not text or text.startswith("|"):
            continue
        if not text.startswith("**"):
            continue
        bare = text.strip("*").strip()
        if bare.endswith("：") or bare.endswith(":"):
            return _trim(bare.rstrip("：:").strip())
    return ""


def _chapter_headline(sections):
    """一章的**一句话结论** —— 篇级总览用它。

    **只抽不编**：取该章**第一条有结论的小节**的原句，并记住它来自哪一节，
    页面上标出来源小节号 —— 读者知道这是某一节的结论，不是整章的完整判定。
    全章都是表格型小节时退到该节的清单标题；再没有就返回空串（不凑数）。
    """
    for section in sections or []:
        text = _section_headline(section.get("lines"))
        if text:
            return {"text": text, "from": section.get("no") or ""}
    for section in sections or []:
        text = _section_label(section.get("lines"))
        if text:
            return {"text": text, "from": section.get("no") or ""}
    return {"text": "", "from": ""}


def _build_chapters(model):
    """按 ``outline`` 生成四篇十三章 —— 每章带它的小节。"""
    chapters = []
    for chapter in outline.CHAPTERS:
        sections = []
        for number, title, state, source in (chapter.get("sections") or []):
            lines = _linkify_refs(_render_section(model, number, title, state, source))
            sections.append({
                "no": number,
                "title": title,
                "state": state,
                # **条目级的「未覆盖」标记** —— 该条目本轮没有规则或采集能力时标；
                # **整章都没有能力的章**（CH 03 / CH 04）由章级能力档位说明，不重复标。
                # **按正文判定** —— 补写通道填了内容就不再标。
                "gap": bool(not chapter.get("whole") and _is_gap_body(lines)),
                "lines": lines,
                "markdown": "\n".join(lines).rstrip() + "\n",
            })
        subs = []
        for number, title, state, source in (chapter.get("subsections") or []):
            lines = _linkify_refs(_render_section(model, number, title, state, source))
            subs.append({
                "no": number,
                "title": title,
                "state": state,
                "gap": False,
                "lines": lines,
                "markdown": "\n".join(lines).rstrip() + "\n",
            })
        lines = []
        for section in sections:
            lines.extend(section["lines"])
        for sub in subs:
            lines.extend(sub["lines"])
        chapters.append({
            "no": chapter["no"],
            "part": chapter["part"],
            "title": chapter["title"],
            "lead": chapter.get("lead") or "",
            "sections": sections,
            "subsections": subs,
            # **本章一句话结论** —— 篇级总览用（只抽正文原句）。
            "headline": _chapter_headline(sections + subs),
            # **老字段保留** —— ``lines`` 仍是这一章的全部正文，兼容旧调用方。
            "lines": lines,
        })
    return chapters


def _build_outline(model):
    """篇 → 章 → 小节 的树（页面导航与 JSON 产物共用这一份）。"""
    parts = []
    for number, title, desc, lead in outline.PARTS:
        chapters = []
        for chapter in model.get("chapters") or []:
            if chapter["part"] != number:
                continue
            chapters.append({
                "no": chapter["no"],
                "title": chapter["title"],
                "lead": chapter.get("lead") or "",
                # 章级一句话结论 —— 页面篇级总览用它。
                "headline": chapter.get("headline") or {"text": "", "from": ""},
                "sections": [
                    {"no": item["no"], "title": item["title"],
                     "state": item["state"], "gap": item["gap"],
                     "lines": item["lines"], "markdown": item["markdown"]}
                    for item in chapter["sections"]
                ],
                "subsections": [
                    {"no": item["no"], "title": item["title"],
                     "state": item["state"], "gap": item["gap"],
                     "lines": item["lines"], "markdown": item["markdown"]}
                    for item in chapter["subsections"]
                ],
            })
        parts.append({
            "no": number,
            "title": title,
            "desc": desc,
            "lead": lead,
            "chapters": chapters,
        })
    return parts


# ── 关键事实（第 1 章与页面共用） ─────────────────────────────────────────────

def _facts(model):
    """关键事实（一行一个，扫一眼就知道这次交付的体量与版本）。

    **页面与 Markdown 共用这一份** —— 第 1 章「交付摘要」把它渲染成表格，
    两边不会各写一套而漂。
    """
    review = model.get("review") or {}
    git = model.get("git") or {}
    recorded = git.get("recorded") or {}
    current = git.get("current") or {}
    scale = model.get("changeScale") or {}
    changed = model.get("changedFiles") or []
    file_list = model.get("fileList") or []
    files_in_scope = model.get("filesInScope") or []

    facts = []
    if scale:
        facts.append(["变更规模",
                      "%s 个文件，+%s / -%s 行"
                      % (scale.get("files") or len(changed),
                         scale.get("added") or 0, scale.get("deleted") or 0)])
    else:
        facts.append(["变更规模", "改动落在 %d 个文件" % len(changed)])
    scope_count = len(file_list) or len(files_in_scope)
    facts.append(["涉及文件", "%d 个" % scope_count])
    # 检出数与第 5 章「静态规则检查 → 检出 N 个问题」是同一个事实 ——
    # 两处口径一致，都要标红（落盘的 Markdown 出库时会剥掉标记）。
    total_found = review.get("totalFindings") or 0
    found_text = "检出 %d 个问题" % total_found
    if total_found:
        found_text = _red(found_text)
    facts.append(["静态检视", "规则 %d 条，%s"
                  % (review.get("rulesTotal") or 0, found_text)])
    head = to_text(recorded.get("shortHead") or current.get("shortHead") or "")
    branch = to_text(recorded.get("branch") or current.get("branch") or "")
    if head:
        facts.append(["代码版本", "%s%s" % (head, ("（%s）" % branch) if branch else "")])
    else:
        facts.append(["代码版本", NOT_PROVIDED])
    facts.append(["流程记录", "%d 个阶段有记录" % len(model.get("sections") or [])])
    return facts


def _important_findings(model):
    """重要问题 —— 严重（critical）+ 高（high）。

    **架构红线维度的问题一律算重要** —— 它是"违反即不得合入"，
    哪怕规则把它标成"中"，也不能从这一档里漏掉。
    """
    items = []
    for finding in model.get("findings") or []:
        severity = to_text(finding.get("severity") or "").lower()
        if severity in IMPORTANT_SEVERITIES:
            items.append(finding)
            continue
        dimension_id = normalize_dimension(finding.get("dimension"))
        if is_blocking(dimension_id):
            items.append(finding)
    return items


def _jump_link(text, key):
    """正文里的跳转链接 —— 点一下跳到页面上的落点。

    页面认 ``[文字](jump:key)`` 这种写法，``key`` 有三种：

    - ``sec:<小节号>`` —— 跳到那一节（``sec:6.3`` → ``#sec-6-3``）；
    - ``issue:<序号>`` —— 跳到问题清单里的那一条（``issue:2`` → ``#issue-2``）；
    - ``title:<问题标题>`` —— 老写法（没有序号时用），页面压成纯文字。

    **落盘的 Markdown 不带链接** —— ``render_chapters_markdown(strip_jumps=True)``
    会把它们还原成纯文字（那边没有页面可跳，写成链接是坏链）。
    """
    return "[%s](jump:%s)" % (to_text(text), to_text(key))


# ── 交叉引用跳转 ─────────────────────────────────────────────────────────
#
# **「见 X.Y」在正文里出现几十处** —— 逐处手写链接会漏，也难维护。
# 这里在正文成型后统一扫一遍：凡是「见 + 小节号」的地方，都变成可点的链接。

# 小节号（可带子项）—— 2.1、1.2.3 这种。
_REF_NO = r"\d+\.\d+(?:\.\d+)?"

# 「见」后面跟的一串小节号 —— 允许用 – - 、 ， 与 和 连接。
_REF_RUN = re.compile(r"(见\s*)((?:%s)(?:\s*(?:[-–—]|[、,，]|与|和)\s*%s)*)"
                      % (_REF_NO, _REF_NO))

# **页面里已有的链接** —— 改写前先遮起来，免得被二次处理。
_MD_LINK = re.compile(r"\[[^\]]*\]\([^)]*\)")


def _section_nos():
    """报告里真实存在的小节号 —— 只有这些才配得上链接。"""
    nos = set()
    for item in outline.all_sections():
        nos.add(item[1])
    for item in outline.all_subsections():
        nos.add(item[1])
    return nos


def linkify_refs_text(text):
    """一行正文里的「见 X.Y」 → 跳转链接。"""
    text = to_text(text)
    if "见" not in text:
        return text
    valid = _section_nos()
    stored = []

    def _stash(match):
        stored.append(match.group(0))
        return "\x00%d\x00" % (len(stored) - 1)

    text = _MD_LINK.sub(_stash, text)

    def _link_run(match):
        head, run = match.group(1), match.group(2)

        def _one(item):
            no = item.group(0)
            if no not in valid:
                return no
            return "[%s](jump:sec:%s)" % (no, no)

        return head + re.sub(_REF_NO, _one, run)

    text = _REF_RUN.sub(_link_run, text)

    for index, raw in enumerate(stored):
        text = text.replace("\x00%d\x00" % index, raw)
    return text


def _linkify_refs(lines):
    """一批正文行 —— 把「见 X.Y」变成可点的链接。"""
    return [linkify_refs_text(line) for line in (lines or [])]


def _finding_index(model, finding):
    """这条问题在问题清单里的序号（与页面 ``#issue-N`` 的 N 一致）。"""
    for index, item in enumerate(model.get("findings") or []):
        if item is finding:
            return index
    return None


def _issue_link(model, finding, text=None):
    """问题标题 → 跳到问题清单（6.3）里那一条。"""
    label = to_text(text if text is not None else (finding.get("title") or ""))
    index = _finding_index(model, finding)
    if index is None:
        # **找不到序号就不给链接** —— 宁可是纯文字，也不要一个跳不过去的锚点。
        return label
    return _jump_link(label, "issue:%d" % index)



def _stage_body_lines(section):
    """某一节总结的正文 —— 标题降一级后原样输出。

    **正文要露出来**：以前节点总结的 markdown 只被用来抽"遗留 / 待确认"，
    正文本身没人看得到（模型白写）。这里把每一节的正文按阶段摆出来。

    标题降一级（``## 结论`` → ``### 结论``）是为了不跟章节标题打架。
    """
    label = to_text(section.get("label") or section.get("key") or "")
    markdown = to_text(section.get("markdown") or "")
    lines = []
    if label:
        lines.append("**%s**" % label)
        lines.append("")
    for raw in markdown.split("\n"):
        line = raw.rstrip()
        if line.startswith("#"):
            line = "#" + line
        lines.append(line)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines:
        lines.append("")
    artifacts = [to_text(item) for item in (section.get("artifacts") or []) if to_text(item)]
    if artifacts:
        lines.append("产物：%s" % "、".join(artifacts))
        lines.append("")
    stored_at = to_text(section.get("storedAt") or "")
    head = to_text(section.get("gitHead") or "")
    if stored_at or head:
        parts = []
        if stored_at:
            parts.append("入库于 %s" % stored_at)
        if head:
            parts.append("对应代码版本 %s" % head)
        lines.append("（%s）" % "；".join(parts))
        lines.append("")
    return lines


def _todo_items(model):
    """待办条目 —— **去掉与检视问题重复的**。

    检视问题已经单列成风险行了；再把同样的条目当"待确认"列一遍，
    同一条问题会在表里出现两次。

    **含收尾总结的三类条目** —— 它们带出处标记，看得出是哪一块来的。
    """
    finding_titles = set()
    for finding in model.get("findings") or []:
        title = to_text(finding.get("title") or "")
        if title:
            finding_titles.add(title)
    items = []
    for raw in model.get("todo") or []:
        text = to_text(raw).strip()
        if not text:
            continue
        # 去掉行尾的 "(文件:行)" 定位后再比对 —— 同一个问题两种写法
        bare = re.sub(r"（[^（）]*:[0-9]+）\s*$", "", text).strip()
        if text in finding_titles or bare in finding_titles:
            continue
        if text not in items:
            items.append(text)
    return items


def _pending_items(model):
    """待确认事项 —— **13.1 与 13.3 的唯一口径**。

    **收尾总结的「风险与遗留」「下一步」不算待确认** ——
    它们分别落在 12.3 与 12.4。留在 13.1 会让口径串了：
    13.1 说"有待确认"、13.3 却说"没有未答复"，同一件事两种说法。
    """
    items = []
    for text in _todo_items(model):
        if text.startswith(DELIVERY_LEGACY_PREFIX) \
                or text.startswith(DELIVERY_NEXT_PREFIX):
            continue
        items.append(text)
    return items


def pending_items(model):
    """待确认事项（公开口）—— 页面视图层用同一份口径，别另抄一遍去重规则。"""
    return _pending_items(model)


def _risk_rows(model):
    """风险清单的行（优先级 / 维度 / 关注事项 / 建议检查动作 / 审查入口）。"""
    rows = []
    for finding in model.get("findings") or []:
        priority = PRIORITY_BY_SEVERITY.get(finding.get("severity"), "提示")
        action = finding.get("suggestion") or "按规则建议修正后复跑检视"
        entry = join_location(finding.get("path"), finding.get("line"))
        # 红线维度的优先级直接抬到"重点" —— 它是"违反即不得合入"，
        # 不能和"可以排期的风格问题"摆在同一档里让人自己分辨。
        dimension_id = normalize_dimension(finding.get("dimension"))
        if is_blocking(dimension_id) and priority != "重点":
            priority = "重点"
        rows.append([priority,
                     to_text(finding.get("dimensionName") or dimension_name(dimension_id)),
                     finding.get("title") or "", action, entry or "—"])
    for item in _todo_items(model):
        # 收尾总结的条目 —— 标清出处与该做什么（它们直通，不走关键词筛选）
        if item.startswith(DELIVERY_ITEM_PREFIX):
            rows.append([DELIVERY_PRIORITY, "—", item, "收尾总结里说的 · 处理后再推进", "—"])
            continue
        if item.startswith(DELIVERY_LEGACY_PREFIX):
            rows.append([DELIVERY_PRIORITY, "—", item, "收尾总结写明的遗留 · 补齐后再收尾", "—"])
            continue
        if item.startswith(DELIVERY_NEXT_PREFIX):
            rows.append([DELIVERY_PRIORITY, "—", item, "收尾总结说的下一步 · 先做这件事", "—"])
            continue
        rows.append(["待确认", "—", item, "需业务或产品确认后再推进", "—"])
    return rows


def _chain_entry_lines(model):
    """调用链上的受影响入口（改动文件之外的入口）。

    **边界不在这里重复说** —— 5.6 删除后，边界统一由 5.5 末尾的
    「边界：」段落承担（同一件事说两遍比少说一句更糟）。
    """
    result = model.get("callGraph") or {}
    entries = result.get("entries") or []
    stats = result.get("stats") or {}
    lines = []
    if not entries:
        reason = ""
        if stats.get("truncated"):
            reason = stats.get("reason") or ""
        lines.append("未找到「改动文件之外」的受影响入口。")
        lines.append("")
        if reason:
            lines.append("注意：%s —— 本次调用链分析没有覆盖全仓库。" % reason)
            lines.append("")
        return lines
    rows = []
    for entry in entries:
        location = entry.get("path") or ""
        if entry.get("line"):
            location = "%s:%s" % (location, entry["line"])
        rows.append([
            entry.get("kindLabel") or "",
            entry.get("method") or "",
            " → ".join(entry.get("chain") or []),
            entry.get("confidence") or "",
            location or "—",
        ])
    lines.extend(_table(["入口类型", "入口方法", "调用链（入口 → 改动处）", "确定度", "位置"], rows))
    lines.append("")
    lines.append("**确定度：** 方法名唯一 → **确定**；多处同名 → **可能相关**。")
    return lines


def _entry_point_lines(model):
    """受影响的入口方法清单（Java 服务）。"""
    entries = model.get("entryPoints") or []
    lines = []
    if not entries:
        files = model.get("fileList") or model.get("filesInScope") or []
        java_files = [to_text(item.get("path") if isinstance(item, dict) else item)
                      for item in files]
        java_files = [path for path in java_files if path.lower().endswith(".java")]
        if not java_files:
            lines.append("本次改动没有 Java 文件 —— 无入口方法可列。")
            return lines
        lines.append("未在改动文件里识别到入口方法（注解式入口：HTTP 端点、MQ 消费、"
                     "定时任务、RPC 服务）。")
        lines.append("")
        lines.append("自定义调度框架、反射注册、配置式路由等写法认不出来；"
                     "间接影响见下面②。")
        return lines
    rows = []
    for entry in entries:
        location = entry.get("path") or ""
        if entry.get("line"):
            location = "%s:%s" % (location, entry["line"])
        method = entry.get("method") or ""
        if entry.get("classLevel"):
            method = "%s（类级基路径）" % method
        rows.append([
            entry.get("kindLabel") or "",
            method,
            entry.get("annotationText") or entry.get("annotation") or "—",
            location or "—",
        ])
    lines.extend(_table(["入口类型", "入口方法", "入口定义", "位置"], rows))
    lines.append("")
    lines.append("**覆盖边界：** 这里只列改动文件里声明的入口方法。")
    return lines


def evidence_index_rows(model):
    """证据索引的行 —— 页面与正文共用这一份（公开口）。"""
    return _evidence_rows(model)


def _evidence_rows(model):
    """证据索引：**流程与检视侧的文件** → 内容 → 有没有。

    **需求与设计侧的输入文档也在这张表里** —— 1.1 已整节删除，
    同一份文件清单不在报告里出现两遍。
    """
    feature_dir = model.get("featureDir") or ""
    rows = []
    known = [(path, desc, None) for path, desc in _INPUT_DOCUMENTS] + [
        ("flow.json", "各节点总结的本地流程记录", None),
        ("review/review.json", "本次检视的原始结果", None),
        ("review/summary.json", "检视总结", None),
        ("review/delivery.json", "宿主补写的证据（验收、场景、追溯、评审、测试）", None),
        ("review/test-targets.json", "本次测试的前/后端项目路径（技能交互时问用户）", None),
        ("review/test-scope.json", "按代码改动算出的测试范围（模块、对应测试、没测到的改动）", None),
        ("review/independent-review-package.json", "独立语义审查包", None),
        ("review/evidence/auto-run.json", "自动编译/测试执行记录", None),
        ("review/evidence/integration.json", "真实环境联调冒烟", None),
        ("review/evidence/performance-baseline.json", "轻量性能基线", None),
        ("review/evidence/security-scan.json", "依赖/密钥安全扫描", None),
        ("review/evidence/traceability-candidates.json", "需求→代码候选追溯", None),
        ("review/evidence/boundary-test-plan.json", "边界/属性测试计划", None),
        ("review/evidence/copy-files.json", "复制文件候选", None),
        ("review/evidence/release-record.json", "本地版本与发布记录", None),
        ("review/evidence/observability-check.json", "可观测性静态检查", None),
        ("review/evidence/next-actions.json", "结构化后续动作", None),
        # **测试与构建侧的常见产物** —— 报告正文会引用它们（"证据：build.log"），
        # 读者却点不开 —— 收进索引，文件不在就照实标「缺失」。
        ("UNIT_TEST_REPORT.md", "单元测试报告", None),
        ("E2E_REPORT.md", "端到端测试报告", None),
        ("build.log", "构建日志", None),
        ("coverage-report.md", "覆盖率报告", None),
        ("VERIFY_REPORT.md", "验证结论", None),
        ("REQUIREMENTS_EVAL.md", "需求实现评估", None),
        ("hooks.ndjson", "看板状态推进流水", None),
        ("CODE_REVIEW.md", "交付总览", "本次生成"),
        (DELIVERY_MARKDOWN_NAME, "AI 代码交付报告", "本次生成"),
        (DELIVERY_JSON_NAME, "交付报告的机器可读版本", "本次生成"),
    ]
    hidden = set(model.get("hiddenEvidence") or [])
    hidden_paths = {
        "integration": "review/evidence/integration.json",
        "independentReview": "review/independent-review-package.json",
        "performance": "review/evidence/performance-baseline.json",
        "security": "review/evidence/security-scan.json",
        "compile": "review/evidence/auto-run.json",
        "coverage": "review/evidence/coverage.json",
    }
    for path, desc, fixed_state in known:
        if any(key in hidden and candidate == path
               for key, candidate in hidden_paths.items()):
            continue
        if fixed_state:
            state = fixed_state
        elif not feature_dir:
            state = NOT_PROVIDED
        elif "*" in path:
            state = "存在" if os.path.isdir(os.path.join(feature_dir, "specs")) else "缺失"
        elif os.path.exists(os.path.join(feature_dir, path)):
            state = "存在"
        else:
            state = "缺失"
        rows.append([_shot_markdown(model, path), desc, state])
    seen = set(row[0] for row in rows)
    for artifact in model.get("artifacts") or []:
        text = to_text(artifact)
        if not text:
            continue
        name = os.path.basename(text.replace("\\", "/"))
        if name in seen:
            continue
        seen.add(name)
        rows.append([_shot_markdown(model, name), "节点总结登记的产物", "登记于总结"])
    # **白名单的补漏** —— 正文里引用过、磁盘上真的存在、但白名单没列的
    # 产物文件也收进来。**只收「被引用过且真实存在」的** ——
    # 目录里躺着但报告没引用的文件不算证据，收进来只会把索引变噪。
    for name in _referenced_artifacts(model, feature_dir):
        if name in seen:
            continue
        seen.add(name)
        rows.append([_shot_markdown(model, name), "正文引用的产物文件", "存在"])
    return rows


def _referenced_artifacts(model, feature_dir):
    """正文里引用过、且在 feature 目录里真实存在的产物文件名。

    **只认「被引用过 + 文件真的在」** —— 两个条件缺一不可：
    目录里有的文件不代表是证据，没被引用的文件收进来只会把索引变噪。

    **引用的来源** —— 补写通道（``review/delivery.json``）的证据字段、
    检视的叙述（``narrative``）、以及各小节正文。
    """
    if not feature_dir:
        return []
    parts = []
    # **补写通道的证据字段** —— 「证据：xxx.md」就写在这儿。
    override = model.get("override") or {}
    if isinstance(override, dict):
        for value in override.values():
            if isinstance(value, dict):
                parts.append(to_text(value.get("evidence") or ""))
            elif isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, dict):
                        parts.append(to_text(item.get("evidence") or ""))
            else:
                parts.append(to_text(value))
    for line in model.get("narrative") or []:
        parts.append(to_text(line))
    parts.append(_all_section_text(model))

    names = []
    for match in _EVIDENCE_FILE_RE.finditer("\n".join(parts)):
        token = match.group(0).strip().strip(u"\"'（）()[]")
        if not token or token in names:
            continue
        # **只收 feature 目录根上的文件** —— 目录树里的深层路径由
        # 白名单（``review/evidence/...``）负责，不重复收。
        if "/" in token.replace("\\", "/"):
            continue
        if not os.path.isfile(os.path.join(feature_dir, token)):
            continue
        names.append(token)
    return names


def _all_section_text(model):
    """所有小节的正文文本 —— 用来找「正文引用了哪些文件」。"""
    parts = []
    for chapter in model.get("outline") or []:
        if not isinstance(chapter, dict):
            continue
        for section in (chapter.get("sections") or []) + (chapter.get("subsections") or []):
            if not isinstance(section, dict):
                continue
            for line in (section.get("lines") or []):
                parts.append(to_text(line))
    return "\n".join(parts)


# ── Markdown 渲染 ────────────────────────────────────────────────────────


def render_chapters_markdown(model, title=None, strip_jumps=False):
    """渲染整份报告正文（页面正文用）—— **篇 → 章 → 小节** 三级。

    ``strip_jumps=True`` 时把跳转链接 ``[文字](jump:key)`` 还原成纯文字 ——
    落盘的 Markdown（``CODE_REVIEW.md`` / ``AI_DELIVERY_REPORT.md``）里
    没有页面可以跳，写成链接反而是坏链。

    **层级**（与 ``docs/AI代码交付可信报告-章节清单.md`` 一致）：

    - ``## PART 00 AI代码可信检测报告``
    - ``### CH 00 交付速览``
    - ``#### 0.1 项目信息``
    """
    lines = []
    parts = model.get("outline") or []
    for part in parts:
        lines.append("## %s %s" % (part.get("no") or "", part.get("title") or ""))
        lines.append("")
        if part.get("desc"):
            lines.append("> %s" % part["desc"])
            lines.append("")
        if part.get("lead"):
            lines.append("> **%s**" % part["lead"])
            lines.append("")
        for chapter in part.get("chapters") or []:
            # **章标题不带徽章** —— 「自动产出 / 需新增能力」是开发口径的分类，
            # 读者要的是这章写了什么；覆盖不到的地方由「本轮未覆盖」标记说。
            lines.append("### %s %s"
                         % (chapter.get("no") or "", chapter.get("title") or ""))
            lines.append("")
            if chapter.get("lead"):
                lines.append("> %s" % chapter["lead"])
                lines.append("")
            for section in chapter.get("sections") or []:
                lines.append("#### %s %s%s"
                             % (section.get("no") or "", section.get("title") or "",
                                " 〔本轮未覆盖〕" if section.get("gap") else ""))
                lines.append("")
                lines.extend(section.get("lines") or [])
                lines.append("")
            for section in chapter.get("subsections") or []:
                lines.append("#### %s %s" % (section.get("no") or "",
                                             section.get("title") or ""))
                lines.append("")
                lines.extend(section.get("lines") or [])
                lines.append("")
    text = "\n".join(lines).rstrip() + "\n"
    if strip_jumps:
        text = _strip_jumps(text)
    return text


def _meta_rows_overview(model):
    """交付总览的表头（与交付报告格式一致）。"""
    git = model.get("git") or {}
    recorded = git.get("recorded") or {}
    current = git.get("current") or {}
    head = to_text(recorded.get("shortHead") or current.get("shortHead") or "")
    branch = to_text(recorded.get("branch") or current.get("branch") or "")
    rows = [
        ["Feature", model.get("featureId") or "—"],
        ["变更基线", NOT_PROVIDED + "（本次基于工作区未提交改动，没有基线提交可比）"],
        ["本次代码版本", ("%s（%s）" % (head, branch)) if head else NOT_PROVIDED],
        ["证据对应版本", head or NOT_PROVIDED],
        ["Verify结论", NOT_PROVIDED],
        ["人工审查状态", "待审查"],
        ["验证环境", NOT_PROVIDED],
    ]
    override = model.get("override") or {}
    verification = _override_section(override, "verification")
    if verification:
        rows[4] = ["Verify结论", _status_of(verification)]
    environment = _override_section(override, "environment")
    if isinstance(environment, dict) and environment.get("text"):
        rows[6] = ["验证环境", to_text(environment["text"])]
    elif isinstance(environment, STRING_TYPES):
        rows[6] = ["验证环境", environment]
    return rows


def _meta_rows_delivery(model):
    """按交付报告的表头（与说明文件一致）。"""
    git = model.get("git") or {}
    recorded = git.get("recorded") or {}
    current = git.get("current") or {}
    head = to_text(recorded.get("shortHead") or current.get("shortHead") or "")
    branch = to_text(recorded.get("branch") or current.get("branch") or "")
    rows = [
        ["Feature", model.get("featureId") or "—"],
        ["变更基线", NOT_PROVIDED + "（本次基于工作区未提交改动，没有基线提交可比）"],
        ["本次代码版本", ("%s（%s）" % (head, branch)) if head else NOT_PROVIDED],
        ["证据对应版本", head or NOT_PROVIDED],
        ["Verify结论", NOT_PROVIDED],
        ["人工审查状态", "待审查"],
        ["验证环境", NOT_PROVIDED],
    ]
    override = model.get("override") or {}
    verification = _override_section(override, "verification")
    if verification:
        rows[4] = ["Verify结论", _status_of(verification)]
    environment = _override_section(override, "environment")
    if isinstance(environment, dict) and environment.get("text"):
        rows[6] = ["验证环境", to_text(environment["text"])]
    elif isinstance(environment, STRING_TYPES):
        rows[6] = ["验证环境", environment]
    return rows


def render_overview_markdown(model):
    """交付总览（``CODE_REVIEW.md``）—— 与交付报告同一套章节。

    **没有附录** —— 问题明细归 6.3、覆盖说明归 6.1 / 6.2，
    同一件事在报告里只出现一次。
    """
    lines = []
    lines.append("# 交付总览")
    lines.append("")
    lines.append("**功能：%s**" % (_feature_title(model)))
    lines.append("")
    lines.extend(_table(["项目", "内容"], _meta_rows_overview(model)))
    lines.append("")
    lines.append(render_chapters_markdown(model, strip_jumps=True).rstrip())
    # 落盘的 Markdown 是纯文本 —— 红色标记在这里剥掉（页面那份保留）。
    return _strip_red("\n".join(lines).rstrip()) + "\n"


def render_delivery_markdown(model):
    """AI 代码交付报告（``AI_DELIVERY_REPORT.md``）。

    **四篇十四章** —— 结构见 ``docs/AI代码交付可信报告-章节清单.md``，
    定义在 ``outline.py``（唯一真源）。
    """
    lines = []
    lines.append("# AI代码交付报告")
    lines.append("")
    lines.append("**功能：%s**" % (_feature_title(model)))
    lines.append("")
    lines.extend(_table(["项目", "内容"], _meta_rows_delivery(model)))
    lines.append("")
    lines.append("> 本报告只汇总需求、代码差异与检视结果，"
                 "**不改变验收结论，也不代表人工批准合入**。")
    lines.append("")
    lines.append("> **读法：** 标「本轮未覆盖」的地方是**没有规则或采集通道**，"
                 "不等于没有问题；标「未提供」的地方是**证据没拿到**，不代表没做。")
    lines.append("")
    lines.append(render_chapters_markdown(model, strip_jumps=True).rstrip())
    # 落盘的 Markdown 是纯文本 —— 红色标记在这里剥掉（页面那份保留）。
    return _strip_red("\n".join(lines).rstrip()) + "\n"


def _feature_title(model):
    """功能名：取编码节点的结论（那是最终落到代码里的东西）。

    没有编码节点就退到需求节点，再退到 featureId。
    """
    for key in ("dev.code", "biz.prd"):
        for section in model.get("sections") or []:
            if to_text(section.get("key")) == key:
                headline = to_text(section.get("headline") or "")
                if headline:
                    return headline
    for section in model.get("sections") or []:
        headline = to_text(section.get("headline") or "")
        if headline:
            return headline
    return model.get("featureId") or "—"


# ── 机器可读版本 ─────────────────────────────────────────────────────────


def model_to_json(model):
    """交付报告的 JSON 版本（给项目视图展示与校验）。

    **向后兼容**：``chapters`` 仍是**平铺的章列表**（老调用方照旧能读），
    每章多了 ``part`` / ``lead`` / ``sections``；
    新增顶层 ``parts`` 给出「篇 → 章 → 小节」的树。

    **不再输出「自动产出 / 需新增能力」这两档** —— 那是开发口径的分类，
    不是报告事实；覆盖不到的地方由小节的 ``gap`` 标记说。
    """
    chapters = []
    for chapter in model.get("chapters") or []:
        chapters.append({
            "no": chapter["no"],
            "title": chapter["title"],
            # JSON 是给机器读的 —— 红色标记（页面的事）在这里剥掉；
            # 跳转链接也剥掉（那边没有页面可跳）。
            "markdown": _strip_jumps(_strip_red("\n".join(chapter["lines"]).rstrip())) + "\n",
            "part": chapter.get("part") or "",
            "lead": chapter.get("lead") or "",
            "sections": [
                {
                    "no": item["no"],
                    "title": item["title"],
                    "state": item.get("state") or "",
                    "gap": bool(item.get("gap")),
                    "markdown": _strip_jumps(_strip_red("\n".join(item["lines"]).rstrip())) + "\n",
                }
                for item in (chapter.get("sections") or [])
            ],
            "subsections": [
                {
                    "no": item["no"],
                    "title": item["title"],
                    "state": item.get("state") or "",
                    "gap": bool(item.get("gap")),
                    "markdown": _strip_jumps(_strip_red("\n".join(item["lines"]).rstrip())) + "\n",
                }
                for item in (chapter.get("subsections") or [])
            ],
        })
    parts = []
    for part in model.get("outline") or []:
        parts.append({
            "no": part.get("no") or "",
            "title": part.get("title") or "",
            "desc": part.get("desc") or "",
            "lead": part.get("lead") or "",
            "chapters": [item["no"] for item in (part.get("chapters") or [])],
        })
    return {
        "version": model.get("version") or MODEL_VERSION,
        "generatedAt": model.get("generatedAt") or "",
        # **这份数据是不是上一次构建的** —— 复用缓存时为 True。
        # 读者要能分清「本轮实时算的」与「沿用上次的」（口径见
        # ``board_core/review/report.py::_delivery_model``）。
        "reusedFromCache": bool(model.get("reusedFromCache")),
        "sourceFingerprint": model.get("sourceFingerprint") or "",
        "featureId": model.get("featureId") or "",
        "repoRoot": model.get("repoRoot") or "",
        "context": model.get("context") or {},
        "metrics": model.get("metrics") or [],
        # **篇 → 章 → 小节 的树** —— 新结构的主入口。
        "parts": parts,
        "chapters": chapters,
        "acceptance": model.get("criteria") or [],
        "findings": model.get("findings") or [],
        "review": model.get("review") or {},
        "git": model.get("git") or {},
        # 各节点总结（含正文与要点）—— 机器要能自己读到，别只看页面
        "sections": model.get("sections") or [],
        # **收尾总结的结构化内容** —— 结论 / 遗留 / 待确认 / 下一步，
        # 下游不用再从 Markdown 里猜"还差什么、先做什么"。
        "delivery": delivery_structure(model),
        # 总结缺口 —— 机器也得知道这次少了哪几节
        "summaryGaps": model.get("summaryGaps") or [],
        # 核心产物解析失败 —— 机器也得知道报告为什么缺内容
        "inputErrors": model.get("inputErrors") or [],
        # **人工补写的证据原样带上** —— 签署位这类内容不进正文了，
        # 但填过的内容不能丢（项目视图/后续统计用得上）。
        "override": model.get("override") or {},
    }


# ── 落盘 ──────────────────────────────────────────────────────────────────


def write_delivery_artifacts(feature_dir, model):
    """写 ``AI_DELIVERY_REPORT.md`` 与 ``AI_DELIVERY_REPORT.json``。"""
    markdown_path = os.path.join(feature_dir, DELIVERY_MARKDOWN_NAME)
    json_path = os.path.join(feature_dir, DELIVERY_JSON_NAME)
    write_text(markdown_path, render_delivery_markdown(model))
    write_text(json_path, json.dumps(model_to_json(model), ensure_ascii=False,
                                     indent=2, sort_keys=True))
    return {"markdown": markdown_path, "json": json_path}
