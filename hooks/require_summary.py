#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stop hook：**兜底对账** —— 这一轮结束时，确认每个已完成节点的总结都在库里。

## 为什么是 hook，而不是改流程

看板流程（nodes / checkpoints / transitions）一行都不动。
本 hook 只做两件事：

1. **对账**：读 ``<项目目录>/.autobizdevops/state.json`` 里当前 feature 的 checkpoint，
   推出"哪些节点已经完成"，逐个核对的总结**是不是已经进了流程记录**
   （``<FEATURE_DIR>/flow.json``）。
2. **卡住收工**：哪个已完成节点还没有总结（或者没入成库），就拦住这一轮，
   并把"该写什么、写到哪里"讲清楚 —— 宿主 agent 写完再收工。

## 入库失败不再静默

入库失败会被**点名**在拦下来的提示里 —— agent 有事可做
（重跑 ``collect_summary.py``），用户也看得见。

## 平时是谁在写总结

**节点推进到"完成"的那一刻**（``hooks/update_checkpoint.py --json`` 的返回值里有
``summaryRequired`` —— 欠哪一节、文件在哪、写成什么样），宿主 agent 就会把这一节的总结写好
并交给 ``hooks/collect_summary.py`` 入库。本 hook 是**兜底**：万一那一轮没写、
或者入库失败没被发现，这里把它揪出来。

**整个 Test 阶段没启用时**（创建特性时五个 Test 节点一个都不勾），总结链路整体跳过：
本 hook 直接安静退出（exit 0），**任何节点总结都不要求**（含主干节点）、不入库、
不生成任何报告产物。

## 入库失败不再静默

以前入库失败会直接放行，结果报告页上就悄悄缺一块，
用户完全不知情。现在失败会被**点名**在拦下来的提示里 —— agent 有事可做
（重跑 ``collect_summary.py``），用户也看得见。

## 输出约定（CMBDevClaw 经典 hook 协议）

- 需要补交：stdout 输出 ``{"decision":"block","reason":...}``，退出码 0；
- 放行：stdout 为空，退出码 0（日志走 stderr）。

## 版本与编码

