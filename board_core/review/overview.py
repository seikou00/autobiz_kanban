# -*- coding: utf-8 -*-
"""交付总览页的**视图模型** —— 页面上的每一块都从这里取数。

**为什么要单独一层**：页面的形状（指标卡 / 关注清单 / 覆盖率进度条 /
分页表格 / 筛选后的问题清单）与 Markdown 的形状（章节 + 表格）不是一回事。
若把页面直接写成 Markdown 渲染，"分页""筛选""进度条"这些交互就没有数据可驱动；
若在页面里现算数据，同一个事实又会在页面与 Markdown 两处各算一遍而漂。

所以这里做一件事：**把交付模型（``delivery.build_model``）翻译成页面要的形状**。
数据仍只有一份（``delivery.py`` 那个模型），页面与 Markdown 都从它派生。

**只写事实** —— 查不到就说"未提供"，不给"质量良好"这种没有信息量的话；
**不替人下结论** —— 验收标准只标"手工验证"，不代业务判通过。

只用标准库，**要求 Python 3.7+**。
"""

import os
import re

from .model import SEVERITY_LABEL, head_of, join_location, read_json, same_commit, to_text
from .dimensions import dimension_name, is_blocking, normalize_dimension
from .acceptance import STATUS_PENDING, STATUS_PENDING_LABEL, display_status
from . import outline

STRING_TYPES = (str,)

NOT_PROVIDED = "未提供"


def testnodes_label(node_id):
    """Test 节点 id → 显示名（读不到退回 id 本身）。

    **页面上不出现节点 id** —— 「test.e2e」这种写法读者看不懂，
    同一句话里出现两套叫法更糟。
    """
    try:
        from . import testnodes
        return testnodes.node_label(node_id)
    except Exception:
        return node_id or ""

# 「验证证据」这一格数的是哪几类 —— 与质量那一节的六张证据卡片同一套口径。
# **静态规则检查也算一类** —— 它有证据（review/review.json），不是"没提供"。
EVIDENCE_CLASSES = [
    ("static", "静态规则检查"),
    ("compile", "编译构建"),
    ("unitTest", "单元测试"),
    ("e2eTest", "E2E 测试"),
    ("integration", "真实环境联调"),
    ("independentReview", "独立代码评审"),
]

# 覆盖率进度条里**另外**单列的两类 —— 它们是"覆盖了没有"，不是"证据给了没有"：
# 覆盖率与性能都可能是"跑了但没达标"，与"未提供"是两回事。
COVERAGE_EXTRA = [
    ("coverage", "变更行覆盖率"),
    ("performance", "性能与压力测试"),
]


def _visible_evidence_classes(model):
    """本项目要显示的证据类别 —— 已按补写文件里的「不适用」声明过滤。

    口径在 ``delivery.py`` 里（页面与正文共用一份），这里只做转发。
    """
    from . import delivery
    override = model.get("override") or {}
    return delivery.visible_evidence_classes(override, EVIDENCE_CLASSES)

# 变更对象按**层次**分组 —— 让人先看懂"改了哪一层"，再下钻文件。
CHANGE_LAYERS = [
    ("api", "接口层 · Controller"),
    ("service", "业务层 · Service"),
    ("data", "数据层 · Mapper / XML"),
    ("test", "测试与交付产物"),
    ("other", "其他改动"),
]


# ── 小工具 ───────────────────────────────────────────────────────────────


def _text(value):
    return to_text(value).strip()


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _short(text, limit=60):
    """截短一句（表格里的说明用） —— 截不出省略号就原样返回。"""
    value = _text(text)
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "…"


def _layer_of(path):
    """变更文件属于哪一层。"""
    value = _text(path).lower()
    if "/test/" in value or value.startswith("test/") or "/tests/" in value:
        return "test"
    if "controller" in value or "/web/" in value or "/api/" in value:
        return "api"
    if "service" in value:
        return "service"
    if "mapper" in value or value.endswith(".xml") or "repository" in value:
        return "data"
    return "other"


# ── 顶部（hero） ─────────────────────────────────────────────────────────


def _hero(model):
    """hero 区：标题 / 概述 / 元信息。"""
    git = model.get("git") or {}
    recorded = git.get("recorded") or {}
    current = git.get("current") or {}

    # **概述**：总体结论的叙述段（那是"交付结论"，不是各步流水账）。
    summary = [_text(item) for item in (model.get("narrative") or []) if _text(item)]

    head = _text(recorded.get("shortHead") or current.get("shortHead") or "")
    branch = _text(recorded.get("branch") or current.get("branch") or "")
    meta = []
    if head:
        meta.append({"icon": "i-git",
                     "text": ("%s%s" % (head, ("（%s）" % branch) if branch else ""))})
    else:
        meta.append({"icon": "i-git", "text": "代码版本未提供"})
    meta.append({"icon": "i-clock",
                 "text": "生成于 %s" % (to_text(model.get("generatedAt") or "") or "未知时间")})
    gaps = model.get("summaryGaps") or []
    if gaps:
        names = "、".join(_text(item.get("label") or item.get("key") or "") for item in gaps)
        meta.append({"icon": "i-alert",
                     "text": "本次流程缺少 %d 节阶段总结（%s）" % (len(gaps), names)})
    errors = model.get("inputErrors") or []
    if errors:
        names = "、".join(_text(item.get("path") or "") for item in errors)
        meta.append({"icon": "i-alert",
                     "text": "有 %d 份核心产物解析失败（%s）—— 报告内容可能不完整"
                             % (len(errors), names)})
    meta.append({"icon": "i-shield", "text": _evidence_consistency(recorded, current)})

    return {
        "title": _hero_title(model),
        "summary": summary,
        "meta": meta,
        "facts": _hero_facts(model),
    }


def _hero_facts(model):
    """项目信息里的三项事实 —— 需求编号 / 需求名称 / 主要实现的功能。

    **抽不到就写「未提供」** —— 不拿别处的话凑数（比如把阶段总结的结论
    硬说成"需求名称"）。特性名称是主标题，不在这里重复。
    """
    prd = model.get("prdFeatures") or {}
    nos = [to_text(item) for item in (prd.get("requirementNos") or []) if to_text(item)]
    names = [to_text(item) for item in (prd.get("featureNames") or []) if to_text(item)]
    requirement = to_text(prd.get("requirementName") or "")
    facts = [
        {"label": "需求编号", "value": " / ".join(nos) if nos else "未提供"},
        {"label": "需求名称", "value": requirement or "未提供"},
        {"label": "主要实现的功能", "value": "、".join(names) if names else "未提供"},
    ]
    return facts


def _hero_title(model):
    """主标题 —— 特性名称。"""
    return to_text(model.get("featureId") or "") or "未提供"


def _evidence_consistency(recorded, current):
    """证据与当前代码版本是否还对得上 —— 一句话，不含糊。

    口径与 0.5 / 11.2、截图版本判定**共用** ``model.head_of`` / ``model.same_commit``
    —— 三处各比各的，同一页会给出相反结论。
    """
    recorded_head = head_of(recorded)
    current_head = head_of(current)
    if not recorded_head and not current_head:
        return "未记录代码版本 · 证据是否对应当前代码无法核对"
    if not recorded_head:
        return "未记录检视时版本 · 证据对应哪个版本无法核对"
    if not current_head:
        return "未取到当前仓库状态 · 检视后是否又有改动无法核对"
    if not same_commit(recorded_head, current_head):
        return "代码在检视之后动过 · 受影响证据需要重新判定"
    if current.get("dirtyFiles"):
        return "版本一致，但工作区仍有 %d 个未提交文件" % _int(current.get("dirtyFiles"))
    return "证据与当前代码版本一致"


# ── 四个指标卡 ───────────────────────────────────────────────────────────


def _metrics(model):
    """交付总览的四个关键数字（原型那四张卡）。

    **每个数字都要能落到具体事实** —— 不给"可信度 98 分"这种综合分。
    """
    review = model.get("review") or {}
    severity_counts = review.get("severityCounts") or {}
    scale = model.get("changeScale") or {}
    criteria = model.get("criteria") or []

    # ① 代码变更
    file_count = _int(scale.get("files")) or len(model.get("fileList") or [])
    added = _int(scale.get("added"))
    deleted = _int(scale.get("deleted"))
    new_files = len([item for item in (model.get("fileList") or [])
                     if _text(item.get("status")) == "added"])
    change_metric = {
        "label": "代码变更",
        "icon": "i-code",
        "tone": "primary",
        "value": str(file_count),
        "unit": "个文件",
        "detail": "+%d / −%d 行 · %d 个新增文件" % (added, deleted, new_files),
        # **数字能点** —— 点一下跳到对应的章/节，别让人自己翻目录找。
        "jump": {"target": "ch-05", "hint": "CH 05",
                 "label": "CH 05 代码改动清单"},
    }

    # ② 需求验收情况
    passed = len([item for item in criteria if _text(item.get("status")) == "通过"])
    failed = len([item for item in criteria if _text(item.get("status")) == "未通过"])
    pending = len(criteria) - passed - failed
    requirement_metric = {
        "label": "需求验收情况",
        "icon": "i-check",
        "tone": "teal",
        "value": str(passed),
        "unit": "/ %d 项验收标准" % len(criteria),
        "detail": ("通过 %d · %s %d · 未通过 %d" %
                   (passed, STATUS_PENDING_LABEL, pending, failed) if criteria
                   else "未找到 PRD.md · 无法列出验收标准"),
        "jump": {"target": "sec-2-1", "hint": "2.1",
                 "label": "2.1 验收标准清单"},
    }

    # ③ 验证证据 —— 详情只点名已提供的，其余用数量带过（卡片宽度有限）
    provided, missing = _evidence_status(model)
    # 分母跟着本项目声明走 —— 声明「不适用」的类别不算在分母里，
    # 否则指标会凭空少一截，看着像漏干了活。
    total_classes = len(_visible_evidence_classes(model))
    if provided:
        detail = "%s已记录" % "、".join(provided[:2])
        if len(provided) > 2:
            detail += " 等 %d 类" % len(provided)
        if missing:
            detail += " · %d 类未提供" % len(missing)
    else:
        detail = "%d 类均未提供" % len(missing)
    evidence_metric = {
        "label": "验证证据",
        "icon": "i-test",
        "tone": "amber",
        "value": str(len(provided)),
        "unit": "/ %d 类已提供" % total_classes,
        "detail": detail,
        "jump": {"target": "sec-0-4", "hint": "0.4",
                 "label": "0.4 验证覆盖一览"},
    }

    # ④ 遗留风险
    critical = _int(severity_counts.get("critical"))
    high = _int(severity_counts.get("high"))
    medium = _int(severity_counts.get("medium"))
    low = _int(severity_counts.get("low"))
    risk_metric = {
        "label": "遗留风险",
        "icon": "i-alert",
        "tone": "red",
        "value": str(critical + high),
        "unit": "项严重/高",
        "detail": "严重 %d · 高 %d · 中/低 %d" % (critical, high, medium + low),
        "jump": {"target": "sec-0-3", "hint": "0.3",
                 "label": "0.3 阻断及风险关注问题"},
    }
    return [change_metric, requirement_metric, evidence_metric, risk_metric]


