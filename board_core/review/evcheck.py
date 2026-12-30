# -*- coding: utf-8 -*-
"""**证据自检** —— 一次性把「证据这块有没有毛病」点出来。

**为什么要有它**：证据散在好几个地方（约定目录、仓库里的标准报告、
人工写的 ``delivery.json``、未执行用例、浏览器产物、节点总结），
**要靠人自己对**才有结论。这里把四类确定性检查收在一起：

1. **浏览器产物**（``browser-test.json``）—— 每条用例有没有写「要完成的页面」、
   截图文件在不在、能不能解码；顶层计数跟用例条数对不对得上；
   登录是用户手动做的，产物里有没有记 ``manualSteps``；
2. **未执行用例**（``skipped-tests.json``）—— 每条有没有写「哪条没跑、为什么」；
   ``blockedBy`` 指回的资源**是不是真的没就绪**（拿豁免糊不过去）；
3. **证据齐不齐** —— 这个仓库该有的几类证据（编译 / 单测 / E2E）有没有拿到，
   声明「不适用」和「已明确写了状态」的算豁免；
4. **总结数字对账** —— 节点总结里写的「X 通过 / Y 失败」跟收编到的产物对不对得上；
5. **验收判定** —— PRD 里的验收标准有没有逐条给结论，结论跟测试证据对不对得上。

**只报事实，不改证据** —— 缺什么、错什么说清楚，改不改是人的决定。

只用标准库，**要求 Python 3.7+**。
"""

import os
import re
import time

from . import evidence as review_evidence
from . import skipped as review_skipped
from .safewrite import to_text

ERROR = "error"
WARN = "warn"
NOTE = "note"
BROWSER_STATUSES = {
    "通过": "passed", "pass": "passed", "passed": "passed",
    "未通过": "failed", "失败": "failed", "fail": "failed", "failed": "failed",
    "无法判定": "blocked", "blocked": "blocked", "unverifiable": "blocked",
    "未执行": "skipped", "跳过": "skipped", "skipped": "skipped", "skip": "skipped",
}


def _read_json(path):
    """与证据收编共用同一套 missing / empty / invalid / ok 读取状态。"""
    return review_evidence.read_json(path)


def _json_problem(path, result):
    name = os.path.basename(path) or to_text(path)
    if result.get("status") == "empty":
        return _problem("证据", ERROR, u"%s 文件存在但为空：%s"
                        % (name, result.get("reason") or u"没有 JSON 内容"))
    return _problem("证据", ERROR, u"%s 文件存在但 JSON 解析失败：%s；%s"
                    % (name, path, result.get("reason") or u"原因未知"))


def _json_payload(path, problems, required=False):
    """取 payload；可选文件缺失不报错，存在但空/坏一律报 ERROR。"""
    result = _read_json(path)
    status = result.get("status")
    if status == "ok":
        return result.get("payload")
    if status == "missing":
        if required:
            problems.append(_problem("证据", ERROR, u"JSON 文件缺失：%s" % path))
    else:
        problems.append(_json_problem(path, result))
    return None


def _problem(area, level, message):
    return {"area": area, "level": level, "message": to_text(message)}


# ── ① 浏览器产物 ──────────────────────────────────────────────────────────


def check_browser_evidence(feature_dir):
    """浏览器端到端产物 → 问题列表。"""
    from . import shotcheck
    problems = []
    directory = os.path.join(feature_dir, "review", "evidence")
    payload = _json_payload(os.path.join(directory, "browser-test.json"), problems)
    if not isinstance(payload, dict):
        return problems

    cases = payload.get("cases")
    cases = cases if isinstance(cases, list) else []
    actual_counts = {"passed": 0, "failed": 0, "skipped": 0, "blocked": 0}
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            problems.append(_problem("浏览器", ERROR,
                                     u"第 %d 条用例不是对象" % (index + 1)))
            continue
        name = to_text(case.get("name") or case.get("title") or u"").strip()
        label = name or (u"第 %d 条" % (index + 1))
        if not name:
            problems.append(_problem("浏览器", WARN,
                                     u"第 %d 条用例没写名字" % (index + 1)))
        if not to_text(case.get("status") or u"").strip():
            problems.append(_problem("浏览器", WARN,
                                     u"用例「%s」没写状态" % label))
        else:
            status = to_text(case.get("status") or u"").strip().lower()
            normalized = BROWSER_STATUSES.get(status)
            if normalized is None:
                problems.append(_problem(
                    "浏览器", ERROR,
                    u"用例「%s」的状态「%s」不合法 —— 只用通过 / 未通过 / 无法判定 / 未执行"
                    % (label, case.get("status"))))
            else:
                actual_counts[normalized] += 1
                if normalized == "blocked" and not to_text(case.get("reason") or u"").strip():
                    problems.append(_problem(
                        "浏览器", ERROR,
                        u"用例「%s」标「无法判定」却没写 reason —— 必须说明哪个环境/数据前提导致无法判断"
                        % label))
        # **要完成的页面** —— 读者要知道这张截图拍的是哪一页。
        if not to_text(case.get("page") or case.get("url") or u"").strip():
            problems.append(_problem(
                "浏览器", ERROR,
                u"用例「%s」没写 page（要完成的页面）—— 读者不知道截图拍的是哪一页" % label))
        shot = to_text(case.get("shot") or case.get("evidence") or u"").strip()
        if not shot:
            problems.append(_problem("浏览器", WARN,
                                     u"用例「%s」没写截图路径" % label))
            continue
        absolute = os.path.join(directory, shot.replace("/", os.sep))
        result = shotcheck.probe(absolute)
        if not result.get("exists"):
            problems.append(_problem("浏览器", ERROR,
                                     u"用例「%s」的截图文件不在：%s" % (label, shot)))
            continue
        if result.get("problems"):
            problems.append(_problem(
                "浏览器", ERROR,
                u"用例「%s」的截图有问题：%s" % (label, shotcheck.describe(result))))

    # **顶层计数 ↔ 用例条数** —— 对不上说明抄错了。
    total = payload.get("total")
    if total is not None and cases:
        try:
            if int(total) != len(cases):
                problems.append(_problem(
                    "浏览器", ERROR,
                    u"产物写 total=%s，但实际列了 %d 条用例 —— 数字对不上"
                    % (total, len(cases))))
        except Exception:
            problems.append(_problem("浏览器", WARN,
                                     u"total 不是数字：%s" % total))
    if cases:
        for key, actual in actual_counts.items():
            value = payload.get(key)
            if value is None and key == "blocked" and not actual:
                continue
            try:
                matches = int(value or 0) == actual
            except Exception:
                matches = False
            if not matches:
                problems.append(_problem(
                    "浏览器", ERROR,
                    u"产物写 %s=%s，但按用例状态重算是 %d —— 先跑 "
                    u"finalize_browser_evidence.py 统一计数" % (key, value, actual)))

    # **登录是用户手动做的** —— 产物里得记一笔。
    manual = payload.get("manualSteps")
    manual = manual if isinstance(manual, list) else []
    try:
        from . import testscope as review_testscope
        conditions = review_testscope.read_conditions(feature_dir)
    except Exception:
        conditions = {}
    browser = conditions.get("browser") or {}
    if browser.get("manualLogin") and not [item for item in manual
                                          if to_text(item).strip()]:
        problems.append(_problem(
            "浏览器", WARN,
            u"登录是用户手动做的，产物里却没有 manualSteps —— 报告会让人以为 "
            u"agent 自己过了登录"))
    return problems


