# -*- coding: utf-8 -*-
"""节点总结的契约：哪些节点算完成、每节该交回什么、怎么算合格。

**这一份是唯一口径。** 脚本层（``hooks/require_summary.py`` 拦截、
``hooks/collect_summary.py`` 入库）与状态层（``board_core/cli.py`` 在节点完成时
给出提示）都从这里取判定 —— 不要在别处再抄一遍"哪些节点完成了"。

**纯标准库**：只用 Python 3.7+ 标准库（没有第三方依赖）。
``hooks/`` 下的脚本由宿主用 ``python`` 直接跑（它必须指向 Python 3）。

**为什么总结要在这里定形状**：宿主 agent 只知道"这轮干了什么"，
但它写出来的东西常常是流水账。形状与长度上限写在这里，
脚本才有理由拒收"没用的废话" —— 宁可不收，也不让页面上出现一段
没人看的过程叙述。

**事实源**：节点与 checkpoint 的顺序来自 ``board_core/board_config.json``；
``state.json`` 里每个 feature 的 checkpoint 落在哪个节点上，
就说明它前面的节点都已经完成。判断口径与 ``board_core/runtime.py::locate()``
一致 —— **按节点数组顺序**推进，不按 checkpoint 链的下标
（``json.loads`` 返回无序 dict，拿 key 顺序当流程顺序会算错）。
"""

import io
import json
import os

TEXT_TYPE = str
BYTE_TYPE = bytes
STRING_TYPES = (str,)

BOM = u"\ufeff"

# ── 硬约束（拒收"废话"就靠这几条） ───────────────────────────────────
# 要点条数上限：超过就不是"精华"，是流水账。
MAX_KEY_POINTS = 5
# markdown 长度上限（字符）：约等于两三屏，看得完。
MAX_MARKDOWN_CHARS = 4000
# headline 长度上限：它是一句话结论，不是标题党。
MAX_HEADLINE_CHARS = 120

# 每个节点"该讲什么" —— 不同阶段关心的东西不一样，
# 套用同一个模板就会写出"这轮我改了 3 个文件"这种没信息量的话。
#
# **每一节自带提示**（``blocks``）—— 之前是"节标题列表 + 要点列表"分开，
# 模板按序号对齐（``points[index-1]``），两边一多一少就会错位：
# ``biz.prd`` 有 4 节却只有 3 个要点 →「影响与风险」那节拿到的是
# 「被砍掉的需求」。现在节与提示写在同一处，不会再错位。
NODE_FOCUS = {
    "biz.prd": {
        "headline": "这次需求澄清的结果是什么（定了什么、砍了什么、还有什么没定）",
        "blocks": [
            {"title": "结论",
             "hint": "<一句话：这次需求澄清定了什么、砍了什么、还有什么没定>"},
            {"title": "澄清与取舍",
             "hint": "<澄清掉的歧义点（问题 → 结论）>"},
            {"title": "影响与风险",
             "hint": "<会影响哪些既有功能 / 与既有口径冲突的地方>"},
            {"title": "遗留待确认",
             "hint": "<没做完的 / 还需要人拍板的>"},
        ],
        "points": [
            "澄清掉的歧义点（问题 → 结论）",
            "被砍掉或推迟的需求（为什么）",
            "仍然没有答案、需要人来拍板的问题",
        ],
        "note": "需求阶段没有代码改动 —— 写清定了什么、为什么这么定，不要写过程。",
    },
    "dev.specs": {
        "headline": "这次规格定了哪些行为与边界（对外承诺了什么）",
        "blocks": [
            {"title": "结论",
             "hint": "<一句话：这次规格对外承诺了什么>"},
            {"title": "规格要点",
             "hint": "<对外承诺的行为（正常路径 / 异常路径）>"},
            {"title": "影响与风险",
             "hint": "<明确的边界（不做什么、谁不负责）>"},
            {"title": "遗留",
             "hint": "<没做完的 / 还需要人拍板的>"},
        ],
        "points": [
            "对外承诺的行为（正常路径 / 异常路径）",
            "明确的边界（不做什么、谁不负责）",
            "会影响既有功能的地方",
        ],
        "note": "规格阶段写行为契约，不要写实现细节，也不要复述需求原文。",
    },
    "dev.plan": {
        "headline": "这次实施计划怎么落地（分几步、依赖谁、风险在哪）",
        "blocks": [
            {"title": "结论",
             "hint": "<一句话：这次实施计划怎么落地>"},
            {"title": "实施计划要点",
             "hint": "<拆成了哪几步（各自产出什么）>"},
            {"title": "依赖与风险",
             "hint": "<步骤之间的依赖与顺序；最可能出问题的一步，为什么>"},
            {"title": "遗留",
             "hint": "<没做完的 / 还需要人拍板的>"},
        ],
        "points": [
            "拆成了哪几步（各自产出什么）",
            "步骤之间的依赖与顺序",
            "最可能出问题的一步，为什么",
        ],
        "note": "计划阶段写怎么排、卡在哪，不要把 plan.md 原样粘一遍。",
    },
    "dev.code": {
        "headline": "这次代码改了什么行为（对使用者意味着什么）",
        "blocks": [
            {"title": "结论",
             "hint": "<一句话：这次改动实现了什么行为>"},
            {"title": "关键变更",
             "hint": "<改了哪些文件 / 哪块行为（一句话一条）>"},
            {"title": "影响与风险",
             "hint": "<对调用方或使用者意味着什么变化>"},
            {"title": "遗留",
             "hint": "<没做完的 / 刻意没做的 / 还需要人拍板的>"},
        ],
        "points": [
            "改了哪些文件 / 哪块行为（一句话一条）",
            "对调用方或使用者意味着什么变化",
            "没做完的、留到后面的、或者刻意没做的",
        ],
        "note": "编码阶段按行为变化写，不要按文件清单流水账写。",
    },
    "dev.test": {
        "headline": "这次测试验证了什么、结果如何、还有什么没测到",
        # **五块与 ``skills/autodev/autodev-test-verify/SKILL.md`` 里的要求一一对应** ——
        # 两边各写一套，agent 就会在「按五块」与「按模板四块」之间反复改写
        # （没有新信息、只自我修正 —— 表现为思考死循环）。
        "blocks": [
            {"title": "测了什么",
             "hint": "<跑了哪些模块 / 测试类；测的是哪个分支与 commit>"},
            {"title": "结果",
             "hint": "<真实数字：通过 / 失败 / 跳过各多少>"},
            {"title": "没测到什么",
             "hint": "<哪些改动没测到、哪些用例未执行，各是什么原因>"},
            {"title": "环境与前置",
             "hint": "<测的是哪个环境、资源就绪情况、造了什么数据、有哪些人工步骤>"},
            {"title": "结论",
             "hint": "<这一轮能不能收>"},
        ],
        "points": [
            "跑了哪些模块 / 测试类",
            "通过 / 失败 / 跳过各多少",
            "哪些改动没测到、为什么",
            "测的是哪个分支、哪个环境",
        ],
        "note": "测试阶段按「测了什么 / 结果 / 没测到什么 / 环境与前置 / 结论」写 —— "
                "数字要与收编到的证据一致，没跑的用例要写出来，"
                "别把没测到的写成测过了。",
    },
    "dev.delivery": {
        "headline": "这次交付能不能收、还差什么、下一步先做什么",
        # **四节与报告的章节一一对应** ——
        # 「结论」→ 0.1 项目信息；「风险与遗留」→ 12.3；
        # 「待用户确认」→ 13.1；「下一步」→ 12.4。
        "blocks": [
            {"title": "结论",
             "hint": "<一句话：这次交付能不能收、还差什么>"},
            {"title": "风险与遗留",
             "hint": "<检视之外的风险、这次刻意没做的事>"},
            {"title": "待用户确认",
             "hint": "<需要用户拍板的事（一句话：是什么 + 要谁定）>"},
            {"title": "下一步",
             "hint": "<先做什么才能交付；谁来做>"},
        ],
        "points": [
            "这次交付实现了什么、对使用者意味着什么",
            "检视发现的问题与还没验证的地方",
            "需要谁做什么才能交付",
        ],
        "note": "这是**整个流程的收尾总结**：只写**报告里拿不到的东西** —— "
                "交付能不能收的判断、需要用户拍板的事、下一步先做什么。"
                "问题清单、覆盖率这些**报告自己会写**（6.3 / 7.1），"
                "不要复述一遍；没证据的事写「未提供」，别写「通过」—— "
                "报告不代表人工批准合入。",
    },
}