def _evidence_status(model):
    """证据哪几类已提供、哪几类没有 —— 返回 ``(已提供, 未提供)`` 两种名字。

    **静态规则检查也算"已提供"** —— 它有证据（``review/review.json``），
    只是"没提供"与"没有可检视的内容"要分开说。

    **本项目声明「不适用」的类别整类不算** —— 它不是"漏了"，
    混进"未提供"是在制造噪音。
    """
    from . import delivery
    review = model.get("review") or {}
    override = model.get("override") or {}
    scope = to_text(review.get("scope") or "changed")
    provided = []
    missing = []
    for key, label in delivery.visible_evidence_classes(override, EVIDENCE_CLASSES):
        if key == "static":
            if scope in ("clean", "unavailable"):
                missing.append(label)
            else:
                provided.append(label)
            continue
        section = delivery.override_section(override, key)
        if section:
            provided.append(label)
        else:
            missing.append(label)
    return provided, missing


# ── 阻断及风险关注问题 ───────────────────────────────────────────────────────────


def _attention_source(chapter_no, section_no):
    chapter = outline.chapter_by_no(chapter_no)
    return {
        "chapterNo": chapter_no,
        "chapterTitle": chapter.get("title") or "",
        "sectionNo": section_no,
    }


def _attention(model):
    """「阻断及风险关注问题」清单 —— 四类来源，按"多急"排。

    1. 严重 / 高问题（要马上动手）；
    2. 已明确验收标准但没有验证证据（要补证据）；
    3. 各步自述的待用户确认（要人拍板）；
    4. 没做的验证（运行时行为未验证）。
    """
    items = []
    review = model.get("review") or {}
    severity_counts = review.get("severityCounts") or {}

    # ① 严重 / 高问题 —— **序号要能对上问题清单里的那条**
    #    （清单按同一个顺序渲染，序号即下标）。
    for index, finding in enumerate(model.get("findings") or []):
        severity = _text(finding.get("severity")).lower()
        dimension_id = normalize_dimension(finding.get("dimension"))
        blocking = is_blocking(dimension_id)
        if severity not in ("critical", "high") and not blocking:
            continue
        location = join_location(finding.get("path"), finding.get("line"))
        rule = _text(finding.get("ruleName"))
        if blocking and severity not in ("critical", "high"):
            tag, tone = "违反即不得合入", "red"
        elif severity == "critical":
            tag, tone = "严重", "red"
        else:
            tag, tone = "高优先级", "red"
        items.append({
            "title": _text(finding.get("title")) or "（未命名问题）",
            "desc": " · ".join([item for item in [location, rule] if item]),
            "tag": tag,
            "tone": tone,
            "urgent": True,
            "findingIndex": index,
            # 页面 0.3 的筛选档位 —— 红线违反（severity 低于 high）与高优先级同档，
            # 它要的是"马上动手"，归到"其余"会把最该看见的沉到底下。
            "group": "critical" if severity == "critical" else "high",
            **_attention_source("CH 06", "6.3"),
        })

    # ② 验收标准有结论但没证据
    for item in model.get("criteria") or []:
        evidence = _text(item.get("evidence"))
        status = _text(item.get("status"))
        if evidence and evidence != NOT_PROVIDED:
            continue
        items.append({
            "title": "%s %s" % (_text(item.get("id")), _short(item.get("text"), 40)),
            "desc": "已明确验收标准，未提供对应测试结果",
            "tag": "待补证据",
            "tone": "amber",
            "urgent": False,
            "findingIndex": None,
            **_attention_source("CH 02", "2.1"),
        })

    # ③ 各步自述的待用户确认 —— **去掉与检视问题重复的**（同一条别出现两次）
    from . import delivery
    from .model import DELIVERY_ITEM_PREFIX, DELIVERY_PRIORITY
    for text in delivery.pending_items(model):
        if text.startswith(DELIVERY_ITEM_PREFIX):
            # 收尾总结的条目 —— 说清出处与该做什么
            items.append({
                "title": _short(text[len(DELIVERY_ITEM_PREFIX):], 44),
                "desc": "收尾总结里说的 · 待用户拍板",
                "tag": DELIVERY_PRIORITY,
                "tone": "amber",
                "urgent": False,
                "findingIndex": None,
                **_attention_source("CH 13", "13.1"),
            })
            continue
        items.append({
            "title": _short(text, 44),
            "desc": "实施依赖 · 需业务或产品确认后推进",
            "tag": "待确认",
            "tone": "amber",
            "urgent": False,
            "findingIndex": None,
            **_attention_source("CH 13", "13.1"),
        })

    # ③' 收尾总结的「风险与遗留」「下一步」—— **不进 13.1，但首页要看得见**。
    #     它们分别落在 12.3 与 12.4；首页只报数，明细不去别处再抄一遍。
    for text in delivery.delivery_legacy_items(model):
        items.append({
            "title": _short(text, 44),
            "desc": "收尾总结写明的遗留 · 补齐后再收尾（见 12.3）",
            "tag": DELIVERY_PRIORITY,
            "tone": "amber",
            "urgent": False,
            "findingIndex": None,
            **_attention_source("CH 12", "12.3"),
        })
    for text in delivery.delivery_next_items(model):
        items.append({
            "title": _short(text, 44),
            "desc": "收尾总结说的下一步 · 先做这件事（见 12.4）",
            "tag": DELIVERY_PRIORITY,
            "tone": "amber",
            "urgent": False,
            "findingIndex": None,
            **_attention_source("CH 12", "12.4"),
        })

    # ④ 没做的验证 —— **「证据没拿到」与「这次没做」是两回事**：
    #    编译 / 单测 / E2E / 覆盖率是前者，性能压测 / 真实环境联调是后者。
    missing_evidence, not_executed = _missing_checks(model)
    if missing_evidence:
        items.append({
            "title": "%s的证据未提供" % "、".join(missing_evidence[:3]),
            "desc": "这几项该有证据而没拿到 —— 运行时行为未验证，变更行覆盖率未提供",
            "tag": "待补证据",
            "tone": "amber",
            "urgent": False,
            "findingIndex": None,
            **_attention_source("CH 00", "0.4"),
        })
    if not_executed:
        items.append({
            "title": "%s未执行" % "、".join(not_executed[:3]),
            "desc": "这次没有做这些验证 —— 不对生产吞吐、并发容量与真实环境表现作结论",
            "tag": "未验证",
            "tone": "amber",
            "urgent": False,
            "findingIndex": None,
            **_attention_source("CH 08" if not_executed == ["性能与压力测试"] else "CH 00",
                                "8.5" if not_executed == ["性能与压力测试"] else "0.4"),
        })

    # ⑤ 总结缺口 —— **该有却没有的节点结论**。
    #    Stop hook 拦两次之后就不再拦，缺口若只留在 hook 里，读者永远看不到。
    gaps = model.get("summaryGaps") or []
    if gaps:
        names = "、".join(_text(item.get("label") or item.get("key") or "") for item in gaps)
        items.append({
            "title": "缺少 %d 节阶段总结（%s）" % (len(gaps), names),
            "desc": "这些节点的结论没有记录下来，报告里关于它们的判断不完整",
            "tag": "总结缺失",
            "tone": "red",
            "urgent": True,
            "findingIndex": None,
            **_attention_source("CH 11", "11.4"),
        })
    # ⑥ 核心产物解析失败 —— 文件在、但读不了。静默按「未提供」处理的话，
    #    一份坏掉的 review.json 会让整份报告看起来像「没做检视」。
    errors = model.get("inputErrors") or []
    if errors:
        names = "、".join(_text(item.get("path") or "") for item in errors)
        items.append({
            "title": "%d 份核心产物解析失败（%s）" % (len(errors), names),
            "desc": "这些文件存在但不是合法 JSON，报告里对应的内容按「未提供」处理 —— 先修文件再重出报告",
            "tag": "产物损坏",
            "tone": "red",
            "urgent": True,
            "findingIndex": None,
            **_attention_source("CH 11", "11.4"),
        })
    # ②–⑤ 都是"要补 / 要拍板"的事项，不是代码问题 —— 一律归"其余"档。
    for item in items:
        item.setdefault("group", "other")
    return items


def _missing_checks(model):
    """哪些验证项没证据 / 哪些这次没做。

    返回 ``(缺证据的项, 未执行的项)`` —— **两个口径不能混**：
    编译 / 单测 / E2E / 覆盖率是「该有而没拿到」，性能压测与真实环境联调
    是「这次没做」。早先页面把两者都写成「均未执行」，读者分不清
    「没做」与「没报」。
    """
    from . import delivery
    override = model.get("override") or {}
    missing = []
    not_executed = []
    for key, label in (("compile", "编译"), ("unitTest", "单元测试"),
                       ("e2eTest", "E2E 测试"), ("coverage", "变更行覆盖率")):
        if delivery.evidence_hidden(override, key):
            continue
        if not delivery.override_section(override, key):
            missing.append(label)
    for key, label in (("performance", "性能与压力测试"),
                       ("integration", "真实环境联调")):
        if delivery.evidence_hidden(override, key):
            continue
        if not delivery.override_section(override, key):
            not_executed.append(label)
    return missing, not_executed


# ── 验证覆盖一览 ─────────────────────────────────────────────────────────


def _split_status(status):
    """``"通过（原因）"`` → ``("通过", "原因")``；没有括号就只给状态。"""
    text = _text(status)
    if not text:
        return "", ""
    if "（" in text and "）" in text:
        head, _, tail = text.partition("（")
        return head.strip(), tail.rstrip("）").strip()
    return text, ""


def _looks_like_ref(token):
    """像不像一个证据引用（路径 / 文件名）—— 用来把引用和长说明分开。"""
    if not token or len(token) > 80:
        return False
    if re.search(r"[\u4e00-\u9fff]", token):
        return False
    return "/" in token or "." in token


def _split_evidence(text):
    """一段证据文字 → ``(证据引用, 补充说明)``。

    证据字段常写成 "evidence/build.log —— 说明文字"：前半是**引用**，
    后半是**说明** —— 页面上分开摆，别把同一段话显示两遍。

    **说明保留整句**：只把开头的路径摘出去当引用，正文里的那句话会被截断
    （"中 surefire 输出为…" 读起来接不上），通顺比去重重要。
    """
    text = _text(text)
    if not text:
        return "", ""
    if "——" in text:
        head, _, tail = text.partition("——")
        return head.strip(), tail.strip()
    parts = text.split(None, 1)
    if len(parts) == 2 and _looks_like_ref(parts[0]):
        return parts[0], text
    # 拆不出引用 → 整段都是说明，别把说明再当成路径显示一遍。
    return "", text


def _join_reason(*parts):
    """把几段说明接成一句 —— 用分号，别让两段话直接黏在一起。"""
    return "；".join([part.strip("；; ") for part in parts if part and part.strip()])