# ── ② 未执行用例 ──────────────────────────────────────────────────────────


def check_skipped_tests(feature_dir, repo_root=""):
    """未执行用例产物 → 问题列表（**豁免的依据要核对**）。

    ## 两条正当理由（都不接受「随口一说」）

    1. ``blockedBy`` 指向**确实未就绪**的环境资源；
    2. ``absentInRepo`` 声明**仓库里没有这个测试类** —— 由插件自己去核对
       文件确实不存在（判定与门禁**共用同一份** :func:`gate.absent_verified`）。

    第 2 条是为了解掉一个死结：原来不写 ``blockedBy`` 被要求补，
    写了又因为不是环境资源被否 —— 而「仓库里没有这个测试类」这种
    正当理由**压根没法表达**。

    ## 两类别的差别（别一刀切）

    **门禁类别**（``compile`` / ``unitTest`` / ``e2eTest`` / ``runtimeCheck``
    等）必须给出**可核对**的豁免依据 —— 门禁要拿它核对这次没跑是不是
    真有正当理由。

    **``abCompare`` / ``browserTest``** 不是门禁必需类，它们只是
    「本轮没做」的如实记录，写清 ``reason`` 就行。
    """
    from . import gate
    from . import testscope as review_testscope

    problems = []
    directory = os.path.join(feature_dir, "review", "evidence")
    payload = _json_payload(os.path.join(directory, "skipped-tests.json"), problems)
    if not isinstance(payload, dict):
        return problems

    try:
        conditions = review_testscope.read_conditions(feature_dir)
    except Exception:
        conditions = {}
    known = {}
    for item in conditions.get("envResources") or []:
        name = to_text(item.get("name") or u"").strip()
        if name:
            known[name] = item
    pending = set(review_testscope.env_resource_pending_names(conditions))

    cases = payload.get("cases")
    if cases is None:
        cases = []
    elif not isinstance(cases, list):
        problems.append(_problem("未执行用例", ERROR, u"cases 必须是列表"))
        cases = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            problems.append(_problem("未执行用例", ERROR,
                                     u"第 %d 条不是对象" % (index + 1)))
            continue
        name = to_text(case.get("name") or u"").strip()
        if not name:
            problems.append(_problem("未执行用例", ERROR,
                                     u"第 %d 条没写用例名" % (index + 1)))
        reason = to_text(case.get("reason") or u"").strip()
        if not reason:
            problems.append(_problem("未执行用例", ERROR,
                                     u"用例「%s」没写为什么没跑" % (name or u"（无名）")))
        refs = case.get("blockedBy")
        if refs is not None and not isinstance(refs, list):
            problems.append(_problem("未执行用例", ERROR,
                                     u"用例「%s」的 blockedBy 必须是列表" % (name or u"（无名）")))
            refs = []
        for ref in refs or []:
            _check_ref(problems, name or u"（无名）", ref, known, pending)

    blocked = payload.get("blockedClasses")
    if blocked is not None and not isinstance(blocked, dict):
        problems.append(_problem("未执行用例", ERROR, u"blockedClasses 必须是对象"))
        blocked = {}
    if isinstance(blocked, dict):
        for key, value in blocked.items():
            if not isinstance(value, dict):
                problems.append(_problem("未执行用例", ERROR,
                                         u"整类豁免「%s」不是对象" % key))
                continue
            # **类别名必须是已知证据类别** —— 别名归一后再判；
            # 认不出来说明拼错了，门禁那边根本不会认这次豁免。
            class_key = review_skipped.canonical_class(key)
            if not review_skipped.is_known_class(class_key):
                problems.append(_problem(
                    "未执行用例", ERROR,
                    u"整类豁免「%s」不是已知证据类别 —— 只用 %s。"
                    % (key, u"、".join(review_skipped.SKIPPED_CLASS_KEYS))))
                continue
            reason = to_text(value.get("reason") or u"").strip()
            if not reason:
                problems.append(_problem("未执行用例", ERROR,
                                         u"整类豁免「%s」没写原因" % key))
            refs = value.get("blockedBy")
            if refs is not None and not isinstance(refs, list):
                problems.append(_problem(
                    "未执行用例", ERROR, u"整类豁免「%s」的 blockedBy 必须是列表" % key))
                refs = []
            for ref in refs or []:
                _check_ref(problems, u"整类 %s" % key, ref, known, pending)

            # **通道二：仓库里没有这个测试类** —— 路径边界、reason 与整类覆盖
            # 都要核对；同时写了 blockedBy 时，上面的逐项校验也不能跳过。
            absent = value.get("absentInRepo")
            if absent is not None:
                if not isinstance(absent, list) or not absent:
                    problems.append(_problem(
                        "未执行用例", ERROR,
                        u"整类豁免「%s」的 absentInRepo 必须是非空路径列表" % key))
                    continue
                ok, detail = gate._absence_covers_class(repo_root, class_key, absent)
                if not ok:
                    problems.append(_problem(
                        "未执行用例", ERROR,
                        u"整类豁免「%s」声称仓库里没有对应的测试类 —— 但核对不过：%s"
                        u" —— 拿豁免糊不过去" % (key, detail)))
                continue
            if not review_skipped.requires_blocked_ref(class_key):
                # **不是门禁必需类**（版本回归测试、浏览器端到端）——
                # 它只是「本轮没做」的如实记录，写清原因就行。
                continue
            if not refs:
                problems.append(_problem(
                    "未执行用例", ERROR,
                    u"整类豁免「%s」没写 blockedBy —— 门禁没依据可核对。"
                    u"（要么写 blockedBy 指向确实未就绪的环境资源，"
                    u"要么写 absentInRepo 说明**仓库里没有这个测试类**，"
                    u"插件会自己去核对）" % key))
    return problems


def _check_ref(problems, label, ref, known, pending):
    """严格核对一个 ``blockedBy`` 引用 —— 格式、资源与就绪状态都不能含糊。"""
    from . import gate
    problem = gate.blocked_ref_problem(ref)
    if problem:
        problems.append(_problem("未执行用例", ERROR,
                                 u"「%s」的 blockedBy %s" % (label, problem)))
        return
    kind, name = gate._parse_blocked_ref(ref)
    if kind == "code":
        if name in review_skipped.CODE_BLOCKERS:
            return
        problems.append(_problem(
            "未执行用例", ERROR,
            u"「%s」的代码阻塞「%s」不受支持 —— 只用 %s，"
            u"并在 reason 写清代码缺口或编排原因。"
            % (label, name, u"、".join("code:" + item
                                      for item in review_skipped.CODE_BLOCKERS))))
        return
    if name not in known:
        problems.append(_problem(
            "未执行用例", ERROR,
            u"「%s」的 blockedBy 指向「%s」，但 test-targets.json 的 envResources "
            u"里没有这条资源 —— 拿豁免糊不过去" % (label, name)))
        return
    resource_type = to_text((known.get(name) or {}).get("type") or "").strip()
    if kind and resource_type and kind != resource_type:
        problems.append(_problem(
            "未执行用例", ERROR,
            u"「%s」的 blockedBy 类型是「%s」，但资源「%s」登记的类型是「%s」"
            % (label, kind, name, resource_type)))
        return
    if name not in pending:
        problems.append(_problem(
            "未执行用例", ERROR,
            u"「%s」说卡在「%s」上，但这条资源**已就绪**（探测过了）—— "
            u"没依据就别拿它当豁免" % (label, name)))


