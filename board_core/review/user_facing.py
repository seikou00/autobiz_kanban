# -*- coding: utf-8 -*-
"""把"还需要修改或加强"的条目分成**用户看得懂的**与**纯工程内部细节**。

报告页与 Markdown 是**给人看的**：用户读完要知道"事情干好没有、哪些还要我做决定"。
所以条目里那些只有开发才看得懂的内部编号（``QQ-007`` / ``Task 2/3/4``）、
框架机制（``PageHelper`` / ``DataScopeAspect`` / ``Mapper``）、
仓库现状（``src/test`` / ``git status`` / 工作区未提交）不该出现在文档里。

**但信息不能丢** —— 被筛掉的条目原样留在 ``review/review.json`` 的
``summary.overall.todoHidden`` 里，机器随时能查。

## 判定口径

**首选**：agent 自己在总结里用 ``## 待用户确认`` / ``## 需用户决策`` 小节标出来的条目
—— 那是 agent 的判断，最准，一律进文档（见 ``run.py`` 的 ``extract_user_marked``）。

**兜底**（agent 没标时用这里的启发式），四步：

1. ``strip_internal_refs`` —— 先剥掉没有信息量的标记
   （``[规格生成]`` / 行首 ``QQ-007：`` / 行尾 ``（QQ-007）``）；
2. **正面判定**：条目里必须出现**用户该关心的信号**
   （``USER_SIGNALS``：待产品确认 / 留白 / 口径 / 授权给哪个角色 / 越权 / 明文…），
   否则判为纯工程细节 —— 内部编号、框架机制、仓库现状都落在这里；
3. ``clean_clauses`` —— 条目**混着**技术细节时，只摘掉技术的那几句
   （整条丢掉会连"岗位与页大小上限为留白"这种事一起丢）；
4. ``dedupe_by_topic`` —— 同一个话题（授权角色、脱敏、工号口径…）只留一条 ——
   各节点总结常把同一件事各写一遍，文档里重复出现没意义。

判定口径只有这一处；改规则连它一起改。

只用标准库，**要求 Python 3.7+**。
"""

import re

# ── 1. 内部引用：剥掉 ──────────────────────────────────────────────────────
#
# 剥的是**没有信息量的标记**，不是内容 ——
# "[规格生成] QQ-007：权限脚本的授权角色待定" 剥完是
# "权限脚本的授权角色待定"，意思一点没少。

# 行首的 "[需求清洗]" 这类节点前缀
_LABEL_PREFIX = re.compile(r"^\s*[\[【（(]\s*[^\]】）)]{1,12}\s*[\]】）)]\s*")

# 行首的 "QQ-007：" / "REQ-001 " 这类内部编号
_ID_PREFIX = re.compile(
    r"^\s*(?:QQ|REQ|SCN|DEC|API|DATA|FEATURE|TASK)[-_]\w+\s*[:：、]?\s*",
    re.IGNORECASE)

# 行尾的 "（QQ-007）。" 这类回指（后面可能还跟着句号）
_ID_SUFFIX = re.compile(
    r"\s*[\(（]\s*(?:QQ|REQ|SCN|DEC)[-_]\w+\s*[\)）]\s*[。．.、，,；;]?\s*$",
    re.IGNORECASE)

# ── 2. 技术细节的判据（用于逐句清理） ─────────────────────────────────────
#
# 命中任意一条 → 这句是"纯技术"，逐句清理时摘掉。
#
# **只收"只有开发看得懂"的**：内部编号、框架机制、任务编排、仓库与工具现状、
# 内部产出位置。像"权限数据初始化 SQL""响应含哪些字段"这种**用户看得懂也用得上**
# 的，不在这里 —— 误伤比漏报更伤审阅信任。
#
# 这份表是**拿真实条目一条条校过的**（tests/test_review_report.py 的 REAL_ITEMS
# 用例钉住判定结果）—— 加标记前先拿真实条目验一遍，别凭感觉加。

