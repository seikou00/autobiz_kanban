# -*- coding: utf-8 -*-
"""**总结入库前的质量体检**。

放在检视层而不是契约层（``board_core/summary.py``）—— 因为它要用检视层的
筛选口径（``user_facing`` 的内部术语表与用户信号表）。契约层不该反过来
依赖检视层。

**只警告，不拒收** —— 判定靠关键词，可能误伤。真正卡人的地方只有"形状不对"
（``summary.parse_summary``）；内容好不好由人判断，脚本不该替人做决定。

体检口径与报告页的筛选口径**同一份**（``user_facing.py``），
不会出现"体检过了、页面上还是被筛掉"。

只用标准库，**要求 Python 3.7+**。
"""

import json
import os
import re

from . import user_facing
from .model import DELIVERY_SECTION_ID
# **契约层**：收尾总结的四块口径只有这一处（review → contract 的方向是对的）。
from ..summary import parse_delivery_blocks
from ..summary import TEST_NODE_ID

# **字符串类型** —— ``json.loads`` 出来的是 ``str``。
STRING_TYPES = (str,)

# 没有信息量的说法 —— 命中就提醒删掉。
EMPTY_PHRASES = [
    r"提升了?代码质量",
    r"质量良好",
    r"基本完成",
    r"显著提升",
    r"优化了?代码",
    r"保证了?代码质量",
    r"提高了?可维护性",
]

# 总结里提到的文件路径（带目录分隔符才查 —— 只有文件名的多半是举例）
_FILE_PATH_RE = re.compile(
    r"(?<![\w./\\-])((?:[\w.-]+[/\\])+[\w.-]+\.[A-Za-z0-9]{1,8})")

# 需要人拍板的信号 —— **别把"需要人工确认"算进来**：
# 那说的是证据没提供，不是"要谁来拍板"。
_DECISION_RE = re.compile(
    r"待确认|待定|待产品确认|待业务确认|需产品确认|需业务确认|"
    r"需用户确认|需在.{0,12}确定")

# ── 收尾总结（`dev.delivery`）专属 ─────────────────────────────────────────
#
# **通用规则对收尾总结不够用** —— 它的风险不在"写得糙"，
# 而在三件具体的事上：
#
# 1. **结论跟检视结果打架** —— 写"可以合入"，报告里却检出严重问题；
# 2. **复述报告已经写好的内容** —— 问题清单、覆盖率；
# 3. **该拍板的事没有出口** —— 「待用户确认」整块漏写，那正是唯一
#    一条直通 13.1 的通道（漏写时静默通过，没人拦）。

# 收尾结论里"这次没问题 / 可以合入"的说法。
_DELIVERY_CLAIM_RE = re.compile(
    r"可以合入|可以收尾|可以交付|可以上线|可以发布|验收通过|测试通过|"
    r"已通过|没有问题|无问题|全部通过|质量良好|基本完成|直接合入")

# **声明"通过了"** —— 与"可以合入"（那是判断）不是一回事。
# 声明"通过了"就得有证据，没证据只能写「未提供」。
_DELIVERY_PASS_CLAIM_RE = re.compile(
    r"验收通过|测试通过|已通过|全部通过|没有问题|无问题")

# 报告**已经写好**的内容 —— 收尾总结再抄一遍就是重复。
_REPORT_ECHO_RE = re.compile(
    r"检出\s*[0-9]+\s*个问题|覆盖率|问题清单|严重\s*[0-9]+\s*个")

# 「谁来做」—— 下一步没有责任人等于没排期。
_OWNER_RE = re.compile(
    r"@\S+|由[^，。；、]{1,10}(负责|来做|来补|来确认|处理|跟进|推动)|"
    r"(开发|测试|产品|业务|前端|后端|架构|运维|安全|数据)同学|"
    r"责任人|负责人|owner", re.IGNORECASE)


def _matched_phrases(text, patterns):
    hits = []
    for pattern in patterns:
        match = re.search(pattern, text or "")
        if match:
            hits.append(match.group(0))
    return hits


def _candidate_paths(text):
    """从文本里摘出"看起来像文件路径"的候选。"""
    found = []
    for raw in _FILE_PATH_RE.findall(text or ""):
        value = raw.replace("\\", "/").strip("/")
        if not value or value in found:
            continue
        found.append(value)
    return found


def _path_exists(value, roots):
    for root in roots:
        if not root:
            continue
        try:
            if os.path.exists(os.path.join(root, value)):
                return True
        except Exception:
            continue
    return False