# ── 数据处理验证记录（2.2 的三格） ────────────────────────────────────────

def check_data_flow_records(feature_dir, repo_root=""):
    """**数据处理验证记录** —— 接口 / E2E 类验收标准的三格齐不齐。

    **两类场景分档**（判据是**关联到的用例来源**，脚本自己算，不是人工标注）：

    - **接口 / E2E 类**（关联到 ``e2e-results.json`` 的用例）→ **必填**
      输入 / 预期 / 实际，缺一格就报 ERROR；
    - **UI 类**（只关联到浏览器用例）→ **不强制** —— 浏览器用例的
      「输入 / 预期 / 实际」本来就在用例清单与截图核对里，不重复要求。

    **三格从哪来**（人工写的优先，插件兜底）：

    1. ``review/evidence/acceptance.json`` / ``review/delivery.json`` 里的
       ``input`` / ``expected`` / ``actual``；
    2. ``review/evidence/e2e-data.json`` —— 接口 / E2E 用例的入参、断言与实测结果。
    """
    from . import acceptance as review_acceptance
    from . import delivery

    problems = []
    feature_dir = feature_dir or ""
    directory = os.path.join(feature_dir, "review", "evidence")

    try:
        prd_text = delivery.read_text_file(os.path.join(feature_dir, "PRD.md"))
        criteria = delivery.extract_acceptance_criteria(prd_text)
    except Exception:
        criteria = []
    if not criteria:
        return problems

    # **已写好的三格** —— 自动收编的 acceptance.json 与人工补写的 delivery.json，
    # **人工优先**（与报告侧口径一致）。
    written = {}
    auto_result = _read_json(os.path.join(directory, "acceptance.json"))
    auto_items = auto_result.get("payload") if auto_result.get("status") == "ok" else None
    for item in auto_items or []:
        if isinstance(item, dict):
            key = to_text(item.get("id") or "").strip()
            if key:
                written[key] = item
    try:
        human = delivery.load_override(feature_dir)
        for item in delivery.override_section(human, "acceptance") or []:
            if isinstance(item, dict):
                key = to_text(item.get("id") or "").strip()
                if key:
                    written[key] = item
    except Exception:
        pass

    try:
        e2e_data = review_acceptance.e2e_data_by_criterion(feature_dir)
    except Exception:
        e2e_data = {}
    try:
        facts = review_acceptance.build_facts(feature_dir, repo_root, criteria)
    except Exception:
        facts = {"criteria": []}

    missing = []
    for row in facts.get("criteria") or []:
        if row.get("kind") != review_acceptance.KIND_E2E:
            continue
        key = to_text(row.get("id") or "").strip()
        item = written.get(key) or {}
        auto_row = e2e_data.get(key) or {}
        cells = {
            u"输入": to_text(item.get("input") or auto_row.get("input") or "").strip(),
            u"预期": to_text(item.get("expected") or auto_row.get("expected") or "").strip(),
            u"实际": to_text(item.get("actual") or auto_row.get("actual") or "").strip(),
        }
        gaps = [name for name, value in cells.items() if not value]
        if gaps:
            missing.append(u"%s（缺 %s）" % (key, u"、".join(gaps)))
    if missing:
        problems.append(_problem(
            u"数据处理验证", ERROR,
            u"接口 / E2E 类的验收标准缺「输入 / 预期 / 实际」：%s —— "
            u"这类标准必须有可核对的数据处理过程记录：把入参、断言与实测结果写进 "
            u"`review/evidence/e2e-data.json`（`criteria` 写验收标准编号），"
            u"或在 `review/evidence/acceptance.json` 里补 "
            u"`input` / `expected` / `actual`。" % u"、".join(missing)))

    # **产物本身的质量** —— 只点名，不拦。
    known_ids = set()
    for item in criteria:
        key = to_text(item.get("id") or "").strip()
        if key:
            known_ids.add(key)
    try:
        rows = review_acceptance.read_e2e_data(feature_dir)
    except Exception:
        rows = []
    for row in rows:
        label = row.get("name") or u"（无名用例）"
        if not row.get("criteria"):
            problems.append(_problem(
                u"数据处理验证", WARN,
                u"`e2e-data.json` 里的用例「%s」没写 criteria —— "
                u"关联不到任何验收标准，这段记录不会进报告 2.2。" % label))
        for key in ("input", "expected", "actual"):
            if not row.get(key):
                problems.append(_problem(
                    u"数据处理验证", WARN,
                    u"`e2e-data.json` 里的用例「%s」没写 %s —— "
                    u"这条记录只会被部分采纳。" % (label, key)))
        for criterion_id in row.get("criteria") or []:
            if known_ids and criterion_id not in known_ids:
                problems.append(_problem(
                    u"数据处理验证", WARN,
                    u"`e2e-data.json` 里的用例「%s」关联的验收标准「%s」"
                    u"在 PRD 里不存在。" % (label, criterion_id)))
    return problems


# ── ⑤ 验收判定 ───────────────────────────────────────────────────────────


def _prd_has_acceptance_section(feature_dir):
    """PRD 里**有没有**写着验收标准（有标题或引用块）。

    只用来区分两种「抽不到」：

    - PRD 根本没写验收标准 → 不提示（正常）；
    - PRD 写了但抽不出来 → 提示（口径不匹配，要改 PRD 写法）。
    """
    try:
        from . import delivery
        text = delivery.read_text_file(os.path.join(feature_dir or "", "PRD.md"))
    except Exception:
        return False
    if not text:
        return False
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#") and ("验收" in stripped or "验收标准" in stripped):
            return True
        if stripped.startswith(">") and len(stripped) > 1:
            return True
    return False


