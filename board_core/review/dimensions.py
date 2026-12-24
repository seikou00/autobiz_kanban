# -*- coding: utf-8 -*-
"""检视维度 —— 规则与问题按哪几个方向分类。

**为什么要有一层"维度"**：规则包是按**语言/文件类型**切的
（Java 一包、TS 一包、配置一包），审阅者关心的却是另一件事 ——
"这次改动在**架构**上有没有踩线""是不是给上云添了麻烦"。
两者对不上，所以需要一层独立的分类轴。

**四个维度**（顺序即展示顺序）：

1. ``code-style`` —— **代码风格**：写法层面的问题。命名、格式、注释、
   未使用的声明、常见缺陷写法。这类问题**不阻断合入**，但会拖慢后续维护。
2. ``architecture-complexity`` —— **架构复杂度**：结构层面的负担。
   方法过长、嵌套过深、重复代码块、职责混杂。这类问题**不阻断合入**，
   但会让改动越来越难做。
3. ``cloud-transformation`` —— **云应用架构转型**：往云上迁时必须处理的问题。
   配置外置、状态外置、依赖治理、可观测性、优雅停机 ——
   留在代码里就是"上云时还得再来一遍"的技术债。
4. ``architecture-redline`` —— **架构红线**：**违反即不得合入**。
   各项目 ``01_References/conventions.md`` 里的「编码红线」表就是口径来源
   （8 条为跨项目基线，个别项目另有 1~2 条）。

**两者的区别（别混）**：维度 1、2 是"该改但可以排期"，
维度 3 是"这次不做将来要还"，
维度 4 是"这次不改不能合入" —— 报告里的**审查优先级**按这个差别排序。

**现在只有维度 1 有规则**：架构复杂度、架构转型与架构红线的规则
尚未实现（规则补齐后再填）。骨架先立住 ——
维度先在数据模型与报告页上占好位置，规则来了直接挂上去。

只用标准库，**要求 Python 3.7+**。
"""

# ── 维度定义 ─────────────────────────────────────────────────────────────
#
# ``id`` 进 JSON、进页面、也被规则包里引用 —— **不要随便改**。
# ``name`` 是给人看的名字，``desc`` 是一句话口径。

DIMENSIONS = [
    {
        "id": "code-style",
        "name": "代码风格",
        "desc": "写法层面的问题：命名、格式、注释、未使用的声明、常见缺陷写法。"
                "不阻断合入，但会拖慢后续维护。",
        # 阻断与否 —— 决定报告里的审查优先级与页面上的标签。
        "blocking": False,
    },
    {
        "id": "architecture-complexity",
        "name": "架构复杂度",
        "desc": "结构层面的负担：方法过长、嵌套过深、重复代码块、职责混杂。"
                "不阻断合入，但会让后续改动越来越难做。",
        "blocking": False,
    },
    {
        "id": "cloud-transformation",
        "name": "云应用架构转型",
        "desc": "往云上迁时必须处理的问题：配置外置、状态外置、依赖治理、"
                "可观测性、优雅停机。留在代码里就是上云时还得再来一遍的技术债。",
        "blocking": False,
    },
    {
        "id": "architecture-redline",
        "name": "架构红线",
        "desc": "违反即不得合入的硬约束：各项目编码公约里的「编码红线」表"
                "（跨项目基线 8 条，个别项目另有 1~2 条）。",
        "blocking": True,
    },
]

# id → 定义
DIMENSION_MAP = dict((item["id"], item) for item in DIMENSIONS)

# id → 展示名
DIMENSION_NAME = dict((item["id"], item["name"]) for item in DIMENSIONS)

# 展示顺序
DIMENSION_ORDER = [item["id"] for item in DIMENSIONS]

# 规则未声明维度时用的默认值 —— 归到"代码风格"：
# 那是覆盖面最广、最不需要解释的一档，落到别处反而会让人困惑。
DEFAULT_DIMENSION = "code-style"


def normalize_dimension(value):
    """把任意值归一成已知维度 id；不认识的落回默认维度。"""
    text = ("" if value is None else str(value)).strip()
    return text if text in DIMENSION_MAP else DEFAULT_DIMENSION


def dimension_name(dimension_id):
    """维度 id → 展示名。"""
    return DIMENSION_NAME.get(normalize_dimension(dimension_id),
                             DIMENSION_NAME[DEFAULT_DIMENSION])


def is_blocking(dimension_id):
    """这个维度是不是"违反即不得合入"。"""
    return bool(DIMENSION_MAP.get(normalize_dimension(dimension_id), {}).get("blocking"))


def sort_key(dimension_id):
    """维度在页面上的排序键（未知的排最后）。"""
    normalized = normalize_dimension(dimension_id)
    if normalized in DIMENSION_ORDER:
        return DIMENSION_ORDER.index(normalized)
    return len(DIMENSION_ORDER)


def dimension_summary(counts=None):
    """四个维度各有多少问题 —— 空维度也占一行。

    **空维度照样列出来**：报告要让人看见"这一类这次没有规则覆盖"，
    而不是让这一行凭空消失（消失了就成了"查过、没问题"）。
    """
    counts = counts or {}
    rows = []
    for item in DIMENSIONS:
        rows.append({
            "id": item["id"],
            "name": item["name"],
            "desc": item["desc"],
            "blocking": bool(item["blocking"]),
            "count": int(counts.get(item["id"]) or 0),
        })
    return rows
