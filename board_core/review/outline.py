# -*- coding: utf-8 -*-
"""**报告的章节结构 —— 唯一真源。**

目录文档（``docs/AI代码交付可信报告-章节清单.md``）与生成器（``delivery.py``）
**共用这一份定义** —— 文档说的 4 篇 / 13 章 / 55 小节 / 0 子项，与报告实际长出来的
结构逐条对得上，不会各写一份而漂。

**三种状态**（决定了报告怎么写这一节）：

- ``ok``      —— 这节有数据，内容由流程自动产出；
- ``partial`` —— 部分覆盖，**明确写出边界**（做了什么、没做什么），不夸大；
- ``gap``     —— 本轮没有采集能力，报告写「未覆盖」，**不写「无问题」**。

**章级能力档位**（开发口径，**不出现在报告产物里**）：

- ``auto``    —— 这章主体能由流程自动产出；
- ``new``     —— 本轮尚无规则或采集通道，整章写「未覆盖」。

只用标准库，**要求 Python 3.7+**。
"""

# ── 篇 ─────────────────────────────────────────────────────────────────────

# (篇号, 篇名, 一句话说明, 警示导语或 None)
#
# **说明位写口径，不写标语** —— 「全局：这次交付的结论……」「需求做到了吗……」这类
# 口号式导语不再出现在报告里：读者要的是结论与事实，不是标语。
# 说明位现在只放**分类口径** —— 「功能性 / 非功能性」到底指哪一类验证，
# 读者在报告里就能看到，不必回头问写报告的人。
# 警示导语（第四位）保留 —— 那是**边界声明**，是事实。
PARTS = [
    ("PART 00", "AI代码可信检测报告", "", None),
    ("PART 01", "功能性验证", "对本次交付的具体功能实现做验证 —— 需求 → 代码 → 前端", None),
    ("PART 02", "非功能性验证", "对代码本身做判断 —— 静态规则 / 独立评审 / 性能压测",
     "并发维度（线程安全、共享状态、锁与事务）与安全的三类检查（注入类、鉴权越权）"
     "本轮有**脚本规则覆盖形态**（写法层面）；语义层面的正确性仍需人工确认 —— "
     "本篇结论不能写成「无问题」。"),
    ("PART 03", "证据与差异", "", None),
]

# ── 章与小节 ───────────────────────────────────────────────────────────────
#
# 每个小节是一个四元组：
#   (小节号, 小节名, 状态, 数据来源键)
#
# ``状态`` 取 ``ok`` / ``partial`` / ``gap``；``数据来源键`` 是 ``delivery.py``
# 里的渲染函数名，``None`` 表示没有来源（按状态给边界声明）。