def check_acceptance_verdicts(feature_dir, repo_root=""):
    """**验收判定** —— 逐条结论齐不齐、结论跟事实对不对得上。

    四类问题（都是确定性的，不用模型）：

    1. **判定缺失** —— PRD 里有验收标准，但 ``review/evidence/acceptance.json``
       没有 → 报告里全是「待人工确认」，等于没验；
    2. **覆盖不全** —— 判定文件只写了几条，剩下的没写；
    3. **结论与事实矛盾** —— 声称「通过」，但没有关联到任何通过的测试用例
       （插件会把这类结论**降级**为「待人工确认」，这里同时点名）；
    4. **路径不存在** —— 追溯映射里的代码路径在仓库里不存在。
    """
    from . import acceptance as review_acceptance
    from . import delivery

    problems = []
    feature_dir = feature_dir or ""
    directory = os.path.join(feature_dir, "review", "evidence")

    criteria = []
    try:
        prd_text = delivery.read_text_file(os.path.join(feature_dir, "PRD.md"))
        criteria = delivery.extract_acceptance_criteria(prd_text)
    except Exception:
        criteria = []
    if not criteria:
        # **别静默跳过** —— 抽不到验收标准时整段追溯核对都不跑，
        # 于是「改 traceability.json 也不见自检变化」，看起来像插件坏了。
        # 这里点出来：PRD 里没抽到可判定的验收标准。
        if _prd_has_acceptance_section(feature_dir):
            problems.append(_problem(
                "验收判定", NOTE,
                u"PRD 里写着验收标准，但一条都没抽出来 —— 追溯核对这一段因此没跑。"
                u"把验收标准写成**列表项**、**表格**或**引用块**（``> 某某``）任一形式，"
                u"插件才认得；写完重跑本自检。"
                u"（此前这里是静默跳过：改了追溯文件也看不到自检变化。）"))
        return problems

    path = os.path.join(directory, "acceptance.json")
    json_result = _read_json(path)
    payload = json_result.get("payload")
    if json_result.get("status") not in ("missing", "ok"):
        problems.append(_json_problem(path, json_result))
    items = payload if isinstance(payload, list) else None
    if items is None:
        if json_result.get("status") == "missing":
            problems.append(_problem(
                "验收判定", ERROR,
                u"PRD 里有 %d 条验收标准，但没有 `review/evidence/acceptance.json` —— "
                u"报告里这些条目只能是「待人工确认」，等于本轮没做验收判定。"
                u"先跑 `python hooks/acceptance_facts.py --feature <feature>` 取事实底稿，"
                u"再逐条写结论。" % len(criteria)))
        elif json_result.get("status") == "ok":
            problems.append(_problem(
                "验收判定", ERROR,
                u"`review/evidence/acceptance.json` 不是逐条判定列表，无法核对验收结论"))
        return problems

    written = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        key = to_text(item.get("id") or "").strip()
        if key:
            written[key] = item
    missing = [to_text(item.get("id") or "").strip() for item in criteria
               if to_text(item.get("id") or "").strip() not in written]
    if missing:
        problems.append(_problem(
            "验收判定", ERROR,
            u"验收判定只覆盖了 %d / %d 条 —— 缺：%s"
            % (len(criteria) - len(missing), len(criteria),
               u"、".join(missing))))

    facts = {}
    try:
        facts = review_acceptance.build_facts(feature_dir, repo_root, criteria)
    except Exception:
        facts = {"criteria": []}
    fact_by_id = {}
    for row in facts.get("criteria") or []:
        fact_by_id[to_text(row.get("id") or "")] = row

    # **人工补写的结论不参与一致性核对** —— 补写通道优先，插件不替人改结论。
    try:
        human = delivery.load_override(feature_dir)
        human_items = delivery.override_section(human, "acceptance") or []
        human_ids = set()
        if isinstance(human_items, (list, tuple)):
            for item in human_items:
                if isinstance(item, dict):
                    key = to_text(item.get("id") or "").strip()
                    if key:
                        human_ids.add(key)
    except Exception:
        human_ids = set()

    for key, item in sorted(written.items()):
        status = to_text(item.get("status") or item.get("result") or "").strip()
        human_written = key in human_ids
        if human_written and status != "通过":
            continue
        fact = fact_by_id.get(key) or {}
        passed = int(fact.get("passed") or 0)
        failed = int(fact.get("failed") or 0)
        if status == "通过" and fact.get("machineVerdict") != "通过":
            if human_written:
                # **人工补写的「通过」不降级，但要说清机器结论** ——
                # ``acceptance.py`` 的口径是「人工补写优先，插件不替人改结论」，
                # 这里以前却仍按 ERROR 报「人工覆盖也不能绕过测试证据」，
                # 人工明明补了「通过」还被判错，连拦四轮。
                # 现在：人工结论**照旧生效**，机器结论**如实并列显示**，
                # 差异只留一条提醒（不拦），让人看得见两边的差在哪。
                problems.append(_problem(
                    "验收判定", NOTE,
                    u"「%s」是**人工补写**的「通过」，机器结论是「%s」"
                    u"（通过 %d / 失败 %d / 跳过或无法判定 %d）—— "
                    u"按人工结论执行，但两者的差异如实列在这里。"
                    % (key, to_text(fact.get("machineVerdict") or u"未知"),
                       passed, failed, int(fact.get("skipped") or 0))))
                continue
            problems.append(_problem(
                "验收判定", ERROR,
                u"「%s」写了「通过」，但关联用例没有全部通过（通过 %d / 失败 %d / 跳过或无法判定 %d）—— "
                u"人工覆盖也不能绕过测试证据。" % (
                    key, passed, failed, int(fact.get("skipped") or 0))))
        if status == "未通过" and not failed and not to_text(
                item.get("reason") or "").strip():
            problems.append(_problem(
                "验收判定", ERROR,
                u"「%s」写了「未通过」，但既没有失败的测试用例也没写原因 —— "
                u"报告已把它降级为「待人工确认」。" % key))

    # **追溯映射的路径核对** —— 不存在的路径不当证据。
    # 两条通道都查：``review/evidence/traceability.json``（自动收编）与
    # ``review/delivery.json``（人工补写）。
    rows = []
    try:
        from . import delivery as delivery_module
        from . import evidence as review_evidence
        override = delivery_module.load_override(feature_dir)
        raw = delivery_module.override_section(override, "traceability") or []
        for item in raw:
            if isinstance(item, dict):
                rows.append({"requirement": to_text(item.get("requirement")
                                                    or item.get("id") or ""),
                             "code": to_text(item.get("code") or item.get("path") or "")})
        directory = os.path.join(feature_dir, "review", "evidence")
        trace_path = os.path.join(directory, "traceability.json")
        trace_result = _read_json(trace_path)
        if trace_result.get("status") not in ("missing", "ok"):
            problems.append(_json_problem(trace_path, trace_result))
        collected = review_evidence.parse_list_payload(trace_result.get("payload"))
        for item in collected or []:
            if isinstance(item, dict):
                rows.append({"requirement": to_text(item.get("requirement")
                                                    or item.get("id") or ""),
                             "code": to_text(item.get("code") or item.get("path") or "")})
    except Exception:
        rows = []
    if rows:
        _, problems_found = review_acceptance.verify_traceability(rows, repo_root)
        for item in problems_found:
            problems.append(_problem(
                "验收判定", ERROR,
                u"追溯映射里的代码路径不存在：%s（%s）"
                % (item.get("code") or "（空）", item.get("message") or "")))
    return problems