# ── 收尾节（交付总结） ────────────────────────────────────────────────
#
# **它不是看板节点**，但 `dev.code` 完成、检视也跑完之后，这一节必须交 ——
# 它是整个流程的收尾：把需求到编码的结果、检视发现的问题、还没验证的地方
# 合起来说清楚。
#
# **为什么不做成看板节点**：它是**产物**，不是"人的工作阶段"——
# 看板流程（nodes / checkpoints / transitions）一行都不动。
# （旁证：`skills/autodev/autodev-test` 这个成品技能本来就没有对应的看板节点。）
#
# **为什么必须由 agent 写**：插件没有任何网络 / 模型调用能力，
# "这次交付整体怎么样、接下来先做什么"这种判断只有 agent 能给。
#
# **什么时候才要求写**：检视跑完之后（没有检视结果，写出来的收尾总结没有依据）。

DELIVERY_SECTION_ID = "dev.delivery"
DELIVERY_SECTION_LABEL = "交付总结"

# ── 收尾总结的四块：口径 → 报告落点 ───────────────────────────────────────
#
# **四块与报告章节一一对应**（承诺写在 ``skills/SUMMARY-CONTRACT.md``）：
#
# | 收尾总结的小节 | 落到报告的哪一节 |
# |---|---|
# | 结论 | 0.1 项目信息 |
# | 风险与遗留 | 12.3 遗留项 |
# | 待用户确认 | 13.1 待用户确认事项 |
# | 下一步 | 12.4 后续动作 |
#
# **靠小节标题分流，不靠关键词** —— 关键词会把「下一步」也当成「待确认」
# （实测踩过：「补单测后再合入」被塞进 13.1「待用户确认事项」，
# 于是 13.1 说"待确认"、13.3 说"没有未答复"，同一件事两种口径）。
# 标题是 agent 自己写的结构，块与块之间不会互相串。
DELIVERY_BLOCK_KEYS = ("conclusion", "legacy", "pending", "next")

# 每块在报告里落到哪一节（文档、提示语都用它说清"这段话落在哪"）
DELIVERY_BLOCK_TARGET = {
    "conclusion": "0.1 项目信息",
    "legacy": "12.3 遗留项",
    "pending": "13.1 待用户确认事项",
    "next": "12.4 后续动作",
}

# 小节标题别名 → 块。
# agent 不一定照抄标题（「风险与遗留」写成「遗留与风险」也算数），
# 但只要标题对得上，就按块分流；认不出来的标题一律并进「结论」，不丢内容。
DELIVERY_BLOCK_ALIASES = {
    "结论": "conclusion",
    "风险与遗留": "legacy",
    "风险和遗留": "legacy",
    "遗留与风险": "legacy",
    "遗留": "legacy",
    "风险": "legacy",
    "待用户确认": "pending",
    "需用户确认": "pending",
    "待用户拍板": "pending",
    "待用户决策": "pending",
    "待产品确认": "pending",
    "下一步": "next",
    "后续动作": "next",
    "后续计划": "next",
    "后续": "next",
}