CHAPTERS = [
    {
        "no": "CH 00",
        "part": "PART 00",
        "title": "交付速览",
        "status": "auto",
        "sections": [
            ("0.1", "项目信息", "ok", "delivery_conclusion"),
            ("0.2", "变更及验证概览", "ok", "metrics"),
            ("0.3", "阻断及风险关注问题", "ok", "attention"),
            ("0.4", "验证覆盖一览", "ok", "coverage_overview"),
            ("0.5", "本次报告对应的代码版本", "ok", "version"),
            # **0.6 浏览器端到端用例清单** —— 0.4 里只有一行「跑没跑」的结论，
            # 截图拍的是哪一页、有没有遮挡，读者在那儿看不到。这里逐条摊开。
            # **编号不重排**（0.1–0.5 原样）—— 同 1.2 / 3.4 / 5.6 的先例。
            ("0.6", "浏览器端到端用例清单", "ok", "browser_case_list"),
            # **0.7 Test 节点执行情况** —— Test 阶段拆成 5 个看板节点后，
            # 读者需要知道这一轮**跑了哪些、跳过了哪些**。
            # **编号不重排**（0.1–0.6 原样）—— 同 1.2 / 3.4 / 5.6 的先例。
            ("0.7", "Test 节点执行情况", "ok", "test_node_execution"),
        ],
    },
    {
        "no": "CH 02",
        "part": "PART 01",
        "title": "需求落实与正确性验证",
        "status": "auto",
        "sections": [
            ("2.1", "验收标准清单", "ok", "acceptance_list"),
            ("2.2", "数据处理逻辑验证", "ok", "data_flow"),
            ("2.3", "正确性验证详细记录", "ok", "correctness_record"),
            ("2.4", "未落实与未验证项", "ok", "unmet"),
        ],
    },
    {
        "no": "CH 03",
        "part": "PART 01",
        "title": "业务场景验证",
        "status": "new",
        # **整章都没有采集能力** —— 章级能力档位（new）已经说明，
        # 不再逐条重复标〔本轮未覆盖〕。
        "whole": True,
        "sections": [
            ("3.1", "业务场景清单", "gap", "scenarios_list"),
            ("3.2", "操作步骤与预期结果", "gap", "scenario_steps"),
            ("3.3", "实际结果与截图证据", "gap", "scenario_actual"),
            # **3.4「业务方确认记录」已删除** —— 插件不代签，人工确认记录
            # 不进报告；后面的编号**不重排**（同 1.2 的先例）。
            ("3.5", "未做场景与原因", "partial", "scenarios_notdone"),
        ],
    },
    {
        "no": "CH 04",
        "part": "PART 01",
        "title": "需求与代码双向追溯",
        "status": "auto",
        # **有采集通道了** —— 映射表走 ``review/evidence/traceability.json``
        # （自动收编），插件**逐条核对代码路径是否真的存在**；
        # 4.3 的「需求外内容」由改动清单与映射求差集**自动算**。
        "whole": True,
        "sections": [
            ("4.1", "需求条目 → 代码位置映射", "ok", "trace_map"),
            ("4.2", "需求覆盖度", "ok", "trace_coverage"),
            ("4.3", "需求外内容检查", "ok", "trace_outofscope"),
            ("4.4", "需求 → 实现 → 验证证据追溯链", "ok", "trace_chain"),
        ],
    },
    {
        "no": "CH 05",
        "part": "PART 01",
        "title": "代码改动清单",
        "status": "auto",
        "sections": [
            ("5.1", "新增文件清单", "ok", "added_files"),
            ("5.2", "修改文件清单", "ok", "modified_files"),
            ("5.3", "复制文件清单", "ok", "copy_files"),
            # **5.4 有数据了** —— git 状态里本来就有删除与重命名，
            # 以前是扫描器把它们丢掉了；现在保留，报告这一节能出清单。
            ("5.4", "删除与迁移文件清单", "ok", "removed_files"),
            ("5.5", "改动波及的入口", "ok", "entry_points"),
            # **5.6「影响边界说明」已删除** —— 边界声明并进 5.5 正文；
            # 后面的编号**不重排**（同 1.2 / 3.4 的先例）。
        ],
    },
    {
        "no": "CH 07",
        "part": "PART 01",
        "title": "完备性",
        "status": "auto",
        # **7.4 幂等** —— 有静态规则（形态层）+ 属性测试证据通道（语义层）。
        "statuses": ["auto"],
        "sections": [
            ("7.1", "代码覆盖检查", "partial", "coverage_check"),
            ("7.2", "边界条件处理", "partial", "boundary_conditions"),
            ("7.3", "异常与错误路径", "ok", "error_paths"),
            ("7.4", "幂等与重复提交", "partial", "idempotency"),
            ("7.5", "死代码与未使用声明", "ok", "dead_code"),
            ("7.6", "已知未覆盖边界", "ok", "known_gaps"),
        ],
    },
    {
        "no": "CH 06",
        "part": "PART 02",
        "title": "代码质量与一致性",
        "status": "auto",
        "sections": [
            ("6.1", "云应用架构转型问题", "ok", "rules_overview"),
            ("6.2", "检视维度覆盖说明", "ok", "dimension_coverage"),
            ("6.3", "问题清单", "ok", "issue_list"),
            ("6.5", "命名一致性", "ok", "naming_consistency"),
            # **6.6 有规则了** —— 配置一致性检查项（占位符、重复键、profile 差异等）。
            ("6.6", "配置一致性", "ok", "config_consistency"),
        ],
    },
    {
        "no": "CH 08",
        "part": "PART 02",
        "title": "并发与性能",
        "status": "auto",
        "sections": [
            # **8.1 / 8.3 有规则了** —— 共享可变状态、事务与锁的形态检查。
            ("8.1", "共享可变状态与线程安全", "ok", "shared_state"),
            ("8.2", "异步与并发执行", "partial", "async_concurrency"),
            ("8.3", "数据库事务与锁", "ok", "transaction"),
            ("8.4", "性能结论边界（无压测证据即写未执行）", "partial", "perf_boundary"),
            ("8.5", "本次未做的性能验证", "partial", "perf_notdone"),
        ],
    },
    {
        "no": "CH 09",
        "part": "PART 02",
        "title": "安全性",
        "status": "auto",
        "statuses": ["auto"],
        "sections": [
            ("9.1", "敏感信息处理", "ok", "sensitive_data"),
            ("9.2", "代码安全", "ok", "code_security"),
            # **9.4 / 9.5 有规则了** —— 鉴权越权、依赖清单与来源核对。
            ("9.4", "鉴权与越权", "ok", "authz"),
            ("9.5", "依赖与供应链", "partial", "dependency_inventory"),
            ("9.6", "架构红线核对", "ok", "architecture_redline"),
        ],
    },
    {
        "no": "CH 10",
        "part": "PART 02",
        "title": "风险与阻断控制",
        "status": "auto",
        # 监控告警、应急回滚、门禁放行三节本轮没有落点，已整节删掉；
        # 本章只保留流程能自动产出的风险控制与阻断项。
        "statuses": ["auto"],
        "sections": [
            ("10.1", "风险控制与阻断项", "ok", "risk_control"),
        ],
    },
    {
        "no": "CH 11",
        "part": "PART 03",
        "title": "可审计性与证据索引",
        "status": "auto",
        "sections": [
            ("11.1", "代码溯源", "ok", "code_trace"),
            ("11.2", "版本管理", "ok", "version_mgmt"),
            ("11.3", "证据索引", "ok", "evidence_index"),
            ("11.4", "开发过程记录", "ok", "process_record"),
        ],
    },
    {
        "no": "CH 12",
        "part": "PART 03",
        "title": "差异清单与遗留",
        "status": "auto",
        "sections": [
            ("12.1", "需求与实现的差异", "ok", "requirement_diff"),
            ("12.2", "与既有实现的差异", "ok", "existing_diff"),
            ("12.3", "遗留项", "ok", "legacy_items"),
            ("12.4", "后续动作", "ok", "next_actions"),
        ],
    },
    {
        "no": "CH 13",
        "part": "PART 03",
        "title": "用户澄清与确认记录",
        "status": "auto",
        "sections": [
            ("13.1", "待用户确认事项", "ok", "pending_user"),
            ("13.2", "澄清记录", "ok", "clarifications"),
            ("13.3", "未答复事项及影响", "ok", "unanswered"),
        ],
    },
]