def check_evidence_classes(feature_dir, repo_root="", node_id=""):
    """这个仓库该有的证据有没有拿到。

    ``node_id`` 给了就**按节点分流**：不属于本节点的证据类别不再报
    「缺证据」，只留一条**提醒**说明「这属于哪个节点产出」。
    """
    from . import delivery
    from . import evidence as review_evidence
    from . import gate
    from . import node_scope

    problems = []
    try:
        required = gate.required_classes(repo_root, feature_dir)
    except Exception as error:
        required = []
        problems.append(_problem("证据", ERROR, u"证据要求检查内部异常：%s" % error))
    try:
        collected, trace = review_evidence.collect_evidence(feature_dir, repo_root)
    except Exception as error:
        collected = {}
        trace = {"failures": []}
        problems.append(_problem("证据", ERROR, u"证据收编内部异常：%s" % error))
    for failure in trace.get("failures") or []:
        problems.append(_problem("证据", ERROR, to_text(failure)))
    try:
        not_applicable = review_evidence.collect_not_applicable(feature_dir)
    except Exception as error:
        not_applicable = {}
        problems.append(_problem("证据", ERROR, u"不适用声明读取内部异常：%s" % error))
    exempt_classes = not_applicable.get("classes") or []
    try:
        override = delivery.load_override(feature_dir)
    except Exception as error:
        override = {}
        problems.append(_problem("证据", ERROR, u"人工补写读取内部异常：%s" % error))

    for key in required:
        # **按节点分流** —— 这一类证据归别的节点产出，本节点不补。
        # 只留一条提醒（别把它当缺项），并写清归谁、怎么补。
        if node_id and not gate.class_belongs_to(key, node_id):
            owners = gate.GATE_CLASS_OWNERS.get(key) or ()
            owner = owners[0] if owners else ""
            label = node_scope.node_label(owner) or owner
            hint = node_scope.node_remedy_hint(owner)
            problems.append(_problem(
                "证据", NOTE,
                u"缺「%s」证据 —— 这属于 %s（%s）节点产出，本节点不补。%s"
                % (key, label, owner, hint or u"")))
            continue
        if key == "unitTest" and key in collected:
            section = collected[key]
            if review_evidence.unit_test_section_valid(section):
                if section.get("outcome") not in ("pass", "passed") \
                        or (section.get("failed") or 0):
                    problems.append(_problem(
                        "证据", ERROR,
                        u"单测证据有效但结论未通过（outcome=%s，failed=%s）"
                        % (section.get("outcome") or u"未写", section.get("failed") or 0)))
                continue
        if key in collected and (key != "unitTest" or
                                 review_evidence.unit_test_section_valid(collected[key])):
            continue
        if key in exempt_classes:
            problems.append(_problem(
                "证据", NOTE,
                u"「%s」声明为不适用（%s）—— 报告里会写「不适用」"
                % (key, not_applicable.get("reason") or u"没写原因")))
            continue
        if isinstance(override, dict):
            value = override.get(key)
            if isinstance(value, dict) and delivery.status_of(value):
                continue
        problems.append(_problem("证据", ERROR,
                                 u"缺「%s」证据（这个仓库该有这一类）" % key))
    return problems


# ── ④ 总结数字对账 ────────────────────────────────────────────────────────
#
# **口径冲突要当 ERROR，不能只提醒** —— 总结里写「24 通过」而产物是
# 12 通过 / 12 失败，就是把跑失败的写成通过了，属于「假绿」，
# 收口时必须拦下来。
#
# **但只对「能归到某一类证据」的数字下判断** —— 总结里同一个数字可能被
# 拿去和多个类别比（单测、E2E 各一套），不分归属地比会误报。
# 所以这里按**类别标签**切段：只有「单元测试 / 单测 / E2E / 端到端」
# 旁边那一段里的数字，才拿去和对应类别的产物计数比。

#: 类别 → 总结里可能出现的标签（大小写不敏感）。
COUNT_LABELS = {
    "unitTest": (u"单元测试", u"单测", u"unit test", u"unittest"),
    "e2eTest": (u"e2e", u"端到端"),
}

#: 标签之后（或同一段之内）的「N 通过 / N 失败」写法。
_PASS_PATTERN = re.compile(r"(\d+)\s*(?:个|条|项|例)?\s*通过")
_FAIL_PATTERN = re.compile(r"(\d+)\s*(?:个|条|项|例)?\s*失败")

#: 一段里最多往后看多少字（超过就截断）—— 防止跨段落乱认。
_SEGMENT_LIMIT = 120


def _count_segments(text):
    """按类别标签把文本切段 → ``[(类别, 片段)]``。

    一个标签拥有**它到下一个标签之间**的那一段 —— 这样「E2E 未执行，
    单测 24 通过」不会被 E2E 段顺手捡到单测的数字。
    """
    lowered = text.lower()
    marks = []
    for key, labels in COUNT_LABELS.items():
        for label in labels:
            start = 0
            while True:
                index = lowered.find(label.lower(), start)
                if index < 0:
                    break
                marks.append((index, key))
                start = index + len(label)
    marks.sort()
    segments = []
    for position, (index, key) in enumerate(marks):
        end = marks[position + 1][0] if position + 1 < len(marks) else len(text)
        piece = text[index:min(end, index + _SEGMENT_LIMIT)]
        if piece.strip():
            segments.append((key, piece))
    return segments


def _claimed_counts(text):
    """总结里按类别认下来的数字 → ``{类别: {"passed": n, "failed": n}}``。

    **同一类别出现多个不同数字时不算数** —— 那是总结自己前后不一致，
    插件不替它挑一个。
    """
    claimed = {}
    for key, piece in _count_segments(text):
        passed = [int(match.group(1)) for match in _PASS_PATTERN.finditer(piece)]
        failed = [int(match.group(1)) for match in _FAIL_PATTERN.finditer(piece)]
        bucket = claimed.setdefault(key, {"passed": set(), "failed": set()})
        bucket["passed"].update(passed)
        bucket["failed"].update(failed)
    result = {}
    for key, bucket in claimed.items():
        entry = {}
        for name in ("passed", "failed"):
            values = bucket[name]
            entry[name] = list(values)[0] if len(values) == 1 else None
        result[key] = entry
    return result


def _count_conflicts(text, counts):
    """总结里的数字 ↔ 产物计数：**能归到某一类且对不上**才算冲突。"""
    problems = []
    claimed = _claimed_counts(text)
    for key, entry in sorted(claimed.items()):
        real = counts.get(key)
        if not real:
            continue
        for name, label in (("passed", u"通过"), ("failed", u"失败")):
            value = entry.get(name)
            if value is None:
                continue
            expected = real.get(name)
            if expected is None or value == expected:
                continue
            problems.append(u"总结里%s的「%d %s」与收编到的产物（%d %s）对不上 —— "
                            u"两处口径冲突，以产物为准（别把跑失败的写成通过）"
                            % (COUNT_LABELS_TEXT.get(key, key), value, label,
                               expected, label))
    return problems


#: 类别 → 给人看的名字。
COUNT_LABELS_TEXT = {
    "unitTest": u"单元测试",
    "e2eTest": u"E2E 测试",
}