只用标准库，**要求 Python 3.7+**（宿主的 ``python`` 到底是哪个版本不确定，
而这个 hook 不该因为版本问题就哑掉）。stdout 一律输出 ASCII 转义的 JSON ——
宿主按 UTF-8 解，中文不会变成乱码。
"""

import io
import json
import os
import sys

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.join(PLUGIN_ROOT, "hooks")
for _path in (PLUGIN_ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core import summary as summary_contract  # noqa: E402 - 需要在 sys.path 调整之后
from board_core.review import lint as review_lint  # noqa: E402 - 同上
from board_core.review import node_scope  # noqa: E402 - 同上
from board_core.review import summary_gate  # noqa: E402 - 同上
import summary_store  # noqa: E402 - 同上

TEXT_TYPE = summary_contract.TEXT_TYPE
STRING_TYPES = summary_contract.STRING_TYPES

BOM = u"\ufeff"


def to_text(value):
    """字节串 → 文本（按 UTF-8，失败就替换）。已经是文本的原样返回。"""
    return summary_contract.to_text(value)


def emit(stream, text):
    """往 stdout / stderr 写文本。"""
    text = to_text(text)
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def read_stdin():
    """读宿主写进来的 stdin JSON 载荷，读不到就当空对象。

    宿主的 stdin 是 ASCII 转义后的 JSON（非 ASCII 转成 \\uXXXX），
    ``json.loads`` 直接就能解，不用管编码。
    """
    try:
        text = sys.stdin.read()
    except Exception:
        return {}
    text = to_text(text)
    if not text or not text.strip():
        return {}
    text = text.lstrip(BOM)
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def pick(payload, payload_keys, env_keys):
    """依次从载荷与环境变量里取第一个非空值。"""
    for key in payload_keys:
        value = payload.get(key)
        if isinstance(value, STRING_TYPES) and value.strip():
            return value.strip()
    for key in env_keys:
        value = os.environ.get(key)
        if isinstance(value, STRING_TYPES) and value.strip():
            return value.strip()
    return None


def resolve_project_dir(payload):
    """解析出"项目目录"（插件状态所在的地方）。

    宿主给的 ``PROJECT_DIR`` 有时是绝对路径、有时是工作区里的目录名，
    两种都认；认不出来就返回 None（本次不拦）。
    """
    raw = pick(payload, ["project_dir"], ["PROJECT_DIR", "PROJECT_CODE"])
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = pick(payload, ["plugin_workspace"], ["PLUGIN_WORKSPACE"])
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def template_hint(node):
    """给 agent 看的"这一节该写成什么样"（口径在 ``summary_contract`` 里，别再抄一份）。"""
    return summary_contract.template_hint_text(node)


def _used_skills(payload):
    """本轮用过的 skill 名（宿主载荷 ``stop_context.usedSkills``）。"""
    context = payload.get("stop_context")
    if not isinstance(context, dict):
        return []
    skills = context.get("usedSkills")
    if not isinstance(skills, list):
        return []
    return [item for item in skills if isinstance(item, STRING_TYPES)]


def _node_artifact_hint(node_id):
    """本节点自己的产物清单（给"该往哪个文件补"的文案用）。

    **事实源是 ``board_config.json`` 的 ``artifacts.outputs``** —— 不手抄清单，
    免得改了看板配置这里的文案就过期。
    """
    paths = node_scope.node_artifact_paths(node_id)
    if not paths:
        return u""
    lines = [u"  - <FEATURE_DIR>/%s" % item for item in paths]
    return u"\n".join(lines)


def _foreign_note(owners, item):
    """一条属于别的节点的缺项 —— 写明归属，**不给补齐步骤**。"""
    labels = []
    for owner in owners:
        label = node_scope.node_label(owner) or owner
        text = "%s（%s）" % (owner, label) if label != owner else owner
        if text not in labels:
            labels.append(text)
    return u"- 【%s】%s —— 这属于 %s 节点，本节点不补（留给它自己收口时查）。" % (
        u"、".join(labels), item.get("message") or u"", u"、".join(labels))


def _refresh_report(feature_dir):
    """重出报告页与交付产物（内容变了才刷新；出错不拦流程）。

    **必须拿 ``review/.report.lock``** —— 与 ``run_review.py`` / ``refresh_report.py``
    写的是同一批产物；不拿锁并发重出会互相覆盖。失败要**说出来**，不能静默吞掉。
    """
    try:
        from board_core.review import report as review_report
        with review_report.report_lock(feature_dir):
            review_report.refresh_artifacts(feature_dir)
    except Exception as error:
        emit(sys.stderr, "[require_summary] 重出报告失败（不拦流程，"
                         "下次跑检视会重出）：%s\n" % error)


def _test_stage_absent(feature_dir):
    """本轮流程里一个 Test 节点都没有（认不出来时按"没有缺席"处理）。"""
    try:
        from board_core.review import teststage
        return teststage.test_stage_absent(feature_dir)
    except Exception:
        return False


def _run_evcheck(feature_dir, repo_root, node_id):
    """真跑一遍证据自检 → ``(errors, warnings)``。"""
    from board_core.review import evcheck

    errors = []
    warnings = []
    # ``False`` = 这一组只提醒不拦。
    #
    # **「该有的证据有没有」只提醒** —— 那一组要靠仓库根判断「这个仓库
    # 该有哪几类证据」，仓库根认不出来时它会把「没找到证据」当成
    # 「缺证据」报上来（假拦截）；证据齐不齐由证据门禁
    # （``hooks/require_evidence.py`` / ``board_core/review/gate.py``）管。
    checks = (
        (u"浏览器", "browser_evidence",
         lambda: evcheck.check_browser_evidence(feature_dir), True),
        (u"未执行用例", "skipped_tests",
         lambda: evcheck.check_skipped_tests(feature_dir, repo_root), True),
        (u"测试命令", "test_command_failures",
         lambda: evcheck.check_test_command_failures(feature_dir), True),
        (u"空跑", "empty_test_run",
         lambda: evcheck.check_empty_test_run(feature_dir), True),
        (u"静默跳过", "silent_skips",
         lambda: evcheck.check_silent_skips(feature_dir), True),
        (u"证据齐不齐", "evidence_classes",
         lambda: evcheck.check_evidence_classes(feature_dir, repo_root), False),
        (u"验收判定", "acceptance_verdicts",
         lambda: evcheck.check_acceptance_verdicts(feature_dir, repo_root), True),
        (u"质量底线", "quality_floor",
         lambda: evcheck.check_quality_floor(feature_dir), True),
        (u"新鲜验证", "fresh_verification",
         lambda: evcheck.check_fresh_verification(feature_dir), True),
        (u"测试有效性", "test_effectiveness",
         lambda: evcheck.check_test_effectiveness(feature_dir), True),
        (u"运行时检查", "runtime_check",
         lambda: evcheck.check_runtime_check(feature_dir), True),
        (u"临时配置", "temporary_config",
         lambda: evcheck.check_temporary_config(feature_dir, repo_root), True),
        (u"总结数字", "summary_counts",
         lambda: evcheck.check_summary_counts(feature_dir, repo_root, node_id), True),
    )
    for _area, name, runner, blocking in checks:
        try:
            group = runner() or []
        except Exception:
            continue
        for item in group:
            if not isinstance(item, dict):
                continue
            tagged = dict(item)
            tagged["check"] = name
            if blocking and item.get("level") == evcheck.ERROR:
                errors.append(tagged)
            else:
                warnings.append(tagged)
    return errors, warnings


def _evcheck_problems(feature_dir, repo_root, node_id):
    """跑一遍**证据自检**（``board_core.review.evcheck``）→ ``(errors, warnings)``。

    **为什么在这里跑** —— ``hooks/evidence_check.py`` 不是 hook，Stop 链路里
    跑的是 ``preflight.check_all``（不含 evcheck），于是「总结写了通过、
    关联用例没全通过」这类最典型的假绿在自动链路里没人拦。

    **不重复跑 preflight** —— preflight 已经单独跑过并单独计数；
    这里只取 evcheck 自己的那些检查。

    **单个检查跑不起来不算 ERROR** —— 体检工具自己坏了不该把用户的流程卡住，
    只当没查到。

    每条结果都带上 ``check`` 字段（检查名）—— 调用方据此**按节点分组**
    （见 ``evcheck.runs_for_node``）。

    **输入没变就复用上次的结论** —— Stop hook 每个步骤都会跑一遍，
    产物没动时重跑一遍纯浪费（口径见 ``board_core/review/incremental``）。
    """
    try:
        from board_core.review import incremental
        fingerprint = incremental.checks_fingerprint(feature_dir, repo_root)
        cached, _ = incremental.cached(
            feature_dir, "evcheck", fingerprint,
            lambda: _run_evcheck(feature_dir, repo_root, node_id))
        if isinstance(cached, dict):
            return list(cached.get("errors") or []), list(cached.get("warnings") or [])
    except Exception:
        pass
    errors, warnings = _run_evcheck(feature_dir, repo_root, node_id)
    return errors, warnings


def main():
    payload = read_stdin()

    feature = pick(payload, ["feature_id"], ["FEATURE_ID"])
    if not feature:
        return 0

    project_dir = resolve_project_dir(payload)
    if not project_dir:
        return 0

    state = summary_contract.read_json(os.path.join(project_dir, ".autobizdevops", "state.json"))
    if not isinstance(state, dict):
        return 0
    features = state.get("features")
    if not isinstance(features, dict):
        return 0
    record = features.get(feature)
    if not isinstance(record, dict):
        return 0
    checkpoint = record.get("checkpoint")
    if not isinstance(checkpoint, STRING_TYPES) or not checkpoint:
        return 0

    board = summary_contract.load_board()
    if board is None:
        return 0

    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    summaries_dir = os.path.join(feature_dir, "summaries")
    # **整个 Test 阶段都不启用 → 总结链路整体跳过** ——
    # 创建特性时一个 Test 节点都没勾，这一轮就没有"测试收口"要总结；
    # 按「全关」口径：不要求总结、不入库、不生成报告产物
    # （口径见 ``board_core/review/teststage``）。
    if _test_stage_absent(feature_dir):
        emit(sys.stderr,
             "[require_summary] 本轮未启用 Test 阶段 —— 总结链路整体跳过"
             "（任何节点总结都不要求，含主干节点；不入库、不生成报告产物）。\n")
        return 0
    # **该交哪几节** —— 看板已完成的节点 + 该交的收尾节（见 summary_contract）。
    done = summary_contract.required_sections(board, checkpoint, feature_dir)
    done_ids = [node["id"] for node in done]

    # ── 测试阶段做完了，却没把流程状态推进到 test_done ────────────────
    # **这条链路以前整个是断的**（实测踩过）：checkpoint 不推进 →
    # ``dev.test`` 压根不在「已完成节点」里 → 这一节既不被检查、也不入库
    # → 收工了流程还停在 test_in_progress、报告页也停在中间版。
    #
    # 判据：**测试总结已经写好**（文件在）—— 说明测试做完了，
    # 欠的只是「把状态推进过去」+「出最终版报告」。
    #
    # **只拦、不入库** —— ``dev.test`` 的产物校验（``test_verification_json`` /
    # ``test_evidence_commands``）是在推进 checkpoint 的那一刻跑的；先写总结
    # 就把这一节记成完成，等于让「先写总结」绕过那两道校验。推进之后下一轮
    # Stop 才会按正常口径把它入库。
    test_node = summary_contract.find_node(board, summary_contract.TEST_NODE_ID)
    test_summary_file = summary_contract.summary_path(
        feature_dir, summary_contract.TEST_NODE_ID)
    test_written = bool(test_node) and os.path.exists(test_summary_file)
    test_pending = bool(test_written) and summary_contract.TEST_NODE_ID not in done_ids

    # **文件已经写好的收尾节也要处理** —— agent 提前写了（先写总结再跑检视）
    # 不该被丢掉：记账无害，缺不缺由"该交哪几节"那条口径说话。
    delivery_path = summary_contract.summary_path(
        feature_dir, summary_contract.DELIVERY_SECTION_ID)
    if summary_contract.DELIVERY_SECTION_ID not in done_ids \
            and os.path.exists(delivery_path):
        done = list(done) + [summary_contract.delivery_node()]
        done_ids = [node["id"] for node in done]
    if not done and not test_pending:
        return 0
    # 流程标识：**统一口径**（宿主载荷 → 本地缓存 → 环境变量 → 记录 → 目录名）。
    # 宿主载荷里的 project_code 是子产品编码（最可信），这里顺手落到项目目录里，
    # CLI 侧（collect_summary / run_review）就能读到同一个值 ——
    # 算成另一个 key 的话，同一次流程会分裂成两条（实测踩过）。
    payload_code = pick(payload, ["project_code"], [])
    project_code = summary_contract.resolve_project_code(project_dir, payload_code)
    if payload_code:
        summary_contract.write_project_code(project_dir, payload_code)
    flow_key = summary_contract.build_flow_key(
        feature_dir, feature, project_code, os.path.basename(project_dir))
    required_sections = [node["id"] for node in done]
    required_labels = dict((node["id"], node["label"]) for node in done)

    # ── 逐节点核对：文件在不在、内容合不合格、入库了没有 ────────────────
    missing = []       # 没写或写得不合格
    failed = []        # 写好了但没入成库
    stored = []        # 已经入库
    pending_store = [] # 写好了、还没入库
    warned = []        # 质量体检的提醒（不拦，只提示）

    for node in done:
        path = summary_contract.summary_path(feature_dir, node["id"])
        raw = summary_contract.read_json(path)
        if raw is None:
            reason = "还没有这个文件" if not os.path.exists(path) else "文件不是合法 JSON"
            missing.append({"node": node, "file": path, "reason": reason})
            continue
        parsed, reason = summary_contract.parse_summary(raw, node_id=node["id"])
        if parsed is None:
            missing.append({"node": node, "file": path, "reason": reason})
            continue

        # 质量体检 —— **只提醒不拦**：内容质量由人判断。
        # ``node_id`` 传进去 —— 收尾总结（``dev.delivery``）有一套专属规则
        # （结论跟检视结果打架、复述报告、缺「待用户确认」块、下一步没责任人）。
        for item in review_lint.lint_summary(
                parsed, feature_dir=feature_dir, repo_root=parsed.get("repoRoot"),
                node_id=node["id"]):
            warned.append({"node": node["id"], "label": node["label"], "text": item})

        if summary_store.already_stored(feature_dir, node["id"], parsed):
            stored.append({"node": node, "summary": parsed})
        else:
            pending_store.append({"node": node, "summary": parsed})

    # ── 对账本地流程记录：本地有戳记，流程记录里也得真的在 ───────────
    # 这一步抓的是"戳记在、但流程记录里没有"的情况（记录被删、换了仓库目录、
    # 上次入库中途失败没写戳记）。报告页上缺的那一块，多半就是这里漏的。
    #
    # 流程记录就在 feature 目录里（``flow.json``）—— **不再问外部框架**，
    # 所以没有"问不到"这一种状态：读不到就是真的没有。
    repo_root = None
    for item in stored + pending_store:
        if item["summary"].get("repoRoot"):
            repo_root = item["summary"]["repoRoot"]
            break
    if not repo_root:
        repo_root = pick(
            payload, ["workspace_path", "workspace"], ["WORKSPACE_PATH", "CLAUDE_PROJECT_DIR"])

    known = summary_store.stored_sections(feature_dir)
    known_state = known.get("state") or "missing"
    known_keys = known.get("sectionKeys") or []
    has_review = bool(known.get("hasReview"))

    if known_state == "missing":
        # 本地还没有这条流程记录 → 明确的"没有"，按缺块处理（重入一次）
        known_keys = []

    # 本地没戳记、但流程记录里其实有 → 补个戳记就行（别重复入库）
    for item in list(pending_store):
        if item["node"]["id"] in known_keys:
            pending_store.remove(item)
            summary_store.mark_stored(feature_dir, item["node"]["id"], item["summary"])
            stored.append(item)
    # 本地有戳记、但流程记录里没有 → 重新入一次（记录被删/换了仓库目录）
    for item in list(stored):
        if item["node"]["id"] not in known_keys:
            stored.remove(item)
            item["hadStamp"] = True
            pending_store.append(item)

    # ── 入库 ────────────────────────────────────────────────────────────
    stored_any = False
    for item in pending_store:
        node = item["node"]
        summary = item["summary"]
        node_repo_root = summary.get("repoRoot") or pick(
            payload, ["workspace_path", "workspace"], ["WORKSPACE_PATH", "CLAUDE_PROJECT_DIR"])
        deploy_unit = summary.get("deployUnit")
        try:
            if not os.path.isdir(summaries_dir):
                os.makedirs(summaries_dir)
        except OSError as error:
            emit(sys.stderr, "[require_summary] 建目录失败：%s\n" % error)
            return 0

        ok, detail = summary_store.store_section(
            node,
            summary,
            flow_key,
            repo_root=node_repo_root,
            export_dir=feature_dir,          # 产物与 PRD.md / plan.md 放在一起
            feature_dir=feature_dir,
            sub_product=project_code,
            deploy_unit=deploy_unit,
            workspace_dir=project_dir,
            required_sections=required_sections,
            required_labels=required_labels,
        )
        if ok:
            summary_store.mark_stored(feature_dir, node["id"], summary)
            stored.append({"node": node, "summary": summary})
            stored_any = True
        else:
            summary_store.mark_error(feature_dir, node["id"], detail)
            failed.append({"node": node, "summary": summary, "reason": detail,
                           "hadStamp": bool(item.get("hadStamp"))})
    # 报告页是快照 —— 入库后重出一份，页面才看得见这一节。
    # **整轮只重出一次**（原来每入一节就重出一次，一轮 Stop 会重复出报告
    # 多次，报告内容一样、白白抢锁）。内容口径不变：入完库再出最终版。
    if stored_any:
        _refresh_report(feature_dir)

    # ── 该拦的拦，不该拦的别拦 ────────────────────────────────────────
    # ⓪ **测试前置：缺了就硬拦** ──────────────────────────────────────
    # 证据齐 ≠ 前置齐。缺了影响分析 / 用例清单 / 造数清单，
    # 测试等于白跑 —— 截图一堆但没人知道它验了什么。
    # **这一组单独计数、单独放行**：与总结缺口、证据缺口互不抵扣。
    # 流程还没走到测试阶段时不查（别在写文档阶段卡人）。
    #
    # **按节点分组查** —— 同一个 feature 上可以同时跑多个会话
    # （``test.runtime`` 与 ``test.e2e`` 并行）。以前这里一律跑全量
    # ``check_all``，于是 ``test.runtime`` 收工时被按「e2e 的要求」审，
    # 越界去改 e2e **正在写**的产物（实测踩过）。
    # 认不出本会话是哪个节点 → **一律放行**（宁可少拦，不可误伤）。
    preflight_errors = []
    preflight_foreign = []
    finish_errors = []
    current_node = ""
    session_id = pick(payload, ["session_id"], ["SESSION_ID", "session_id"])
    try:
        from board_core.review import preflight
        current_node = node_scope.resolve_session_node(
            feature_dir, session_id, _used_skills(payload))
        if preflight.test_stage_reached(board, checkpoint, feature_dir):
            # **全量口径** —— 只用来判断「能不能停服务」（见下面的收工标记）。
            # 这里跑全量是对的：e2e 会话正在写的半成品会让全量口径报错，
            # 报出来就**不落标记** → 服务留着给 e2e 用，正是我们要的。
            try:
                finish_errors = preflight.errors_only(preflight.check_all(feature_dir))
            except Exception:
                finish_errors = []
            if current_node:
                try:
                    scoped = preflight.errors_only(
                        preflight.check_for_node(feature_dir, current_node))
                except Exception:
                    scoped = []
                for item in scoped:
                    owners = preflight.problem_owners(item)
                    if owners and current_node not in owners:
                        # **别人的缺项** —— 写明归属，不喂补齐步骤，也不拦。
                        preflight_foreign.append((owners, item))
                    else:
                        preflight_errors.append(item)
    except Exception:
        pass
    if not current_node:
        emit(sys.stderr,
             "[require_summary] 认不出本会话负责哪个节点（session=%s）—— "
             "本次不按前置口径拦，避免越界去动别的节点的产物。\n"
             % (session_id or "(空)"))
    for owners, item in preflight_foreign:
        emit(sys.stderr, "[require_summary] %s\n" % _foreign_note(owners, item))
    # ⓪' **证据自检（evcheck）：假绿就该在收工前被拦下** ──────────────
    # 验收判定与用例对不上、验证结论不是通过、总结里的数字和产物对不上 ——
    # 这些 ERROR 以前只在 ``hooks/evidence_check.py`` 里报（那不是 hook，
    # 自动链路根本跑不到），于是最典型的「假通过」没人拦。这里与
    # ``preflight.check_all`` **并列**跑一次，ERROR 并入拦截，WARN 只提示。
    evcheck_errors = []
    evcheck_warnings = []
    finish_evcheck_errors = []
    try:
        from board_core.review import evcheck as evcheck_module
        from board_core.review import preflight as preflight_module
        if preflight_module.test_stage_reached(board, checkpoint, feature_dir):
            all_errors, all_warnings = _evcheck_problems(
                feature_dir, repo_root or "", summary_contract.TEST_NODE_ID)
            # **全量口径** —— 只用来判断「能不能停服务」（见下面的收工标记）。
            finish_evcheck_errors = all_errors
            if current_node:
                # **按节点分组** —— 同一 feature 上可以同时跑多个会话；
                # 以前这里把整套自检都跑一遍，于是 ``test.runtime`` 收工时被按
                # 「端到端的要求」审，越界去动 ``test.e2e`` 正在写的取证产物。
                evcheck_errors = [
                    item for item in all_errors
                    if evcheck_module.runs_for_node(item.get("check"), current_node)]
                evcheck_warnings = [
                    item for item in all_warnings
                    if evcheck_module.runs_for_node(item.get("check"), current_node)]
            else:
                evcheck_warnings = all_warnings
    except Exception:
        evcheck_errors = []
        evcheck_warnings = []
        finish_evcheck_errors = []
    if not finish_errors and not finish_evcheck_errors:
        # **收工检查通过 → 落标记** —— 停服务的顺序门禁靠它判断
        # 「收工检查过了没」。服务必须活到这一刻之后才停。
        #
        # **这里用全量口径，不用按节点分组的那一套** —— 标记的语义是
        # 「这一整个 feature 的收工检查过了没」。runtime 收工不该被 e2e 的
        # 缺项拦下，但**整个 feature 还没收工**，服务要留着给 e2e 用。
        try:
            from board_core.review import finishgate
            finishgate.write_marker(feature_dir, feature=feature,
                                    error_count=0, warning_count=0)
        except Exception:
            pass
    if preflight_errors:
        should_block_pf, pf_blocks = summary_gate.should_block_preflight(feature_dir, session_id)
        gap_lines = [u"- %s" % (item.get("message") or u"") for item in preflight_errors]
        if not should_block_pf:
            # **防卡死兜底**：这个会话已经被拦过两次 —— 放行，
            # 但缺口要留在报告里（别让它变成"没人提"）。
            emit(sys.stderr,
                 "[require_summary] 测试前置还缺 %d 项，但这个会话已经被拦 %d 次 —— "
                 "本次放行；这些缺口会留在报告里：\n%s\n"
                 % (len(preflight_errors), pf_blocks, "\n".join(gap_lines)))
        else:
            summary_gate.record_preflight_block(feature_dir, session_id)
            node_label = node_scope.node_label(current_node) or current_node
            reason = (
                u"%s（%s）这一轮不能就这么收工（%d 项要改）。\n"
                u"**缺前置的测试等于白跑** —— 截图一堆，但没人知道它验了什么。\n"
                u"当前 feature：%s\n%s\n"
                u"补齐后再收工 —— 下面是 **%s 自己的产物**（别的节点的产物不要碰）：\n%s\n"
                u"%s\n"
                u"补不齐就如实写「未执行」+ 原因 —— 同一会话连续被拦两次后会放行，"
                u"别拿改写当解决办法。"
                % (node_label, current_node, len(preflight_errors), feature,
                   "\n".join(gap_lines), node_label,
                   _node_artifact_hint(current_node),
                   node_scope.node_remedy_hint(current_node))
            )
            if preflight_foreign:
                reason += (
                    u"\n\n以下几项**不属于本节点**，本节点不要补：\n%s\n"
                    % "\n".join(_foreign_note(owners, item)
                               for owners, item in preflight_foreign))
            emit(sys.stdout,
                 json.dumps(
                     {
                         "decision": "block",
                         "reason": reason,
                         "additionalContext": (
                             "本节点（%s）的产物落在 <FEATURE_DIR>/ 下：\n%s\n"
                             "自检命令：`python \"<插件根目录>/hooks/evidence_check.py\" "
                             "--feature %s`。\n"
                             "只写事实：做不到的写「未执行」+ 原因，不要编。\n"
                             "**别的节点的产物不要碰** —— 各节点产物归属见 "
                             "board_config.json 的 artifacts.outputs；"
                             "越界改写会破坏另一个会话正在生成的证据。"
                             % (node_label, _node_artifact_hint(current_node), feature)),
                     },
                     ensure_ascii=True,
                 ))
            return 0

    # ⓪'' **证据自检没过 → 拦** ────────────────────────────────────────
    # **假绿不能就这么收工** —— 验收判定与用例对不上、验证结论不是通过、
    # 总结里的数字和产物计数对不上，这些都要在这一轮说清楚。
    # WARN 级只提示不拦；ERROR 级单独计数（同一会话连续被拦两次后放行），
    # 与「缺总结」「缺前置」互不抵扣。
    if evcheck_errors:
        session_id = pick(payload, ["session_id"], ["SESSION_ID", "session_id"])
        should_block_ev, ev_blocks = summary_gate.should_block(
            feature_dir, "evcheck:%s" % (session_id or ""))
        gap_lines = [u"- 【%s】%s" % (item.get("area") or u"", item.get("message") or u"")
                     for item in evcheck_errors]
        if not should_block_ev:
            emit(sys.stderr,
                 "[require_summary] 证据自检还有 %d 项要改，但这个会话已经被拦 %d 次 —— "
                 "本次放行；这些问题会留在报告里：\n%s\n"
                 % (len(evcheck_errors), ev_blocks, "\n".join(gap_lines)))
        else:
            summary_gate.record_block(feature_dir, "evcheck:%s" % (session_id or ""))
            reason = (
                u"证据自检没过（%d 项要改），这一轮不能就这么收工。\n"
                u"当前 feature：%s\n%s\n"
                u"**这些不是措辞问题** —— 验收结论与用例对不上、验证结论不是通过、"
                u"总结里的数字与产物对不上，都属于「假绿」：按证据改，别改结论。\n"
                u"补不齐就如实写「未执行」+ 原因 —— 同一会话连续被拦两次后会放行。\n"
                % (len(evcheck_errors), feature, "\n".join(gap_lines))
            )
            emit(sys.stdout,
                 json.dumps(
                     {
                         "decision": "block",
                         "reason": reason,
                         "additionalContext": (
                             "自检命令：`python \"<插件根目录>/hooks/evidence_check.py\" "
                             "--feature %s`（会跑同一套检查并写 "
                             "<FEATURE_DIR>/review/selfcheck.json）。\n"
                             "只写事实：没证据就写「未提供」，不要自己编检视结论。"
                             % feature),
                     },
                     ensure_ascii=True,
                 ))
            return 0
    for item in evcheck_warnings:
        emit(sys.stderr,
             "[require_summary] 证据自检提醒（%s）：%s\n"
             % (item.get("area") or u"", item.get("message") or u""))

    # ① 欠总结 → 拦（agent 有事可做：写总结）；
    # ② 曾经入过库、现在入不成了 → 拦（状态变了，得让人知道）；
    # ③ 从没入成库、现在也入不成 → **不拦**（磁盘写失败不该把编码流程堵死），
    #    只在 stderr 记清楚 —— 报告页上会缺这一块，但用户不至于被卡住；
    # ④ 已进入/完成代码检视节点（test.review）却还没做代码检视 → 拦（报告页上不能是"未做"）；
    #    若节点选择或运行时明确跳过 test.review，则不要求检视结果。
    blocking_failed = [item for item in failed if item.get("hadStamp")]
    soft_failed = [item for item in failed if not item.get("hadStamp")]
    for item in soft_failed:
        emit(sys.stderr,
             "[require_summary] 节点 %s 的总结没能入库（%s）—— 磁盘写入失败时先不拦流程，"
             "但报告页上会缺这一块；重跑 collect_summary.py 即可补上。\n"
             % (item["node"]["id"], item["reason"]))

    review_missing = (
        summary_contract.review_required(board, checkpoint, feature_dir, record)
        and not has_review
    )

    if missing or blocking_failed or review_missing or test_pending:
        # ── 防卡死：同一会话被拦两次就放行 ──────────────────────────────
        # 证据门禁早就有这条兜底（``gate.MAX_BLOCKS_PER_SESSION``），
        # 这道门禁以前没有 —— agent 写不出合格的总结、或入库反复失败时，
        # Stop hook 会一轮一轮拦下去，宿主不会自己收手（思考死循环）。
        # **放行不等于通过**：缺口照旧留在报告里（那一节没有内容）。
        session_id = pick(payload, ["session_id"], ["SESSION_ID", "session_id"])
        should_block, blocks = summary_gate.should_block(feature_dir, session_id)
        if not should_block:
            gap = (["缺总结：" + "、".join(item["node"]["label"] for item in missing)]
                   if missing else [])
            if blocking_failed:
                gap.append("总结没能入库：" + "、".join(
                    item["node"]["label"] for item in blocking_failed))
            if review_missing:
                gap.append("还没做代码检视")
            if test_pending:
                gap.append("测试阶段还没推进到 test_done"
                           "（流程状态没改、报告页还是中间版）")
            emit(sys.stderr,
                 "[require_summary] 这个会话已经被拦 %d 次 —— 本次放行，"
                 "不再无限拦下去；但这些缺口会留在报告里：%s\n"
                 % (blocks, "；".join(gap) or "（详见自检结果）"))
            return 0
        summary_gate.record_block(feature_dir, session_id)

        lines = []
        # **「推进状态」排在最前面** —— 它是这次收尾最该做的一件事
        # （推进完才有最终版报告、这一轮起的服务也才会被收掉）。
        if test_pending:
            done_checkpoint = (test_node or {}).get("doneCheckpoint") or "test_done"
            lines.append(
                "- 测试总结**已经写好**了，但**流程状态还停在 %s** —— "
                "测试这一段算做完了，欠的是把状态推进过去：\n"
                "  跑 `python \"<插件根目录>/hooks/update_checkpoint.py\" --feature %s "
                "--checkpoint %s`，\n"
                "  这条命令的返回值里会带 `reviewRequired` —— 接着跑 "
                "`python \"<插件根目录>/hooks/refresh_report.py\" --feature %s` "
                "出**最终版**报告（测试证据也进去了）。\n"
                "  不推进的后果：流程记录停在测试前、报告页停在编码完成那版，"
                "而且本轮起的服务也不会被收掉（端口一直占着）。\n"
                % (checkpoint, feature, done_checkpoint, feature))
        for item in missing:
            node = item["node"]
            lines.append("- %s（%s）：%s → %s\n%s\n"
                         % (node["label"], node["id"], item["reason"], item["file"],
                            template_hint(node)))
        for item in blocking_failed:
            node = item["node"]
            lines.append("- %s（%s）：总结写好了，但**没能入库**（%s）\n"
                         "  总结文件本身没问题，别重写；重跑一次 "
                         "`python \"<插件根目录>/hooks/collect_summary.py\" --feature %s` 即可重试。\n"
                         % (node["label"], node["id"], item["reason"], feature))
        if review_missing:
            lines.append(
                "- 本次流程**已进入代码检视节点（test.review），但还没做代码检视**（报告页上会是「未做」）：\n"
                "  跑一次 `python \"<插件根目录>/hooks/run_review.py\" --feature %s` 即可 ——\n"
                "  它会检视本次改动、生成总结，并把报告页放在 <FEATURE_DIR>/review.html。\n"
                "  报告页是自包含的：双击就能看，页面右下角能下载 Markdown。\n"
                "  跑完检视之后还要交一节**交付总结**（%s）—— 收尾总结要基于检视结果写，\n"
                "  所以这一步排在检视后面；如已按 testNodes 跳过 test.review，则无需补检视。\n"
                % (feature, summary_contract.DELIVERY_SECTION_ID))
        # 质量提醒：**不拦**，但要说出来 —— 写完了不代表用户看得懂。
        for item in warned:
            lines.append("- %s（%s）：提醒 —— %s\n"
                         % (item["label"], item["node"], item["text"]))
        reason = (
            "本次流程还有 %d 项没做完，不能就这么收工。\n"
            "当前 feature：%s（该交总结的阶段：%s）\n%s\n"
            "做完这些再结束这一轮；总结与检视都会自动收录到本次流程记录里。\n"
            "**别反复重试同一条路** —— 同一会话连续被拦两次后就会放行，"
            "补不齐就如实写「未提供」并说明原因，别拿改写当解决办法。"
            % (
                len(missing) + len(blocking_failed) + (1 if review_missing else 0)
                + (1 if test_pending else 0),
                feature,
                "、".join(node["label"] for node in done),
                "\n".join(lines),
            )
        )
        # ensure_ascii=True：输出纯 ASCII，宿主按 UTF-8 解也不会乱码
        emit(sys.stdout,
             json.dumps(
                 {
                     "decision": "block",
                     "reason": reason,
                     "additionalContext": "交付总结与检视都会收录到 <FEATURE_DIR>/flow.json，"
                     "报告页是 <FEATURE_DIR>/review.html。\n"
                     "报告是**四篇十四章**（AI代码可信检测报告 / 功能性验证 / 非功能性验证 / 证据与差异），"
                     "内容按章节各写各的：问题清单、覆盖率这些**报告自己会写**，"
                     "收尾总结只补报告拿不到的判断 —— 能不能收、要用户拍板什么、下一步先做什么。\n"
                     "只写事实：没证据就写「未提供」，不要自己编造检视结论，"
                     "也不要把「无阻断项」写成「已批准合入」。",
                 }
             )
        )
        return 0

    if stored:
        emit(sys.stderr,
             "[require_summary] 本轮 %d 个节点的总结都在库里（flowKey=%s）\n"
             % (len(stored), flow_key))
    for item in warned:
        emit(sys.stderr, "[require_summary] 节点 %s 的总结有提醒：%s\n"
             % (item["node"], item["text"]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as error:
        # hook 自己出错也不能把用户的流程卡住
        import traceback

        emit(sys.stderr, "[require_summary] hook 出错（已放行）：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        sys.exit(0)