def lint_summary(summary, feature_dir=None, repo_root=None, node_id=None):
    """入库前的质量体检 —— 返回**警告列表**（空列表 = 没问题）。

    警告不是拒收：判定可能误伤。真正卡人的地方只有"形状不对"。

    ``node_id`` 给了就按那一节的**专属规则**再查一遍 ——
    目前只有 ``dev.delivery``（收尾总结）有。
    """
    warnings = []
    summary = summary or {}
    headline = summary.get("headline") or ""
    markdown = summary.get("markdown") or ""
    points = summary.get("keyPoints") or []
    artifacts = summary.get("artifacts") or []

    # ① 内部术语 —— 报告页会把这类内容筛掉，白写。
    for text in [headline] + list(points):
        if user_facing.has_tech(text):
            warnings.append("要点里出现了只有开发看得懂的内部细节（%s）—— "
                            "报告页会筛掉，换成用户能读懂的说法"
                            % user_facing.strip_internal_refs(text)[:30])
            break

    # ② 没有信息量的说法
    empty = _matched_phrases(headline + "\n" + markdown, EMPTY_PHRASES)
    if empty:
        warnings.append("出现了没有信息量的说法（%s）—— 换成具体的事实"
                        % "、".join(sorted(set(empty))[:3]))

    # ③ 要点重复
    seen = []
    for point in points:
        text = point.strip()
        if text in seen:
            warnings.append("要点里有重复条目：%s" % text[:30])
            break
        seen.append(text)

    # ④ 需要人拍板的事，最好单独写进「## 待用户确认」
    #    （收尾总结不走这条 —— 它的条目直通报告，不过滤；
    #     收尾总结另有专属规则，说的也更准）
    if node_id != DELIVERY_SECTION_ID \
            and _DECISION_RE.search(markdown) \
            and "待用户确认" not in markdown and "需用户确认" not in markdown:
        warnings.append("markdown 里有需要人拍板的事，但没写进「## 待用户确认」小节 —— "
                        "那一节的条目一律进报告页，混在「## 遗留」里会被筛掉")

    # ⑤ 路径对不上 —— 可能是编的，也可能是写错了。
    roots = [feature_dir, repo_root]
    missing = []
    for value in _candidate_paths(markdown) + [str(item) for item in artifacts]:
        if not value or value in missing:
            continue
        if not _path_exists(value, roots):
            missing.append(value)
    if missing:
        warnings.append("提到了找不到的文件：%s —— 确认路径写对没有（找不到会让人以为是编的）"
                        % "、".join(missing[:3]))

    # ⑥ 收尾总结专属规则 —— 只在这一节查（别的节点没有这些风险）。
    if node_id == DELIVERY_SECTION_ID:
        warnings.extend(_lint_delivery(summary, feature_dir=feature_dir))
    # ⑥′ 测试节点专属规则 —— 免责性结论必须附一条可复现观测。
    if node_id == TEST_NODE_ID:
        warnings.extend(_lint_test_observations(summary))
    # ⑦ **总结里的测试数字 ↔ 收编到的证据** —— 哪个节点都算数。
    warnings.extend(_lint_test_counts(summary, feature_dir=feature_dir,
                                      repo_root=repo_root))
    return warnings


# ── 测试节点（`dev.test`）专属 ─────────────────────────────────────────────
#
# **免责性结论必须附一条可复现观测** —— 上一轮整轮最大的失误就是：子代理给出
# 「后端签名与前端不一致」这类**免责性结论**，未经复核就进了交付报告，而真实
# 观测是「HTTP 200 + result 全 null」。**证据要写观测，不是推导出的机制。**
#
# 这里**只查文本形状，不判结论真伪** —— 真伪由人判；插件只保证「有没有附证据」。

# 免责性措辞
_EXCULPATORY_RE = re.compile(
    r"环境缺陷|不是本次改动的问题|与本次改动无关|历史遗留|外部原因|环境问题")

# 可复现观测的特征：HTTP 状态码 / 命令退出码 / review 产物路径
_OBSERVATION_RE = re.compile(
    r"HTTP\s*\d{3}|退出码\s*\d+|exit\s*code\s*\d+|"
    r"review[/\\]evidence[/\\][\w./\\-]+|review[/\\][\w./\\-]+\.json",
    re.IGNORECASE)

# 只看这三节（`dev.test` 的五块里，免责性结论最容易出现在这里）
_TEST_OBSERVATION_SECTIONS = (u"环境与前置", u"结论", u"没测到什么")


def _markdown_sections(markdown):
    """按 ``## 标题`` 切块 → ``[(标题, 正文)]``（标题前的内容归到「（前言）」）。"""
    sections = []
    title = u"（前言）"
    lines = []
    for line in (markdown or u"").splitlines():
        stripped = line.strip()
        if stripped.startswith(u"## "):
            sections.append((title, u"\n".join(lines)))
            title = stripped[3:].strip()
            lines = []
        else:
            lines.append(line)
    sections.append((title, u"\n".join(lines)))
    return sections