def _verdict(section):
    """一段验证证据 → 计数短词 / 百分比 / 色调 / 原因。

    **计数短词只回答"几项通过、总共有几项"** —— 解释性文字一律走"原因"，
    另起一行显示。挤在右边那一列里会把整块版面撑变形（长中文被压成竖排单字）。
    """
    from . import delivery
    if not section:
        return {"value": NOT_PROVIDED, "percent": 0, "tone": "gray",
                "detail": "本次流程没有提供该项证据，不据此判断这一类已覆盖"}
    raw_status = delivery.status_of(section)
    status, reason = _split_status(raw_status)
    raw_evidence = delivery.evidence_of(section)
    if raw_evidence == NOT_PROVIDED:
        raw_evidence = ""
    ref, note = _split_evidence(raw_evidence)
    why = _join_reason(reason, note)
    if not why:
        why = "本次流程只记录了结果，没有写明原因"
    if "不适用" in raw_status:
        # 「不适用」**就是「不适用」** —— 早先这里把它写回「未提供」，
        # 读者会以为漏干了活（这正是 hiddenEvidence 要避免的噪音）。
        return {"value": "不适用", "percent": 0, "tone": "gray", "detail": why}
    if ("失败" in raw_status or "FAIL" in raw_status.upper()
            or "未通过" in raw_status or "不通过" in raw_status):
        return {"value": "0 / 1 项通过", "percent": 0, "tone": "red", "detail": why}
    if "未" in raw_status:
        return {"value": "0 / 1 项通过", "percent": 0, "tone": "amber", "detail": why}
    return {"value": "1 / 1 项通过", "percent": 100, "tone": "green", "detail": why}


def _coverage(model):
    """覆盖率进度条 —— 每条都要有"分母"才叫覆盖率。

    **查不到就是 0%**，不用"未知"糊弄过去 —— 0% 与"没查"在同一张图上一眼可见。
    右侧那一列**只放计数**（几项通过 / 总共有几项），原因另起一行。
    """
    from . import delivery
    review = model.get("review") or {}
    override = model.get("override") or {}
    criteria = model.get("criteria") or []
    rows = []

    # 静态规则 —— 规则检查不是"通过 / 不通过"，所以右侧说"几条已执行"。
    rules_total = _int(review.get("rulesTotal"))
    scope = to_text(review.get("scope") or "changed")
    if review.get("scanBlocked"):
        rows.append({"label": "静态规则", "percent": 0, "value": "未真正检视",
                     "detail": "改动定了 %d 个文件，但一个都没真正扫到"
                               "（未检视不代表没问题）"
                               % _int(review.get("filesInScopeCount")),
                     "tone": "gray"})
    elif scope in ("clean", "unavailable"):
        rows.append({"label": "静态规则", "percent": 0, "value": "未执行",
                     "detail": ("工作区没有未提交改动" if scope == "clean"
                                else "不是 git 仓库，或 git 不可用"),
                     "tone": "gray"})
    else:
        rows.append({"label": "静态规则", "percent": 100,
                     "value": "%d / %d 项已执行" % (rules_total, rules_total),
                     "detail": "%d 条规则扫描 %d 个文件" % (
                         rules_total, _int(review.get("scannedFiles"))),
                     "tone": "green"})

    # 编译 / 单测 / E2E / 覆盖率 / 性能 —— 每一项都是"一项验证"，分母是 1。
    for key, label in (("compile", "编译构建"), ("unitTest", "单元测试"),
                       ("e2eTest", "E2E 测试")):
        verdict = _verdict(delivery.override_section(override, key))
        rows.append({"label": label,
                     "percent": verdict["percent"],
                     "value": verdict["value"],
                     "detail": verdict["detail"],
                     "tone": verdict["tone"]})

    # 验收标准 —— 分母是验收清单的条数，不是 1。
    passed = len([item for item in criteria if _text(item.get("status")) == "通过"])
    failed = len([item for item in criteria if _text(item.get("status")) == "未通过"])
    machine_passed = len([item for item in criteria
                          if _text(item.get("machineVerdict")) == "通过"])
    if criteria:
        percent = int(round(100.0 * passed / len(criteria)))
        tone = "green" if passed == len(criteria) else "amber"
        pending = len(criteria) - passed - failed
        detail = ("%s %d · 未通过 %d" % (STATUS_PENDING_LABEL, pending, failed)
                  if pending or failed else "全部验收标准都有通过结论")
        # **机器判定通过数另起一句** —— 不能让人把机器判定读成人工确认。
        if machine_passed:
            detail += "；其中 %d 项机器判定为通过（测试用例全过，但还没人确认结论）" % machine_passed
        rows.append({"label": "验收标准", "percent": percent,
                     "value": "%d / %d 项通过" % (passed, len(criteria)),
                     "detail": detail,
                     "tone": tone})
    else:
        rows.append({"label": "验收标准", "percent": 0, "value": NOT_PROVIDED,
                     "detail": "未找到 PRD.md · 无法列出验收标准", "tone": "gray"})

    # 覆盖率与性能 —— **它们是"跑了没有、跑了多少"，与"证据给了没有"是两回事**，
    # 所以单列在覆盖率里，不混进"验证证据"那一类计数。
    for key, label in COVERAGE_EXTRA:
        verdict = _verdict(delivery.override_section(override, key))
        rows.append({"label": label,
                     "percent": verdict["percent"],
                     "value": verdict["value"],
                     "detail": verdict["detail"],
                     "tone": verdict["tone"]})
    return rows


# ── 02 需求与验收 ────────────────────────────────────────────────────────


def _requirements(model):
    """验收标准表 —— 与 0.4 同口径：**最终结论**过没过是主口径，
    「机器判定」单独一列（不能被读成人工确认）。

    **已验证 = 有核对结论**（通过或未通过都算验过）；手工验证才算未验证。
    """
    criteria = model.get("criteria") or []
    rows = []
    passed = 0
    failed = 0
    verified = 0
    machine_passed = 0
    for item in criteria:
        status = _text(item.get("status")) or STATUS_PENDING
        if status == "通过":
            passed += 1
        if status == "未通过":
            failed += 1
        done = 1 if status in ("通过", "未通过") else 0
        verified += done
        machine = _text(item.get("machineVerdict")) or "无证据"
        if machine == "通过":
            machine_passed += 1
        source = _text(item.get("source"))
        rows.append({
            "id": _text(item.get("id")),
            "text": _text(item.get("text")),
            "source": ("PRD.md · %s" % source) if source else "PRD.md",
            "evidence": _text(item.get("evidence")) or NOT_PROVIDED,
            "status": status,
            "tone": _status_tone(status),
            "mark": "pass" if status == "通过" else ("fail" if status == "未通过" else "pending"),
            "done": done,
            "total": 1,
            "machineVerdict": machine,
            "machineTone": _machine_tone(machine),
            "verdictSource": _text(item.get("verdictSource")),
            "candidates": list(item.get("candidates") or []),
            "candidateSummary": _text(item.get("candidateSummary")),
            "downgradedReason": _text(item.get("downgradedReason")),
            "reason": _text(item.get("reason")),
        })
    pending = len(criteria) - passed - failed
    return {
        "total": len(criteria),
        "passed": passed,
        "failed": failed,
        "pending": pending,
        "verified": verified,
        "unverified": len(criteria) - verified,
        "machinePassed": machine_passed,
        "rows": rows,
        "footnote": "来源：PRD.md / review/evidence/acceptance.json / review/delivery.json",
    }


def _machine_tone(machine):
    """机器判定 → 标签色。"""
    if machine == "通过":
        return "green"
    if machine == "未通过":
        return "red"
    return "gray"


def _status_tone(status):
    """验收状态 → 标签色。"""
    if status == "通过":
        return "green"
    if status == "未通过":
        return "red"
    return "amber"


# ── 03 变更与影响 ────────────────────────────────────────────────────────


def _changes(model):
    """变更对象表 + 层次分组 + 受影响入口。"""
    file_list = model.get("fileList") or []
    findings = model.get("findings") or []

    # 每个文件上的问题数（按严重程度取最重的一档做标签）
    per_file = {}
    for finding in findings:
        path = _text(finding.get("path"))
        if not path:
            continue
        bucket = per_file.setdefault(path, {"count": 0, "worst": "info"})
        bucket["count"] += 1
        severity = _text(finding.get("severity")).lower()
        order = ["critical", "high", "medium", "low", "info"]
        if severity in order and order.index(severity) < order.index(bucket["worst"]):
            bucket["worst"] = severity

    rows = []
    groups = dict((key, 0) for key, _label in CHANGE_LAYERS)
    for item in file_list:
        path = _text(item.get("path"))
        if not path:
            continue
        layer = _layer_of(path)
        groups[layer] = groups.get(layer, 0) + 1
        bucket = per_file.get(path) or {"count": 0, "worst": "info"}
        rows.append({
            "path": path,
            "status": _text(item.get("status")) or "modified",
            "added": _int(item.get("added")),
            "deleted": _int(item.get("deleted")),
            "result": _result_label(bucket),
            "tone": _result_tone(bucket),
            "findingIndex": None,
        })

    group_cards = []
    for key, label in CHANGE_LAYERS:
        count = groups.get(key) or 0
        if count or key in ("api", "service", "data", "test"):
            group_cards.append({"count": count, "label": label})

    return {
        "fileCount": len(file_list),
        "groups": group_cards,
        "rows": rows,
        "entries": _entries(model),
    }


def _result_label(bucket):
    count = bucket.get("count") or 0
    if not count:
        return "未检出"
    worst = bucket.get("worst") or "info"
    label = SEVERITY_LABEL.get(worst, worst)
    return "%d 项%s" % (count, label)


def _result_tone(bucket):
    count = bucket.get("count") or 0
    if not count:
        return "green"
    worst = bucket.get("worst") or "info"
    if worst in ("critical", "high"):
        return "red"
    if worst == "medium":
        return "amber"
    return "blue"


def _entries(model):
    """受影响入口 —— 直接（改动文件里声明的）与间接（调用链上的）合并。"""
    rows = []
    for entry in model.get("entryPoints") or []:
        method = _text(entry.get("method"))
        if entry.get("classLevel"):
            method = "%s（类级基路径）" % method
        rows.append({
            "name": _entry_name(entry),
            "type": _text(entry.get("kindLabel")) or "入口",
            "chain": method,
            "relation": "直接",
            "tone": "green",
        })
    for entry in (model.get("callGraph") or {}).get("entries") or []:
        chain = entry.get("chain") or []
        rows.append({
            "name": _entry_name(entry),
            "type": _text(entry.get("kindLabel")) or "入口",
            "chain": " → ".join([_text(item) for item in chain]),
            "relation": "间接",
            "tone": "amber",
        })
    return rows


def _entry_name(entry):
    """入口的名字 —— 有 HTTP 路径就显示路径，否则显示方法名。"""
    path = _text(entry.get("path"))
    method = _text(entry.get("method"))
    annotation = _text(entry.get("annotationText") or entry.get("annotation"))
    route = _route_of(annotation)
    if route:
        return route
    if path and method:
        return "%s.%s" % (path.rsplit("/", 1)[-1].rsplit(".", 1)[0], method)
    return method or path or "—"


