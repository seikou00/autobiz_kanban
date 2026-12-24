# -*- coding: utf-8 -*-
"""测试深度 —— 同一个 ``dev.test`` 节点内的三档可选口径。

**为什么要有这一层**：``dev.test`` 原来只有「做 / 不做」两态。只有文档改动的
小特性也得背满端到端、版本回归测试、性能基线，跑不动就只能造假绿；反过来大改动
想多要几样证据，也没有地方说「这轮要更严」。深度把「做多深」变成**显式选择**：

===========  ==========================================  ====================
档位          含义                                          门禁要求
===========  ==========================================  ====================
``light``    轻量：编译 + 定向单测 + 新鲜验证              端到端 / 版本回归测试 / 性能 /
             先回答"这次改的能不能跑"                      测试有效性可以不做，
                                                          但**必须留原因**
``standard`` 标准：现状口径（默认档）                     不新增、也不放宽任何要求
``deep``     深度：标准之上再要三样硬证据                  变更行覆盖率 + 测试有效性
             （改动面大、高风险、要签字时用）              （required=true）+ 版本回归测试
                                                          必须真跑，不能只留痕
===========  ==========================================  ====================

**深度是用户选的，不是 agent 自定的** —— 用户在主 agent 会话里说「这轮跑轻量」
「要深度验证」，或者在主 agent 提问后选择，主 agent 把它落进
``review/test-context.json`` 的 ``depth``。``prepare_test.py`` 把归一后的结果
**盖章**到 ``review/test-scope.json`` 的 ``depth`` 段：后面所有阶段、门禁与
报告优先读 context 的显式值，context 缺失时才用 scope 快照（重渲染是另一个
进程，用户上下文可能已经被下一轮覆盖）。

**缺省是 ``standard``** —— 没选不等于没要求。取不到上下文时按标准档走，
行为与引入深度之前完全一致；但**「没选」本身会被准备阶段列成缺口**，由主
agent 问一次，不再静默替用户决定。

取值优先级是 **显式 context → 显式 scope → 默认**：``test-context.json`` 是
用户口径的唯一入口，用户改口后不该被旧 scope 挡住；scope 只是 context 缺失
时的快照。scope 里 ``source="default"`` 的盖章不算用户选择。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os

try:  # pragma: no cover - 仅 2.x 会走到
    STRING_TYPES = (str, unicode)  # noqa: F821
except NameError:  # pragma: no cover
    STRING_TYPES = (str,)


DEFAULT_LEVEL = "standard"

#: 三档的规范键 —— 别处比档位用这三个常量，别再各写各的字符串。
LIGHT = "light"
STANDARD = "standard"
DEEP = "deep"

#: 上下文文件 —— 用户口径的唯一载体（主 agent 落盘）。
CONTEXT_NAME = "test-context.json"

#: 范围文件 —— 归一后的深度盖在这里。
SCOPE_NAME = "test-scope.json"

#: 三档的定义。**顺序即严格程度**（轻 → 标准 → 深度），别乱排。
LEVELS = (
    {
        "level": "light",
        "label": "轻量",
        "english": "light",
        "summary": "先回答「这次改的能不能跑」：编译 + 定向单测 + 新鲜验证。",
        "description": (
            "端到端、版本回归测试、性能基线、测试有效性抽查允许不做，"
            "但每一类都要在 skipped-tests.json 或 not-applicable.json 里写明原因。"),
        "does": "编译 + 定向单测 + 新鲜验证。",
        "does_not": (
            "端到端、浏览器端到端、版本回归测试、性能基线、测试有效性抽查"
            "允许不做，但要在 skipped-tests.json 或 not-applicable.json 写明原因。"),
        #: 允许"不做"，但必须在产物里留原因的证据类别。
        "skippable_classes": ("e2eTest", "browserTest", "abCompare",
                              "testEffectiveness", "performanceBaseline"),
        #: 额外硬证据：轻量没有额外的，只有下限。
        "extra_evidence": (),
    },
    {
        "level": "standard",
        "label": "标准",
        "english": "standard",
        "summary": "默认口径：按本次改动算范围，能测的都测，缺的写原因。",
        "description": "与引入测试深度之前的行为一致，不新增也不放宽任何要求。",
        "does": "按本次改动算范围，能测的都测（编译、单测、接口/落库、适用的浏览器验证等）。",
        "does_not": (
            "版本回归测试、浏览器端到端允许记原因不做；其它适用类别缺了要补，"
            "不能整类跳过。"),
        "skippable_classes": ("abCompare", "browserTest"),
        "extra_evidence": (),
    },
    {
        "level": "deep",
        "label": "深度",
        "english": "deep",
        "summary": "标准 + 三样硬证据：变更行覆盖率、测试有效性抽查、版本回归测试。",
        "description": (
            "适合改动面大、高风险或需要签字确认的改动。"
            "这三样**不能只留原因**，必须真跑出产物。"),
        "does": (
            "标准档全部 + 变更行覆盖率、测试有效性抽查（required=true）、"
            "版本回归测试，三样必须真跑出产物。"),
        "does_not": "没有任何可豁免类别；不接受「整类不适用」或「记原因不做」。",
        "skippable_classes": (),
        "extra_evidence": (
            {"path": "review/evidence/changed-line-coverage.json",
             "label": "变更行覆盖率"},
            {"path": "review/evidence/test-effectiveness.json",
             "label": "测试有效性抽查"},
            {"path": "review/evidence/differential-test.json",
             "label": "版本回归测试"},
        ),
    },
)

_BY_LEVEL = dict((item["level"], item) for item in LEVELS)

#: 证据类别 → 给人看的名字。
#:
#: **报告里不能直接写 ``abCompare``** —— 那是产物里的键名，读者是业务与评审，
#: 一句「允许不做：abCompare、browserTest」等于没说。只做展示映射，
#: 门禁判断仍用规范键。
CLASS_LABELS = {
    "compile": "编译构建",
    "unitTest": "单元测试",
    "e2eTest": "端到端测试",
    "browserTest": "浏览器端到端",
    "abCompare": "版本回归测试",
    "testEffectiveness": "测试有效性抽查",
    "performanceBaseline": "性能基线",
    "runtimeCheck": "运行时检查",
    "acceptance": "验收标准",
    "freshVerification": "新鲜验证",
    "independentReview": "独立评审",
    "qualityFloor": "质量底线",
}


def class_label(name):
    """证据类别 → 中文名（认不出来就原样返回，不编名字）。"""
    return CLASS_LABELS.get(name, name)

#: 用户可能顺手怎么说。**中文与英文都收**，归一后再落盘 —— 下游只看规范化键。
ALIASES = {
    "light": "light", "lite": "light", "quick": "light", "fast": "light",
    "minimal": "light", "smoke": "light",
    "轻量": "light", "轻": "light", "快速": "light", "快": "light",
    "快速验证": "light", "冒烟": "light", "最小": "light",
    "standard": "standard", "normal": "standard", "default": "standard",
    "std": "standard", "basic": "standard",
    "标准": "standard", "默认": "standard", "常规": "standard", "普通": "standard",
    "deep": "deep", "full": "deep", "thorough": "deep", "strict": "deep",
    "深度": "deep", "全量": "deep", "严格": "deep", "完整": "deep",
    "深度验证": "deep", "全验证": "deep",
}


def _clean(value):
    """深度取值 → 归一用的文本。

    用户经常带着引号 / 括号写（``“深度”``、``【轻量】``、`` depth ``），
    这些装饰字符不参与匹配 —— 剥掉比让用户重写好。
    """
    if not isinstance(value, STRING_TYPES):
        return ""
    drop = u"\"'`“”‘’《》〈〉「」『』【】（）()[]{}<>\u3000 \t\r\n"
    text = value.strip()
    for char in drop:
        text = text.replace(char, "")
    return text.lower().replace("_", "").replace("-", "")


def normalize(value):
    """用户写的深度 → 规范键。认不出来返回空串（**不猜**）。"""
    text = _clean(value)
    if not text:
        return ""
    for alias, level in ALIASES.items():
        if text == _clean(alias):
            return level
    return ""


def describe(level):
    """一档的完整描述（深拷贝，调用方改不到常量）。"""
    item = _BY_LEVEL.get(level) or _BY_LEVEL[DEFAULT_LEVEL]
    return {
        "level": item["level"],
        "label": item["label"],
        "english": item["english"],
        "summary": item["summary"],
        "description": item["description"],
        #: 给用户选档位时看的「做 / 不做」口径 —— 只写"轻量/标准/深度"用户没法选。
        "does": item["does"],
        "doesNot": item["does_not"],
        "skippableClasses": list(item["skippable_classes"]),
        "skippableLabels": [class_label(name) for name in item["skippable_classes"]],
        "extraEvidence": [dict(entry) for entry in item["extra_evidence"]],
    }


def all_levels():
    """三档的说明清单 —— 给文档、提示语与报告列选项用。"""
    return [describe(item["level"]) for item in LEVELS]


def _read_json(path):
    if not os.path.isfile(path):
        return {}
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return {}
    try:
        payload = json.loads(handle.read())
    except Exception:
        return {}
    finally:
        handle.close()
    return payload if isinstance(payload, dict) else {}


def context_path(feature_dir):
    return os.path.join(feature_dir, "review", CONTEXT_NAME)


def scope_path(feature_dir):
    return os.path.join(feature_dir, "review", SCOPE_NAME)


def _depth_from_payload(payload):
    """从上下文或 scope 里取深度段的原始值。

    两处写法都收：``{"depth": "light"}`` 与 ``{"depth": {"level": "light"}}``
    —— 前者是用户上下文（人写的），后者是 scope 里的盖章结果（机器写的）。
    """
    if not isinstance(payload, dict):
        return ""
    raw = payload.get("depth")
    if isinstance(raw, STRING_TYPES):
        return raw
    if isinstance(raw, dict):
        for field in ("level", "depth"):
            value = raw.get(field)
            if isinstance(value, STRING_TYPES):
                return value
    return ""


def _declared_source(payload):
    """深度段自报的来源（``scope`` / ``context`` / ``default``）。

    只有 scope 里的盖章结果会带 ``source``；用户手写的
    ``test-context.json`` 通常没有这个字段，返回空串。
    """
    if isinstance(payload, dict):
        raw = payload.get("depth")
        if isinstance(raw, dict):
            value = raw.get("source")
            if isinstance(value, STRING_TYPES):
                return value.strip().lower()
    return ""


def _resolve_depth(scope, context):
    """按「显式 context → 显式 scope → 默认」取档位。

    **context 优先**：``test-context.json`` 是深度唯一的用户入口，用户改口后
    不必先手工清 scope。scope 只是 context 缺失时的快照 —— 阶段子代理、
    重渲染、收工检查都可能读不到用户上下文。

    **scope 里 ``source="default"`` 的盖章不算用户选择** —— 它是第一次准备时
    悄悄回落的默认档，不能让后续补写的 context 被它挡住。旧版 scope 没有
    ``source`` 字段，按显式选择处理（兼容已有产物）。
    """
    result = describe(DEFAULT_LEVEL)
    result["source"] = "default"
    result["raw"] = ""

    for payload, source in ((context, "context"), (scope, "scope")):
        raw = _depth_from_payload(payload)
        if not raw.strip():
            continue
        if source == "scope" and _declared_source(payload) == "default":
            continue
        level = normalize(raw)
        if level:
            result = describe(level)
        else:
            # 写了但认不出来 —— 回落标准档，并且**把问题带出去**。
            result = describe(DEFAULT_LEVEL)
            result["problem"] = (
                "无法识别的测试深度：%s（只认 %s）"
                % (raw.strip(),
                   " / ".join("%s(%s)" % (item["label"], item["level"])
                              for item in LEVELS)))
        result["source"] = source
        result["raw"] = raw.strip()
        return result
    return result


def read(feature_dir):
    """当前 feature 的测试深度。

    取值顺序：``test-context.json`` 的显式用户口径 → ``test-scope.json``
    的盖章结果 → 默认 ``standard``。context 优先是因为它是用户改口的入口；
    context 缺失时才用 scope 快照（重渲染/收工检查可能已经拿不到用户上下文）。

    返回的字典里 ``source`` 说明来源（``context`` / ``scope`` / ``default``），
    ``problem`` 只在"用户写了认不出来的值"时出现 —— 门禁拿它点名，
    而不是**悄悄按标准档跑**。
    """
    return _resolve_depth(_read_json(scope_path(feature_dir)),
                          _read_json(context_path(feature_dir)))


def stamp(scope, feature_dir=None):
    """把归一后的深度盖进 ``scope``（就地修改），**返回深度本身**。

    返回深度而不是 scope —— 调用方要的是"这一轮按哪一档跑"，
    回一个 scope 出去，取值方就得再 ``["depth"]`` 一次（踩过：写成
    ``depth = stamp(...)`` 之后 ``depth["label"]`` 全是空）。

    **context 显式值优先于 scope 旧盖章**：用户在准备之后改了口（或第一次
    准备时还没选、后来补上），重跑一次就能重新盖章；scope 里
    ``source="default"`` 的盖章不算已确认。
    """
    if not isinstance(scope, dict):
        return describe(DEFAULT_LEVEL)
    context = _read_json(context_path(feature_dir)) if feature_dir else {}
    depth = _resolve_depth(scope, context)
    scope["depth"] = depth
    return depth


def stamp_scope(feature_dir):
    """读 ``test-scope.json`` → 盖深度 → 落盘。返回深度字典。

    scope 不存在时不动手（**不给还没算过范围的 feature 凭空造一份 scope**）。
    """
    path = scope_path(feature_dir)
    scope = _read_json(path)
    if not scope:
        return read(feature_dir)
    depth = stamp(scope, feature_dir)
    try:
        from . import safewrite
        safewrite.atomic_write_json(path, scope)
    except Exception:
        pass
    return depth


def allows_skip(depth, class_name):
    """这一档允不允许把某个证据类别记成「不做」？

    ``standard`` 只认 ``abCompare`` / ``browserTest``（框架原本就允许留原因的两类），
    ``light`` 再多几类，``deep`` 一类都不许。
    """
    level = (depth or {}).get("level") or DEFAULT_LEVEL
    allowed = describe(level).get("skippableClasses") or []
    return class_name in allowed


def extra_evidence(depth):
    """这一档额外要求的硬证据（轻/标准为空）。"""
    level = (depth or {}).get("level") or DEFAULT_LEVEL
    return describe(level).get("extraEvidence") or []


def summary(depth, feature_dir=None):
    """一句话口径（提示语与报告里用）。"""
    if depth is None:
        depth = read(feature_dir) if feature_dir else describe(DEFAULT_LEVEL)
    text = "%s（%s）" % (depth.get("label") or "", depth.get("level") or "")
    detail = depth.get("summary") or ""
    return "%s —— %s" % (text, detail) if detail else text
