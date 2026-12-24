# -*- coding: utf-8 -*-
"""**未执行 / 整类豁免的类别名与引用类型** —— 单一事实源。

**为什么单独一个模块** —— 「某类证据因正当原因没跑」这件事有**四处**要认：
门禁（:mod:`.gate`）、自检（:mod:`.evcheck`）、前置检查（:mod:`.preflight`），
外加两个脚本会**写**它（``hooks/run_test_pipeline.py`` 与 ``hooks/ab_compare.py``）。
以前每处各写一套类别名与一套引用白名单，于是同一个意思有好几种写法：
门禁认不出（豁免落空）、自检判错（拿自己写的产物报错）、报告读不懂。

**类别名**：写进 ``review/evidence/skipped-tests.json`` 的 ``blockedClasses``
的键，只能是**证据类别名**。门禁只认 :data:`GATE_CLASS_KEYS` 里的那些；
``abCompare`` 是另一回事（它不是门禁必需类，只是「本轮没做版本回归测试」的如实记录）。

**引用类型**（``blockedBy`` 的每一项）：

- ``env:<类型>:<资源名>`` —— 指回 ``test-targets.json`` 的 ``envResources``，
  门禁会去核对「这条资源**确实未就绪**」；
- ``code:missing-writer`` / ``code:missing-data-template`` —— 代码或数据缺口；
- ``code:dependency-failed`` / ``code:budget-exceeded`` —— **编排原因**：
  依赖节点失败、或超出本轮自动执行预算，导致这一类本轮没跑成。
"""

# 门禁关心的证据类别 —— 与 ``gate.GATE_CLASSES`` 的键名保持一致。
GATE_CLASS_KEYS = (
    "compile", "unitTest", "independentReview", "qualityFloor",
    "freshVerification", "testEffectiveness", "runtimeCheck",
    "e2eTest", "acceptance",
)

# **版本回归测试**是独立一类：不是门禁必需类，前置检查单独认它。
AB_COMPARE_CLASS = "abCompare"

# ``blockedClasses`` 的合法键全集 —— 没有第三种写法。
# ``browserTest``（浏览器端到端）不是门禁必需类，跟 ``abCompare`` 一样：
# 记「本轮没做 + 原因」就行，门禁不拿它核对。
SKIPPED_CLASS_KEYS = GATE_CLASS_KEYS + (AB_COMPARE_CLASS, "browserTest")

# 历史别名 → 规范类别名。
# 早先 ``run_test_pipeline.py`` 写的是 ``runtime`` / ``integration``，
# 而门禁只认 ``runtimeCheck``，于是这些记录门禁根本认不出来（豁免落空）。
# 归一之后，老产物也能按规范类别参与判断。
CLASS_ALIASES = {
    "runtime": "runtimeCheck",
    "runtimecheck": "runtimeCheck",
    "integration": "runtimeCheck",
    "unittest": "unitTest",
    "e2etest": "e2eTest",
    "abcompare": AB_COMPARE_CLASS,
}

# 编排原因的引用类型 —— 它们说的不是「代码缺口」，是「本轮自动执行没跑成」。
DEPENDENCY_FAILED = "dependency-failed"
BUDGET_EXCEEDED = "budget-exceeded"
#: 被测仓库路径在本机不存在 —— 构建/服务/端到端都因此跑不了。
REPO_UNAVAILABLE = "repo-unavailable"

#: 这些 ``code:`` 引用说的是「本轮自动执行没跑成」，不是「代码有缺口」。
ORCHESTRATION_CODES = (DEPENDENCY_FAILED, BUDGET_EXCEEDED, REPO_UNAVAILABLE)

# ``blockedBy`` 里合法的 ``code:`` 引用类型。
CODE_BLOCKERS = (
    "missing-writer",
    "missing-data-template",
    DEPENDENCY_FAILED,
    BUDGET_EXCEEDED,
    # **被测项目不在本机** —— 本轮根本没地方跑代码/起服务。
    # 这不是代码缺口，是「这台机器上没有那个仓库」的编排原因。
    REPO_UNAVAILABLE,
)


def canonical_class(name):
    """类别名 → 规范类别名；认不出来就原样返回（交由调用方判非法）。"""
    if not isinstance(name, str):
        return ""
    text = name.strip()
    if not text:
        return ""
    if text in SKIPPED_CLASS_KEYS:
        return text
    return CLASS_ALIASES.get(text.lower(), text)


def is_known_class(name):
    """这个键是不是已知证据类别（别名也算）。"""
    return canonical_class(name) in SKIPPED_CLASS_KEYS


def requires_blocked_ref(name):
    """这一类要不要**可核对的**豁免依据（``blockedBy`` / ``absentInRepo``）。

    **门禁类别要** —— 门禁得拿它核对「这次没跑是不是真有正当理由」，
    只写一句 reason 糊不过去。

    **``abCompare`` 不要** —— 它不是门禁必需类，没有「证据齐不齐」要核对；
    它只是「本轮没做版本回归测试」的如实记录，写清原因就行（前置检查读它出提示）。
    """
    return canonical_class(name) in GATE_CLASS_KEYS


def exempt_prefix(code_blockers, has_env):
    """豁免说明的前缀 —— 说清「为什么这一类没跑」。

    ``code_blockers`` 是 ``code:<类型>`` 的列表，``has_env`` 表示还有
    未就绪的环境资源。认不出来的代码引用按「代码缺口」算。
    """
    names = [item.split(":", 1)[-1] for item in code_blockers]
    gap = any(name not in ORCHESTRATION_CODES for name in names)
    if not names:
        return u"因资源未就绪未执行" if has_env else u"因正当原因未执行"
    if gap:
        return u"因环境资源与代码缺口未执行" if has_env else u"因代码缺口未执行"
    parts = []
    if REPO_UNAVAILABLE in names:
        parts.append(u"被测项目不在本机")
    if DEPENDENCY_FAILED in names:
        parts.append(u"依赖节点失败")
    if BUDGET_EXCEEDED in names:
        parts.append(u"超出本轮预算")
    base = u"因%s未执行" % u"、".join(parts) if parts else u"因正当原因未执行"
    return base + (u"（另有环境资源未就绪）" if has_env else u"")