TECH_MARKERS = [
    # 内部编号 / 任务编号
    r"\bQQ-\d+",
    r"\bREQ-\d+",
    r"\bSCN-\d+",
    r"\bDEC-\d+",
    r"\bTask\s*\d",
    r"任务\s*\d+",
    # 框架与框架内部机制
    r"Mapper",
    r"\bService\b",
    r"\bController\b",
    r"\bXML\b",
    r"PageHelper",
    r"startPage",
    r"setReasonable",
    r"PageDomain",
    r"TableSupport",
    r"Convert\.toInt",
    r"DataScope\w*",
    r"BaseEntity",
    r"PageTableDataInfo",
    r"PageInfo",
    # 任务编排与评审流程
    r"依赖[:：]",
    r"串行于",
    r"可并行",
    r"收口",
    r"阻断项",
    r"命名约定",
    # 仓库与工作区现状
    r"src/test",
    r"无测试框架",
    r"不引入测试框架",
    r"自动化断言",
    r"git\s+status",
    r"未跟踪目录",
    r"工作区改动尚未提交",
    r"看板卡片编号",
    r"本地\s*MySQL",
    # 知识库与内部产出位置
    r"知识库",
    r"技术栈差异",
    r"领域依据",
    r"design\s+Context",
    r"spec\.md",
    r"proposal\.md",
    r"plan\.md",
    r"上游\s*`?PRD",
    r"本轮只产出",
    r"未修改[^\n]{0,40}业务代码",
    # "规格阶段不固定角色 ID" 这类**流程阶段**的交代 —— 用户不关心是哪个阶段定的
    r"规格阶段",
    r"计划阶段",
    r"需求阶段",
    r"编码阶段",
]

_TECH_RE = re.compile("|".join(TECH_MARKERS))

# ── 3. 用户该关心的信号（正面判定） ───────────────────────────────────────
#
# 条目里出现任意一条 → 它说的是**用户要决定 / 要知道 / 要担心**的事 → 进文档。
# 没有这些信号的 → 纯工程内部细节 → 不进文档。
#
# 这是**正面**判定而不是"黑名单剔除"：黑名单永远补不全（下一个新术语就漏进来），
# 正面判定漏一条的代价也小得多（用户可以问"还有什么没查"）。

USER_SIGNALS = [
    # 需要人拍板 / 等确认
    r"待产品确认",
    r"待确认",
    r"需产品确认",
    r"需确认",
    r"留白",
    r"未定",
    r"待定",
    r"留待",
    r"口径",
    r"授权给哪个",
    r"授权角色",
    r"目标角色",
    r"须按.{0,12}指定",
    r"需在.{0,12}确定",
    # 需要人知道的风险 / 影响
    r"越权",
    r"越范围",
    r"数据权限",
    r"退化为",
    r"明文",
    r"脱敏",
    r"敏感信息",
    r"红线",
    r"风险项",
    r"最高风险",
    # 需求本身的口径问题
    r"验收标准",
    r"工号",
    r"权限标识",
    r"权限数据初始化",
    r"需配套",
    r"不改",
    r"零改动",
    # 检视检出的真缺陷 —— 哪怕标题里是技术词，也是用户必须知道的事
    r"比较字符串",
    r"==",
]

_USER_SIGNAL_RE = re.compile("|".join(USER_SIGNALS))

# ── 4. 话题去重 ───────────────────────────────────────────────────────────
#
# 同一件事常在各节点总结里各写一遍（"授权给哪个角色待定" 出现在规格、计划、编码三处）。
# 文档里重复出现没意义 —— 同一个话题只留第一条（节点顺序即重要性）。
#
# 顺序敏感：先匹配到的先占位。

TOPIC_PATTERNS = [
    ("授权角色", r"授权给哪个|授权角色|目标角色|role_key|权限脚本默认授权"),
    ("脱敏", r"脱敏|明文|敏感信息"),
    ("工号口径", r"工号"),
    ("字段留白", r"留白"),
    ("数据权限", r"数据权限|越权|越范围|退化为"),
    ("权限初始化", r"权限数据初始化|权限初始化"),
    ("分页参数", r"分页参数|越界页码"),
]

_TOPIC_RES = [(name, re.compile(pattern)) for name, pattern in TOPIC_PATTERNS]

# 逐句清理用的分隔符
_CLAUSE_SPLIT = re.compile(r"[；：。，、]+")