# 通用模板（看板新增节点、还没给它定制 focus 时用）
GENERIC_FOCUS = {
    "headline": "这一步到底做了什么、定了什么（一句话结论）",
    "blocks": [
        {"title": "结论",
         "hint": "<一句话：这一步到底做了什么、定了什么>"},
        {"title": "关键内容",
         "hint": "<这一步做出的关键决定或改动>"},
        {"title": "影响与风险",
         "hint": "<它带来的影响>"},
        {"title": "遗留",
         "hint": "<没做完的 / 还需要人拍板的>"},
    ],
    "points": [
        "这一步做出的关键决定或改动",
        "它带来的影响",
        "还没做的事 / 需要注意的地方",
    ],
    "note": "写结论，不写过程。",
}

# 代码检视节点 —— ``test.review`` 是 Test 阶段的可选节点（位于 test.e2e 之后、
# test.runtime 之前）。检出结果由 ``hooks/run_review.py`` 写入 ``review/``，本模块只
# 负责判断流程是否已进入该节点、以及该节点是否被跳过。
REVIEW_NODE_ID = "test.review"

# 哪个节点完成之后该出**最终版**报告（测试跑完之后）。
#
# **两个时机，两个版本**：
# - 编码完成（dev.code）→ 出**中间版**报告：能看改了哪些地方，但还没测过；
# - 测试完成（dev.test）→ 出**最终版**报告：测试证据也进去了。
#
# 最终版优先走"只重渲染不重扫"（``hooks/refresh_report.py``）——
# 测试期间没改代码的话，重扫只会换掉 runId、让"证据与代码的对应"断掉。
TEST_NODE_ID = "dev.test"


def test_done(board_or_config, checkpoint):
    """这次 checkpoint 之后，测试节点是不是已经完成了（该出最终版报告了）。"""
    for node in completed_nodes(board_or_config, checkpoint):
        if node.get("id") == TEST_NODE_ID:
            return True
    return False


def node_completed(board_or_config, checkpoint, node_id):
    """某个节点是不是已经完成了（通用判定）。"""
    for node in completed_nodes(board_or_config, checkpoint):
        if node.get("id") == node_id:
            return True
    return False


def review_status(board_or_config, checkpoint):
    """流程相对 ``test.review`` 节点的位置：before / in_progress / done / after / unknown。"""
    if not isinstance(board_or_config, dict) or not isinstance(checkpoint, STRING_TYPES):
        return "unknown"
    raw = _raw_nodes(board_or_config)
    target_idx = -1
    current_idx = -1
    for idx, node in enumerate(raw):
        if node.get("id") == REVIEW_NODE_ID:
            target_idx = idx
        if checkpoint in (node.get("checkpoints") or []):
            current_idx = idx
    if target_idx < 0 or current_idx < 0:
        return "unknown"
    if current_idx < target_idx:
        return "before"
    if current_idx > target_idx:
        return "after"
    target = raw[target_idx]
    checkpoints = list(target.get("checkpoints") or [])
    done_cp = checkpoints[1] if len(checkpoints) >= 2 else (checkpoints[0] if checkpoints else "")
    return "done" if checkpoint == done_cp else "in_progress"


def review_reached(board_or_config, checkpoint):
    """流程是否已经走到 ``test.review`` 节点（进行中/已完成/已越过）。"""
    return review_status(board_or_config, checkpoint) in ("in_progress", "done", "after")


def review_skipped(feature_dir=None, record=None):
    """``test.review`` 是否被跳过：选择（testNodes）或运行时 workflowSkippedNodes 任一说跳过。

    **统一入口**：``testselection.is_node_skipped`` 同时看两个来源 ——
    以前这里看两个、preflight 只看选择、gate 只看选择，同一件事三套口径。
    """
    if feature_dir:
        try:
            from .review import testselection
            if testselection.is_node_skipped(feature_dir, REVIEW_NODE_ID):
                return True
        except Exception:
            pass
    if isinstance(record, dict):
        try:
            from .workflow_compiler import normalize_workflow_skipped_nodes
            if REVIEW_NODE_ID in normalize_workflow_skipped_nodes(
                    record.get("workflowSkippedNodes")):
                return True
        except Exception:
            pass
    return False


def review_skip_reason(feature_dir=None, record=None):
    """跳过 ``test.review`` 的原因（没有就返回空串）。"""
    if feature_dir:
        try:
            from .review import testselection
            reason = testselection.node_skip_reason_of(feature_dir, REVIEW_NODE_ID)
            if reason:
                return reason
        except Exception:
            pass
    if isinstance(record, dict):
        reasons = record.get("workflowSkipReasons")
        if isinstance(reasons, dict):
            reason = str(reasons.get(REVIEW_NODE_ID) or "").strip()
            if reason:
                return reason
    return ""


def review_required(board_or_config, checkpoint, feature_dir=None, record=None):
    """流程已进入 ``test.review`` 且未被跳过 → 必须有代码检视结果。"""
    if not review_reached(board_or_config, checkpoint):
        return False
    return not review_skipped(feature_dir, record)


def review_requirement(board_or_config, checkpoint, feature=""):
    """这次 checkpoint 之后，**该跑什么命令出报告**（没有就返回 ``None``）。

    **两个时机、两个版本**：

    - 到达代码检视节点（test.review）→ **中间版**报告（还没测过）；
    - 测试完成（dev.test）→ **最终版**报告（测试证据也进去了）。

    最终版优先走「只重渲染不重扫」（``hooks/refresh_report.py``）——
    测试期间没改代码的话，重扫只会换掉 runId，让「证据与代码的对应」断掉。
    """
    if test_done(board_or_config, checkpoint):
        return {
            "reason": "测试节点已完成，这次流程该出最终版交付报告了",
            "command": 'python "${pluginPath}/hooks/refresh_report.py" --feature "%s"' % feature,
            "note": ("它**只重渲染、不重扫代码**：测试证据（review/evidence/）会被"
                     "自动收编进报告，runId 与 review/review.json 都不动。"
                     "**测试期间如果改过代码**，就改跑 "
                     "`python \"${pluginPath}/hooks/run_review.py\" --feature \"%s\"` "
                     "重扫一次再出报告。" % feature),
            "stage": "final",
        }
    if review_status(board_or_config, checkpoint) == "in_progress":
        return {
            "reason": "已进入代码检视节点（test.review），这次流程该做一次代码检视",
            "command": 'python "${pluginPath}/hooks/run_review.py" --feature "%s"' % feature,
            "note": ("它会检视本次改动、生成总结，并把自包含报告页放在 "
                     "<FEATURE_DIR>/review.html（双击就能看，页面上能下载 Markdown）。"
                     "要换成你自己的总结：加 --summary <你的总结.json>。"
                     "**这是中间版** —— 测试节点（dev.test）跑完后会再提示刷一次，"
                     "出带测试证据的最终版。"),
            "stage": "intermediate",
        }
    return None