def check_summary_counts(feature_dir, repo_root="", node_id="dev.test"):
    """节点总结里写的数字 ↔ 收编到的产物。

    **对不上分两档**：
    - 归得到某一类证据的「N 通过 / N 失败」与产物冲突 → **ERROR**（假绿，收口要拦）；
    - 说不清归属的写法 → 仍是提醒（``lint`` 那边的口径，不动）。
    """
    from . import lint

    problems = []
    path = os.path.join(feature_dir, "summaries", "%s.json" % node_id)
    payload = _json_payload(path, problems)
    if not isinstance(payload, dict):
        return problems
    body = payload.get("section")
    if not isinstance(body, dict):
        body = payload
    try:
        warnings = lint.lint_summary(body, feature_dir=feature_dir,
                                     repo_root=repo_root, node_id=node_id)
    except Exception as error:
        return [_problem("总结", ERROR, u"体检跑不起来：%s" % error)]
    for item in warnings:
        problems.append(_problem("总结", WARN, item))
    try:
        counts = lint._evidence_counts(feature_dir, repo_root or "")
    except Exception:
        counts = {}
    text = u"%s\n%s" % (body.get("headline") or "", body.get("markdown") or "")
    for item in _count_conflicts(text, counts):
        problems.append(_problem("总结", ERROR, item))
    return problems


# ── ⑥ 代码生成后的可信验证 ──────────────────────────────────────────────


def check_quality_floor(feature_dir):
    """质量底线产物：有失败就逐条点名。"""
    problems = []
    payload = _json_payload(os.path.join(feature_dir, "review", "evidence",
                                         "quality-floor.json"), problems)
    if not isinstance(payload, dict):
        return problems
    findings = payload.get("findings")
    findings = findings if isinstance(findings, list) else []
    for item in findings:
        if not isinstance(item, dict):
            continue
        location = to_text(item.get("file") or u"")
        if item.get("line"):
            location += ":%s" % item.get("line")
        problems.append(_problem(
            "质量底线", ERROR,
            u"%s（%s）" % (to_text(item.get("message") or u"降低了质量基线"),
                          location or u"位置未写")))
    if payload.get("outcome") == "fail" and not findings:
        problems.append(_problem("质量底线", ERROR, u"产物标记未通过，但没有 findings 明细"))
    return problems


def check_fresh_verification(feature_dir):
    """新鲜验证：test 阶段 pending/incomplete/fail 都不能当通过。"""
    problems = []
    payload = _json_payload(os.path.join(feature_dir, "review", "evidence",
                                         "verification.json"), problems)
    if not isinstance(payload, dict):
        return problems
    outcome = to_text(payload.get("outcome")).strip().lower()
    if outcome == "pass":
        return []
    reason = to_text(payload.get("reason") or payload.get("summary") or u"").strip()
    return [_problem("新鲜验证", ERROR,
                     u"当前代码版本没有完整的新鲜验证证据：%s" % (reason or outcome or u"原因未写"))]


def check_test_effectiveness(feature_dir):
    """高风险测试有效性抽查：必须真有 RED 与恢复后的 GREEN。"""
    problems = []
    payload = _json_payload(os.path.join(feature_dir, "review", "evidence",
                                         "test-effectiveness.json"), problems)
    if not isinstance(payload, dict):
        return problems
    required = payload.get("required") is True
    cases = payload.get("cases")
    cases = cases if isinstance(cases, list) else []
    if required and not cases:
        problems.append(_problem("测试有效性", ERROR,
                                 u"声明 required=true，但没有抽查用例"))
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            problems.append(_problem("测试有效性", ERROR,
                                     u"第 %d 条抽查不是对象" % (index + 1)))
            continue
        label = to_text(case.get("name") or case.get("id") or u"第 %d 条" % (index + 1))
        for key in ("name", "file", "mutation", "testCommand"):
            if not to_text(case.get(key)).strip():
                problems.append(_problem("测试有效性", ERROR,
                                         u"抽查「%s」缺 %s" % (label, key)))
        if case.get("redObserved") is not True:
            problems.append(_problem("测试有效性", ERROR,
                                     u"抽查「%s」没有证明变异后测试确实失败" % label))
        if case.get("restored") is not True:
            problems.append(_problem("测试有效性", ERROR,
                                     u"抽查「%s」没有证明业务代码已恢复" % label))
        if case.get("greenObserved") is not True or case.get("greenExitCode") != 0:
            problems.append(_problem("测试有效性", ERROR,
                                     u"抽查「%s」没有证明恢复后测试退出码为 0" % label))
    if required and payload.get("outcome") != "pass":
        problems.append(_problem("测试有效性", ERROR,
                                 u"required=true 但 outcome 不是 pass"))
    return problems


def check_runtime_check(feature_dir):
    """运行时/安全检查：required=true 时每项都要有明确结论。"""
    problems = []
    payload = _json_payload(os.path.join(feature_dir, "review", "evidence",
                                         "runtime-check.json"), problems)
    if not isinstance(payload, dict):
        return problems
    checks = payload.get("checks")
    checks = checks if isinstance(checks, list) else []
    if payload.get("required") is True and not checks:
        problems.append(_problem("运行时检查", ERROR,
                                 u"声明 required=true，但没有检查项"))
    for index, item in enumerate(checks):
        if not isinstance(item, dict):
            problems.append(_problem("运行时检查", ERROR,
                                     u"第 %d 项检查不是对象" % (index + 1)))
            continue
        kind = to_text(item.get("kind")).strip()
        status = to_text(item.get("status")).strip().lower()
        if not kind:
            problems.append(_problem("运行时检查", ERROR,
                                     u"第 %d 项检查缺 kind" % (index + 1)))
        if status not in ("pass", "fail", "not_applicable"):
            problems.append(_problem("运行时检查", ERROR,
                                     u"检查「%s」状态不合法" % (kind or index + 1)))
        if status == "fail":
            problems.append(_problem("运行时检查", ERROR,
                                     u"检查「%s」失败：%s" %
                                     (kind, to_text(item.get("detail") or u"原因未写"))))
        if status == "not_applicable" and not to_text(item.get("reason")).strip():
            problems.append(_problem("运行时检查", ERROR,
                                     u"检查「%s」声明不适用但没写原因" % kind))
    if payload.get("required") is True and payload.get("outcome") != "pass":
        problems.append(_problem("运行时检查", ERROR,
                                 u"required=true 但 outcome 不是 pass"))
    return problems


# ── 对外入口 ──────────────────────────────────────────────────────────────


def check_silent_skips(feature_dir):
    """单测点名选择未出现在对应模块报告里 → 必须可见的未验证错误。"""
    problems = []
    payload = _json_payload(os.path.join(feature_dir, "review", "evidence",
                                         "unit-test.json"), problems)
    if not isinstance(payload, dict):
        return problems
    skipped = payload.get("silentSkips")
    skipped = skipped if isinstance(skipped, list) else []
    names = [to_text(item.get("selector") or item.get("name") or item)
             if isinstance(item, dict) else to_text(item) for item in skipped]
    names = [item for item in names if item]
    if not names:
        return problems
    note = to_text(payload.get("silentSkipNote") or "").strip()
    message = (u"**%d 个测试选择被静默跳过/未执行**：%s —— 对应结论不能写通过。"
               % (len(names), u"、".join(names[:10])))
    if note:
        message += u"\n" + note
    problems.append(_problem("单测", ERROR, message))
    return problems


