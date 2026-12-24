# -*- coding: utf-8 -*-
"""插件侧的代码检视结果模型。

框架那边（``crv``）有一套自己的结果结构，插件这边**不共用同一份类型** ——
插件要能独立跑（机器上没装 ``crv`` 也能出报告），所以自己定义一份，
但**字段名刻意与框架对齐**（``severity`` / ``checkId`` / ``path`` / ``line`` …），
这样同一份结果既能写进产物目录给人看，也能在需要时喂给框架。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os

from .dimensions import (
    DEFAULT_DIMENSION,
    DIMENSION_ORDER,
    normalize_dimension,
)

STRING_TYPES = (str,)

# 严重程度排序（从重到轻）
SEVERITY_ORDER = ["critical", "high", "medium", "low", "info"]

# ── 收尾节（交付总结） ────────────────────────────────────────────────
#
# 放在这里而不是某个模块里 —— ``run`` / ``delivery`` / ``overview`` 都要用，
# 而它们彼此有导入关系（run → delivery），常量放 ``model`` 才不会绕成环。
#
# **它不是看板节点**：看板流程（nodes / checkpoints / transitions）一行都没动，
# 它是编码完成之后的收尾产物（详见 ``board_core/summary.py``）。

DELIVERY_SECTION_ID = "dev.delivery"

# 收尾总结的条目在清单里的**出处标记** —— 让读者知道这句话是收尾时说的。
# 不用方括号（会被 ``user_facing.strip_internal_refs`` 剥掉）。
DELIVERY_ITEM_PREFIX = "交付总结："

# 收尾总结**另外两块**的出处标记 —— 让报告能按块分流：
# 「风险与遗留」→ 12.3 遗留项；「下一步」→ 12.4 后续动作。
#
# **为什么要分开标**：以前三类条目共用一个标记，报告分不出
# 「这条是遗留」还是「这条是下一步」—— 「下一步」于是被塞进
# 13.1「待用户确认事项」（实测踩过），口径直接串了。
DELIVERY_LEGACY_PREFIX = "交付总结·遗留："
DELIVERY_NEXT_PREFIX = "交付总结·下一步："

# 收尾总结条目在风险清单里的**优先级档位** —— 与 ``DELIVERY_ITEM_PREFIX`` 配套。
# 页面「阻断及风险关注问题」与 Markdown 第 6 章用的是同一个档位名，两边才对得上。
DELIVERY_PRIORITY = "收尾结论"

SEVERITY_LABEL = {
    "critical": "严重",
    "high": "高",
    "medium": "中",
    "low": "低",
    "info": "提示",
}

# 总体结论的判定（内部是英文标识，展示给用户时用中文）
VERDICT_LABEL = {
    "pass": "通过",
    "issues_found": "检出问题",
    "blocking": "有严重问题待处理",
    "unknown": "未真正检视",
}

# 问题类别（与框架的 outputSchema 对齐）
CATEGORIES = [
    "bug",
    "security",
    "performance",
    "maintainability",
    "test",
    "style",
    "documentation",
    "other",
]


def to_text(value):
    """把任何值转成文本（str / bytes 都能收）。"""
    if value is None:
        return ""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, STRING_TYPES):
        return value
    return str(value)


def head_of(state):
    """git 状态里的提交哈希 —— 长短都认（``head`` 优先，退到 ``shortHead``）。"""
    state = state if isinstance(state, dict) else {}
    return to_text(state.get("head") or state.get("shortHead") or "").strip()


def same_commit(left, right):
    """两个哈希是不是同一个提交 —— **按前缀匹配**。

    宿主可能只记短哈希（``dace704``），而 ``gitState`` 里存的是长哈希
    （``dace704aaaa``）—— 直接比会误判成两个版本。

    **三处口径统一走这里**（页面 0.1、0.5 / 11.2、截图版本）：各比各的
    时候，同一页会给出相反结论。
    """
    first = to_text(left or "").strip().lower()
    second = to_text(right or "").strip().lower()
    if not first or not second:
        return False
    if first == second:
        return True
    shorter, longer = (first, second) if len(first) <= len(second) else (second, first)
    return longer.startswith(shorter) and len(shorter) >= 7


def join_location(path, line):
    """``路径:行号`` —— **行号只拼一次**。

    有些规则给的 ``path`` 里已经带了 ``:57``（演示数据与外部规则会这样），
    再拼一遍就成了 ``PersonController.java:57:57``。

    盘符不算行号（``C:/repo/Foo.java`` 里的 ``:`` 在最后一段之前）。
    """
    location = to_text(path or "")
    if not location or not line:
        return location
    tail = location.rsplit("/", 1)[-1]
    if ":" in tail:
        # 路径里已经带行号了 —— 别再拼一遍
        return location
    return "%s:%s" % (location, line)


def read_json(path):
    """读 JSON 文件；读不了或不是 JSON 返回 None（不抛错 —— 报告页不该因为一个坏文件就整个失败）。"""
    try:
        if not os.path.isfile(path):
            return None
        with io.open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def write_text(path, text):
    """写文本（UTF-8，不带 BOM）。

    **原子写** —— 写一半崩了不会在目标位置留下半个文件。
    报告页是给人看的，半截 HTML 比旧页面更糟；原子替换保证目标位置
    要么是旧内容、要么是完整的新内容（见 ``safewrite``）。
    """
    from . import safewrite

    safewrite.atomic_write_text(path, to_text(text))
    return path


def normalize_severity(value):
    """把严重程度归一到已知取值（未知的一律当 info）。"""
    text = to_text(value).strip().lower()
    return text if text in SEVERITY_ORDER else "info"


def make_finding(**kwargs):
    """造一条问题（字段与框架的 finding 对齐）。

    ``dimension`` 是本插件自己加的分类轴（见 ``dimensions.py``）：
    框架那边按 bug/security/style 分，本插件按**检视方向**分 ——
    代码风格 / 架构复杂度 / 云应用架构转型 / 架构红线。
    """
    severity = normalize_severity(kwargs.get("severity"))
    finding = {
        "severity": severity,
        "category": to_text(kwargs.get("category") or "other"),
        "dimension": normalize_dimension(kwargs.get("dimension")),
        "title": to_text(kwargs.get("title") or ""),
    }
    for key in ("detail", "path", "evidence", "suggestion", "checkId"):
        value = to_text(kwargs.get(key))
        if value:
            finding[key] = value
    for key in ("line", "endLine"):
        value = kwargs.get(key)
        if isinstance(value, int) and value > 0:
            finding[key] = value
    tags = kwargs.get("tags")
    if isinstance(tags, list) and tags:
        finding["tags"] = [to_text(tag) for tag in tags]
    return finding


def make_check(check_id, name, description="", findings=0, dimension=None):
    """造一条检查项（与框架的 checks[] 对齐）。

    ``dimension`` 与 finding 同义 —— 规则包声明这条检查项属于哪个维度。
    """
    return {
        "id": to_text(check_id),
        "name": to_text(name),
        "description": to_text(description),
        "findings": int(findings or 0),
        "dimension": normalize_dimension(dimension or DEFAULT_DIMENSION),
    }


def make_rule_result(rule_id, rule_name, checks=None, findings=None, status=None,
                     message="", duration_ms=0, files_scanned=0, dimension=None):
    """造一条规则的执行结果。

    ``dimension`` 是这条规则**整体**归属的维度（规则包声明）。
    单条问题的维度可能落在别的维度上（比如一条风格规则里混着架构复杂度的检查项）——
    那种情况下以 finding 自己的 ``dimension`` 为准。
    """
    findings = list(findings or [])
    if status is None:
        status = "finding" if findings else "pass"
    return {
        "ruleId": to_text(rule_id),
        "ruleName": to_text(rule_name),
        "dimension": normalize_dimension(dimension or DEFAULT_DIMENSION),
        "checks": list(checks or []),
        "status": to_text(status),
        "severity": worst_severity(findings),
        "findings": findings,
        "stats": {
            "filesScanned": int(files_scanned or 0),
            "durationMs": int(duration_ms or 0),
        },
        "message": to_text(message),
    }


def worst_severity(findings):
    """一批问题里最重的那个严重程度。"""
    worst = "info"
    for finding in findings or []:
        severity = normalize_severity(finding.get("severity"))
        if SEVERITY_ORDER.index(severity) < SEVERITY_ORDER.index(worst):
            worst = severity
    return worst


def compute_stats(results, scanned_files=0, skipped_files=0):
    """汇总统计（字段与框架的 stats 对齐）。"""
    findings = []
    for result in results or []:
        for finding in result.get("findings") or []:
            findings.append(finding)
    by_severity = {}
    for severity in SEVERITY_ORDER:
        by_severity[severity] = 0
    for finding in findings:
        by_severity[normalize_severity(finding.get("severity"))] += 1

    # 维度分布：**四个维度都出现**，没问题的记 0 ——
    # 报告要让人看见"这一类这次没有规则覆盖"，而不是让这一行凭空消失。
    by_dimension = {}
    for dimension_id in DIMENSION_ORDER:
        by_dimension[dimension_id] = 0
    for finding in findings:
        dimension_id = normalize_dimension(finding.get("dimension"))
        by_dimension[dimension_id] = by_dimension.get(dimension_id, 0) + 1

    return {
        "totalFiles": int(scanned_files),
        "scannedFiles": int(scanned_files),
        "skippedFiles": int(skipped_files),
        "totalFindings": len(findings),
        "findingsBySeverity": by_severity,
        "findingsByDimension": by_dimension,
        "rulesTotal": len(results or []),
        "rulesPassed": len([r for r in (results or []) if r.get("status") == "pass"]),
        "rulesFailed": len([r for r in (results or []) if r.get("status") == "error"]),
        "rulesSkipped": len([r for r in (results or []) if r.get("status") == "skip"]),
    }