def _lint_test_observations(summary):
    """测试节点专属体检 —— **只提醒，不拒收**。

    命中免责性措辞、同一节里却没有任何可复现观测特征 → 提醒补上。
    """
    warnings = []
    markdown = summary.get("markdown") or u""
    for title, text in _markdown_sections(markdown):
        if not any(name in title for name in _TEST_OBSERVATION_SECTIONS):
            continue
        hit = _EXCULPATORY_RE.search(text)
        if not hit:
            continue
        if _OBSERVATION_RE.search(text):
            continue
        warnings.append(
            u"「%s」里写了免责性结论（%s），却没附一条可复现观测 —— "
            u"证据要写观测（HTTP 状态码 / 命令退出码 / review 产物路径），"
            u"不是推导出的机制；没验证的必须标注「未验证」。"
            % (title, hit.group(0)))
    return warnings


# ── 收尾总结（`dev.delivery`）的专属体检 ───────────────────────────────────


def _read_json(path):
    try:
        with open(path, "rb") as handle:
            return json.load(handle)
    except Exception:
        return None


def _review_critical_count(feature_dir):
    """这次检视的**严重**问题数 —— 读不到就当 0（不凭空指控）。"""
    if not feature_dir:
        return 0
    data = _read_json(os.path.join(feature_dir, "review", "review.json"))
    if not isinstance(data, dict):
        return 0
    stats = data.get("stats") or {}
    counts = stats.get("findingsBySeverity") or {}
    try:
        return int(counts.get("critical") or 0)
    except Exception:
        return 0


def _has_evidence(feature_dir):
    """这次流程有没有补写过证据（``review/delivery.json``）。"""
    if not feature_dir:
        return False
    data = _read_json(os.path.join(feature_dir, "review", "delivery.json"))
    if not isinstance(data, dict):
        return False
    for value in data.values():
        if isinstance(value, dict) and (value.get("status") or value.get("evidence")):
            return True
    return False


# ── 总结里的测试数字 ↔ 收编到的证据 ───────────────────────────────────────
#
# **先抽数字，再判成败** —— 别用 ``"失败" in status`` 这种子串判断：
# 「0 失败」里也有"失败"两个字，会把全过判成失败。
_PASS_COUNT_RE = re.compile(r"(\d+)\s*(?:个|条|项)?\s*通过")
_FAIL_COUNT_RE = re.compile(r"(\d+)\s*(?:个|条|项)?\s*失败")
_SKIP_COUNT_RE = re.compile(r"(\d+)\s*(?:个|条|项)?\s*跳过")
_STATUS_COUNT_RE = re.compile(r"(\d+)\s*通过\s*/\s*(\d+)\s*失败"
                               r"(?:\s*/\s*(\d+)\s*跳过)?")


def _evidence_counts(feature_dir, repo_root=""):
    """收编到的**单测 / E2E 计数** —— ``{"unitTest": {...}, "e2eTest": {...}}``。

    **只认能解析出数字的产物** —— 解析不出来就当没有这一类，
    不拿半个结果去对账。
    """
    counts = {}
    if not feature_dir:
        return counts
    try:
        from . import evidence as review_evidence
        collected, _trace = review_evidence.collect_evidence(feature_dir,
                                                             repo_root or "")
    except Exception:
        return counts
    for key in ("unitTest", "e2eTest"):
        section = collected.get(key)
        if not isinstance(section, dict):
            continue
        status = section.get("status")
        if not isinstance(status, STRING_TYPES):
            continue
        match = _STATUS_COUNT_RE.search(status)
        if not match:
            continue
        counts[key] = {
            "passed": int(match.group(1)),
            "failed": int(match.group(2)),
            "skipped": int(match.group(3) or 0),
            "evidence": section.get("evidence") or "",
        }
    return counts


def _lint_test_counts(summary, feature_dir=None, repo_root=None):
    """总结里写的测试数字 ↔ 收编到的证据 —— **对不上就点出来**。

    **只提醒，不拒收** —— 数字口径可能有出入（比如总结写的是本次重跑的那一轮，
    产物是上一轮的），但读者有权知道这两者对不上。
    """
    warnings = []
    text = "%s\n%s" % (summary.get("headline") or "",
                        summary.get("markdown") or "")
    counts = _evidence_counts(feature_dir, repo_root or "")
    if not counts:
        return warnings
    labels = (("unitTest", "单元测试"), ("e2eTest", "E2E"))
    for key, label in labels:
        real = counts.get(key)
        if not real:
            continue
        claimed_pass = _PASS_COUNT_RE.search(text)
        claimed_fail = _FAIL_COUNT_RE.search(text)
        if claimed_pass:
            value = int(claimed_pass.group(1))
            if value != real["passed"]:
                warnings.append(
                    "总结里写「%d 通过」，但收编到的%s产物是 %d 通过 / %d 失败 —— "
                    "数字对不上，按证据改（别把跑失败的写成通过）"
                    % (value, label, real["passed"], real["failed"]))
        if claimed_fail:
            value = int(claimed_fail.group(1))
            if value != real["failed"]:
                warnings.append(
                    "总结里写「%d 失败」，但收编到的%s产物是 %d 失败 —— "
                    "两处口径不一致，以产物为准"
                    % (value, label, real["failed"]))
    return warnings