def _route_of(annotation):
    """从注解里抠出 HTTP 路径（``@PostMapping("/x")`` → ``/x``）。"""
    if not annotation:
        return ""
    match = re.search(r"""["']([^"']+)["']""", annotation)
    if not match:
        return ""
    value = match.group(1)
    if value.startswith("/"):
        return value
    return ""


# ── 04 质量与验证证据 ───────────────────────────────────────────────────


# ── 0.4 验证覆盖一览：功能性 / 非功能性两组 ─────────────────────────────
#
# **每项的分母都是真实条目数** —— 功能性侧能数到「验收标准 N 条 / 业务场景 N 个 /
# 需求追溯 N 条」；数不到条目的（编译、单测这类整体性证据）按"一项一格"算。
# 不能拿"卡片张数"当分母 —— 那样没填的项会从缺口里消失。


def _v_item(name, icon, done, total, tag="", tone="gray", text="", evidence="", right=""):
    """一条验证项 —— 分母 / 分子 / 状态 / 原因 / 证据。

    ``right`` 是这一行右侧显示的字（"24 / 24"、"87%"…）。
    **数不出条目的项不给分数** —— 「1 / 1」既没有信息量，又让人以为只覆盖了一条；
    那种项只留进度条和状态标签（"通过" / "未执行"）。
    """
    total = max(_int(total), 0)
    done = max(_int(done), 0)
    percent = int(round(100.0 * done / total)) if total else 0
    if not right:
        right = ("%d / %d" % (done, total)) if total > 1 else ""
    return {
        "name": name, "icon": icon, "done": done, "total": total,
        "percent": percent, "tag": tag or NOT_PROVIDED, "tone": tone,
        "barTone": _bar_tone(done, total, tone),
        "text": text, "evidence": evidence, "right": right,
    }


def _bar_tone(done, total, tone):
    """进度条的颜色 —— 说的是"这一项覆盖了没有"，不是"有没有问题"。

    满项绿、部分有绿、失败红、没做灰。
    """
    if total and done >= total:
        return "green"
    if done > 0:
        return "amber"
    if tone == "red":
        return "red"
    return "gray"


def _test_depth_item(scope_info, feature_dir):
    """「Test 节点选择」这一行 —— 这轮要运行哪些 Test 节点与节点选项。

    旧的 ``depth`` 档位只用于历史数据兼容，不再作为用户选择项展示。
    **这一行不报进度** —— 节点选择是"口径"，不是"做完了多少"。
    """
    from . import testdepth
    try:
        from . import testselection
        selection = (testselection.read(feature_dir) if feature_dir
                     else scope_info.get("testNodes") if isinstance(scope_info, dict)
                     else None)
        if isinstance(selection, dict) and selection.get("has_testnodes"):
            if selection.get("source") == "default" and not selection.get("custom"):
                return _v_item(
                    "Test 节点选择", "i-flow", 0, 0,
                    tag=u"待选择", tone="amber",
                    text=u"还没选要运行的 Test 节点 —— 按 prepare-gaps.json 的 "
                         u"test-nodes 缺口直接选节点（不再选 light/standard/deep 档位）。",
                    evidence="review/test-context.json")
            text = testselection.summary(selection)
            reasons = []
            for node_id in testselection.skipped_nodes(selection):
                reason = (testselection.node_skip_reason_of(feature_dir, node_id)
                          if feature_dir else "")
                reason = reason or testselection.node_skip_reason(selection, node_id)
                if reason:
                    # **用显示名** —— 同一句话里「端到端验证=跳过」与
                    # 「test.e2e：…」两套叫法，读者要自己对上。
                    reasons.append("%s：%s" % (
                        testnodes_label(node_id), reason))
            if reasons:
                text += u"；跳过原因：%s" % u"；".join(reasons)
            req_evidence = testselection.extra_evidence(selection)
            if req_evidence:
                text += u"；节点要求证据：%s" % u"、".join(
                    to_text(item.get("label") or item.get("path"))
                    for item in req_evidence)
            if selection.get("problem"):
                return _v_item(
                    "Test 节点选择", "i-flow", 0, 0,
                    tag=u"配置无效（已按默认口径）", tone="red",
                    text=u"%s —— %s" % (to_text(selection.get("problem")), text),
                    evidence="review/test-scope.json")
            enabled_count = len(testselection.enabled_nodes(selection))
            item = _v_item(
                "Test 节点选择", "i-flow", 0, 0,
                tag=u"%d / %d 节点启用" % (enabled_count, len(testselection.NODE_ORDER)),
                tone="blue", text=text, evidence="review/test-scope.json")
            item["informational"] = True
            return item
    except Exception:
        pass
    # 旧 feature 没有 testNodes 快照：回退历史 depth 展示（仅兼容）。
    depth = (scope_info or {}).get("depth")
    if not isinstance(depth, dict) or not depth.get("level"):
        depth = (testdepth.read(feature_dir) if feature_dir
                 else testdepth.describe(testdepth.DEFAULT_LEVEL))
    text = to_text(depth.get("summary")).rstrip("。；; ")
    extra = [to_text(item.get("label")) for item in (depth.get("extraEvidence") or [])
             if isinstance(item, dict)]
    extra = [item for item in extra if item]
    if extra:
        text += "；本档额外硬要求：%s" % "、".join(extra)
    allowed = [to_text(item) for item in (depth.get("skippableLabels")
                                          or [testdepth.class_label(name) for name
                                              in (depth.get("skippableClasses") or [])])]
    allowed = [item for item in allowed if item]
    if allowed:
        text += "；允许不做（须写原因）：%s" % "、".join(allowed)
    try:
        from . import testselection
        selection = (testselection.read(feature_dir) if feature_dir
                     else scope_info.get("testNodes") if isinstance(scope_info, dict)
                     else None)
        if isinstance(selection, dict) and selection.get("has_testnodes"):
            text += "；节点选择：%s" % testselection.summary(selection)
            skipped = testselection.skipped_nodes(selection)
            reasons = []
            for node_id in skipped:
                reason = (testselection.node_skip_reason_of(feature_dir, node_id)
                          if feature_dir else "")
                reason = reason or testselection.node_skip_reason(selection, node_id)
                if reason:
                    reasons.append("%s：%s" % (testnodes_label(node_id), reason))
            if reasons:
                text += "；跳过原因：%s" % "；".join(reasons)
            req_evidence = testselection.extra_evidence(selection)
            if req_evidence:
                text += "；节点要求证据：%s" % "、".join(
                    to_text(item.get("label") or item.get("path"))
                    for item in req_evidence)
    except Exception:
        pass
    if depth.get("problem"):
        return _v_item("测试深度", "i-flow", 0, 0,
                       tag="取值无效，已按标准档", tone="red",
                       text="%s —— %s" % (to_text(depth.get("problem")), text),
                       evidence="review/test-scope.json")
    level = to_text(depth.get("level"))
    item = _v_item("测试深度", "i-flow", 0, 0,
                   tag=to_text(depth.get("label")) or NOT_PROVIDED,
                   tone={"light": "amber", "standard": "blue",
                         "deep": "green"}.get(level, "gray"),
                   text=text, evidence="review/test-scope.json")
    # **这是"口径"不是"检查项"** —— 结果列不该出现「未验证」或「已通过」，
    # 那会让读者以为深度本身也需要被验证一遍。
    item["informational"] = True
    return item


def _status_counts(status):
    """状态里的数字 —— 「24 通过 / 0 失败 / 0 跳过」→ ``(24, 0, 0)``。

    解析不到就返回 ``(-1, -1, -1)`` —— 那说明状态里没有计数，按别的口径判。
    """
    text = to_text(status)
    passed = re.search(r"(\d+)\s*通过", text)
    failed = re.search(r"(\d+)\s*失败", text)
    skipped = re.search(r"(\d+)\s*跳过", text)
    if not passed and not failed:
        return (-1, -1, -1)
    return (int(passed.group(1)) if passed else 0,
            int(failed.group(1)) if failed else 0,
            int(skipped.group(1)) if skipped else 0)


def _status_percent(status):
    """状态里的百分比 —— 「变更行覆盖率 87%」→ ``87``；没有就 ``None``。"""
    match = re.search(r"(\d+(?:\.\d+)?)\s*%", to_text(status))
    if not match:
        return None
    return int(round(float(match.group(1))))


def _v_override_item(label, icon, override, key, hideable=True):
    """一项补写证据 → 验证项。

    **分母按证据里数得出来的东西定**：
    - 状态里有「N 通过 / M 失败 / K 跳过」→ 分母 = 用例总数（单测 24/24、E2E 6/7）；
    - 状态里有百分比（覆盖率 87%）→ 分母 = 100；
    - 数不出来（编译、独立评审）→ **不给分数**，只留进度条与状态标签。

    **标签写原始状态**（"6 通过 / 1 失败"），不写成"0 / 1 项通过" ——
    把"跑了 6 个、挂了 1 个"说成"一项都没通过"，是在替人改口径。

    **状态里有数字就按数字判** —— 「24 通过 / 0 失败」里有"失败"两个字，
    按子串判会把它算成失败（那是把"0 失败"读成"失败"）。
    """
    from . import delivery
    if hideable and delivery.evidence_hidden(override, key):
        return None
    section = delivery.override_section(override, key)
    verdict = _verdict(section)
    evidence = ""
    raw_status = ""
    if section:
        raw_status = delivery.status_of(section)
        raw_evidence = delivery.evidence_of(section)
        if raw_evidence != NOT_PROVIDED:
            ref, _note = _split_evidence(raw_evidence)
            evidence = ref
    status, _reason = _split_status(raw_status)
    if not section:
        status = ""
    if "不适用" in raw_status:
        tag = "不适用"
    else:
        tag = status or NOT_PROVIDED
    passed, failed, skipped = _status_counts(raw_status)
    total = max(passed, 0) + max(failed, 0) + max(skipped, 0)
    right = ""
    if (passed >= 0 or failed >= 0) and total > 0:
        # 用例数是真实分母 —— 通过的算覆盖，失败的不算。
        done = max(passed, 0)
        tone = "red" if failed > 0 else ("green" if done > 0 else "gray")
        right = "%d / %d" % (done, total)
    else:
        percent = _status_percent(raw_status)
        if percent is not None:
            done, total = percent, 100
            tone = "green" if percent >= 100 else "amber"
            right = "%d%%" % percent
        else:
            # 数不出条目 —— 只说"做没做"，不给"1 / 1"这种假分数。
            done = 1 if verdict["percent"] > 0 else 0
            total = 1
            tone = _evidence_tone(status) if status else "gray"
    return _v_item(label, icon, done, total,
                   tag=tag, tone=tone,
                   text=verdict["detail"], evidence=evidence, right=right)