def flow_key_from_record(feature_dir):
    """从**本地流程记录**里读回这次流程的标识。

    流程记录（``flow.json``）是入库时写下的，里面带着定好的 flowKey ——
    它比"环境变量里的项目编码"可靠：环境变量可能没传、可能传的是目录名，
    一旦算成另一个 key，就会多出一条"同一次流程"的记录，两边还各写各的
    （实测踩过：目录名 33444 与子产品编码 111 分成了两条）。

    读不到就返回 None（第一次入库时还没有记录）。

    **兼容旧产物**：``code-review.json``（框架导出那套）也读一下 ——
    目录里可能还留着上一轮流程留下的导出件。
    """
    for name in ("flow.json", "code-review.json"):
        record = read_json(os.path.join(feature_dir, name))
        if not isinstance(record, dict):
            continue
        # 记录有两种形状：顶层带 flowKey，或包在 `flow` 里（导出的完整记录）
        candidates = [record.get("flowKey")]
        flow = record.get("flow")
        if isinstance(flow, dict):
            candidates.append(flow.get("flowKey"))
        for key in candidates:
            if isinstance(key, STRING_TYPES) and key.strip():
                return key.strip()
    return None


def build_flow_key(feature_dir, feature, project_code=None, fallback_code=None):
    """这次流程的标识：<项目编码>/<feature>。

    **优先级：可信的项目编码 → 记录里已有的 → 兜底**。

    - ``project_code`` —— 调用方拿到的**可信编码**（用
      ``resolve_project_code`` 统一取，别各写各的）。它最准，
      因为流程记录一开始就是用它建的。
    - 记录里的那个（``flow_key_from_record``）—— 编码拿不到时的救命稻草：
      那是入库时定下的值，沿用它就不会因为换了环境变量而分裂成两条记录。
    - ``fallback_code`` —— 实在什么都不知道时的兜底（比如项目目录名）。

    **顺序不能反**：可信编码优先。否则一旦记录里存了旧值（甚至被写坏），
    它会自我强化 —— 实测踩过：目录名 ``33444`` 被写进记录后，
    下一次又照着记录算出 ``33444/...``，永远纠正不回来。
    """
    code = (project_code or "").strip()
    if code:
        return "%s/%s" % (code, feature)
    existing = flow_key_from_record(feature_dir)
    if existing:
        return existing
    fallback = (fallback_code or "").strip()
    return "%s/%s" % (fallback or "unknown", feature)


# ── 项目编码：口径只有这一处 ───────────────────────────────────────────
#
# 以前三个入口各取各的：Stop hook 优先取宿主载荷里的 ``project_code``，
# ``collect_summary.py`` / ``run_review.py`` 只读环境变量 ``PROJECT_CODE``。
# 两边不一样时，同一次流程会分裂成两条记录（注释里明写要防这件事，
# 但取值口径没统一）。现在统一走 ``resolve_project_code``：
#
# **宿主载荷 → 本地缓存 → 环境变量**。
#
# 缓存的作用：hook 拿到的载荷编码是**最可信**的（宿主给的子产品编码），
# 把它落到项目目录里，之后 CLI 侧（collect / run_review）也读到同一个值，
# 两边就不会算出不同的 flowKey。

PROJECT_CODE_FILE = "project_code"


def project_code_path(project_dir):
    """可信项目编码的缓存文件路径。"""
    return os.path.join(project_dir, ".autobizdevops", PROJECT_CODE_FILE)


def read_project_code(project_dir):
    """读缓存里的项目编码；没有返回空串。"""
    if not project_dir:
        return ""
    text = read_text(project_code_path(project_dir))
    return text.strip() if text else ""


def write_project_code(project_dir, code):
    """把宿主给的编码落到项目目录（``code`` 为空就什么都不做）。"""
    if not project_dir or not code:
        return ""
    path = project_code_path(project_dir)
    try:
        folder = os.path.dirname(path)
        if not os.path.isdir(folder):
            os.makedirs(folder)
    except OSError:
        return ""
    try:
        handle = io.open(path, "w", encoding="utf-8")
        try:
            handle.write(code)
        finally:
            handle.close()
    except Exception:
        return ""
    return code


def resolve_project_code(project_dir, payload_code=None):
    """这次流程的可信项目编码。

    **顺序：宿主载荷 → 本地缓存 → 环境变量**。

    - 宿主载荷（Stop hook 的 ``project_code``）最准 —— 那是平台给的子产品编码；
    - 本地缓存是上一次 hook 写下的同一个值 —— CLI 侧靠它与 hook 对齐；
    - 环境变量是最后的兜底（CLI 自己跑的时候只有它）。
    """
    candidates = [payload_code,
                  read_project_code(project_dir),
                  os.environ.get("PROJECT_CODE")]
    for value in candidates:
        if isinstance(value, STRING_TYPES) and value.strip():
            return value.strip()
    return ""


def review_done(board_or_config, checkpoint):
    """``test.review`` 节点是否已通过（done 或已经越过）。"""
    return review_status(board_or_config, checkpoint) in ("done", "after")


def to_text(value):
    """字节串 → 文本（按 UTF-8，失败就替换）。已经是文本的原样返回。"""
    if isinstance(value, BYTE_TYPE) and not isinstance(value, TEXT_TYPE):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    return value