# 清理后仍然像"半句话"的碎片（太短、以连接词开头）→ 丢掉
_MIN_CLAUSE_CHARS = 12
_DANGLING_PREFIX = re.compile(r"^(并|且|而|与|以及|同时|再|又|另|其中|其|则|就|的|了|把|被)")


def strip_internal_refs(text):
    """剥掉条目里的内部引用（节点前缀、内部编号）。

    剥的是**没有信息量的标记**，不是内容 ——
    ``[规格生成] QQ-007：权限脚本的授权角色待定`` 剥完是
    ``权限脚本的授权角色待定``，意思一点没少。
    """
    value = (text or "").strip()
    if not value:
        return ""
    previous = None
    # 前缀可能要剥多层（"[需求清洗] [规格生成] QQ-007："）
    while previous != value:
        previous = value
        value = _LABEL_PREFIX.sub("", value)
        value = _ID_PREFIX.sub("", value)
    value = _ID_SUFFIX.sub("", value)
    return value.strip()


def has_tech(text):
    """这句里有没有工程内部细节。"""
    return bool(_TECH_RE.search(text or ""))


def has_user_signal(text):
    """这句里有没有"用户该关心"的信号。"""
    return bool(_USER_SIGNAL_RE.search(text or ""))


def is_technical(text):
    """这条是不是"纯工程内部细节"（不该进用户看的文档）。

    **正面判定**：没有用户信号 → 判为技术细节。
    """
    value = (text or "").strip()
    if not value:
        return True
    return not has_user_signal(value)


def _is_fragment(clause):
    """这句是不是被切碎的半句话（切完读不通）。"""
    if len(clause) < _MIN_CLAUSE_CHARS:
        return True
    if _DANGLING_PREFIX.match(clause):
        return True
    return False


def clean_clauses(text):
    """逐句清理：只摘掉技术的那几句，留下用户读得懂的部分。

    整条丢掉会连业务风险一起丢（"最高风险是数据权限静默失效：DataScopeAspect
    只在…注入过滤片段，不满足时接口照常 200 但返回越范围数据" ——
    后半句是用户必须知道的）。

    切碎的半句话（"并把入参继承"、"注解位置"）一并丢掉 —— 留着读不通。
    """
    value = (text or "").strip()
    if not value:
        return ""
    if not has_tech(value):
        return value
    kept = []
    for clause in _CLAUSE_SPLIT.split(value):
        piece = clause.strip(" —-—")
        if not piece:
            continue
        if has_tech(piece):
            continue
        if _is_fragment(piece):
            continue
        kept.append(piece)
    if not kept:
        return ""
    return "；".join(kept)


def topic_of(text):
    """这条属于哪个话题（用于去重）；不属于任何已知话题返回 ``None``。"""
    for name, pattern in _TOPIC_RES:
        if pattern.search(text or ""):
            return name
    return None


def split_user_facing(items):
    """把待办条目分成两组。

    返回 ``(user_facing, hidden)``：
    - ``user_facing`` —— 剥掉内部引用、去掉技术细节后，用户看得懂；
    - ``hidden`` —— 纯工程内部细节与同话题重复项，**不进文档**，
      但原样保留在记录里（``summary.overall.todoHidden``），信息不丢。

    **先剥再判**：``[规格生成] QQ-007：xxx`` 剥完是 ``xxx`` ——
    不能因为前面带个编号就把内容判成技术。
    """
    user_facing = []
    hidden = []
    seen = set()
    topics = {}
    for raw in items or []:
        text = (raw or "").strip()
        if not text:
            continue
        cleaned = strip_internal_refs(text)
        if not cleaned:
            hidden.append(text)
            continue
        if is_technical(cleaned):
            hidden.append(text)
            continue
        # 混着技术细节的 → 逐句清理
        cleaned = clean_clauses(cleaned)
        if not cleaned:
            hidden.append(text)
            continue
        # 清理后与另一条重了 → 只留一条
        if cleaned in seen:
            hidden.append(text)
            continue
        # 同一个话题只留第一条（节点顺序即重要性）
        topic = topic_of(cleaned)
        if topic and topic in topics:
            hidden.append(text)
            continue
        if topic:
            topics[topic] = cleaned
        seen.add(cleaned)
        user_facing.append(cleaned)
    return user_facing, hidden