def _verification_table(model):
    """0.4 验证覆盖一览 —— 功能性 + 非功能性合成一张横表。

    **分组口径**：功能性 = 对具体实现的功能的验证（代码层面 + 前端层面，
    先需求再代码）；非功能性 = 对代码问题的判断（静态规则 / 独立评审 / 性能）。

    每行带 ``group``（类别列）与 ``mark``（结果列：打钩 / 未通过 / 部分 / 未验证 / 不适用），
    已验证 / 未验证按真实条目数计；整体性证据（编译这类）按一项一格。
    """
    from . import delivery
    override = model.get("override") or {}
    review = model.get("review") or {}
    criteria = model.get("criteria") or []
    scope = to_text(review.get("scope") or "changed")
    findings = model.get("findings") or []
    severity_counts = review.get("severityCounts") or {}
    feature_dir = to_text(model.get("featureDir") or "")
    repo_root = to_text(model.get("repoRoot") or "")
    review_evidence = delivery.real_evidence("review/review.json", feature_dir, repo_root)

    functional = []
    nonfunctional = []

    # ── 功能性验证 ──────────────────────────────────────────────────
    # 对具体实现的功能的验证：需求与前端验证在前，代码实现验证在后。
    # 验收标准落实 —— 分母是 PRD 里的验收标准条数。
    if criteria:
        passed = len([item for item in criteria if _text(item.get("status")) == "通过"])
        failed = len([item for item in criteria if _text(item.get("status")) == "未通过"])
        pending = len(criteria) - passed - failed
        functional.append(_v_item(
            "验收标准落实", "i-check", passed, len(criteria),
            tag="%d / %d 项通过" % (passed, len(criteria)),
            tone="green" if not pending else "amber",
            text=("%s %d · 未通过 %d —— 验收结论由业务判定，报告不代判" %
                  (STATUS_PENDING_LABEL, pending, failed))
            if pending or failed else "全部验收标准都有通过结论"))
    else:
        functional.append(_v_item(
            "验收标准落实", "i-check", 0, 1, tag=NOT_PROVIDED, tone="gray",
            text="未找到 PRD.md · 无法列出验收标准"))

    # 业务场景验证 —— 分母是补写文件里登记的场景数。
    scenarios = delivery.override_section(override, "scenarios") or []
    if isinstance(scenarios, list) and scenarios:
        # **口径与 3.5 一致** —— 「未执行」的场景不算验过（空白页截图不是证据），
        # 只看有没有截图会把没验过的算成验过了。
        covered = len([item for item in scenarios
                       if isinstance(item, dict) and delivery.scenario_covered(item)])
        functional.append(_v_item(
            "业务场景验证", "i-route", covered, len(scenarios),
            tag="%d / %d 个场景有证据" % (covered, len(scenarios)),
            tone="green" if covered == len(scenarios) else "amber",
            text=("每个场景都要有可查的证据（截图 / 记录）才算验证过；"
                  "「未执行」的场景不算（原因见 3.5）"
                  if covered < len(scenarios) else "全部场景都带上了证据")))
    else:
        functional.append(_v_item(
            "业务场景验证", "i-route", 0, 1, tag=NOT_PROVIDED, tone="gray",
            text="本次没有提供业务场景验证记录，不据此判断场景已覆盖"))

    # 需求追溯 —— 分母是补写文件里登记的追溯条数。
    trace = delivery.override_section(override, "traceability") or []
    if isinstance(trace, list) and trace:
        covered = len([item for item in trace
                       if isinstance(item, dict) and _text(item.get("requirement"))
                       and _text(item.get("code"))])
        functional.append(_v_item(
            "需求追溯", "i-file", covered, len(trace),
            tag="%d / %d 条可追溯" % (covered, len(trace)),
            tone="green" if covered == len(trace) else "amber",
            text=("需求与代码双向对上才算可追溯"
                  if covered < len(trace) else "全部追溯条目都关联到了代码")))
    else:
        functional.append(_v_item(
            "需求追溯", "i-doc", 0, 1, tag=NOT_PROVIDED, tone="gray",
            text="本次没有提供需求追溯记录，不据此判断需求已落到代码"))

    for label, icon, key in (("E2E 测试", "i-route", "e2eTest"),
                             ("真实环境联调", "i-flow", "integration")):
        item = _v_override_item(label, icon, override, key)
        if item:
            functional.append(item)

    # **编译 / 单测 / 覆盖率归功能性** —— 它们验证的是「具体实现的功能
    # 对不对」（代码层面的实现验证），不是对代码问题的判断。
    for label, icon, key, hideable in (
            ("编译构建", "i-code", "compile", True),
            ("单元测试", "i-test", "unitTest", True),
            ("变更行覆盖率", "i-grid", "coverage", False)):
        item = _v_override_item(label, icon, override, key, hideable=hideable)
        if item:
            functional.append(item)

    # **测试范围** —— 范围按本次代码改动算出来（``review/test-scope.json``），
    # 分母是改动的文件数，分子是有对应测试的那部分。
    # **没算过就是没算过** —— 不假装有范围。
    scope_info = model.get("testScope") or {}
    if scope_info:
        changed = 0
        modules = 0
        tests = 0
        untested = 0
        for key in ("backend", "frontend"):
            part = scope_info.get(key)
            if not isinstance(part, dict):
                continue
            changed += len(part.get("changedFiles") or [])
            modules += len(part.get("modules") or [])
            tests += len(part.get("suggestedTests") or [])
            untested += len(part.get("untested") or [])
        covered = max(changed - untested, 0)
        detail = []
        for key, caption in (("backend", "后端"), ("frontend", "前端")):
            part = scope_info.get(key)
            if not isinstance(part, dict):
                continue
            part_modules = len(part.get("modules") or [])
            part_tests = len(part.get("suggestedTests") or [])
            if not part_modules:
                continue
            detail.append("%s %d 个模块 / %d 个对应测试"
                          % (caption, part_modules, part_tests))
        text = "；".join(detail) or "没有可用的模块信息"
        if untested:
            # **页面的说明文字是纯文本** —— 不写 Markdown 星号（会露出来）。
            text += "；%d 处改动没有对应测试文件（测不到的地方要写明）" % untested
        functional.append(_v_item(
            "测试范围", "i-target", covered, changed,
            tag="%d / %d 处改动有对应测试" % (covered, changed),
            tone="green" if not untested else "amber",
            text=text,
            evidence="review/test-scope.json"))
    else:
        functional.append(_v_item(
            "测试范围", "i-target", 0, 1, tag=NOT_PROVIDED, tone="gray",
            text="没有算过测试范围 —— 跑 hooks/test_scope.py "
                 "按本次改动算出该测哪些模块与测试"))

    # **Test 节点选择** —— 这一轮运行哪些 Test 节点、启用了哪些节点选项。
    # 放在「测试范围」紧后面：范围说的是"该测什么"，节点选择说的是"这轮跑哪些环节"。
    functional.append(_test_depth_item(scope_info, feature_dir))

    # **浏览器端到端测试** —— 宿主 agent 用内置浏览器跑的那一轮。
    # 不是所有项目都有 UI —— 没跑就写「未执行」，不当成缺证据。
    if not delivery.evidence_hidden(override, "browserTest"):
        browser = delivery.override_section(override, "browserTest")
        conditions = model.get("testConditions") or {}
        browser_conditions = conditions.get("browser") or {}
        # 复用既有的补写证据行 —— 成败**按数字判**（「0 失败」不是失败）。
        # **没产物不算「缺证据」** —— 那一行写「未执行」。
        item = _v_override_item("浏览器端到端测试", "i-route", override,
                                "browserTest") if browser else None
        if browser and item:
            manual = [to_text(entry) for entry
                      in (browser.get("manualSteps") or [])
                      if to_text(entry).strip()]
            if manual:
                extra = "用户手动完成的步骤：%s" % "、".join(manual)
                item["text"] = ("%s；%s" % (item.get("text"), extra)
                                if item.get("text") else extra)
            functional.append(item)
        else:
            functional.append(_v_item(
                "浏览器端到端测试", "i-route", 0, 1, tag="未执行", tone="gray",
                text=_text(browser_conditions.get("note"))
                or "本次没有浏览器端到端产物（项目没有 UI，或这一轮没跑）"))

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
    # **页面的说明文字是纯文本** —— 不留 Markdown 反引号与加粗（会露出来）。
    condition_text = condition_text.replace("`", "").replace("**", "")
    if condition_text and pending_resources:
        functional.append(_v_item(
            "测试前置条件", "i-flow", 0, 1, tag="资源未就绪", tone="red",
            text=condition_text))
    elif condition_text:
        functional.append(_v_item(
            "测试前置条件", "i-flow", 1, 1, tag="已提供", tone="green",
            text=condition_text))
    else:
        functional.append(_v_item(
            "测试前置条件", "i-flow", 0, 1, tag=NOT_PROVIDED, tone="gray",
            text="没有记录启动方式 / 权限控制 / 认证信息 / 环境资源 —— "
                 "测试节点开始前问一次用户并写进 review/test-targets.json"))

    # **测试方案** —— 跑之前定下的「测什么、怎么算通过、哪些不测」。
    plan = delivery.test_plan_section(model)
    if plan:
        headings = "、".join(plan.get("headings") or [])
        functional.append(_v_item(
            "测试方案", "i-doc", 1, 1, tag="已提供", tone="green",
            text="review/test-plan.md%s" % ("：%s" % headings if headings else ""),
            evidence="review/test-plan.md"))
    else:
        functional.append(_v_item(
            "测试方案", "i-doc", 0, 1, tag=NOT_PROVIDED, tone="gray",
            text="没有 review/test-plan.md —— 测试节点开始前把"
                 "「测什么 / 判定标准 / 排除项 / 回归范围 / 阻塞项」写下来"))

    # **未执行用例** —— 因资源没建好等原因没跑的用例，逐条有原因。
    skipped = delivery.skipped_tests_section(override)
    if skipped:
        cases = skipped.get("cases") or []
        reasons = []
        for entry in cases:
            reason = to_text(entry.get("reason") or "").strip()
            if reason and reason not in reasons:
                reasons.append(reason)
        text = "%d 条未执行" % len(cases)
        if reasons:
            text += "；%s" % "；".join(reasons[:3])
        functional.append(_v_item(
            "未执行用例", "i-route", 0, max(len(cases), 1),
            tag="%d 条" % len(cases), tone="amber", text=text,
            evidence="review/evidence/skipped-tests.json"))

    # ── 非功能性验证 ────────────────────────────────────────────────
    # **口径：对代码问题的判断** —— 静态规则检出、独立评审意见、性能隐患。
    # 编译 / 单测 / 覆盖率验证的是实现本身，归功能性（见上）。
    if not delivery.evidence_hidden(override, "static"):
        if review.get("scanBlocked"):
            nonfunctional.append(_v_item(
                "静态规则检查", "i-shield", 0, 1, tag="未真正检视", tone="gray",
                text="改动定了 %d 个文件，但一个都没真正扫到"
                     "（未检视不代表没问题）"
                     % _int(review.get("filesInScopeCount")),
                evidence=review_evidence))
        elif scope in ("clean", "unavailable"):
            nonfunctional.append(_v_item(
                "静态规则检查", "i-shield", 0, 1, tag="未真正检视", tone="gray",
                text=("工作区没有未提交改动" if scope == "clean"
                      else "不是 git 仓库，或 git 不可用"),
                evidence=review_evidence))
        else:
            total = len(findings)
            detail = "严重 %d / 高 %d / 中 %d / 低 %d" % (
                _int(severity_counts.get("critical")), _int(severity_counts.get("high")),
                _int(severity_counts.get("medium")), _int(severity_counts.get("low")))
            nonfunctional.append(_v_item(
                "静态规则检查", "i-shield", 1, 1,
                tag=("%d 项问题" % total) if total else "未检出",
                tone="red" if total else "green",
                text="%d 条规则扫描 %d 个文件 · %s" % (
                    _int(review.get("rulesTotal")), _int(review.get("scannedFiles")), detail),
                evidence=review_evidence))

    for label, icon, key, hideable in (
            ("独立代码评审", "i-user", "independentReview", True),
            ("性能与压力测试", "i-clock", "performance", False)):
        item = _v_override_item(label, icon, override, key, hideable=hideable)
        if item:
            nonfunctional.append(item)

    # **功能性篇内顺序：先需求，再代码，最后前端** —— 需求侧在前
    # （验收 / 场景 / 追溯），代码实现验证居中（编译 / 单测 / 覆盖率），
    # 前端与联调随后（E2E / 浏览器端到端），测试组织项殿后
    # （范围 / 前置 / 方案 / 未执行）。**顺序即口径** —— 与篇说明、
    # 0.4 的口径句说的是同一件事。
    order = ["验收标准落实", "业务场景验证", "需求追溯",
             "编译构建", "单元测试", "变更行覆盖率",
             "E2E 测试", "浏览器端到端测试", "真实环境联调",
             "测试范围", "测试前置条件", "测试方案", "未执行用例"]
    functional.sort(key=lambda item: order.index(item["name"])
                    if item["name"] in order else len(order))

    rows = []
    for label, items in (("功能性验证", functional), ("非功能性验证", nonfunctional)):
        for item in items:
            item["group"] = label
            if item.get("tag") == "不适用":
                # 不适用不进已验证 / 未验证的合计。
                item["done"], item["total"], item["percent"] = 0, 0, 0
            item["mark"] = _v_mark(item)
            rows.append(item)
    done = sum(item.get("done") or 0 for item in rows)
    pending = sum((item.get("total") or 0) - (item.get("done") or 0) for item in rows)
    return {"rows": rows, "total": len(rows), "done": done, "pending": pending}