def check_test_command_failures(feature_dir):
    """失败、超时、拒绝执行与超预算命令都要在证据自检里点名。"""
    problems = []
    runs = _json_payload(os.path.join(feature_dir, "review", "evidence",
                                      "test-runs.json"), problems)
    if not isinstance(runs, dict):
        return problems
    for phase, caption in (("compile", u"编译"), ("tests", u"单测")):
        result = runs.get(phase)
        if not isinstance(result, dict):
            continue
        counts = result.get("counts")
        if phase == "tests" and isinstance(counts, dict):
            try:
                failed_count = int(counts.get("failed") or 0)
            except Exception:
                failed_count = 0
            if failed_count > 0:
                problems.append(_problem(
                    "单测", ERROR, u"JUnit 报告里有 %d 条失败/错误" % failed_count))
        for item in result.get("commands") or []:
            if not isinstance(item, dict):
                continue
            command = to_text(item.get("command") or u"（无名命令）")
            if item.get("timedOut") or item.get("killed"):
                problems.append(_problem(
                    caption, ERROR, u"命令超时/被终止，未取得完整结果：%s" % command))
            elif item.get("rejected"):
                problems.append(_problem(
                    caption, ERROR, u"命令被拒绝执行：%s" % command))
            elif item.get("skipped"):
                problems.append(_problem(
                    caption, ERROR, u"命令超预算未执行：%s" % command))
            elif item.get("exitCode") != 0:
                problems.append(_problem(
                    caption, ERROR, u"命令失败/未启动（exitCode=%s）：%s"
                    % (item.get("exitCode"), command)))
    return problems


def check_empty_test_run(feature_dir):
    """**跑了，但一条都没跑到** —— 证据看着齐，其实什么都没测。

    ## 为什么要查

    插件生成的测试命令带 ``-Dtest=`` 过滤（只跑这次改动相关的测试类）。
    过滤写错（类名拼错、类被挪了地方）时，maven 可能**一条都没跑**就「成功」，
    收编到的计数是 ``total=0`` —— 报告上「单元测试：通过」，实际一条没测。

    这种绿比红危险多了，所以要点名。
    """
    problems = []
    directory = os.path.join(feature_dir, "review", "evidence")
    counts = _json_payload(os.path.join(directory, "unit-test.json"), problems)
    runs = _json_payload(os.path.join(directory, "test-runs.json"), problems)
    commands = []
    tests_result = {}
    if isinstance(runs, dict):
        tests_result = runs.get("tests") if isinstance(runs.get("tests"), dict) else {}
        commands = tests_result.get("commands") or []
    if not commands and isinstance(counts, dict):
        # 直接调用 testexec.run_tests() 的回归场景只落 unit-test.json；
        # 其 commands 与报告配置字段同样可作为事实来源。
        commands = counts.get("commands") or []
    executed = [item for item in commands
                if isinstance(item, dict) and item.get("exitCode") == 0
                and not item.get("timedOut") and not item.get("skipped")
                and not item.get("rejected")]
    zero_commands = [item for item in executed if item.get("zeroTests")]
    no_report = tests_result.get("noReportCommands") or (
        counts.get("noReportCommands") if isinstance(counts, dict) else []) or []
    marked_empty = bool(tests_result.get("emptyTestRun")
                        or (isinstance(counts, dict) and counts.get("emptyTestRun")))
    unconfigured = tests_result.get("reportNotConfiguredCommands") or (
        counts.get("reportNotConfiguredCommands") if isinstance(counts, dict) else []) or []
    not_verifiable = tests_result.get("countsNotVerifiableCommands") or (
        counts.get("countsNotVerifiableCommands") if isinstance(counts, dict) else []) or []
    invalid_reports = tests_result.get("invalidReportCommands") or (
        counts.get("invalidReportCommands") if isinstance(counts, dict) else []) or []
    if not executed and not marked_empty and not (unconfigured or not_verifiable):
        return problems
    if zero_commands or no_report or marked_empty or invalid_reports:
        message = (u"**部分测试命令零报告/零用例（一条都没跑到）**"
                   u"（不能拿其他命令的报告冒充）：%s"
                   % u"、".join([to_text(item.get("command") or u"（无名命令）")
                                 for item in zero_commands] + [to_text(item) for item in no_report]
                               + [to_text(item) for item in invalid_reports]))
        message += (u"这种「绿」比红危险：报告上写着通过，实际什么都没测。"
                    u"请核对 test-scope.json 里的测试类名，或去掉过滤整模块跑一遍。")
        if invalid_reports:
            message += u" 报告无法解析的条目是「计数不可核对」，不是已确认的零用例。"
        problems.append(_problem("证据", ERROR, message))
        return problems

    # pytest/Node 等未配置文件型报告时，成功命令不是零用例；把「未配置」
    # 与「计数不可核对」显式暴露，不能沿用旧的 total=0 误判。
    unconfigured_names = [to_text(item) for item in unconfigured if to_text(item)]
    uncertain = [to_text(item) for item in not_verifiable
                 if to_text(item) and to_text(item) not in unconfigured_names]
    if unconfigured_names or uncertain:
        parts = []
        if unconfigured_names:
            parts.append(u"**%d 条命令未配置文件型测试报告（不是零用例）**：%s"
                         % (len(unconfigured_names), u"、".join(unconfigured_names[:10])))
        if uncertain:
            parts.append(u"**%d 条命令的计数不可核对**（报告归属边界不明或报告无法解析）：%s"
                         % (len(uncertain), u"、".join(uncertain[:10])))
        parts.append(u"请配置 JUnit XML 输出后重跑，或保留「计数不可核对」结论，"
                     u"不要据此声明零用例或测试通过。")
        problems.append(_problem("证据", WARN, u"\n".join(parts)))
        return problems

    total = None
    if isinstance(counts, dict):
        try:
            total = int(counts.get("total") or 0)
        except Exception:
            total = 0
    if total is not None and total > 0:
        return problems
    message = (u"**跑了测试，但一条都没跑到**（没有有效计数或 unit-test.json 的 total=0）—— "
               u"多半是 ``-Dtest=`` 过滤写错了（类名拼错 / 类挪了地方）。")
    message += (u"这种「绿」比红危险：报告上写着通过，实际什么都没测。"
                u"请核对 test-scope.json 里的测试类名，或去掉过滤整模块跑一遍。")
    problems.append(_problem("证据", ERROR, message))
    return problems


def check_temporary_config(feature_dir, repo_root=""):
    from . import config_guard
    try:
        return config_guard.check(feature_dir, repo_root)
    except Exception as error:
        return [_problem("临时配置", ERROR, u"临时配置复原检查执行失败：%s" % error)]


