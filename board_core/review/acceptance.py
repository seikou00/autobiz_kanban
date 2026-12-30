# -*- coding: utf-8 -*-
"""**验收标准的事实与判定** —— 第 2 章与第 4 章的数据层。

## 为什么单独一个模块

第 2 章「需求落实与正确性验证」以前只有两样东西：

- ``PRD.md`` 抽出来的验收标准清单（**只抽不判**）；
- ``review/delivery.json`` 里人工补写的结论。

没有补写就全是「待人工确认」—— 报告看起来什么都没说。
但**结论本身并不需要人来写**：测试产物里已经有「哪条用例跑了、过没过」，
只要能把用例和验收标准对号，「机器判定」就能算出来。

所以分工是：

- **脚本（这里）出事实**：抽标准、关联用例、算机器判定、校验结论自不自洽；
- **模型只判语义**：确认「这条用例真的验到了这条验收标准吗」，
  结论写进 ``review/evidence/acceptance.json``；
- **插件收编**：把机器判定与最终结论分两列展示，**结论与事实矛盾时降级点名**。

## 三条硬规矩

1. **关联只认显式 id** —— ``browser-cases.json`` 的 ``criteria`` 字段，
   或用例名 / 类名里出现验收标准编号（``FR1-1`` / ``FR1_1``）。
   **不做关键词模糊匹配** —— 猜出来的证据比没有证据更危险。
2. **机器判定与最终结论永远分列** —— 机器判定是脚本按证据推导的，
   最终结论是模型 / 人工确认的；**两者都不等于业务验收签字**。
3. **候选必须全过才判通过** —— 失败、跳过或无法判定任一存在，
   都不能被其他候选的通过掩盖；矛盾结论降级点名，宁可少判通过，不许假绿。

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import re

# ── 状态词 ────────────────────────────────────────────────────────────────

# **最终结论**（与报告里既有的三态一致）
STATUS_PASS = "通过"
STATUS_FAIL = "未通过"
STATUS_PENDING = "待人工确认"
STATUS_PENDING_LABEL = "手工验证"
FINAL_STATUSES = (STATUS_PASS, STATUS_FAIL, STATUS_PENDING)


def display_status(status):
    text = _text(status).strip()
    if text in (STATUS_PENDING, "待业务签字"):
        return STATUS_PENDING_LABEL
    return text

# **机器判定**（独立的三态，**不与最终结论混用**）
MACHINE_PASS = "通过"
MACHINE_FAIL = "未通过"
MACHINE_NONE = "无证据"

# 未提供证据时的统一说法
NOT_PROVIDED = "未提供"


# ── 小工具 ────────────────────────────────────────────────────────────────

def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


def _read_text(path):
    if not path or not os.path.isfile(path):
        return ""
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


def _read_json(path):
    raw = _read_text(path)
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _normalize_path(path):
    """统一成相对路径（正斜杠）。"""
    text = _text(path).strip().strip("\"'")
    text = text.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def _status_bucket(value):
    """用例状态 → ``passed`` / ``failed`` / ``skipped``。"""
    text = _text(value).strip().lower()
    if text in ("passed", "pass", "通过", "success", "ok", "绿色"):
        return "passed"
    if text in ("failed", "fail", "failure", "error", "未通过", "失败", "红色"):
        return "failed"
    return "skipped"


def _criteria_ids(value):
    """一条记录里列的验收标准 id —— 列表或单个都收。"""
    if isinstance(value, (list, tuple)):
        return [_text(item).strip() for item in value if _text(item).strip()]
    text = _text(value).strip()
    return [text] if text else []


def _id_pattern(criterion_id):
    """验收标准 id → 能在用例名里匹配到的正则。

    ``FR1-1`` 同时匹配 ``FR1-1`` 与 ``FR1_1``；
    **编号后面不能再跟数字** —— ``FR1-1`` 不该被 ``FR1-11`` 命中。
    """
    text = _text(criterion_id).strip()
    if not text:
        return None
    escaped = re.escape(text).replace("\\-", "[-_]")
    return re.compile(r"(?<![A-Za-z0-9])%s(?![0-9])" % escaped, re.IGNORECASE)


def _match_criterion(criterion_id, haystack):
    """``haystack`` 里有没有出现这个验收标准 id。"""
    pattern = _id_pattern(criterion_id)
    if not pattern or not haystack:
        return False
    return bool(pattern.search(haystack))


# ── 事实：把测试产物收成「用例」列表 ─────────────────────────────────────

def collect_cases(feature_dir):
    """所有可用的测试用例 → 统一形状的列表。

    返回 ``[{"kind", "name", "classname", "status", "criteria", "shot",
    "source"}]``；**没有任何产物时返回空列表**（不编用例）。

    三类来源：

    - ``unit-test.junit.xml``（或仓库里的 surefire 报告）—— 单测；
    - ``e2e-results.json`` —— 接口 / E2E；
    - ``browser-test.json`` + ``browser-cases.json`` —— 浏览器端到端
      （``criteria`` 字段是**显式**关联，优先级最高）。
    """
    if not feature_dir:
        return []
    cases = []
    cases.extend(_unit_cases(feature_dir))
    cases.extend(_e2e_cases(feature_dir))
    cases.extend(_browser_cases(feature_dir))
    return cases


def _unit_cases(feature_dir):
    from . import evidence as review_evidence

    rows = []
    source = "unit-test.junit.xml"
    for group in review_evidence.test_case_details(feature_dir):
        if group.get("key") == "unit":
            rows = group.get("cases") or []
            break
    result = []
    for item in rows:
        result.append({
            "kind": "unitTest",
            "name": _text(item.get("name") or ""),
            "classname": _text(item.get("classname") or ""),
            "status": _status_bucket(item.get("status")),
            "criteria": [],
            "shot": "",
            "source": source,
        })
    return result


def _e2e_cases(feature_dir):
    from . import evidence as review_evidence

    directory = review_evidence.evidence_dir(feature_dir)
    payload = _read_json(os.path.join(directory, "e2e-results.json"))
    if not isinstance(payload, dict):
        return []
    raw = payload.get("cases") or payload.get("tests") or payload.get("results") or []
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name") or item.get("title") or "").strip()
        if not name:
            continue
        result.append({
            "kind": "e2e",
            "name": name,
            "classname": _text(item.get("classname") or item.get("suite") or "").strip(),
            "status": _status_bucket(item.get("status") or item.get("outcome")),
            "criteria": _criteria_ids(item.get("criteria") or item.get("acceptance")),
            "shot": _text(item.get("shot") or item.get("screenshot") or "").strip(),
            "source": "e2e-results.json",
        })
    return result


def _browser_cases(feature_dir):
    from . import evidence as review_evidence

    rows = review_evidence.browser_scenarios(feature_dir)
    result = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name") or "").strip()
        if not name:
            continue
        result.append({
            "kind": "browser",
            "name": name,
            "classname": "",
            "status": _status_bucket(item.get("status")),
            "criteria": _criteria_ids(item.get("criteria")),
            "shot": _text(item.get("evidence") or "").strip(),
            "source": "browser-test.json",
        })
    return result


# ── E2E 数据处理记录（e2e-data.json）─────────────────────────────────────

#: **接口 / E2E 用例的「输入 / 预期 / 实际」记录** —— 报告 2.2 的三格来源之一。
E2E_DATA_FILE = "e2e-data.json"

#: 场景类型 —— 判据是**关联到的用例来源**，不是人工标注。
KIND_E2E = "e2e"
KIND_BROWSER = "browser"


def read_e2e_data(feature_dir):
    """读 ``review/evidence/e2e-data.json`` → 归一后的用例列表。

    **形状**::

        {"cases": [{"name", "criteria", "input", "expected", "actual", "source"}]}

    别名都收：``request`` → ``input``、``expect`` → ``expected``、
    ``result`` → ``actual``、``acceptance`` → ``criteria``。

    **为什么要有这个产物**：接口 / E2E 用例的请求入参、断言与实测结果
    只在被测项目的测试框架里，``e2e-results.json`` 压根没存这三样
    （它只有 ``name`` / ``status`` / ``criteria``）。不落一份出来，
    报告 2.2「数据处理逻辑验证」永远是「未提供」。
    """
    payload = _read_json(_e2e_data_path(feature_dir))
    if not isinstance(payload, dict):
        return []
    raw = payload.get("cases") or payload.get("results") or payload.get("tests") or []
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        rows.append({
            "name": _text(item.get("name") or item.get("title")
                          or item.get("id") or "").strip(),
            "criteria": _criteria_ids(item.get("criteria") or item.get("acceptance")
                                      or item.get("criterion")),
            "input": _text(item.get("input") or item.get("request") or "").strip(),
            "expected": _text(item.get("expected") or item.get("expect") or "").strip(),
            "actual": _text(item.get("actual") or item.get("result") or "").strip(),
            "source": _text(item.get("source") or item.get("evidence") or "").strip(),
        })
    return rows


def _e2e_data_path(feature_dir):
    return os.path.join(feature_dir or "", "review", "evidence", E2E_DATA_FILE)


def e2e_data_by_criterion(feature_dir):
    """验收标准 id → 该标准的「输入 / 预期 / 实际」。

    **只认显式 ``criteria``** —— 与用例关联同一条硬规矩，不做关键词模糊匹配。

    **一条用例关联多条标准时，三格对每条都适用** —— 那条用例跑的就是
    这个流程本身。同一条标准有多份记录时：**先登记的优先，只补空格**。
    """
    result = {}
    for row in read_e2e_data(feature_dir):
        if not (row["input"] or row["expected"] or row["actual"]):
            continue
        for criterion_id in row["criteria"]:
            existing = result.get(criterion_id)
            if existing is None:
                result[criterion_id] = {
                    "input": row["input"], "expected": row["expected"],
                    "actual": row["actual"], "source": row["source"],
                    "case": row["name"],
                }
                continue
            for key in ("input", "expected", "actual"):
                if not existing.get(key) and row.get(key):
                    existing[key] = row[key]
            if not existing.get("source") and row.get("source"):
                existing["source"] = row["source"]
            if not existing.get("case") and row.get("name"):
                existing["case"] = row["name"]
    return result


def criterion_kind(candidates):
    """这条验收标准的场景类型 —— ``e2e`` / ``browser`` / 空。

    **判据是关联到的用例来源**（脚本自己算的事实，不是人工标注）：

    - 关联到 ``e2e-results.json`` 的用例 → **接口 / E2E 类**；
    - 只关联到浏览器用例 → **UI 类**；
    - 没有任何关联用例 → **空**（本来就没证据，不强制填三格）。
    """
    kinds = set()
    for row in candidates or []:
        if not isinstance(row, dict):
            continue
        kind = _text(row.get("kind") or "").strip()
        if kind:
            kinds.add(kind)
    if KIND_E2E in kinds:
        return KIND_E2E
    if KIND_BROWSER in kinds:
        return KIND_BROWSER
    return ""


# ── 事实：每条验收标准的候选证据与机器判定 ───────────────────────────────

def build_facts(feature_dir, repo_root="", criteria=None, changed_files=None):
    """验收标准 × 测试用例 → 事实包。

    返回::

        {
          "criteria": [{"id", "text", "source", "candidates": [...],
                        "passed", "failed", "skipped",
                        "machineVerdict", "machineReason"}],
          "changedFiles": [{"path", "status"}],
          "orphanCases": [...]      # 关联不上任何验收标准的用例（提示用）
        }

    **机器判定规则**（确定性、可解释）：

    - 有关联用例且**全部通过** → ``通过``；
    - 有关联用例且有失败 → ``未通过``；
    - 有关联用例但混有跳过/无法判定 → ``无证据``（一个通过不能掩盖未跑项）；
    - 没有关联用例 → ``无证据``。
    """
    criteria = criteria or []
    cases = collect_cases(feature_dir)
    e2e_data = e2e_data_by_criterion(feature_dir)
    rows = []
    used = set()
    for item in criteria:
        criterion_id = _text(item.get("id") or "").strip()
        candidates = []
        for index, case in enumerate(cases):
            matched_by = ""
            if criterion_id and _id_in(case.get("criteria"), criterion_id):
                matched_by = "explicit"
            elif criterion_id and _match_criterion(
                    criterion_id, "%s %s" % (case.get("name") or "",
                                            case.get("classname") or "")):
                matched_by = "name"
            if not matched_by:
                continue
            used.add(index)
            candidates.append({
                "kind": case.get("kind") or "",
                "name": case.get("name") or "",
                "classname": case.get("classname") or "",
                "status": case.get("status") or "skipped",
                "shot": case.get("shot") or "",
                "source": case.get("source") or "",
                "matchedBy": matched_by,
            })
        passed = len([row for row in candidates if row["status"] == "passed"])
        failed = len([row for row in candidates if row["status"] == "failed"])
        skipped = len([row for row in candidates if row["status"] == "skipped"])
        verdict, reason = _machine_verdict(candidates, passed, failed, skipped)
        rows.append({
            "id": criterion_id,
            "text": _text(item.get("text") or ""),
            "source": _text(item.get("source") or ""),
            "candidates": candidates,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "machineVerdict": verdict,
            "machineReason": reason,
            # **场景类型** —— 接口 / E2E 类必填三格，UI 类不强制。
            "kind": criterion_kind(candidates),
            # **e2e-data.json 里已登记的三格** —— 给模型当底稿看，
            # 它可以直接沿用，也可以在 acceptance.json 里改。
            "e2eData": e2e_data.get(criterion_id) or {},
        })
    orphans = []
    for index, case in enumerate(cases):
        if index in used:
            continue
        orphans.append({
            "kind": case.get("kind") or "",
            "name": case.get("name") or "",
            "status": case.get("status") or "skipped",
        })
    return {
        "criteria": rows,
        "changedFiles": _changed_files(changed_files),
        "orphanCases": orphans,
    }


def _id_in(values, criterion_id):
    """显式关联：列表里有这个 id（大小写不敏感）。"""
    if not values:
        return False
    target = _text(criterion_id).strip().lower()
    for value in values:
        if _text(value).strip().lower() == target:
            return True
    return False


def _machine_verdict(candidates, passed, failed, skipped):
    """机器判定 —— 所有关联候选都必须通过，不允许部分通过冒充全过。"""
    if not candidates:
        return MACHINE_NONE, "没有测试用例显式关联到这条验收标准"
    if failed:
        return MACHINE_FAIL, "关联到的 %d 个用例里有 %d 个失败" % (len(candidates), failed)
    if skipped:
        return MACHINE_NONE, ("关联到的 %d 个用例中有 %d 个跳过或无法判定，"
                              "%d 个通过不能代表全部通过"
                              % (len(candidates), skipped, passed))
    if passed == len(candidates):
        return MACHINE_PASS, "关联到的 %d 个用例全部通过" % passed
    return MACHINE_NONE, "关联到的 %d 个用例没有完整通过结果" % len(candidates)


def _all_candidates_passed(candidates):
    """合并人工/模型结论时再次核对候选，防止外部事实计数掩盖跳过项。"""
    return bool(candidates) and all(
        isinstance(row, dict) and row.get("status") == "passed"
        for row in candidates)


def _changed_files(changed_files):
    """本次改动的文件清单 —— 归一成 ``[{"path", "status"}]``。"""
    result = []
    for item in changed_files or []:
        if isinstance(item, dict):
            path = _normalize_path(item.get("path") or "")
            status = _text(item.get("status") or "").strip()
        else:
            path = _normalize_path(item)
            status = ""
        if path:
            result.append({"path": path, "status": status})
    return result


# ── 判定合并：把模型写的结论并进验收标准 ─────────────────────────────────

def _normalize_item(item):
    """一条结论 → 统一形状（字段别名都收）。"""
    if not isinstance(item, dict):
        return None
    criterion_id = _text(item.get("id") or item.get("requirement") or "").strip()
    if not criterion_id:
        return None
    status = _text(item.get("status") or item.get("result")
                   or item.get("conclusion") or "").strip()
    if status not in FINAL_STATUSES:
        status = STATUS_PENDING
    return {
        "id": criterion_id,
        "status": status,
        "evidence": _text(item.get("evidence") or item.get("ref") or "").strip(),
        "reason": _text(item.get("reason") or item.get("note") or "").strip(),
        "text": _text(item.get("text") or item.get("criterion") or "").strip(),
        "source": _text(item.get("source") or "").strip(),
        "input": _text(item.get("input") or "").strip(),
        "expected": _text(item.get("expected") or "").strip(),
        "actual": _text(item.get("actual") or "").strip(),
    }


def merge_verdicts(criteria, acceptance_items, facts=None, source_kind="",
                    e2e_data=None):
    """把模型写的结论并进验收标准清单。

    ``criteria`` 每条会被补上这些字段：

    - ``machineVerdict`` / ``machineReason`` —— 脚本算出来的机器判定；
    - ``candidates`` —— 关联到的用例（证据明细）；
    - ``status`` —— 最终结论（模型 / 人工写的）；
    - ``verdictSource`` —— 结论出处（``acceptance.json`` / ``delivery.json``）；
    - ``missingVerdict`` —— PRD 里有、但结论文件里没写；
    - ``downgradedReason`` —— 结论与事实矛盾被降级的原因。

    **三格（``input`` / ``expected`` / ``actual``）的优先级**：

    1. 人工 / 模型写的（``acceptance.json`` 或 ``delivery.json``）—— **优先**；
    2. ``review/evidence/e2e-data.json`` 里登记的接口 / E2E 处理记录 —— 兜底。

    ``dataFlowSource`` 记下这三条格最终**出自哪条通道**，报告 2.2 会标出来。

    **降级规则**（结论与事实矛盾时）：

    - 声称「通过」但关联候选没有全部通过 → 降级为「待人工确认」；
    - 声称「未通过」但没有失败证据、也没写原因 → 降级为「待人工确认」。

    **降级只对模型写的结论生效**（``source_kind == "acceptance.json"``）——
    人工补写（``delivery.json``）沿用既有语义：**补写通道优先，插件不替人改结论**，
    只清洗不存在的证据文件引用。
    """
    criteria = criteria or []
    items = {}
    for item in acceptance_items or []:
        normalized = _normalize_item(item)
        if normalized:
            items[normalized["id"]] = normalized
    fact_by_id = {}
    for row in (facts or {}).get("criteria") or []:
        fact_by_id[_text(row.get("id") or "")] = row
    enforce = (source_kind == "acceptance.json")
    # **PRD 登记过的编号** —— 一致性核对只针对这些条目。
    # **补写的条目不算**（标了 ``extraCriterion``）—— 它没有事实依据可比。
    prd_ids = set()
    for item in criteria:
        criterion_id = _text(item.get("id") or "").strip()
        if criterion_id and not item.get("extraCriterion"):
            prd_ids.add(criterion_id)

    result = []
    for item in criteria:
        criterion_id = _text(item.get("id") or "").strip()
        fact = fact_by_id.get(criterion_id) or {}
        candidates = list(fact.get("candidates") or [])
        passed = int(fact.get("passed") or 0)
        failed = int(fact.get("failed") or 0)
        verdict = _normalize_item(item) or {}
        written = items.get(criterion_id)
        if written:
            verdict = written
        status = verdict.get("status") or STATUS_PENDING
        evidence = verdict.get("evidence") or NOT_PROVIDED
        reason = verdict.get("reason") or ""
        downgraded = ""
        # **只对 PRD 登记过的条目做一致性核对** —— 补写的、PRD 里没有的编号
        # 没有事实依据可比，**不降级**（免得误伤）。
        # 判定依据是「PRD 里有没有这条」，**不是**「事实表里有没有这条」——
        # 没有测试产物时事实表是空的，但那条没证据的事实照样成立。
        judged = criterion_id in prd_ids
        if enforce and judged and status == STATUS_PASS \
                and not _all_candidates_passed(candidates):
            downgraded = ("结论写「通过」，但关联候选没有全部通过"
                          "（%d 个通过、%d 个失败、%d 个跳过/无法判定）—— "
                          "已降级为「待人工确认」"
                          % (passed, failed, len(candidates) - passed - failed))
            status = STATUS_PENDING
        elif enforce and judged and status == STATUS_FAIL and not failed and not reason:
            downgraded = ("结论写「未通过」，但既没有失败的测试用例也没写原因 —— "
                          "已降级为「待人工确认」")
            status = STATUS_PENDING
        merged = dict(item)
        # **三格兜底** —— 人工 / 模型写的优先，``e2e-data.json`` 兜底。
        auto = (e2e_data or {}).get(criterion_id) or {}
        data_flow_source = ""
        if written and (verdict.get("input") or verdict.get("expected")
                        or verdict.get("actual")):
            data_flow_source = source_kind or "acceptance.json"
        elif auto:
            data_flow_source = E2E_DATA_FILE
        merged.update({
            "status": status,
            "evidence": evidence,
            "reason": reason,
            "machineVerdict": fact.get("machineVerdict") or MACHINE_NONE,
            "machineReason": fact.get("machineReason") or "",
            "candidates": candidates,
            "candidateSummary": _candidate_summary(candidates),
            "input": verdict.get("input") or auto.get("input") or "",
            "expected": verdict.get("expected") or auto.get("expected") or "",
            "actual": verdict.get("actual") or auto.get("actual") or "",
            # **场景类型** —— 接口 / E2E 类必填三格，UI 类不强制。
            "kind": fact.get("kind") or criterion_kind(candidates),
            "dataFlowSource": data_flow_source,
            "dataFlowCase": auto.get("case") or "",
            "missingVerdict": not bool(written),
            "downgradedReason": downgraded,
            "verdictSource": source_kind if written else "",
        })
        result.append(merged)
    return result


def _candidate_summary(candidates):
    """候选证据摘要 —— 「用例名 · 结果 · 来源」。"""
    parts = []
    for row in candidates or []:
        name = _text(row.get("name") or "")
        status = _text(row.get("status") or "")
        source = _text(row.get("source") or "")
        label = {"passed": "通过", "failed": "失败", "skipped": "跳过"}.get(status, status)
        parts.append("%s · %s · %s" % (name, label, source) if source
                     else "%s · %s" % (name, label))
    return "；".join(parts)


# ── 追溯校验：需求 → 代码位置的路径必须真实存在 ──────────────────────────

def verify_traceability(rows, repo_root=""):
    """校验映射表里的代码路径 —— 不存在的剔除并记问题。

    返回 ``(checked_rows, problems)``：

    - ``checked_rows`` —— 原样返回，但每行多一个 ``valid`` 布尔字段
      （``False`` 表示代码路径在仓库里不存在，**不当追溯证据**）；
    - ``problems`` —— ``[{"requirement", "code", "message"}]``。
    """
    checked = []
    problems = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        code = _text(item.get("code") or item.get("path") or "").strip()
        requirement = _text(item.get("requirement") or item.get("id") or "").strip()
        if not code:
            item["valid"] = False
            problems.append({"requirement": requirement, "code": code,
                             "message": "映射条目没写代码位置"})
            checked.append(item)
            continue
        if not repo_root:
            # 没有仓库根就**不判定** —— 不能因为拿不到仓库就说路径不存在。
            item["valid"] = True
            checked.append(item)
            continue
        path = _strip_line_number(code)
        absolute = os.path.join(repo_root, path.replace("/", os.sep))
        if os.path.isfile(absolute):
            item["valid"] = True
        else:
            item["valid"] = False
            problems.append({"requirement": requirement, "code": code,
                             "message": "代码路径在仓库里不存在：%s" % path})
        checked.append(item)
    return checked, problems


def _strip_line_number(code):
    """``src/A.java:42`` → ``src/A.java``。"""
    text = _text(code).strip()
    if ":" in text:
        head, tail = text.rsplit(":", 1)
        if tail.isdigit() and head:
            return _normalize_path(head)
    return _normalize_path(text)


def covered_files(rows, changed_files):
    """映射表覆盖到的文件 —— 用来找「改了但没被任何需求覆盖」的文件。

    路径比较按**目录前缀**也算覆盖（映射到 ``src/main/java/A.java``
    也算覆盖了 ``src/main/java/A.java`` 这一个文件）。
    """
    covered = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        path = _strip_line_number(row.get("code") or row.get("path") or "")
        if path:
            covered.add(path)
    result = []
    for item in changed_files or []:
        path = _normalize_path(item.get("path") if isinstance(item, dict) else item)
        if not path:
            continue
        if _covered_by(path, covered):
            continue
        result.append(path)
    return result


def _covered_by(path, covered):
    for item in covered:
        if item == path:
            return True
        if path.startswith(item.rstrip("/") + "/"):
            return True
        if item.startswith(path.rstrip("/") + "/"):
            return True
    return False