def _v_mark(item):
    """结果列的档位 —— 全部验证通过才打钩；检出问题算未通过。"""
    if item.get("tag") == "不适用":
        return "na"
    # **口径类条目不进"验证"口径** —— 比如「Test 节点选择」说明的是这轮跑哪些节点，
    # 它没有被验证与否可言；标成「不适用」，计数列也会留空。
    if item.get("informational"):
        return "na"
    total = item.get("total") or 0
    done = item.get("done") or 0
    if total and done >= total and item.get("tone") != "red":
        return "pass"
    if item.get("tone") == "red":
        return "fail"
    if done > 0:
        return "partial"
    return "none"


def _rule_row(rule_id, rule_name, check, result, scope, findings):
    """一条检查项的检视结论 —— 验没验 / 几个问题 / 未验证原因。"""
    check_id = _text(check.get("id"))
    dimension = normalize_dimension(check.get("dimension"))
    hits = 0
    done = 0
    reason = ""
    if result is None:
        if scope == "clean":
            reason = "工作区没有未提交改动，本轮未真正检视"
        elif scope == "unavailable":
            reason = "不是 git 仓库或 git 不可用，本轮未真正检视"
        else:
            reason = "本轮没有这条规则的执行记录"
    else:
        status = _text(result.get("status"))
        scanned = _int(result.get("filesScanned"))
        matched = [item for item in (result.get("checks") or [])
                   if isinstance(item, dict) and _text(item.get("id")) == check_id]
        if matched:
            hits = _int(matched[0].get("findings"))
        elif check_id == rule_id:
            # 结果没带检查项清单时的规则级行 —— 数这条规则的全部问题
            hits = len([item for item in findings
                        if _text(item.get("ruleId")) == rule_id])
        else:
            hits = len([item for item in findings
                        if _text(item.get("ruleId")) == rule_id
                        and _text(item.get("checkId")) == check_id])
        if status == "skip":
            reason = _text(result.get("message")) or "规则被跳过，未执行"
        elif status == "error":
            reason = _text(result.get("message")) or "规则执行失败"
        elif not scanned:
            reason = "本次没有适用文件，规则未真正扫到代码"
        else:
            done = 1
    return {
        "id": check_id, "name": _text(check.get("name")) or check_id,
        "desc": _text(check.get("description")),
        "ruleId": rule_id, "ruleName": rule_name,
        "dimension": dimension, "dimensionLabel": dimension_name(dimension),
        "blocking": is_blocking(dimension),
        "issues": hits, "done": done, "total": 1,
        "mark": ("fail" if hits else "pass") if done else "none",
        "reason": reason,
    }


def _browser_case_rows(model):
    """0.6 浏览器端到端用例清单 —— 逐条：页面 / 截图 / 结论。

    **与正文（``delivery._sec_browser_case_list``）同源** ——
    页面组件与落盘 Markdown 各写一份必然漂。

    **没有「遮挡」「可用性」这类自检栏** —— 插件没有视觉能力，判不出遮挡；
    「画面别被挡住」「截图里要有真实数据」是宿主 agent 截图时就该满足的
    （提示词里的要求），报告只呈现它交上来的结论。
    """
    from . import delivery
    override = model.get("override") or {}
    if delivery.evidence_hidden(override, "browserTest"):
        return {"cases": [], "hidden": True}
    browser = delivery.override_section(override, "browserTest")
    cases = []
    for index, case in enumerate(delivery.browser_cases(model) or [], 1):
        if not isinstance(case, dict):
            continue
        shot = _text(case.get("shot") or "").strip()
        relative = ""
        if shot:
            try:
                from . import shots
                relative = shots.resolve(shot, _text(model.get("featureDir") or ""))
            except Exception:
                relative = ""
        cases.append({
            "index": index,
            "name": _text(case.get("name") or "").strip(),
            "status": _text(case.get("status") or "").strip(),
            "page": _text(case.get("page") or "").strip(),
            "shot": shot,
            "relative": relative,
        })
    manual = []
    if isinstance(browser, dict):
        manual = [_text(item) for item in (browser.get("manualSteps") or [])
                  if _text(item).strip()]
    status = ""
    if isinstance(browser, dict):
        status = _text(browser.get("status") or "").strip()
    return {"cases": cases, "hidden": False, "manual": manual, "status": status}


def _recorded_rule_scope(review):
    """这次检视**实际用的规则范围** —— 页面按它决定规则清单。

    **优先用产物里记下的范围**（``review.ruleScope``）：报告页可能由
    ``refresh_report.py`` 在另一个进程里重渲染，那时候配置文件有没有被改过
    都不一定；产物里记的是这次扫描的真实口径。

    老产物没有这个字段（升级前跑的）→ 退回当前配置（默认 ``all``）。
    """
    from . import rules as rule_packages
    recorded = to_text((review or {}).get("ruleScope") or "").strip()
    if recorded:
        return recorded
    return rule_packages.resolve_scope()


def _rule_rows(model):
    """6.2 规则级检视表 —— 一个类别下每条检查项各占一行。

    验没验看**这条规则本轮真的扫到文件没有**：扫到了，它的每个检查项都算验过
    （0 命中打钩、有命中记未通过）；没扫到 / 跳过 / 执行失败 / 没有执行记录，
    都算未验证并写明原因。规则清单以规则包注册表为准，结果里多出来的规则也列。

    **注册表按本次开放范围取** —— 只开放了部分规则时，页面上就只列这些规则；
    没开的规则不是"未验证"，而是压根不在这轮范围内。
    """
    from . import rules as rule_packages
    review = model.get("review") or {}
    results = [item for item in (review.get("rules") or [])
               if isinstance(item, dict)]
    scope = to_text(review.get("scope") or "changed")
    findings = model.get("findings") or []
    by_rule = dict((_text(item.get("ruleId")), item) for item in results)
    loaded = rule_packages.load_rule(scope=_recorded_rule_scope(review))
    registry_ids = set(rule["id"] for rule in loaded)

    rows = []
    seen = set()

    def append(rule_id, rule_name, check, result):
        seen.add((rule_id, _text(check.get("id"))))
        rows.append(_rule_row(rule_id, rule_name, check, result, scope, findings))

    for rule in loaded:
        result = by_rule.get(rule["id"])
        for check in rule["checks"]:
            append(rule["id"], rule["name"], check, result)
    for result in results:
        rule_id = _text(result.get("ruleId"))
        rule_name = _text(result.get("ruleName")) or rule_id
        checks = [item for item in (result.get("checks") or [])
                  if isinstance(item, dict)]
        if checks:
            for check in checks:
                if (rule_id, _text(check.get("id"))) not in seen:
                    append(rule_id, rule_name, check, result)
        elif rule_id not in registry_ids and (rule_id, rule_id) not in seen:
            append(rule_id, rule_name,
                   {"id": rule_id, "name": rule_name, "description": "",
                    "dimension": result.get("dimension")}, result)
    return rows


def _dimension_rule_counts(rule_scope=None):
    """每个维度有多少条检查项 —— 用来分「有规则未命中」与「本类无规则」。

    **口径来自规则注册表**（``rules.load_rule()``），不是从报告里的命中数反推 ——
    反推只能知道「命中过」，不知道「本来有多少条规则」。

    ``rule_scope`` 跟 ``_rule_rows`` 用同一份：本轮没开放的维度算
    「本类无规则覆盖」（**根本没查**），不能写成「有规则未命中」（查过没问题）。
    """
    from . import rules as rule_packages
    counts = {}
    try:
        loaded = rule_packages.load_rule(scope=rule_scope)
    except Exception:
        return counts
    for rule in loaded:
        for check in rule.get("checks") or []:
            dimension = normalize_dimension(check.get("dimension"))
            counts[dimension] = counts.get(dimension, 0) + 1
    return counts