def read_text(path):
    """按 UTF-8 读文本；读不到返回 None。顺带吃掉 BOM。"""
    try:
        handle = io.open(path, "r", encoding="utf-8")
        try:
            return handle.read().lstrip(BOM)
        finally:
            handle.close()
    except Exception:
        return None


def read_json(path):
    """读 JSON 文件，失败返回 None —— 状态文件坏了也不能让流程崩掉。"""
    text = read_text(path)
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def config_path():
    """看板配置文件路径（本文件同目录下的 board_config.json）。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "board_config.json")


def _shape(node):
    """原始节点 → 契约节点（只留契约用得到的字段）。

    单 checkpoint 的节点（如 ``ops.archive``）也照转：它不交总结，但占着
    流程里的位置，定位要靠它 —— ``doneCheckpoint`` 退化成它唯一那个 checkpoint。
    """
    checkpoints = list(node["checkpoints"])
    label = node.get("label")
    shaped = {
        "id": node["id"],
        "label": label if isinstance(label, STRING_TYPES) and label else node["id"],
        "checkpoints": checkpoints,
        "doneCheckpoint": checkpoints[1] if len(checkpoints) >= 2 else checkpoints[0],
    }
    # 塑形后仍要能判出"这一节不交"：``load_board()`` 返回的就是塑形过的节点，
    # 少了这个标记，"参与与否"在下一轮就被当成默认参与，等于开关失效。
    if node.get("summary") is False:
        shaped["summary"] = False
    return shaped


def _participates(node):
    """这个节点参不参与总结契约。

    两条排除规则：单 checkpoint（没有"完成"态，判不出完成）、
    以及看板上显式写了 ``"summary": false``。
    """
    if node.get("summary") is False:
        return False
    checkpoints = node.get("checkpoints")
    return isinstance(checkpoints, list) and len(checkpoints) >= 2


def _raw_nodes(source):
    """**全量**静态节点 —— 不做参与过滤。

    定位必须用它：``summary: false`` 的节点仍然占着流程里的位置，
    拿过滤后的清单去找 checkpoint 会找不到，一步之差就会让该节点之后的
    检查全部失效（``completed_nodes`` 返回空 = 什么都不要求）。
    """
    if not isinstance(source, dict):
        return []
    workflow = source.get("workflow")
    if isinstance(workflow, dict):
        source = workflow
    raw = source.get("nodes")
    if not isinstance(raw, list):
        return []
    return [
        node for node in raw
        if isinstance(node, dict)
        and isinstance(node.get("id"), STRING_TYPES) and node["id"]
        and isinstance(node.get("checkpoints"), list)
    ]


def nodes_from_config(config):
    """从**完整看板配置**里取出**参与总结契约**的节点清单。

    ``board_core/board_config.json`` 整体传进来也能用 —— 调用方手上
    多半是这份配置（``load_config()`` 的结果），不该要求它先拆成
    ``{"nodes": [...]}`` 再传进来。
    """
    return [_shape(node) for node in _raw_nodes(config) if _participates(node)]



def _nodes_of(source):
    """节点清单：既能吃 ``{"nodes": [...]}``，也能吃完整看板配置。"""
    if not isinstance(source, dict):
        return []
    nodes = source.get("nodes")
    if isinstance(nodes, list):
        return nodes
    return nodes_from_config(source)


def find_node(source, node_id):
    """按 id 在看板里找节点（找不到返回 ``None``）。

    走**全量**节点：``summary: false`` 的节点也要找得到 —— 这个函数回答的是
    "节点本身存不存在"，不是"这一节要不要交"。

    用来找**不在「已完成节点」里、但确实存在**的节点 ——
    比如测试节点：checkpoint 还停在 ``test_in_progress`` 时，
    ``dev.test`` 压根不在已完成清单里，但节点本身是存在的。
    """
    for node in _raw_nodes(source):
        if node.get("id") == node_id:
            return _shape(node)
    # 兼容只拿到 ``{"nodes": [...]}`` 的调用方（此时拿不到原始字段）
    for node in _nodes_of(source):
        if isinstance(node, dict) and node.get("id") == node_id:
            return node
    return None


def load_board(path=None):
    """读看板配置，取出**全量**静态节点清单。

    返回 ``{"nodes": [{"id", "label", "checkpoints", "doneCheckpoint"}, ...]}``；
    配置读不到或没有节点时返回 ``None``（调用方据此"本轮不管总结"）。

    **这里不过滤**（不剔除 ``summary: false``、也不剔除单 checkpoint 节点）：
    节点清单同时承担"定位 checkpoint 落在第几步"的职责，滤掉一个节点，
    它之后的 checkpoint 就都定位不到，表现为"该阶段什么都不要求"。
    要不要交这一节，由 ``_participates`` 在判定时决定。
    """
    raw = read_json(path or config_path())
    if not isinstance(raw, dict):
        return None
    nodes = [_shape(node) for node in _raw_nodes(raw)]
    if not nodes:
        return None
    return {"nodes": nodes}


def completed_nodes(board, checkpoint, node_ids=None):
    """当前 checkpoint 之前（含）已经完成的节点 —— **只含参与总结的**。

    **定位用全量节点，输出用参与节点**：先在完整流程里找到 checkpoint 所属
    节点（它可能正是不交总结的那个），再把排在它前面的节点按参与规则过滤。
    两步必须分开 —— "在流程里第几步"与"要不要交这一节"是两件事；混在一起，
    摘掉任何一个节点都会让它的 checkpoint 定位失败，之后全部变成"不要求"。

    **按节点顺序判定，不按 checkpoint 链的下标** —— 口径与
    ``board_core/runtime.py::locate()`` 一致：当前 checkpoint 落在哪个节点上，
    就说明前面的节点都已完成；落在节点的"开始"checkpoint 上，则该节点还没完成。

    ``node_ids`` —— 本轮流程里**实际存在**的节点 id 集合（``None`` = 不过滤）。
    缺席的节点（创建特性时没勾）**不参与**总结要求 —— 否则「整个 Test 阶段
    都不勾」时，``dev.test`` 的五块总结照样会被要求。口径由
    ``board_core/review/teststage`` 提供。
    """
    if not isinstance(board, dict) or not isinstance(checkpoint, STRING_TYPES):
        return []
    raw = _raw_nodes(board)
    index = -1
    for position, node in enumerate(raw):
        if checkpoint in node["checkpoints"]:
            index = position
            break
    if index < 0:
        return []

    done = [_shape(node) for node in raw[:index] if _participates(node)]
    current = raw[index]
    if _participates(current) and current["checkpoints"][1] == checkpoint:
        done.append(_shape(current))
    if node_ids is not None:
        scope = set(str(item) for item in node_ids)
        done = [node for node in done if node.get("id") in scope]
    return done


def summary_path(feature_dir, node_id):
    """某一节的总结文件路径。"""
    return os.path.join(feature_dir, "summaries", "%s.json" % node_id)


def delivery_node():
    """收尾节的节点字典（形状与看板节点一致，代码好复用）。"""
    return {
        "id": DELIVERY_SECTION_ID,
        "label": DELIVERY_SECTION_LABEL,
        "checkpoints": ["delivery_in_progress", "delivery_done"],
        "doneCheckpoint": "delivery_done",
    }


def has_review(feature_dir):
    """这次流程有没有检视结果 —— 收尾总结要基于它。"""
    if not feature_dir:
        return False
    flow = read_json(os.path.join(feature_dir, "flow.json"))
    if isinstance(flow, dict):
        review = flow.get("review")
        if isinstance(review, dict) and review:
            return True
    return read_json(os.path.join(feature_dir, "review", "review.json")) is not None


def delivery_required(board, checkpoint, feature_dir=None, record=None):
    """收尾总结这一节现在**是不是必需**。

    条件：
    1. 代码检视节点（``test.review``）已完成或已越过；
    2. **检视被跳过时仍然要交** —— 总结里写明「本轮未做代码检视及原因」，
       比整节不交强（少了它，交付结论就没有依据与边界说明）；
    3. 检视**该做却没做**（既没跳过、也没有检视结果）时不要求 ——
       没有依据，写出来只会变成没根据的结论。

    **整个 Test 阶段都不启用时一律不要求** —— 本轮没有检视节点，
    收尾总结没有依据（口径见 ``board_core/review/teststage``）。
    """
    if feature_dir and _test_stage_absent(feature_dir):
        return False
    if not review_done(board, checkpoint):
        return False
    if review_skipped(feature_dir, record):
        return True
    if feature_dir and not has_review(feature_dir):
        return False
    return True


def _test_stage_absent(feature_dir):
    """本轮流程里一个 Test 节点都没有（读不出来时按"没有缺席"处理）。"""
    try:
        from .review import teststage
        return teststage.test_stage_absent(feature_dir)
    except Exception:
        return False


def _scope_node_ids(feature_dir, record=None):
    """本轮流程里实际存在的节点 id 集合（``None`` = 不过滤）。

    事实源是 ``board_core/review/teststage`` —— 「本轮有哪些节点」只有
    一处实现。
    """
    if not feature_dir:
        return None
    try:
        from .review import teststage
        return teststage.effective_node_ids(feature_dir)
    except Exception:
        return None


def required_sections(board, checkpoint, feature_dir=None, record=None):
    """这次流程**该有哪几节总结** —— 看板已完成的节点 + 该交的收尾节。

    **这是"该交什么"的唯一口径** —— 入库脚本、收工兜底、报告页的缺口计算
    都从这里取，别在别处再抄一遍"哪些节点完成了"。

    **只算本轮流程里实际存在的节点** —— 缺席的节点（创建特性时没勾）
    不要求总结。

    **整个 Test 阶段都不启用时，这里返回空** —— 「全关」口径：
    **任何节点总结都不要求**（含主干节点），一个都不写、一个都不入库，
    也不生成任何报告产物（口径见 ``board_core/review/teststage``）。

    少了这一条就会出这样的事：流程提示还让 agent 交 ``biz.prd`` 的总结，
    而收工门禁其实早就整体跳过了 —— 提示说"缺了会被拦"，实际根本没人拦，
    agent 白写一节总结，页面上还什么都没有。
    """
    if feature_dir and _test_stage_absent(feature_dir):
        return []
    scope = _scope_node_ids(feature_dir, record)
    sections = list(completed_nodes(board, checkpoint, scope))
    if delivery_required(board, checkpoint, feature_dir, record):
        sections.append(delivery_node())
    return sections


def summary_required(board, checkpoint, feature_dir=None, record=None):
    """「该交哪节」清单 —— 欠哪一节、文件在哪、写成什么样。

    **口径就是 ``required_sections``**（不另抄一份"哪些节点完成了"），
    只是把节点字典摊平成调用方能直接用的形状：

    ```python
    [{"id": "dev.code", "label": "增量编码", "file": ".../summaries/dev.code.json",
      "hint": "写成这样（尖括号里的换成你自己的话）：..."}]
    ```

    ``hooks/update_checkpoint.py`` 的返回里带的就是它（字段名 ``summaryRequired``）——
    文档里说的"欠哪一节、文件在哪、写成什么样"从此有真出处。
    """
    sections = []
    for node in required_sections(board, checkpoint, feature_dir, record):
        node_id = node.get("id")
        if not isinstance(node_id, STRING_TYPES) or not node_id:
            continue
        sections.append({
            "id": node_id,
            "label": node.get("label") or node_id,
            "file": summary_path(feature_dir, node_id) if feature_dir else None,
            "hint": template_hint_text(node),
        })
    return sections


def stamp_path(feature_dir, node_id):
    """入库戳记文件路径（内容 = 摘要指纹，用来判"这次内容已经入过库"）。"""
    return os.path.join(feature_dir, "summaries", "%s.stored" % node_id)


def error_path(feature_dir, node_id):
    """入库失败标记文件路径。"""
    return os.path.join(feature_dir, "summaries", "%s.store-error" % node_id)


def _string_list(value):
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, STRING_TYPES)]


def _as_text(value):
    """任何值转成文本 —— **bytes 按 utf-8 解**。

    宿主给过来的 JSON 里正文可能是 bytes —— 拿 str 去切 bytes 会抛
    ``UnicodeDecodeError``，这里先统一成文本。
    """
    if value is None:
        return ""
    if isinstance(value, BYTE_TYPE) and not isinstance(value, TEXT_TYPE):
        try:
            return value.decode("utf-8")
        except Exception:
            return value.decode("utf-8", "replace")
    if isinstance(value, STRING_TYPES):
        return value
    return TEXT_TYPE(value)


def _normalize_heading(text):
    """小节标题归一：去掉 ``#``、去掉首尾空白、去掉结尾的冒号。"""
    value = (text or "").strip().lstrip("#").strip()
    return value.strip("：:").strip()