# ── 查询helper ─────────────────────────────────────────────────────────────


def part_of(chapter_no):
    """章号 → 篇号。"""
    for chapter in CHAPTERS:
        if chapter["no"] == chapter_no:
            return chapter["part"]
    return ""


def part_info(part_no):
    """篇号 → (篇号, 篇名, 说明, 警示导语)。"""
    for item in PARTS:
        if item[0] == part_no:
            return item
    return (part_no, part_no, "", None)


def chapters_of(part_no):
    """某篇下的章（按声明顺序）。"""
    return [item for item in CHAPTERS if item["part"] == part_no]


def chapter_by_no(chapter_no):
    """章号 → 章定义（找不到返回空字典）。"""
    for chapter in CHAPTERS:
        if chapter["no"] == chapter_no:
            return chapter
    return {}


def all_sections():
    """全部小节 —— (章号, 小节号, 小节名, 状态, 来源键)。"""
    rows = []
    for chapter in CHAPTERS:
        for item in chapter.get("sections") or []:
            rows.append((chapter["no"], item[0], item[1], item[2], item[3]))
    return rows


def all_subsections():
    """全部子项 —— (章号, 子项号, 子项名, 状态, 来源键)。"""
    rows = []
    for chapter in CHAPTERS:
        for item in chapter.get("subsections") or []:
            rows.append((chapter["no"], item[0], item[1], item[2], item[3]))
    return rows


def counts():
    """结构计数 —— (篇, 章, 小节, 子项)。"""
    sections = len(all_sections())
    subsections = len(all_subsections())
    return (len(PARTS), len(CHAPTERS), sections, subsections)


def statuses_of(chapter):
    """一章的能力档位（可双档：``["auto", "new"]``）。

    **这是开发口径，不是报告事实** —— 报告产物里不出现这两个词
    （页面、落盘 Markdown、JSON 都不带）。它在代码里只用来回答
    「这一章本轮有没有采集能力」：CH 03 / CH 04 整章没有，
    CH 07 / 09 / 10 各有一处维度没有（幂等 / 安全三类 / 监控与回滚）。
    """
    if not isinstance(chapter, dict):
        return []
    statuses = chapter.get("statuses")
    if isinstance(statuses, (list, tuple)) and statuses:
        return [item for item in statuses if item]
    status = chapter.get("status")
    return [status] if status else []