def _quality(model):
    """验证卡片 + 维度覆盖 + 问题清单。"""
    from . import delivery
    review = model.get("review") or {}
    override = model.get("override") or {}
    severity_counts = review.get("severityCounts") or {}
    scope = to_text(review.get("scope") or "changed")
    findings = model.get("findings") or []

    cards = []
    feature_dir = to_text(model.get("featureDir") or "")
    repo_root = to_text(model.get("repoRoot") or "")
    # 证据位上只放**真实存在**的文件 —— 检视产物没落盘就不写文件名。
    review_evidence = delivery.real_evidence("review/review.json", feature_dir, repo_root)

    # 静态规则检查
    if review.get("scanBlocked"):
        if not delivery.evidence_hidden(override, "static"):
            cards.append({
                "name": "静态规则检查", "icon": "i-shield", "tag": "未真正检视",
                "tone": "gray",
                "text": "改动定了 %d 个文件，但一个都没真正扫到"
                        "（未检视不代表没问题）"
                        % _int(review.get("filesInScopeCount")),
                "evidence": review_evidence,
            })
    elif scope in ("clean", "unavailable"):
        if not delivery.evidence_hidden(override, "static"):
            cards.append({
                "name": "静态规则检查", "icon": "i-shield", "tag": "未真正检视",
                "tone": "gray",
                "text": ("工作区没有未提交改动" if scope == "clean"
                         else "不是 git 仓库，或 git 不可用"),
                "evidence": review_evidence,
            })
    else:
        total = len(findings)
        detail = "严重 %d / 高 %d / 中 %d / 低 %d" % (
            _int(severity_counts.get("critical")), _int(severity_counts.get("high")),
            _int(severity_counts.get("medium")), _int(severity_counts.get("low")))
        if not delivery.evidence_hidden(override, "static"):
            cards.append({
                "name": "静态规则检查", "icon": "i-shield",
                "tag": "%d 项问题" % total if total else "未检出",
                "tone": "red" if total else "green",
                "text": "%d 条规则扫描 %d 个文件 · %s" % (
                    _int(review.get("rulesTotal")), _int(review.get("scannedFiles")), detail),
                "evidence": review_evidence,
            })

    # 补写证据的六类 —— 与原型一致：六张卡片，顺序固定。
    # 本项目声明「不适用」的类别**整张卡片都不出现**（不是"未提供"）。
    icons = {
        "compile": "i-code", "unitTest": "i-test", "e2eTest": "i-route",
        "integration": "i-flow", "independentReview": "i-user",
    }
    for key, label in delivery.visible_evidence_classes(override, EVIDENCE_CLASSES):
        if key == "static":
            continue
        section = delivery.override_section(override, key)
        if section:
            # 框内三件套：**标题 / 短状态标签 / 原因正文**，证据引用单独一行。
            # 原因必须落在框里 —— 标签只放"通过 / 未提供"这类短词，
            # 长解释塞进标签会把卡片撑变形。
            raw_status = delivery.status_of(section)
            status, reason = _split_status(raw_status)
            raw_evidence = delivery.evidence_of(section)
            if raw_evidence == NOT_PROVIDED:
                raw_evidence = ""
            ref, note = _split_evidence(raw_evidence)
            why = _join_reason(reason, note)
            if not why:
                why = "本次流程只记录了结果，没有写明原因"
            cards.append({
                "name": label, "icon": icons.get(key, "i-check"),
                "tag": status or NOT_PROVIDED,
                "tone": _evidence_tone(status),
                "text": why,
                "evidence": ref,
            })
        else:
            cards.append({
                "name": label, "icon": icons.get(key, "i-check"),
                "tag": NOT_PROVIDED, "tone": "gray",
                "text": "本次流程没有提供该项证据，不据此判断场景已覆盖",
                "evidence": "",
            })

    # 维度覆盖 —— **三态**：
    #   ① 检出了问题      → 「N 项问题」；
    #   ② 有规则、没命中  → 「0 项 · 有规则未命中」（**验过了，没问题**）；
    #   ③ 这一类没规则    → 「0 项 · 本类无规则覆盖」（**根本没查**）。
    # 早先②③都写成「未覆盖规则」，读者分不清「查过没问题」与「没查」。
    rule_checks = _dimension_rule_counts(_recorded_rule_scope(review))
    dimensions = []
    for item in model.get("dimensions") or []:
        count = _int(item.get("count"))
        dimension_id = _text(item.get("id"))
        has_rules = rule_checks.get(dimension_id, 0) > 0
        if count:
            result = "%d 项问题" % count
            mark = "fail"
            done = 1
        elif has_rules:
            result = "0 项 · 有规则未命中"
            mark = "pass"
            done = 1
        else:
            result = "0 项 · 本类无规则覆盖"
            mark = "none"
            done = 0
        dimensions.append({
            "id": dimension_id,
            "name": _text(item.get("name")),
            "count": count,
            "result": result,
            "nature": "违反即不得合入" if item.get("blocking") else "不阻断合入",
            "natureTone": "red" if item.get("blocking") else "gray",
            "desc": _text(item.get("desc")),
            # 与 0.4 同口径：检出问题 = 验过但未通过；没有规则覆盖 = 未验证。
            "mark": mark,
            "done": done,
            "total": 1,
        })

    # 问题清单
    issues = []
    for index, finding in enumerate(findings):
        severity = _text(finding.get("severity")).lower() or "info"
        location = join_location(finding.get("path"), finding.get("line"))
        issues.append({
            "index": index,
            "severity": severity,
            "severityLabel": SEVERITY_LABEL.get(severity, severity),
            "severityTone": _severity_tone(severity),
            "dimension": _text(finding.get("dimensionName")),
            "title": _text(finding.get("title")),
            "location": location,
            "rule": _text(finding.get("ruleName")),
            "detail": _text(finding.get("detail")),
            "suggestion": _text(finding.get("suggestion")),
            "evidence": _text(finding.get("evidence")),
        })

    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "info": 0}
    for issue in issues:
        key = issue["severity"]
        if key in counts:
            counts[key] += 1

    return {
        "cards": cards,
        "verification": _verification_table(model),
        "dimensions": dimensions,
        "ruleRows": _rule_rows(model),
        "issues": issues,
        "issueCounts": counts,
        "rulesTotal": _int(review.get("rulesTotal")),
        "scannedFiles": _int(review.get("scannedFiles")),
        "dimensionTotal": len(dimensions),
        "issueTotal": len(issues),
        "scopeNote": ("静态规则覆盖不到业务逻辑、并发与全部安全风险"
                      if scope not in ("clean", "unavailable")
                      else "本次没有对代码做出任何判断"),
    }


def _test_nodes(model):
    """「Test 节点执行情况」—— 五个 Test 节点逐个：口径 + 实际跑没跑。

    **为什么要单列一块** —— 「Test 节点选择」那一行说的是**口径**
    （这轮选了哪些节点）；读者真正想知道的是「**实际跑了哪些、跳过了哪些**」。
    两个都要有：口径说启用、实际没跑的节点，报告上必须看得出来。
    """
    from . import testnodes
    feature_dir = _text(model.get("featureDir") or "")
    rows = testnodes.node_rows(feature_dir, model.get("sections") or [])
    return {
        "rows": rows,
        "summary": testnodes.summary_line(rows),
        "total": len(rows),
    }


def _stages(model):
    """各阶段总结 —— 结论、要点与正文。

    **正文也要露出来**：节点总结的 markdown 以前只被用来抽"遗留 / 待确认"，
    结论本身没人看得到；页面是给人看的，那段话就该在页面上。
    """
    from . import delivery
    stages = []
    for section in model.get("sections") or []:
        label = _text(section.get("label") or section.get("key") or "")
        stages.append({
            "label": label,
            "headline": _text(section.get("headline") or ""),
            "keyPoints": [_text(point) for point in (section.get("keyPoints") or [])],
            # **正文里的「见 X.Y」也变成可点的链接** —— 节点总结里
            # 提到别的章节时，点一下就能跳过去（落盘的 Markdown 里是纯文字）。
            "markdown": delivery.linkify_refs_text(section.get("markdown") or ""),
            "artifacts": [_text(item) for item in (section.get("artifacts") or [])],
            "storedAt": _text(section.get("storedAt") or ""),
            "gitHead": _text(section.get("gitHead") or ""),
        })
    return stages


def _evidence_tone(status):
    text = _text(status)
    if not text:
        return "gray"
    if "未" in text or "不" in text:
        return "gray"
    if "失败" in text or "FAIL" in text.upper():
        return "red"
    return "green"


def _severity_tone(severity):
    if severity == "critical":
        return "red"
    if severity == "high":
        return "red"
    if severity == "medium":
        return "amber"
    if severity == "low":
        return "blue"
    return "gray"


# ── 组装 ─────────────────────────────────────────────────────────────────


def _timeline_view(feature_dir):
    from . import evidence
    from . import timeline
    items = []
    for raw in timeline.entries(feature_dir):
        step = evidence.redact_text(raw.get("step") or "")
        detail = evidence.redact_text(raw.get("detail") or "")
        log_path = _text(raw.get("logPath") or "")
        if not log_path:
            match = re.search(r"完整输出：([^）)]+)", detail)
            log_path = _text(match.group(1)) if match else ""
        log = evidence.file_metadata(feature_dir, log_path, "命令日志") if log_path else None
        try:
            duration = round(float(raw.get("durationSeconds") or 0), 1)
        except (TypeError, ValueError):
            duration = 0.0
        items.append({"step": step, "phase": _text(raw.get("phase") or "other"),
                      "status": _text(raw.get("status") or "unknown"),
                      "durationSeconds": duration,
                      "startedAt": _text(raw.get("startedAt") or ""),
                      "endedAt": _text(raw.get("endedAt") or ""),
                      "detail": detail, "log": log})
    phases = {}
    for item in items:
        phase = phases.setdefault(item["phase"], {"phase": item["phase"],
                                                  "durationSeconds": 0.0, "count": 0})
        phase["durationSeconds"] += item["durationSeconds"]
        phase["count"] += 1
    phase_rows = sorted(phases.values(), key=lambda item: -item["durationSeconds"])
    total = round(sum(item["durationSeconds"] for item in items), 1)
    maximum = max([item["durationSeconds"] for item in phase_rows] or [0])
    for item in phase_rows:
        item["percent"] = round(item["durationSeconds"] * 100 / maximum, 1) if maximum else 0
    return {"entries": items, "phases": phase_rows, "totalSeconds": total,
            "running": len([item for item in items if item["status"] == "running"])}