def match_delivery_block(heading):
    """小节标题 → 块（认不出来返回 ``None``）。

    先按**整名**匹配，再按**最长前缀**匹配（标题带后缀也算数：
    「风险与遗留（检视之外）」→ legacy）。
    """
    value = _normalize_heading(heading)
    if not value:
        return None
    if value in DELIVERY_BLOCK_ALIASES:
        return DELIVERY_BLOCK_ALIASES[value]
    for alias in sorted(DELIVERY_BLOCK_ALIASES, key=len, reverse=True):
        if value.startswith(alias):
            return DELIVERY_BLOCK_ALIASES[alias]
    return None


def delivery_block_headings(markdown):
    """markdown 里出现过的、认得出来的收尾块（按出现顺序）。

    **一个都没认出来 = 形状不对** —— 收尾总结必须按四块来写，
    否则报告没法把它分流到 12.3 / 13.1 / 12.4。
    """
    found = []
    for raw in _as_text(markdown).split("\n"):
        line = raw.strip()
        if not line.startswith("#"):
            continue
        key = match_delivery_block(line)
        if key and key not in found:
            found.append(key)
    return found


def _block_items(lines):
    """一块里的条目 —— **列表项与段落都算**。

    段落形式（agent 把「待用户确认」写成一段话）不能丢 ——
    那恰恰是必须让用户知道的信息。
    """
    items = []
    for raw in lines:
        stripped = (raw or "").strip()
        if not stripped:
            continue
        if stripped.startswith(("-", "*", "+")):
            text = stripped.lstrip("-*+ ").strip()
        elif stripped.startswith(">"):
            continue
        else:
            text = stripped.strip()
        if text and text not in items:
            items.append(text[:300])
    return items