def _lint_delivery(summary, feature_dir=None):
    """收尾总结专属体检 —— **只提醒，不拒收**。"""
    warnings = []
    headline = summary.get("headline") or ""
    markdown = summary.get("markdown") or ""
    blocks = parse_delivery_blocks(markdown)
    conclusion = "%s\n%s" % (headline, blocks["conclusion"]["text"])

    # ① 结论跟检视结果打架 —— **最危险的一种**：
    #    报告 0.1 会同时印「本次交付可以合入」和「检出 N 个严重问题」。
    critical = _review_critical_count(feature_dir)
    if critical and _DELIVERY_CLAIM_RE.search(conclusion):
        warnings.append("收尾结论说「可以合入 / 已通过」，但本轮检视检出 %d 个严重问题 —— "
                        "两者不能同时成立，按检视结果改写（0.1 会把冲突点出来）"
                        % critical)

    # ①' 声明"通过了"却没有证据 —— 未提供 ≠ 没做，但也不能反过来写「通过」。
    if _DELIVERY_PASS_CLAIM_RE.search(conclusion) and not _has_evidence(feature_dir):
        warnings.append("结论里声明了「通过 / 没问题」，但本次流程没有提供对应证据 —— "
                        "没证据就写「未提供」，报告不代表人工批准合入")

    # ② 复述报告已经写好的内容（6.3 / 7.1）—— 同一件事出现两次。
    echo = _REPORT_ECHO_RE.search(markdown)
    if echo:
        warnings.append("markdown 里在复述报告已有的内容（%s）—— "
                        "问题清单、覆盖率报告会自己写，别抄一遍"
                        % echo.group(0))

    # ③ 「待用户确认」整块漏写 —— 那是唯一一条直通 13.1 的通道。
    has_pending_block = ("待用户确认" in markdown) or ("需用户确认" in markdown)
    if not has_pending_block:
        signals = []
        for item in blocks["legacy"]["items"] + blocks["next"]["items"]:
            if _DECISION_RE.search(item):
                signals.append(item)
        if signals:
            warnings.append("有需要人拍板的事（%s）却没写进「## 待用户确认」小节 —— "
                            "那一节的条目直通 13.1，混在「风险与遗留」里会丢"
                            % signals[0][:30])
        else:
            warnings.append("没有「## 待用户确认」小节 —— 13.1 会是空的；"
                            "确实没有要拍板的事就写「无」")

    # ④ 下一步没有责任人 —— 没人的下一步等于没排期。
    for item in blocks["next"]["items"]:
        if not _OWNER_RE.search(item):
            warnings.append("下一步没写谁来做：%s —— 补上责任人（谁 / 哪一环）"
                            % item[:40])
            break
    # ⑤ **环境资源未就绪** —— 要人做的事得有出口。
    #    「请用户跑流水线建好 X」是典型的人工作业，
    #    漏在总结外就没人知道还差这一步。
    warnings.extend(_lint_blocked_resources(blocks, feature_dir, markdown))
    return warnings


def _lint_blocked_resources(blocks, feature_dir, markdown=""):
    """环境资源没就绪时，提醒把它写进「待用户确认」或「下一步」。"""
    if not feature_dir:
        return []
    warnings = []
    try:
        from . import testscope as review_testscope
        conditions = review_testscope.read_conditions(feature_dir)
        pending = review_testscope.env_resources_pending(conditions)
    except Exception:
        return []
    if not pending:
        return []
    names = [item.get("name") or "" for item in pending]
    mentioned = []
    for key in ("pending", "next"):
        for item in blocks.get(key, {}).get("items") or []:
            for name in names:
                if name and name in item:
                    mentioned.append(name)
            if re.search(r"流水线|未就绪|环境资源", item):
                mentioned.append("*")
    if not mentioned:
        warnings.append(
            "有 %d 项环境资源未就绪（%s），但「待用户确认」「下一步」里都没写 —— "
            "要人去跑流水线这件事得有出口（写谁来做）"
            % (len(names), "、".join(names[:3])))
    # **未执行的用例也要写出来** —— 读者只看得到总结里说了什么。
    if not re.search(r"未执行|没跑|未测|阻塞", markdown or ""):
        warnings.append(
            "有 %d 项环境资源未就绪，但总结里没写哪些用例因此未执行 —— "
            "如实写出来（写进「风险与遗留」或「待用户确认」）"
            % len(names))
    return warnings