def _checks_view(feature_dir, model):
    from . import evidence
    from . import services
    checks = []
    for relative, label in (("review/preflight-check.json", "测试前置检查"),
                            ("review/selfcheck.json", "证据自检")):
        payload = read_json(os.path.join(feature_dir, relative)) if feature_dir else None
        payload = payload if isinstance(payload, dict) else {}
        problems = []
        for item in payload.get("problems") or []:
            if not isinstance(item, dict):
                continue
            problems.append({"level": _text(item.get("level") or "warn"),
                             "area": _text(item.get("area") or ""),
                             "message": evidence.redact_text(item.get("message") or "")})
        notes = []
        for item in payload.get("notes") or []:
            if isinstance(item, dict):
                notes.append({"area": _text(item.get("area") or ""),
                              "message": evidence.redact_text(item.get("message") or "")})
        # **开跑前与收工写同一个文件** —— 标签上标清是哪一轮的结果，
        # 否则读者会把「开跑前查过了」当成「收工也查过了」。
        run_kind = _text(payload.get("runKind") or "")
        if relative.endswith("preflight-check.json"):
            if run_kind == "finish":
                label = u"%s（收工）" % label
            elif run_kind == "before-run":
                label = u"%s（开跑前）" % label
        checks.append({"label": label, "path": relative,
                       "available": bool(payload),
                       "checkedAt": _text(payload.get("checkedAt") or ""),
                       "runKind": run_kind,
                       "problems": problems, "notes": notes})
    registry = services.load_registry(feature_dir) if feature_dir else {}
    service_rows = []
    for item in services.services_of(registry):
        service_rows.append({
            "name": _text(item.get("name") or ""),
            "status": _text(item.get("status") or ""),
            "ready": item.get("ready") is True,
            "pid": item.get("pid") or "",
            "startedAt": _text(item.get("startedAt") or ""),
            "stoppedAt": _text(item.get("stoppedAt") or ""),
            "stopReason": evidence.redact_text(item.get("stopReason") or ""),
            "error": evidence.redact_text(item.get("error") or ""),
            "log": evidence.file_metadata(feature_dir, item.get("log") or "", "服务日志")
            if item.get("log") else None,
        })
    override = model.get("override") or {}
    from . import delivery
    env = delivery.override_section(override, "envProbe") or {}
    resources = []
    for item in env.get("resources") or []:
        if not isinstance(item, dict):
            continue
        resources.append({"name": _text(item.get("name") or ""),
                          "type": _text(item.get("type") or ""),
                          "ready": item.get("ready") is True,
                          "method": evidence.redact_text(item.get("method") or ""),
                          "detail": evidence.redact_text(item.get("detail") or "")})
    return {"checks": checks, "services": service_rows,
            "resources": resources, "envCheckedAt": _text(env.get("checkedAt") or "")}


def _test_cases_view(model):
    from . import evidence
    groups = evidence.test_case_details(_text(model.get("featureDir") or ""),
                                        _text(model.get("repoRoot") or ""))
    for group in groups:
        for item in group["cases"]:
            item["message"] = evidence.redact_text(item.get("message") or "")
            item["detail"] = evidence.redact_text(item.get("detail") or "")
    return groups


def _ab_view(model):
    from . import delivery
    from . import evidence
    section = delivery.override_section(model.get("override") or {}, "differentialTest")
    if not isinstance(section, dict):
        return None
    comparisons = section.get("comparisons") or []
    if not isinstance(comparisons, list) or not comparisons:
        return None
    timing = section.get("timing") or {}
    slower_names = set(_text(item.get("name") or "")
                       for item in timing.get("slower") or [] if isinstance(item, dict))
    threshold = _number(timing.get("thresholdPct") or 20)
    rows = []
    for item in comparisons:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name") or "")
        details = []
        for diff in item.get("bodyDiffDetails") or []:
            if not isinstance(diff, dict):
                continue
            details.append({"path": _text(diff.get("path") or ""),
                            "old": evidence.redact_text(diff.get("old")),
                            "new": evidence.redact_text(diff.get("new"))})
        try:
            delta = float(item.get("deltaPct") or 0)
        except (TypeError, ValueError):
            delta = 0.0
        old_ms = _ms_list(item.get("oldMs"))
        new_ms = _ms_list(item.get("newMs"))
        maximum = max(old_ms + new_ms + [1])
        rows.append({
            "name": name,
            "method": _text(item.get("method") or ""),
            "path": _text(item.get("path") or ""),
            "oldStatus": item.get("oldStatus") or 0,
            "newStatus": item.get("newStatus") or 0,
            "bodyEqual": item.get("bodyEqual") is True,
            "diffFields": [_text(value) for value in item.get("bodyDiffFields") or []],
            "diffTotal": _int(item.get("bodyDiffTotal") or len(details)),
            "diffs": details,
            "oldError": evidence.redact_text(item.get("oldError") or ""),
            "newError": evidence.redact_text(item.get("newError") or ""),
            "oldMs": old_ms, "newMs": new_ms,
            "oldMedianMs": _number(item.get("oldMedianMs")),
            "newMedianMs": _number(item.get("newMedianMs")),
            "deltaPct": delta,
            "slower": name in slower_names or delta >= float(threshold),
            "oldBars": [round(value * 100 / maximum, 1) for value in old_ms],
            "newBars": [round(value * 100 / maximum, 1) for value in new_ms],
        })
    return {"rows": rows, "outcome": _text(section.get("outcome") or ""),
            "reason": evidence.redact_text(section.get("reason") or ""),
            "thresholdPct": threshold,
            "skipped": section.get("skipped") or []}


def _number(value):
    try:
        return round(float(value or 0), 1)
    except (TypeError, ValueError):
        return 0.0


def _ms_list(value):
    """耗时字段 → 数字列表。

    **两种形状都收** —— 插件自己写的是**列表**（``abcompare.py`` 的
    ``old_ms`` / ``new_ms``），但人工 / agent 手写的
    ``review/evidence/differential-test.json`` 常写成**单个数字**。
    以前这里直接迭代，旧写法会抛 ``'int' object is not iterable`` ——
    报告页在落盘阶段崩掉，**整轮 280 秒白跑**（review.json 与 summary.json
    已落盘，只有报告页与交付产物没出来）。

    现在：标量 → 单元素列表；列表 → 逐项转数字（非数字项丢弃）；
    ``None`` / 空 → 空列表。
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [_number(item) for item in value
                if isinstance(item, (int, float)) and not isinstance(item, bool)]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [_number(value)]
    return []


def _evidence_path(raw):
    text = _text(raw)
    match = re.search(r"!\[[^\]]*\]\(([^)]+)\)", text)
    if match:
        return match.group(1)
    match = re.search(r"`([^`]+)`", text)
    return match.group(1) if match else text


def _evidence_index(model):
    """证据索引与证据中心共用：保留缺失项，同时给实际文件附元数据。"""
    from . import delivery
    from . import evidence
    feature_dir = _text(model.get("featureDir") or "")
    catalog = evidence.evidence_catalog(feature_dir)
    by_path = dict((item["path"], item) for item in catalog)
    rows = []
    seen = set()
    for raw, desc, state in delivery.evidence_index_rows(model):
        path = _evidence_path(raw)
        meta = by_path.get(path) or evidence.file_metadata(feature_dir, path, desc)
        rows.append({"path": path, "description": desc, "state": state, "file": meta})
        seen.add(path)
    for item in catalog:
        if item["path"] in seen:
            continue
        rows.append({"path": item["path"], "description": item["description"],
                     "state": "存在", "file": item})
    return {"rows": rows}


def _chapter_counts(model):
    """各章的角标数字 —— 只标要紧的（要人动手的）。"""
    from . import delivery
    quality = model.get("quality") or {}
    review = model.get("review") or {}
    issue_counts = quality.get("issueCounts") or review.get("severityCounts") or {}
    requirements = model.get("requirements") or {}
    criteria = model.get("criteria") or []
    pending_requirements = _int(requirements.get("pending"))
    if criteria:
        pending_requirements = len([item for item in criteria
                                    if _text(item.get("status")) not in ("通过", "未通过")])
    return {
        "CH 02": pending_requirements,
        "CH 06": _int(issue_counts.get("critical")) + _int(issue_counts.get("high")),
        "CH 13": len(delivery.pending_items(model)),
    }


CHAPTER_COUNT_LABELS = {
    "CH 02": "手工验证",
    "CH 06": "严重/高",
    "CH 13": "待确认",
}


def _outline(model):
    """篇 → 章 → 小节 的导航树（报告页侧栏用）。

    **结构来自 ``delivery.py`` 的交付模型** —— 页面与 Markdown 同源，
    不会出现"页面一套章节、文档另一套章节"。
    """
    counts = _chapter_counts(model)
    parts = []
    for part in model.get("outline") or []:
        chapters = []
        for chapter in part.get("chapters") or []:
            chapters.append({
                "no": chapter.get("no") or "",
                "title": chapter.get("title") or "",
                "lead": chapter.get("lead") or "",
                "count": counts.get(chapter.get("no") or "", 0),
                "countLabel": CHAPTER_COUNT_LABELS.get(chapter.get("no") or "", "项"),
                # **章级一句话结论** —— 篇级总览用（正文原句抽取）。
                "headline": chapter.get("headline") or {"text": "", "from": ""},
                # **正文必须带过来** —— 页面的小节正文就是交付模型里那份
                # Markdown；导航树只留标题的话，页面上就只有小节名没有事实。
                "sections": [
                    {"no": item.get("no") or "", "title": item.get("title") or "",
                     "state": item.get("state") or "", "gap": bool(item.get("gap")),
                     "lines": item.get("lines") or [],
                     "markdown": item.get("markdown") or ""}
                    for item in (chapter.get("sections") or [])
                ],
                "subsections": [
                    {"no": item.get("no") or "", "title": item.get("title") or "",
                     "state": item.get("state") or "", "gap": bool(item.get("gap")),
                     "lines": item.get("lines") or [],
                     "markdown": item.get("markdown") or ""}
                    for item in (chapter.get("subsections") or [])
                ],
            })
        parts.append({
            "no": part.get("no") or "",
            "title": part.get("title") or "",
            "desc": part.get("desc") or "",
            "lead": part.get("lead") or "",
            "chapters": chapters,
        })
    return parts


def build_overview(model):
    """把交付模型翻译成页面要的形状。"""
    model = model or {}
    quality = _quality(model)
    changes = _changes(model)
    attention = _attention(model)

    # 侧栏的角标：需求与验收 → 待确认数；质量与验证 → 严重 + 高
    issue_counts = quality["issueCounts"]
    attention_count = _int(issue_counts.get("critical")) + _int(issue_counts.get("high"))

    view = {
        "hero": _hero(model),
        "metrics": _metrics(model),
        "attention": attention,
        "attentionTotal": len(attention),
        "coverage": _coverage(model),
        "requirements": _requirements(model),
        "changes": changes,
        "quality": quality,
        "stages": _stages(model),
        # **五个 Test 节点逐个的执行情况** —— 口径与实况分开说。
        "testNodes": _test_nodes(model),
        # **证据索引** —— 11.3 的表，页面与正文共用一份。
        "evidenceIndex": _evidence_index(model),
        "runtime": {
            "timeline": _timeline_view(_text(model.get("featureDir") or "")),
            "checks": _checks_view(_text(model.get("featureDir") or ""), model),
            "testCases": _test_cases_view(model),
            "ab": _ab_view(model),
        },
        # **浏览器端到端用例清单** —— 0.6 逐条：页面 / 截图 / 结论。
        "browserCases": _browser_case_rows(model),
        # **feature 目录** —— 页面要把截图证据**直接内嵌出来**，
        # 得知道图相对页面（页面在 feature 目录根上）在哪里。
        "featureDir": _text(model.get("featureDir") or ""),
        "repoRoot": _text(model.get("repoRoot") or ""),
        "nav": [
            {"index": "01", "id": "overview", "label": "交付总览", "count": 0},
            {"index": "02", "id": "requirements", "label": "需求与验收",
             "count": _requirements(model)["pending"]},
            {"index": "03", "id": "changes", "label": "变更与影响", "count": 0},
            {"index": "04", "id": "quality", "label": "质量与验证", "count": attention_count},
        ],
    }
    # **篇 → 章 → 小节 的树** —— 报告页侧栏与正文按它走。
    view["outline"] = _outline(model)
    return view