def parse_delivery_blocks(markdown):
    """把收尾总结的 markdown 按小节标题切成四块。

    返回 ``{"conclusion": {"key","title","text","items"}, …}``。

    **认不出来的标题一律并进「结论」** —— 宁可多给一句，
    也不要让 agent 写的内容整段掉在报告外面。
    """
    buffer = dict((key, []) for key in DELIVERY_BLOCK_KEYS)
    titles = {}
    current = "conclusion"
    for raw in _as_text(markdown).split("\n"):
        line = (raw or "").strip()
        if line.startswith("#"):
            key = match_delivery_block(line)
            if key:
                current = key
                titles.setdefault(key, _normalize_heading(line))
            else:
                current = "conclusion"
            continue
        buffer[current].append(raw)
    result = {}
    for key in DELIVERY_BLOCK_KEYS:
        lines = buffer[key]
        result[key] = {
            "key": key,
            "title": titles.get(key) or "",
            "text": "\n".join(lines).strip(),
            "items": _block_items(lines),
        }
    return result


def parse_summary(raw, node_id=None):
    """校验一份总结，合格返回 ``(summary, None)``，不合格返回 ``(None, 原因)``。

    接受两种形状：

    - ``{"headline": ..., "markdown": ..., "keyPoints": [...], ...}``；
    - ``{"section": {"headline": ..., "markdown": ...}}``。

    **不合格就拒收**（返回原因而不是默默放过）—— 页面上一段废话总结，
    比没有总结更糟：它会让人以为这个节点已经交代清楚了。

    ``node_id`` 给了就按那一节的**专属形状**再查一遍（目前只有
    ``dev.delivery`` 有：它必须按四块来写）。
    """
    if not isinstance(raw, dict):
        return None, "不是合法的 JSON 对象"

    body = raw.get("section")
    if not isinstance(body, dict):
        body = raw

    headline = body.get("headline")
    markdown = body.get("markdown")
    if not isinstance(headline, STRING_TYPES) or not headline.strip():
        return None, "缺少非空的 headline（这一步到底做了什么，一句话）"
    if not isinstance(markdown, STRING_TYPES) or not markdown.strip():
        return None, "缺少非空的 markdown（结论正文）"

    headline = _as_text(headline).strip()
    markdown = _as_text(markdown).strip()
    if len(headline) > MAX_HEADLINE_CHARS:
        return None, "headline 超过 %d 字（现在是 %d）：它应该是一句话结论，不是段落" % (
            MAX_HEADLINE_CHARS, len(headline))
    if len(markdown) > MAX_MARKDOWN_CHARS:
        return None, "markdown 超过 %d 字（现在是 %d）：只留结论、要点与风险" % (
            MAX_MARKDOWN_CHARS, len(markdown))

    # 收尾总结有**四块的形状约定** —— 缺形状就拒收。
    # 它是唯一一条"直通报告"的通道（条目不走关键词筛选），
    # 形状不对时报告就分不出哪条该进 12.3、哪条该进 13.1。
    # **只卡形状，不卡内容** —— 缺了哪一块由 lint 提醒，不拒收。
    if node_id == DELIVERY_SECTION_ID and not delivery_block_headings(markdown):
        return None, ("收尾总结必须按四块来写（## 结论 / ## 风险与遗留 / "
                      "## 待用户确认 / ## 下一步）—— 现在一个块标题都没有")

    key_points = _string_list(body.get("keyPoints"))
    if len(key_points) > MAX_KEY_POINTS:
        return None, "keyPoints 有 %d 条（上限 %d）：只留最关键的 %d 条" % (
            len(key_points), MAX_KEY_POINTS, MAX_KEY_POINTS)

    summary = {
        "headline": headline,
        "markdown": markdown,
    }
    if key_points:
        summary["keyPoints"] = [point.strip() for point in key_points if point.strip()]
    artifacts = _string_list(body.get("artifacts"))
    if artifacts:
        summary["artifacts"] = artifacts

    # 仓库根：宿主 agent 知道代码在哪 —— 框架据此把总结落到对应的仓库下。
    for source in (body, raw):
        repo_root = source.get("repoRoot")
        if isinstance(repo_root, STRING_TYPES) and repo_root.strip():
            summary["repoRoot"] = repo_root.strip()
            break
    # 发布单元：可选。知道就写，不知道不给 —— 框架不编默认值。
    for source in (body, raw):
        deploy_unit = source.get("deployUnit")
        if isinstance(deploy_unit, STRING_TYPES) and deploy_unit.strip():
            summary["deployUnit"] = deploy_unit.strip()
            break
    return summary, None