#: **检查名 → 归属节点**（``None`` = 所有节点都查）。
#:
#: 依据：每条检查读哪份产物、那份产物归哪个节点（归属事实源见
#: ``board_core/review/node_scope.py``；``board_config.json`` 的
#: ``artifacts.outputs``）。
#:
#: **为什么要按节点分组** —— 同一个 feature 上可以同时跑多个会话。
#: 以前 Stop 门禁把整套自检都跑一遍，于是 ``test.runtime`` 收工时被
#: 按「端到端的要求」审，越界去动 ``test.e2e`` 正在写的取证产物。
CHECK_NODE_OWNERS = {
    "browser_evidence": ("test.e2e",),
    "skipped_tests": ("test.runtime", "test.e2e"),
    "test_command_failures": ("test.runtime",),
    "empty_test_run": ("test.runtime",),
    "silent_skips": ("test.runtime",),
    "evidence_classes": None,
    "acceptance_verdicts": ("dev.test",),
    "data_flow_records": ("dev.test",),
    "quality_floor": ("dev.test",),
    "fresh_verification": ("dev.test",),
    "test_effectiveness": ("dev.test",),
    "runtime_check": ("dev.test",),
    "temporary_config": None,
    "summary_counts": None,
}


def runs_for_node(name, node_id):
    """这条检查在 ``node_id`` 这一轮要不要跑。

    - 归属是 ``None``（跨节点口径）→ **所有节点都跑**；
    - 认不出本节点 → **不跑**（宁可少拦，也不能让一个节点去动
      另一个节点的产物）。
    """
    owners = CHECK_NODE_OWNERS.get(name)
    if owners is None:
        return True
    if not node_id:
        return False
    return node_id in owners


def check_all(feature_dir, repo_root="", node_id=""):
    """跑完全部检查 → ``{"checkedAt", "problems", "notes"}``。

    **第 0 组是「测试前置」**（``preflight.py``）—— 开跑之前该有的准备有没有：
    前端路径与改动对不对得上、影响分析、用例清单、造数清单、清单与证据对账、
    服务是不是用插件脚本起的。**证据齐 ≠ 前置齐**，两件事分开查。

    ``node_id`` 给了就**按节点分流**：只跑该节点收工该跑的检查，
    别的节点的缺项不报（``node_id`` 为空 = 旧的全量口径）。
    """
    problems = []
    notes = []
    # **前置检查按节点取** —— 节点认得出来就只跑该节点的口径，
    # 认不出来（不是看板节点）就退回全量（别把门禁削弱掉）。
    try:
        from . import preflight
        if node_id and node_id in preflight.NODE_CHECK_SCOPES:
            preflight_problems = preflight.check_for_node(feature_dir, node_id)
        else:
            preflight_problems = preflight.check_all(feature_dir)
    except Exception as error:
        preflight_problems = [_problem(
            "测试前置", ERROR, u"检查内部异常：%s" % error)]
    groups = (
        ("preflight", preflight_problems),
        ("browser_evidence", check_browser_evidence(feature_dir)),
        ("skipped_tests", check_skipped_tests(feature_dir, repo_root)),
        ("test_command_failures", check_test_command_failures(feature_dir)),
        ("empty_test_run", check_empty_test_run(feature_dir)),
        ("silent_skips", check_silent_skips(feature_dir)),
        ("evidence_classes",
         check_evidence_classes(feature_dir, repo_root, node_id)),
        ("acceptance_verdicts", check_acceptance_verdicts(feature_dir, repo_root)),
        ("data_flow_records", check_data_flow_records(feature_dir, repo_root)),
        ("quality_floor", check_quality_floor(feature_dir)),
        ("fresh_verification", check_fresh_verification(feature_dir)),
        ("test_effectiveness", check_test_effectiveness(feature_dir)),
        ("temporary_config", check_temporary_config(feature_dir, repo_root)),
        ("runtime_check", check_runtime_check(feature_dir)),
        ("summary_counts", check_summary_counts(feature_dir, repo_root, node_id)),
    )
    for name, group in groups:
        # **没给节点 = 旧的全量口径**（全都跑）；给了节点才按归属分流。
        if node_id and not runs_for_node(name, node_id):
            continue
        for item in group:
            if item.get("level") == NOTE:
                notes.append(item)
            else:
                problems.append(item)
    return {
        "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "problems": problems,
        "notes": notes,
    }


def write_report(feature_dir, result):
    """把自检结果落盘。

    **规范路径 = ``review/evidence/selfcheck.json``** —— 与
    ``board_config.json`` 的产物声明一致（产物登记表是事实源）；
    以前写在 ``review/selfcheck.json``，产物扫描按声明的路径找，
    报的是「未生成」—— 自检明明跑完了，产物清单却说没有。

    **旧路径同时留一份** —— 文档与既有脚本里还有引用
    （``skills/SUMMARY-CONTRACT.md``、诊断脚本），删掉会让它们读空。
    """
    from . import safewrite
    path = os.path.join(feature_dir, "review", "evidence", "selfcheck.json")
    try:
        safewrite.atomic_write_json(path, result)
    except Exception:
        return None
    legacy = os.path.join(feature_dir, "review", "selfcheck.json")
    try:
        safewrite.atomic_write_json(legacy, result)
    except Exception:
        pass
    return path


def summarize(result, max_chars=0):
    """自检结果 → 给人看的几行。

    ``max_chars`` 大于 0 时**只回摘要**（条数 + 每类前几条），
    细节留在 ``review/selfcheck.json`` 里 —— 输出过长会被宿主截断
    （实测踩过：342 条问题刷屏，输出超 80KB 被截断，agent 只能去翻产物文件）。
    """
    problems = (result or {}).get("problems") or []
    notes = (result or {}).get("notes") or []
    errors = [item for item in problems if item.get("level") == ERROR]
    warns = [item for item in problems if item.get("level") != ERROR]
    lines = [u"证据自检：%d 处要改、%d 处提醒、%d 处说明"
             % (len(errors), len(warns), len(notes))]
    if not max_chars:
        for item in errors:
            lines.append(u"  [要改] %s：%s" % (item.get("area") or u"", item.get("message") or u""))
        for item in warns:
            lines.append(u"  [提醒] %s：%s" % (item.get("area") or u"", item.get("message") or u""))
        for item in notes:
            lines.append(u"  [说明] %s：%s" % (item.get("area") or u"", item.get("message") or u""))
        return u"\n".join(lines)
    # **摘要模式** —— 每类先给几条，剩下的说清楚去哪儿看。
    budget = max(500, int(max_chars))
    used = [len(lines[0])]

    def _append(prefix, items):
        shown = 0
        for item in items:
            text = u"  %s %s：%s" % (prefix, item.get("area") or u"",
                                     item.get("message") or u"")
            if used[0] + len(text) > budget:
                return shown
            lines.append(text)
            used[0] += len(text)
            shown += 1
        return shown

    shown_errors = _append(u"[要改]", errors)
    shown_warns = _append(u"[提醒]", warns)
    shown_notes = _append(u"[说明]", notes)
    hidden = ((len(errors) - shown_errors) + (len(warns) - shown_warns)
              + (len(notes) - shown_notes))
    if hidden:
        lines.append(u"  …… 还有 %d 条 —— 完整清单见 review/selfcheck.json" % hidden)
    return u"\n".join(lines)