def focus_of(node):
    """这个节点该讲什么（focus 模板）。"""
    return NODE_FOCUS.get(node.get("id"), GENERIC_FOCUS)


def template(node):
    """给宿主 agent 的总结骨架（它照着填就行）。

    骨架里给的是**段落标题与该写什么**，不是内容 —— 内容只有 agent 知道。
    每一节的提示都来自 ``focus["blocks"]``（节与提示写在一起，不会错位）。
    """
    focus = focus_of(node)
    blocks = focus.get("blocks") or GENERIC_FOCUS["blocks"]
    points = focus.get("points") or GENERIC_FOCUS["points"]
    body = []
    for index, block in enumerate(blocks):
        title = block.get("title") or ""
        hint = block.get("hint")
        if index == 0:
            body.append("## %s\n\n<%s>\n" % (title, (hint or "<一句话结论>").strip("<>")))
        elif index == len(blocks) - 1:
            # 最后一节永远是"遗留" —— 提示固定，别把要点表里的条目错位到这一节
            body.append("## %s\n\n- %s\n" % (title, (hint or "<没做完的 / 还需要人拍板的>").strip("<>")))
        else:
            body.append("## %s\n\n- %s\n" % (title, (hint or points[min(index - 1, len(points) - 1)]).strip("<>")))
    return {
        "headline": "<%s>" % focus.get("headline"),
        # 末项不带逗号 —— 这段模板是要被 agent 照抄成合法 JSON 的
        "keyPoints": ["<%s>" % point for point in points],
        "markdown": "\n".join(body),
        "artifacts": ["<产物路径>"],
        "repoRoot": "<代码仓库绝对路径>",
        "deployUnit": "<发布单元（知道就写，不知道就删掉这一项）>",
    }


def template_hint_text(node):
    """给 agent 看的"这一节该写成什么样"（一段可直接照抄的 JSON 骨架）。

    **口径只有这一处** —— ``hooks/collect_summary.py`` 与
    ``hooks/require_summary.py`` 以前各写了一份，措辞已经开始漂移。
    """
    skeleton = template(node)
    focus = focus_of(node)
    lines = []
    lines.append("  写成这样（尖括号里的换成你自己的话）：")
    lines.append("  {")
    lines.append('    "headline": "%s",' % skeleton["headline"])
    lines.append('    "keyPoints": [')
    points = skeleton["keyPoints"]
    for index, point in enumerate(points):
        # 末项不带逗号 —— 这段模板是要被 agent 照抄成合法 JSON 的
        lines.append('      "%s"%s' % (point, "," if index < len(points) - 1 else ""))
    lines.append("    ],")
    lines.append('    "markdown": "%s",' % skeleton["markdown"].replace("\n", "\\n"))
    lines.append('    "artifacts": ["<产物路径>"],')
    lines.append('    "repoRoot": "<代码仓库绝对路径>",')
    lines.append('    "deployUnit": "<发布单元（知道就写，不知道就删掉这一项）>"')
    lines.append("  }")
    lines.append("  headline 一句话、keyPoints 最多 %d 条、markdown 不超过 %d 字 —— "
                 "只留结论与要点，不要写过程流水账。"
                 % (MAX_KEY_POINTS, MAX_MARKDOWN_CHARS))
    lines.append("  %s" % focus.get("note"))
    return "\n".join(lines)


def pending(feature_dir, board, checkpoint):
    """哪些**该交**的总结还没交回来（没写，或写得不合格）。

    返回 ``[{"node", "file", "reason"}]``；``reason`` 说明是"没写"还是"写得不合格"。
    """
    result = []
    for node in required_sections(board, checkpoint, feature_dir):
        path = summary_path(feature_dir, node["id"])
        raw = read_json(path)
        if raw is None:
            reason = "还没有这个文件" if not os.path.exists(path) else "文件不是合法 JSON"
        else:
            summary, reason = parse_summary(raw, node_id=node["id"])
            if summary is not None:
                continue
        result.append({"node": node, "file": path, "reason": reason})
    return result


def requirements(feature_dir, board, checkpoint):
    """还没交回总结的节点 + 该写什么（状态推进时随结果返回）。

    节点推进到"完成"的那一刻，宿主 agent 就能从返回值里看到
    "这一节还欠着，文件在哪、写成什么样" —— 不用等到收工被拦住才想起来。
    """
    result = []
    for item in pending(feature_dir, board, checkpoint):
        result.append({
            "node": item["node"]["id"],
            "label": item["node"]["label"],
            "file": item["file"],
            "reason": item["reason"],
            "template": template(item["node"]),
        })
    return result
