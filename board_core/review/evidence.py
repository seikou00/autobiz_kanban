# -*- coding: utf-8 -*-
"""**验证证据的收编器** —— 把宿主跑出来的证据产物收进报告。

**为什么需要它**：报告里的编译 / 单测 / E2E / 覆盖率这几格，
以前只有一个填写通道（``review/delivery.json``）—— 全靠人把结论抄进去。
没有抄，就永远是「未提供」。

**这里做的是"收编"，不是"执行"** —— 插件**不跑业务命令**
（构建与测试由宿主 agent 在目标仓库里跑），插件只做两件事：

1. 扫**约定的产物目录**（``FEATURE_DIR/review/evidence/``），把标准格式的
   证据文件解析成报告能用的结构；
2. 顺手看一眼**仓库里的标准覆盖率报告**（jacoco / istanbul），能解析就收
   —— **只读，绝不改仓库**。仓库里的旧 Surefire / JUnit 报告无法证明属于
   本轮，不再作为 ``unitTest`` 证据。

**优先级**：人工写的 ``review/delivery.json`` **高于**这里收编到的结果
（人在 ``delivery.json`` 里写了就以它为准）。合并逻辑在
``delivery.build_model`` 里，本模块只负责"收"。

**只写事实**：解析不出来就是解析不出来 —— 记进 ``review/evidence.json``
的失败原因，报告里仍然显示「未提供」，不拿半个结果充数。

只用标准库，**要求 Python 3.7+**。
"""

import hashlib
import io
import json
import os
import re
import time

try:
    from urllib.parse import quote
except ImportError:  # pragma: no cover - Python 3 标准库
    quote = None

try:
    import xml.etree.ElementTree as ElementTree
except Exception:  # pragma: no cover - 标准库一定有，兜底而已
    ElementTree = None

# **字符串类型** —— ``json.loads`` 出来的是 ``str``。
STRING_TYPES = (str,)

# 证据产物目录（约定落点）
EVIDENCE_DIR_NAME = "evidence"

# **约定文件名 → 证据类别**
EVIDENCE_FILES = {
    "compile.txt": "compile",
    "unit-test.junit.xml": "unitTest",
    "unit-test.xml": "unitTest",
    "unit-test.json": "unitTest",
    "e2e-results.json": "e2eTest",
    # **浏览器端到端** —— 宿主 agent 用内置浏览器跑的那一轮。
    # 不是所有项目都有 UI，所以**门禁不强制要求**（见 ``gate.required_classes``），
    # 但有就跑一份，收编进报告。
    "browser-test.json": "browserTest",
    "coverage-summary.json": "coverage",
    "coverage.xml": "coverage",
    "environment.md": "environment",
    "acceptance.json": "acceptance",
    "scenarios.json": "scenarios",
    "traceability.json": "traceability",
    "property-test.json": "propertyTest",
    "differential-test.json": "differentialTest",
    "independent-review.md": "independentReview",
    "independent-review.json": "independentReview",
    "quality-floor.json": "qualityFloor",
    "verification.json": "freshVerification",
    "test-effectiveness.json": "testEffectiveness",
    "runtime-check.json": "runtimeCheck",
    "auto-run.json": "autoRun",
    "integration.json": "integration",
    "performance-baseline.json": "performanceBaseline",
    "security-scan.json": "securityScan",
    "traceability-candidates.json": "traceability",
    "boundary-test-plan.json": "boundaryTestPlan",
    "copy-files.json": "copyFiles",
    "release-record.json": "releaseRecord",
    "observability-check.json": "observabilityCheck",
    "next-actions.json": "nextActions",
    # **真实变更行覆盖率** —— 与 git diff 求交集；优先于全量报告。
    "changed-line-coverage.json": "coverage",
    # **环境资源探测** —— 就绪状态以它为准（不是清单里的布尔）。
    # 不是门禁必需类：探测不到就按「未就绪」算，不当成缺证据。
    "env-probe.json": "envProbe",
    # **未执行的用例** —— 因环境资源没建好等原因没跑的用例，逐条带原因。
    # 也不是门禁必需类，但门禁会拿它认「正当未执行」（见 ``gate.py``）。
    "skipped-tests.json": "skippedTests",
}


def evidence_dir(feature_dir):
    """约定证据目录的路径。"""
    if not feature_dir:
        return ""
    return os.path.join(feature_dir, "review", EVIDENCE_DIR_NAME)


def _read_text(path):
    try:
        handle = io.open(path, "r", encoding="utf-8", errors="replace")
        try:
            return handle.read()
        finally:
            handle.close()
    except Exception:
        return ""


def json_error_detail(error, raw=u""):
    """JSONDecodeError → 带行列、附近字段与裸换行线索的说明。"""
    message = _to_text(getattr(error, "msg", "") or error)
    line = getattr(error, "lineno", None)
    column = getattr(error, "colno", None)
    position = getattr(error, "pos", -1)
    parts = [message]
    if line is not None and column is not None:
        parts.append(u"第 %s 行第 %s 列" % (line, column))
    if raw and line is not None and column is not None:
        lines = raw.split(u"\n")
        if 0 < line <= len(lines):
            current = lines[line - 1].rstrip(u"\r")
            prefix = current[:max(column - 1, 0)]
            fields = re.findall(r'"((?:[^"\\]|\\.)*)"\s*:\s*$',
                                raw[:max(position, 0)]) if position >= 0 else []
            if not fields:
                fields = re.findall(r'"((?:[^"\\]|\\.)*)"\s*:', prefix)
            field = fields[-1] if fields else u""
            if not field and 0 < column <= len(current) \
                    and current[column - 1] == u'"':
                match = re.match(r'"((?:[^"\\]|\\.)*)"\s*:',
                                 current[column - 1:])
                if match:
                    field = match.group(1)
            if field:
                parts.append(u"附近字段 %s" % json.dumps(field, ensure_ascii=False))
            parts.append(u"上下文：%s\n%s^" % (current, u" " * max(column - 1, 0)))
    if position is not None and position >= 0 and position < len(raw) \
            and raw[position] in (u"\r", u"\n") \
            and u"control character" in message.lower():
        parts.append(u"检测到字符串中有未转义的裸换行（请改写为 \\n）")
    return u"；".join(parts)


def read_json(path):
    """统一读取 JSON → ``missing / empty / invalid / ok`` 状态。

    返回值始终带 ``status`` 与 ``payload``；``invalid`` 另带可定位的
    ``reason``。合法 ``null`` 的 status 仍是 ``ok``，不会与读取失败混淆。
    """
    if not path or not os.path.exists(path):
        return {"status": "missing", "payload": None, "path": _to_text(path)}
    if not os.path.isfile(path):
        return {"status": "invalid", "payload": None, "path": _to_text(path),
                "reason": u"路径存在但不是普通文件"}
    try:
        with io.open(path, "r", encoding="utf-8-sig") as handle:
            raw = handle.read()
    except Exception as error:
        return {"status": "invalid", "payload": None, "path": _to_text(path),
                "reason": u"文件读取失败：%s" % error}
    if not raw.strip():
        return {"status": "empty", "payload": None, "path": _to_text(path),
                "reason": u"文件为空（没有 JSON 内容）"}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        return {"status": "invalid", "payload": None, "path": _to_text(path),
                "reason": json_error_detail(error, raw)}
    except Exception as error:
        return {"status": "invalid", "payload": None, "path": _to_text(path),
                "reason": u"JSON 解析失败：%s" % error}
    return {"status": "ok", "payload": payload, "path": _to_text(path)}


def _read_json(path):
    """兼容既有调用：只取 payload；需要区分状态时用 :func:`read_json`。"""
    return read_json(path).get("payload")


def _to_int(value, default=0):
    try:
        return int(value)
    except Exception:
        try:
            return int(float(value))
        except Exception:
            return default


def _to_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return str(value)


# ── 编译产物 ─────────────────────────────────────────────────────────────

_EXIT_CODE_RE = re.compile(r"^\s*exit_code\s*=\s*(-?\d+)\s*$", re.MULTILINE)


def parse_compile(text):
    """``compile.txt`` → 编译结论。

    约定：第一行是命令，最后一行是 ``exit_code=0``；多命令编译时
    末行是全部命令的聚合退出码。**没有退出码就说明没跑完** —— 不猜。
    """
    if not text or not text.strip():
        return None
    matches = _EXIT_CODE_RE.findall(text)
    if not matches:
        return None
    code = _to_int(matches[-1], 1)
    command = ""
    for line in text.split("\n"):
        if line.strip():
            command = line.strip()
            break
    return {
        "status": "通过" if code == 0 else "失败（退出码 %d）" % code,
        "evidence": "compile.txt",
        "command": command,
    }


# ── 测试报告 ─────────────────────────────────────────────────────────────


def parse_junit(text):
    """JUnit XML → ``{"passed", "failed", "skipped", "total"}``。

    认两种形状：根是 ``<testsuites>``（子 ``<testsuite>``）或根就是 ``<testsuite>``。
    解析不了返回 ``None`` —— **不拿半个结果充数**。
    """
    if not text or ElementTree is None:
        return None
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if not isinstance(text, bytes)
                                      else text)
    except Exception:
        return None
    suites = []
    tag = (root.tag or "").split("}")[-1]
    if tag == "testsuite":
        suites = [root]
    elif tag == "testsuites":
        suites = [item for item in root if (item.tag or "").split("}")[-1] == "testsuite"]
    else:
        return None
    total = failed = errors = skipped = 0
    for suite in suites:
        total += _to_int(suite.get("tests"))
        failed += _to_int(suite.get("failures"))
        errors += _to_int(suite.get("errors"))
        skipped += _to_int(suite.get("skipped"))
    if total <= 0:
        return None
    failed += errors
    passed = max(total - failed - skipped, 0)
    return {"total": total, "passed": passed, "failed": failed, "skipped": skipped}


def parse_junit_cases(text):
    """JUnit XML → 逐用例记录，保留失败堆栈与跳过原因。"""
    if not text or ElementTree is None:
        return []
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if not isinstance(text, bytes)
                                      else text)
    except Exception:
        return []
    rows = []
    for node in root.iter():
        if (node.tag or "").split("}")[-1] != "testcase":
            continue
        name = _to_text(node.get("name") or "").strip()
        classname = _to_text(node.get("classname") or "").strip()
        if not name and not classname:
            continue
        status = "passed"
        message = ""
        detail = ""
        for child in node:
            tag = (child.tag or "").split("}")[-1]
            if tag not in ("failure", "error", "skipped"):
                continue
            status = "skipped" if tag == "skipped" else "failed"
            message = _to_text(child.get("message") or "").strip()
            detail = _to_text(child.text or "").strip()
            break
        rows.append({
            "name": name or classname or "未命名用例",
            "classname": classname,
            "status": status,
            "message": message,
            "detail": detail,
            "durationSeconds": node.get("time") or "",
            "source": "JUnit",
        })
    return rows


def parse_counts_json(payload):
    """``{"total", "passed", "failed", "skipped", "blocked"}`` → 计数。

    **只认能算清的那几个字段** —— 算不清就返回 ``None``。
    """
    if not isinstance(payload, dict):
        return None
    total = payload.get("total")
    failed = payload.get("failed")
    skipped = payload.get("skipped")
    passed = payload.get("passed")
    if total is None and passed is None:
        return None
    total = _to_int(total, 0)
    failed = _to_int(failed, 0)
    skipped = _to_int(skipped, 0)
    blocked = _to_int(payload.get("blocked"), 0)
    if passed is None:
        passed = max(total - failed - skipped - blocked, 0)
    else:
        passed = _to_int(passed, 0)
        if not total:
            total = passed + failed + skipped + blocked
    if total <= 0:
        return None
    return {"total": total, "passed": passed, "failed": failed,
            "skipped": skipped, "blocked": blocked}


def parse_unit_test_json(payload, name="unit-test.json"):
    """本轮单测执行记录 → 有效证据片段。

    ``outcome=incomplete``、``silentSkips`` 非空或计数不可核对时，即使目录里
    还躺着旧 XML，也不能拿旧计数继续充当本轮结果。``failed`` 是有效的失败
    证据（门禁可据此拦截），但不等于通过。
    """
    if not isinstance(payload, dict):
        raise ValueError(u"unit-test.json 不是对象")
    silent = payload.get("silentSkips")
    if silent is not None and not isinstance(silent, list):
        raise ValueError(u"unit-test.json 的 silentSkips 必须是列表")
    if silent:
        raise ValueError(u"unit-test.json 存在 silentSkips，本轮单测结论不完整")
    # **这轮是不是跑完了所有单测节点** —— 只跑了一部分不能当成通过。
    expected = payload.get("expectedNodes")
    if isinstance(expected, list) and expected:
        covered = payload.get("coveredNodes")
        covered = covered if isinstance(covered, list) else []
        missing = [str(item) for item in expected if item not in covered]
        if missing:
            raise ValueError(
                u"unit-test.json 只覆盖了 %d/%d 个单测节点，缺：%s；"
                u"本轮没跑完，不能当成通过"
                % (len(expected) - len(missing), len(expected),
                   u"、".join(missing)))
    if payload.get("countsVerifiable") is False:
        raise ValueError(u"unit-test.json 标记 countsVerifiable=false，计数不可核对")
    if payload.get("emptyTestRun") is True:
        raise ValueError(u"unit-test.json 标记 emptyTestRun=true，本轮没有有效用例")
    outcome = _to_text(payload.get("outcome") or "").strip().lower()
    if outcome == "incomplete":
        raise ValueError(u"unit-test.json 标记 outcome=incomplete，本轮单测没跑完")
    if outcome and outcome not in ("pass", "passed", "fail", "failed"):
        raise ValueError(u"unit-test.json 的 outcome=%s 不是有效执行结论" % outcome)
    counts = parse_counts_json(payload)
    if not counts:
        raise ValueError(u"unit-test.json 没有可核对的单测计数")
    if outcome in ("pass", "passed") and counts.get("failed"):
        raise ValueError(u"unit-test.json 声明 outcome=pass，但计数里存在失败用例")
    section = {"status": counts_to_status(counts), "evidence": name,
               "outcome": outcome or "unknown", "valid": True,
               "silentSkips": []}
    section.update(counts)
    return section


def unit_test_section_valid(section):
    """收编后的单测片段是否可作为有效（未必通过）证据。"""
    return isinstance(section, dict) and section.get("valid") is True \
        and bool(section.get("status"))


def counts_to_status(counts):
    """计数 → 「N 通过 / M 失败 / K 跳过」。"""
    if not counts:
        return None
    status = "%d 通过 / %d 失败 / %d 跳过" % (
        counts.get("passed") or 0, counts.get("failed") or 0, counts.get("skipped") or 0)
    if counts.get("blocked"):
        status += " / %d 无法判定" % counts["blocked"]
    return status


# ── 覆盖率 ───────────────────────────────────────────────────────────────


def parse_coverage_summary(payload):
    """``coverage-summary.json`` → 覆盖率结论。

    认两种形状：``{"lines": {"total": 100, "covered": 87}}``
    与 ``{"total": 100, "covered": 87}``。
    """
    if not isinstance(payload, dict):
        return None
    lines = payload.get("lines")
    if isinstance(lines, dict):
        total = _to_int(lines.get("total"))
        covered = _to_int(lines.get("covered"))
    else:
        total = _to_int(payload.get("total"))
        covered = _to_int(payload.get("covered"))
    if total <= 0:
        return None
    percent = int(round(100.0 * covered / total))
    changed_only = bool(payload.get("changedOnly") or payload.get("scope") == "changed")
    label = "变更行覆盖率" if changed_only else "行覆盖率（范围未声明）"
    return {"status": "%s %d%%" % (label, percent),
            "evidence": "coverage-summary.json",
            "scope": "changed" if changed_only else "unknown",
            "percent": percent, "covered": covered, "total": total}


def parse_jacoco(text):
    """JaCoCo ``coverage.xml`` → 全量行覆盖率结论。

    普通 JaCoCo 报告的 LINE 计数覆盖整个报告范围，**不是变更行覆盖率**。
    真正的变更行覆盖率由 ``changed-line-coverage.json`` 提供。
    """
    if not text or ElementTree is None:
        return None
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if not isinstance(text, bytes)
                                      else text)
    except Exception:
        return None
    counters = {}
    for counter in root.iter():
        if (counter.tag or "").split("}")[-1] != "counter":
            continue
        counters[_to_text(counter.get("type"))] = {
            "covered": _to_int(counter.get("covered")),
            "missed": _to_int(counter.get("missed")),
        }
    line = counters.get("LINE")
    if not line:
        return None
    total = line["covered"] + line["missed"]
    if total <= 0:
        return None
    percent = int(round(100.0 * line["covered"] / total))
    return {"status": "全量行覆盖率 %d%%" % percent,
            "evidence": "coverage.xml", "scope": "project",
            "percent": percent, "covered": line["covered"], "total": total}


def parse_independent_review(payload):
    """独立审查 JSON → 结论与发现。"""
    if not isinstance(payload, dict):
        return None
    verdict = _to_text(payload.get("verdict")).strip().lower()
    findings = payload.get("findings")
    findings = findings if isinstance(findings, list) else []
    cannot = payload.get("cannotVerify")
    cannot = cannot if isinstance(cannot, list) else []
    blocking = []
    for item in findings:
        if not isinstance(item, dict) or item.get("resolved") is True:
            continue
        severity = _to_text(item.get("severity")).strip().lower()
        if severity in ("critical", "high", "严重", "高"):
            blocking.append(item)
    if verdict in ("pass", "approved", "通过") and blocking:
        status = "需修复（%d 项高优先级发现未解决）" % len(blocking)
        normalized = "needs_fixes"
    elif verdict in ("pass", "approved", "通过"):
        status = "通过"
        normalized = "pass"
    elif verdict in ("blocked", "阻断"):
        status = "阻断（%d 项发现）" % len(findings)
        normalized = "blocked"
    elif verdict in ("needs_fixes", "fail", "未通过"):
        status = "需修复（%d 项发现）" % len(findings)
        normalized = "needs_fixes"
    else:
        return None
    return {"status": status, "verdict": normalized, "findings": findings,
            "cannotVerify": cannot, "reviewer": _to_text(payload.get("reviewer")),
            "reviewedAt": _to_text(payload.get("reviewedAt")),
            "base": _to_text(payload.get("base")), "head": _to_text(payload.get("head")),
            "codeFingerprint": _to_text(payload.get("codeFingerprint")),
            "evidence": "independent-review.json"}


def _outcome_section(payload, name):
    if not isinstance(payload, dict):
        return None
    outcome = _to_text(payload.get("outcome")).strip().lower()
    if outcome not in ("pass", "fail", "incomplete", "pending", "planned", "partial", "blocked"):
        return None
    summary = _to_text(payload.get("summary")).strip()
    if not summary:
        summary = {"pass": "通过", "fail": "未通过",
                   "incomplete": "证据不完整或已过期", "pending": "待执行",
                   "planned": "已生成计划（未执行）", "partial": "部分采集",
                   "blocked": "被环境/认证/路由阻塞"}[outcome]
    result = {"status": summary, "outcome": outcome, "evidence": name}
    for key in ("findings", "commands", "checks", "cases", "reason", "stage",
                "codeRef", "codeFingerprint", "base", "head", "mode", "probeId",
                "requiresUserFeedback", "userFeedback", "blockedBy",
                "classification", "interface", "error",
                "impactScope", "blockedCount", "affectedCases", "changeRelation"):
        if key in payload:
            result[key] = payload[key]
    return result


def parse_quality_floor(payload):
    return _outcome_section(payload, "quality-floor.json")


def parse_fresh_verification(payload):
    return _outcome_section(payload, "verification.json")


def parse_test_effectiveness(payload):
    section = _outcome_section(payload, "test-effectiveness.json")
    if section:
        section["required"] = bool(payload.get("required"))
        cases = payload.get("cases")
        cases = cases if isinstance(cases, list) else []
        valid = bool(cases)
        for case in cases:
            if not isinstance(case, dict):
                valid = False
                continue
            if not all(_to_text(case.get(key)).strip()
                       for key in ("name", "file", "mutation", "testCommand")):
                valid = False
            if case.get("redObserved") is not True or case.get("restored") is not True \
                    or case.get("greenObserved") is not True or case.get("greenExitCode") != 0:
                valid = False
        if payload.get("required") is True and (not valid or payload.get("outcome") != "pass"):
            section["outcome"] = "fail"
            section["status"] = "未通过（RED/恢复/GREEN 证据不完整）"
    return section


def parse_runtime_check(payload):
    section = _outcome_section(payload, "runtime-check.json")
    if section:
        section["required"] = bool(payload.get("required"))
        checks = payload.get("checks")
        checks = checks if isinstance(checks, list) else []
        valid = bool(checks)
        for item in checks:
            if not isinstance(item, dict):
                valid = False
                continue
            status = _to_text(item.get("status")).strip().lower()
            if status not in ("pass", "fail", "not_applicable") \
                    or not _to_text(item.get("kind")).strip():
                valid = False
            if status == "not_applicable" and not _to_text(item.get("reason")).strip():
                valid = False
            if status == "fail":
                valid = False
        if payload.get("required") is True and (not valid or payload.get("outcome") != "pass"):
            section["outcome"] = "fail"
            section["status"] = "未通过（运行时检查缺失或失败）"
    return section


def parse_auto_run(payload):
    return _outcome_section(payload, "auto-run.json")


def parse_integration(payload):
    section = _outcome_section(payload, "integration.json")
    if section:
        section["cases"] = payload.get("cases") if isinstance(payload.get("cases"), list) else []
        if "status" in payload:
            section["httpStatus"] = payload.get("status")
    return section


def parse_performance_baseline(payload):
    section = _outcome_section(payload, "performance-baseline.json")
    if section:
        section["cases"] = payload.get("cases") if isinstance(payload.get("cases"), list) else []
        section["boundary"] = _to_text(payload.get("boundary"))
    return section


def parse_security_scan(payload):
    section = _outcome_section(payload, "security-scan.json")
    if section:
        section["checks"] = payload.get("checks") if isinstance(payload.get("checks"), list) else []
    return section


def parse_boundary_plan(payload):
    section = _outcome_section(payload, "boundary-test-plan.json")
    if section:
        section["cases"] = payload.get("cases") if isinstance(payload.get("cases"), list) else []
    return section


def parse_copy_files(payload):
    if not isinstance(payload, dict):
        return None
    items = payload.get("items")
    items = items if isinstance(items, list) else []
    return {"status": _to_text(payload.get("summary")) or "%d 个复制候选" % len(items),
            "evidence": "copy-files.json", "items": items}


def parse_release_record(payload):
    section = _outcome_section(payload, "release-record.json")
    if section:
        for key in ("branch", "head", "shortHead", "commitTime", "commitMessage",
                    "tags", "freezeStatus", "ciStatus"):
            if key in payload:
                section[key] = payload[key]
    return section


def parse_observability(payload):
    section = _outcome_section(payload, "observability-check.json")
    if section:
        section["findings"] = payload.get("findings") if isinstance(payload.get("findings"), list) else []
    return section


def parse_next_actions(payload):
    if not isinstance(payload, dict):
        return None
    actions = payload.get("actions")
    actions = actions if isinstance(actions, list) else []
    return {"status": _to_text(payload.get("summary")) or "%d 条后续动作" % len(actions),
            "evidence": "next-actions.json", "actions": actions}



# ── 仓库里的标准报告（只读） ─────────────────────────────────────────────


def _repo_candidates(repo_root, relative):
    if not repo_root:
        return []
    return [os.path.join(repo_root, relative.replace("/", os.sep))]


def collect_from_repo(repo_root, failures=None):
    """扫仓库里的标准覆盖率报告（**只读**）。

    认这几处（都是各技术栈的默认落点）：

    - ``target/site/jacoco/jacoco.xml``（JaCoCo）
    - ``coverage/coverage-summary.json``（istanbul）

    **不再收编仓库里的 Surefire / JUnit 作为单测证据**：没有本轮执行记录，
    旧报告无法与当前代码和本轮命令绑定。单测只接受 ``review/evidence/`` 下
    由 ``unit-test.json`` 证明属于本轮的产物。

    ``failures`` 是可选的失败清单 —— 仓库里的覆盖率报告**存在却解析不出来**
    也要留痕（否则报告上只写「未提供」，人无从判断是缺文件还是文件坏了）。
    """
    result = {}
    if not repo_root or not os.path.isdir(repo_root):
        return result

    # 覆盖率报告仍可按仓库默认路径只读收编。
    coverage_tried = []
    for relative in ("coverage/coverage-summary.json", "coverage-summary.json"):
        for path in _repo_candidates(repo_root, relative):
            if not os.path.isfile(path):
                continue
            coverage_tried.append(relative)
            json_result = read_json(path)
            parsed = parse_coverage_summary(json_result.get("payload"))
            if parsed:
                parsed["evidence"] = relative
                parsed["source"] = "repo"
                result["coverage"] = parsed
                break
            if json_result.get("status") in ("empty", "invalid") and failures is not None:
                failures.append(u"解析 %s 失败：%s"
                                % (relative, json_result.get("reason") or u"JSON 读取失败"))
        if "coverage" in result:
            break
    if "coverage" not in result:
        for path in _repo_candidates(repo_root, "target/site/jacoco/jacoco.xml"):
            if not os.path.isfile(path):
                continue
            coverage_tried.append("target/site/jacoco/jacoco.xml")
            parsed = parse_jacoco(_read_text(path))
            if parsed:
                parsed["evidence"] = "target/site/jacoco/jacoco.xml"
                parsed["source"] = "repo"
                result["coverage"] = parsed
                break
    if "coverage" not in result and coverage_tried and failures is not None:
        failures.append(u"仓库里的覆盖率报告没解析出结果：%s"
                        % u"、".join(coverage_tried))
    return result


# ── 约定目录的收编 ───────────────────────────────────────────────────────


def parse_list_payload(payload):
    """列表类产物 → 列表（公开口）。

    **两种形状都收**：直接是数组，或者包一层
    ``{"items": [...] }`` / ``{"acceptance": [...]}``。
    都不是列表就返回 ``None``（**收不到就当没有**，不猜）。
    """
    return _list_payload(payload)


def _list_payload(payload):
    """列表类产物 → 列表。

    **两种形状都收**：直接是数组，或者包一层
    ``{"items": [...] }`` / ``{"acceptance": [...]}``。
    都不是列表就返回 ``None``（**收不到就当没有**，不猜）。
    """
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "acceptance", "scenarios", "traceability",
                    "criteria", "cases"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return None


def _required_json(path):
    """收编已存在的 JSON 证据；空或坏文件必须把原因交给 failures trace。"""
    result = read_json(path)
    if result.get("status") != "ok":
        raise ValueError(result.get("reason") or u"JSON 读取失败")
    return result.get("payload")


def _current_unit_test_record(feature_dir):
    """读取本轮 ``unit-test.json``；缺失或无效时返回可定位原因。"""
    if not feature_dir:
        return None, u"缺少 feature 目录"
    path = os.path.join(evidence_dir(feature_dir), "unit-test.json")
    result = read_json(path)
    if result.get("status") != "ok":
        return None, result.get("reason") or u"缺少本轮 unit-test.json 执行记录"
    try:
        parse_unit_test_json(result.get("payload"))
    except ValueError as error:
        return None, _to_text(error)
    return result.get("payload"), ""


def _parse_one(key, name, path):
    """解析一个约定产物文件 → 覆盖片段（解析不了返回 ``None``）。"""
    text = _read_text(path)
    if key == "compile":
        return parse_compile(text)
    if key == "unitTest":
        if name.endswith(".json"):
            return parse_unit_test_json(_required_json(path), name)
        feature_dir = os.path.dirname(os.path.dirname(os.path.dirname(path)))
        _record, reason = _current_unit_test_record(feature_dir)
        if reason:
            raise ValueError(u"旧 XML 标记 stale，不计入本轮单测：%s；请清理旧 XML 或重跑测试生成 unit-test.json"
                             % reason)
        counts = parse_junit(text)
        status = counts_to_status(counts)
        return status and {"status": status, "evidence": name, "valid": True,
                           "outcome": _record.get("outcome") or "unknown"}
    if key == "e2eTest":
        status = counts_to_status(parse_counts_json(_required_json(path)))
        return status and {"status": status, "evidence": name}
    if key == "browserTest":
        return _browser_section(_required_json(path), name)
    if key == "coverage":
        if name == "changed-line-coverage.json":
            payload = _required_json(path)
            parsed = parse_coverage_summary(payload)
            if parsed:
                parsed["scope"] = "changed"
                parsed["method"] = _to_text(payload.get("method"))
                parsed["files"] = payload.get("files") if isinstance(payload.get("files"), list) else []
                parsed["evidence"] = name
            return parsed
        if name.endswith(".xml"):
            return parse_jacoco(text)
        return parse_coverage_summary(_required_json(path))
    if key == "environment":
        return {"text": text.strip(), "evidence": name} if text.strip() else None
    if key in ("acceptance", "scenarios", "traceability"):
        return _list_payload(_required_json(path))
    if key == "propertyTest":
        return _property_section(_required_json(path), name)
    if key == "differentialTest":
        return _differential_section(_required_json(path), name)
    if key == "independentReview":
        if name.endswith(".json"):
            return parse_independent_review(_required_json(path))
        return {"status": "已提供", "evidence": name,
                "text": text.strip()} if text.strip() else None
    if key == "qualityFloor":
        return parse_quality_floor(_required_json(path))
    if key == "freshVerification":
        return parse_fresh_verification(_required_json(path))
    if key == "testEffectiveness":
        return parse_test_effectiveness(_required_json(path))
    if key == "runtimeCheck":
        return parse_runtime_check(_required_json(path))
    if key == "autoRun":
        return parse_auto_run(_required_json(path))
    if key == "integration":
        return parse_integration(_required_json(path))
    if key == "performanceBaseline":
        return parse_performance_baseline(_required_json(path))
    if key == "securityScan":
        return parse_security_scan(_required_json(path))
    if key == "boundaryTestPlan":
        return parse_boundary_plan(_required_json(path))
    if key == "copyFiles":
        return parse_copy_files(_required_json(path))
    if key == "releaseRecord":
        return parse_release_record(_required_json(path))
    if key == "observabilityCheck":
        return parse_observability(_required_json(path))
    if key == "nextActions":
        return parse_next_actions(_required_json(path))
    if key == "envProbe":
        section = parse_env_probe(_required_json(path))
        if not section.get("resources"):
            return None
        section["evidence"] = name
        return section
    if key == "skippedTests":
        section = parse_skipped_tests(_required_json(path))
        if not section.get("cases") and not section.get("blockedClasses"):
            return None
        section["evidence"] = name
        section["status"] = "%d 条未执行" % len(section.get("cases") or [])
        return section
    return None


def compile_from_service_log(feature_dir):
    """服务启动日志里的编译痕迹 → 编译证据（认不出返回 ``None``）。

    **为什么要这条** —— 后端常常是用 ``start_service.py``
    （``mvn spring-boot:run``）起的：Maven 在拉起应用**之前**已经完成
    ``compile`` 与 ``testCompile``，但那段输出写在**服务日志**里，
    不会被解析成 ``compile.txt``。于是编译证据「没有」，
    只能手工补一份（实测踩过）。

    这里**如实记录来源** —— 写清「编译发生在服务启动过程中」，
    不伪装成一次独立跑过的编译命令。
    """
    directory = evidence_dir(feature_dir)
    if not directory:
        return None
    logs_dir = os.path.join(os.path.dirname(directory), "logs")
    if not os.path.isdir(logs_dir):
        return None
    try:
        names = sorted(os.listdir(logs_dir))
    except OSError:
        return None
    for name in names:
        if not name.endswith(".log"):
            continue
        path = os.path.join(logs_dir, name)
        try:
            with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read(4 * 1024 * 1024)
        except (IOError, OSError):
            continue
        if "maven-compiler-plugin" not in text and "Compiling " not in text:
            continue
        compiled = [line.strip() for line in text.split("\n")
                    if "Compiling " in line][:6]
        if not compiled:
            continue
        failed = ("BUILD FAILURE" in text or "COMPILATION ERROR" in text
                  or "COMPILATION FAILED" in text)
        relative = os.path.join("review", "logs", name).replace("\\", "/")
        return {
            "status": "失败" if failed else "通过",
            "evidence": relative,
            "command": u"（编译发生在服务启动过程中 —— 日志 %s）" % relative,
            "source": "service-log",
            "note": u"编译证据来自服务启动日志，不是一次独立执行的编译命令；"
                    u"关键片段：%s" % u"；".join(compiled[:3]),
        }
    return None


def collect_from_evidence_dir(feature_dir, failures=None):
    """扫约定目录 ``FEATURE_DIR/review/evidence/``。

    ``failures`` 是可选的失败清单 —— **文件存在但解析不出来**要留痕，
    不能跟「压根没这个文件」混成一样：报告里两者都写「未提供」，
    但人得能分清是缺文件还是文件坏了。
    """
    result = {}
    directory = evidence_dir(feature_dir)
    if not directory or not os.path.isdir(directory):
        return result
    unit_json_path = os.path.join(directory, "unit-test.json")
    stale_xml_reported = False
    for name in sorted(os.listdir(directory)):
        key = EVIDENCE_FILES.get(name)
        if not key:
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        # 真实变更行覆盖率优先于全量报告；结构化独立审查优先于 md。
        # 文件名排序保证这两份权威产物先被读到。
        if key in ("coverage", "independentReview") and key in result:
            continue
        if key == "unitTest" and not name.endswith(".json"):
            # JSON 是本轮执行记录，优先于同目录 XML；没有 JSON 时 XML 一律 stale。
            if os.path.isfile(unit_json_path) or stale_xml_reported:
                continue
            stale_xml_reported = True
        try:
            parsed = _parse_one(key, name, path)
        except Exception as error:
            if failures is not None:
                failures.append(u"解析 %s 失败：%s" % (name, error))
            continue
        # **「没收到」与「收到空结果」要分开** ——
        # 以前用 `if parsed:` 真值判断，空列表（``{"items": []}``，
        # 例如「0 条追溯候选」）被判成「没解析出来」，门禁直接报
        # 「解析 traceability-candidates.json 没出结果」——
        # 那不是解析失败，那是**合法的空结果**。
        # 现在：空列表照收（收到，就是没有）；空字典与 None 仍算没收到。
        if parsed is not None and not (isinstance(parsed, dict) and not parsed):
            result[key] = parsed
        elif failures is not None:
            failures.append(u"解析 %s 没出结果（文件在，但内容对不上约定格式）" % name)
    if "unitTest" not in result and os.path.isfile(unit_json_path) \
            and any(name.lower().endswith(".xml") and
                    EVIDENCE_FILES.get(name) == "unitTest"
                    for name in os.listdir(directory)) and failures is not None:
        failures.append(u"约定目录的单测 XML 标记 stale：本轮 unit-test.json 未提供有效执行计数，旧 XML 不计入证据；请清理或重跑")
    if "compile" not in result:
        # **没有 compile.txt 就看服务启动日志** ——
        # Maven 在拉起应用前已经编译过了，只是那段输出不在 compile.txt 里。
        try:
            from_log = compile_from_service_log(feature_dir)
        except Exception:
            from_log = None
        if from_log:
            result["compile"] = from_log
    return result


def _property_section(payload, name):
    """属性测试产物 → 结论。

    ``{"property": "...", "cases": 1000, "violations": 0}``
    """
    if not isinstance(payload, dict):
        return None
    cases = _to_int(payload.get("cases"))
    violations = _to_int(payload.get("violations"))
    if not cases:
        return None
    status = "%d 个用例，%d 处违反" % (cases, violations)
    if violations:
        status = "未通过 —— " + status
    else:
        status = "通过 —— " + status
    prop = _to_text(payload.get("property"))
    return {"status": status, "evidence": name,
            "property": prop, "cases": cases, "violations": violations}


def _differential_section(payload, name):
    """差分测试产物 → 结论。

    旧形状 ``{"cases": 200, "diffs": [...]}`` 的文案保持不变；
    版本回归测试的新形状额外带 ``comparisons`` / ``timing`` / ``outcome`` /
    ``reason``，一并回填给报告 12.2 渲染逐接口对比表。
    """
    if not isinstance(payload, dict):
        return None
    cases = _to_int(payload.get("cases"))
    diffs = payload.get("diffs")
    if isinstance(diffs, list):
        count = len(diffs)
    elif isinstance(diffs, dict):
        # **字典形状的 diffs** —— key 是差异名、value 是明细。
        # 旧写法（``{"isInTopTier": {...}}``）不该被算成「0 处不一致」。
        count = len(diffs)
    else:
        count = _to_int(diffs)
    outcome = _to_text(payload.get("outcome")).strip()
    reason = _to_text(payload.get("reason")).strip()
    # **写了 outcome（含「未完成」）也算证据** —— 没跑完要如实出现在报告里，
    # 不能因为 cases=0 就被当成「压根没做过」。
    if not cases and not count and not outcome:
        return None
    status = "%d 个用例，%d 处与旧实现不一致" % (cases, count)
    status = ("未通过 —— " if count else "通过 —— ") + status

    comparisons = payload.get("comparisons")
    if not isinstance(comparisons, list):
        comparisons = []
    timing = payload.get("timing")
    if not isinstance(timing, dict):
        timing = {}
    baseline = payload.get("baseline")
    baseline = baseline if isinstance(baseline, dict) else {}
    current = payload.get("current")
    current = current if isinstance(current, dict) else {}
    # **没跑完就别写「通过 / 未通过」** —— 原因必须直接出现在状态里。
    if outcome and outcome != "完成":
        brief = reason if len(reason) <= 80 else reason[:80] + "…"
        status = u"未完成 —— " + (brief or u"原因未写（产物 outcome 不是完成）")
    return {"status": status, "evidence": name, "cases": cases, "diffs": count,
            "comparisons": comparisons, "timing": timing,
            "baseline": baseline, "current": current,
            "outcome": outcome, "reason": reason}


def _join_actions(value):
    """用例清单里的 ``actions``（数组或文本）→ 一行步骤文字。"""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        parts = [_to_text(item).strip() for item in value]
        return "；".join([part for part in parts if part])
    return _to_text(value).strip()


def browser_scenarios(feature_dir):
    """浏览器端到端产物 → **业务场景行**（报告第 3 章要用的形状）。

    第 3 章「业务场景验证」讲的是**业务场景**：走哪个页面、点哪些按钮、
    预期什么、实际怎样、有没有截图。**端到端跑出来的用例正好就是这些** ——
    所以它不该只是 0.6 小节里的一张清单，而该是第 3 章的**场景来源**。

    两份产物合起来才够：

    - ``review/evidence/browser-test.json`` —— 实际跑了什么、结果、**截图**；
    - ``review/browser-cases.json``（用例清单）—— 点了什么、**预期**什么、
      菜单在哪、依赖哪份数据。

    **清单里有、实际没跑的用例也要列出来**（状态「未执行」+ 原因）——
    它们是第 3.5「未做场景与原因」的内容，不能因为没跑就从报告里消失。

    返回 ``[{"id", "name", "steps", "expected", "actual", "evidence",
    "status", "reason", "page", "menu", "data", "criteria"}]``；
    没有产物返回空列表。

    **``reason`` 从三处来源合并**（清单 → 产物 → skipped-tests），
    **``actual`` 不再用状态兜底** —— 状态词不是实际结果。
    """
    if not feature_dir:
        return []
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                       "browser-test.json"))
    if not isinstance(payload, dict):
        return []
    raw_cases = payload.get("cases")
    raw_cases = raw_cases if isinstance(raw_cases, list) else []

    plan = _read_json(os.path.join(feature_dir, "review", "browser-cases.json"))
    plan_items = plan.get("cases") if isinstance(plan, dict) else []
    plan_items = plan_items if isinstance(plan_items, list) else []
    plan_by_name = {}
    for item in plan_items:
        if not isinstance(item, dict):
            continue
        name = _to_text(item.get("name") or item.get("title") or "").strip()
        if name:
            plan_by_name[name] = item

    skipped_reasons = _skipped_reasons(feature_dir)

    rows = []
    seen = set()
    for item in raw_cases:
        case = _browser_case(item)
        if not case:
            continue
        name = case.get("name") or ""
        seen.add(name)
        planned = plan_by_name.get(name) or {}
        rows.append({
            "id": _to_text(planned.get("id") or "").strip(),
            "name": name,
            "steps": _join_actions(planned.get("actions")),
            "expected": _to_text(planned.get("expected") or "").strip(),
            # **实际结果不再用状态兜底** —— 状态词（"未执行"）不是实际结果，
            # 拿它冒充会把「没验过」说成「验过」。状态只留在 ``status`` 里。
            "actual": _to_text(case.get("actual") or planned.get("actual") or "").strip(),
            "evidence": _to_text(case.get("shot") or "").strip(),
            "status": _to_text(case.get("status") or "").strip(),
            "reason": _reason_of(planned, case, skipped_reasons, name),
            "page": _to_text(case.get("page") or planned.get("page") or "").strip(),
            "menu": _to_text(planned.get("menu") or "").strip(),
            "data": _to_text(planned.get("data") or "").strip(),
            "criteria": _criteria_of(planned),
        })

    # 清单里有、实际没跑的 —— 未执行场景（进第 3.5）
    for name, planned in plan_by_name.items():
        if name in seen:
            continue
        status = _to_text(planned.get("status") or "").strip()
        if status and status != "未执行":
            # 清单里标了「通过」但产物里没有 —— 那不是"未执行"，
            # 是产物与清单对不上；这种情况由前置检查点名，不进场景表。
            continue
        rows.append({
            "id": _to_text(planned.get("id") or "").strip(),
            "name": name,
            "steps": _join_actions(planned.get("actions")),
            "expected": _to_text(planned.get("expected") or "").strip(),
            "actual": "",
            "evidence": "",
            "status": "未执行",
            "reason": _reason_of(planned, {}, skipped_reasons, name),
            "page": _to_text(planned.get("page") or "").strip(),
            "menu": _to_text(planned.get("menu") or "").strip(),
            "data": _to_text(planned.get("data") or "").strip(),
            "criteria": _criteria_of(planned),
        })
    return rows


def _skipped_reasons(feature_dir):
    """``review/evidence/skipped-tests.json`` → ``{用例名: 未执行原因}``。

    **未执行用例的原因常写在这里**（那份产物的口径就是「哪条没跑、为什么」）
    —— 场景行只从用例清单取原因，会把这条原因漏掉，3.5 就只剩一个状态词。
    """
    payload = _read_json(os.path.join(feature_dir, "review", "evidence",
                                       "skipped-tests.json"))
    cases = payload.get("cases") if isinstance(payload, dict) else []
    cases = cases if isinstance(cases, list) else []
    reasons = {}
    for item in cases:
        if not isinstance(item, dict):
            continue
        name = _to_text(item.get("name") or "").strip()
        reason = _to_text(item.get("reason") or "").strip()
        if name and reason and name not in reasons:
            reasons[name] = reason
    return reasons


def _reason_of(planned, case, skipped_reasons, name):
    """一条用例的「未执行原因」—— **三处来源按优先级合并**。

    1. ``review/browser-cases.json`` 的 ``reason``（清单是执行依据，权威）；
    2. ``review/evidence/browser-test.json`` 用例自带的 ``reason``；
    3. ``review/evidence/skipped-tests.json`` 里按用例名匹配到的 ``reason``。

    **都取第一个非空** —— 不拼接，免得同一件事在报告里出现两遍。
    """
    for source in (planned, case):
        reason = _to_text((source or {}).get("reason") or "").strip()
        if reason:
            return reason
    return _to_text((skipped_reasons or {}).get(name or "") or "").strip()


def _criteria_of(planned):
    """用例对应的验收标准 id（可选）—— 用于把场景与验收标准对上号。"""
    raw = (planned or {}).get("criteria")
    if isinstance(raw, (list, tuple)):
        values = [_to_text(item).strip() for item in raw]
        return [value for value in values if value]
    value = _to_text(raw or "").strip()
    return [value] if value else []


def _browser_case(item):
    """一条浏览器用例 → 结构化记录。

    ``{"name": "人员分页第 2 页", "status": "通过",
       "page": "/staff/list?page=2", "shot": "screenshots/list-p2.png"}``

    **页面（``page``）与截图（``shot``）是宿主 agent 写的** ——

    - ``page``  —— 这条用例要完成的页面是哪个（读者要知道截图拍的是哪一页）；
    - ``shot``  —— 截图文件（相对 ``review/evidence/`` 的路径）。

    **兼容旧格式** —— 老产物里截图路径就叫 ``evidence``，仍然认。

    **遮挡不进产物** —— 「画面别被挡住」是**截图时就该避开的**，
    插件没有视觉能力、报告里也没有「遮挡」这一栏（见技能里的
    「截图怎么拍」）。所以这里不解析任何遮挡声明字段。
    """
    if not isinstance(item, dict):
        return None
    name = _to_text(item.get("name") or item.get("title") or "").strip()
    status = _to_text(item.get("status") or "").strip()
    if not name and not status:
        return None
    # 截图路径：新字段叫 ``shot``，旧字段叫 ``evidence`` —— 两个都认。
    shot = _to_text(item.get("shot") or item.get("evidence") or "").strip()
    page = _to_text(item.get("page") or item.get("url") or "").strip()
    # **``dataRows`` 不进报告** —— 截图里有没有数据是**门禁要核对的凭据**，
    # 不是给读者看的说明；报告只呈现页面、截图与结论。
    #
    # **``readyEvidence`` 同样不进报告** —— 截图时组件渲没渲染完、
    # 浮层收没收起，是**门禁要核对的凭据**。读者看的是「这张图是什么、
    # 结论是什么」，不关心它是用什么等待策略拍出来的。
    return {
        "name": name,
        "status": status,
        "page": page,
        "shot": shot,
        # **用例自带的未执行原因与实际结果** —— 执行产物优先于计划。
        "reason": _to_text(item.get("reason") or "").strip(),
        "actual": _to_text(item.get("actual") or item.get("result") or "").strip(),
    }


def _browser_section(payload, name):
    """浏览器端到端测试产物 → 结论。

    ``{"total": 5, "passed": 4, "failed": 1, "skipped": 0,
       "cases": [{"name": "...", "status": "通过", "page": "/staff/list",
                  "evidence": "截图路径", "clear": true}],
       "manualSteps": ["登录（用户在宿主内置浏览器里手动完成）"]}``

    **``manualSteps`` 是这类产物特有的东西** —— 登录那一步常常是用户手动做的，
    报告里要写出来（不然读者以为 agent 自己过了登录）。

    **``cases`` 逐条保留** —— 以前只留了条数，截图和「拍的是哪一页」
    从没进过报告；现在每条都要能落到报告的用例清单里。
    """
    if not isinstance(payload, dict):
        return None
    counts = parse_counts_json(payload)
    status = counts_to_status(counts)
    if not status:
        return None
    raw_cases = payload.get("cases")
    raw_cases = raw_cases if isinstance(raw_cases, list) else []
    cases = []
    for item in raw_cases:
        record = _browser_case(item)
        if record:
            cases.append(record)
    manual = payload.get("manualSteps")
    manual = manual if isinstance(manual, list) else []
    section = {"status": status, "evidence": name, "cases": len(cases)}
    if cases:
        section["caseList"] = cases
    if manual:
        section["manualSteps"] = [_to_text(item) for item in manual
                                   if _to_text(item).strip()]
    return section


# ── 环境资源探测 / 未执行用例 ──────────────────────────────────────────────


def parse_env_probe(payload):
    """环境资源探测产物 → 探测结果。

    ``{"checkedAt": "2026-11-19T10:20:00",
       "resources": [{"type": "ddl", "name": "t_staff_export 表",
                      "ready": true, "method": "查 information_schema.tables",
                      "detail": "查到 1 行"}]}``

    **这是就绪状态的唯一来源** —— 清单（``test-targets.json``）只写
    「有哪些资源、谁来建、怎么查」，不写结论。没探测过就是没探测过。
    """
    if not isinstance(payload, dict):
        return {"checkedAt": "", "resources": []}
    checked_at = _to_text(payload.get("checkedAt") or "").strip()
    resources = []
    raw = payload.get("resources")
    if isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = _to_text(entry.get("name") or "").strip()
            if not name:
                continue
            item = {"name": name, "ready": entry.get("ready") is True}
            for field in ("type", "method", "detail"):
                value = _to_text(entry.get(field) or "").strip()
                if value:
                    item[field] = value
            resources.append(item)
    return {"checkedAt": checked_at, "resources": resources}


def parse_skipped_tests(payload):
    """未执行用例产物 → 逐条清单 + 被阻塞的证据类别。

    ``{"cases": [{"name": "StaffExportApiTest#export",
                  "reason": "t_staff_export 表未建（DB 流水线未跑）",
                  "blockedBy": ["env:ddl:t_staff_export 表"]}],
       "blockedClasses": {"unitTest": {"reason": "同上",
                                       "blockedBy": ["env:ddl:t_staff_export 表"]}}}``

    ``blockedBy`` 里的每一项是 **``env:<类型>:<资源名>``**（指回
    ``test-targets.json`` 的 ``envResources`` 清单）或 **``code:<类型>``**
    （代码缺口与编排原因，见 ``review/skipped.py``）—— 门禁靠它核对
    「这个未执行是不是真有正当理由」（见 ``gate.py``）。
    """
    if not isinstance(payload, dict):
        return {"cases": [], "blockedClasses": {}}
    cases = []
    raw_cases = payload.get("cases")
    if isinstance(raw_cases, list):
        for entry in raw_cases:
            if not isinstance(entry, dict):
                continue
            name = _to_text(entry.get("name") or "").strip()
            reason = _to_text(entry.get("reason") or "").strip()
            if not name and not reason:
                continue
            blocked = []
            raw_blocked = entry.get("blockedBy")
            if isinstance(raw_blocked, list):
                for value in raw_blocked:
                    if isinstance(value, STRING_TYPES) and value.strip():
                        blocked.append(value.strip())
            cases.append({"name": name, "reason": reason,
                          "blockedBy": blocked})
    blocked_classes = {}
    raw_classes = payload.get("blockedClasses")
    if isinstance(raw_classes, dict):
        for key, value in raw_classes.items():
            if not isinstance(value, dict):
                continue
            reason = _to_text(value.get("reason") or "").strip()
            blocked = []
            raw_blocked = value.get("blockedBy")
            if isinstance(raw_blocked, list):
                for item in raw_blocked:
                    if isinstance(item, STRING_TYPES) and item.strip():
                        blocked.append(item.strip())
            blocked_classes[_to_text(key)] = {"reason": reason,
                                              "blockedBy": blocked}
    return {"cases": cases, "blockedClasses": blocked_classes}


def collect_not_applicable(feature_dir):
    """``not-applicable.json`` → 声明「本项目不适用」的类别与原因。

    ``{"classes": ["integration"], "reason": "..."}``
    """
    directory = evidence_dir(feature_dir)
    if not directory:
        return {}
    payload = _read_json(os.path.join(directory, "not-applicable.json"))
    if not isinstance(payload, dict):
        return {}
    classes = payload.get("classes")
    if isinstance(classes, STRING_TYPES):
        classes = [classes]
    if not isinstance(classes, list):
        return {}
    names = []
    for item in classes:
        text = _to_text(item).strip()
        if text and text not in names:
            names.append(text)
    return {"classes": names, "reason": _to_text(payload.get("reason"))}


# ── 页面明细：脱敏、预览、文件指纹 ─────────────────────────────────────

PREVIEW_MAX_BYTES = 256 * 1024
PREVIEW_MAX_CHARS = 12000
_TEXT_SUFFIXES = (".txt", ".log", ".json", ".xml", ".md", ".csv", ".tsv",
                  ".ts", ".js", ".py", ".java", ".kt", ".properties", ".conf",
                  ".yml", ".yaml", ".sql", ".html", ".htm")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")
_QUOTED_SECRET_ASSIGNMENT = re.compile(
    r"(?i)([\"']?(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"client[_-]?secret|credential|session(?:id)?|authorization)[\"']?\s*[:=]\s*)"
    r"([\"'])(.*?)\2")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"client[_-]?secret|credential|session(?:id)?|authorization)\b\s*[:=]\s*)"
    r"([^\s,;&\"']+)")
_BEARER = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]+=*")
_URL_USERINFO = re.compile(r"(https?://)[^\s/:@]+:[^\s/@]+@")


def redact_text(text):
    """报告预览前的脱敏；只掩码，不改变原始证据文件。"""
    value = _to_text(text)
    value = _URL_USERINFO.sub(r"\1***:***@", value)
    value = _BEARER.sub(r"\1***", value)
    value = _QUOTED_SECRET_ASSIGNMENT.sub(
        lambda match: match.group(1) + match.group(2) + "***" + match.group(2), value)
    value = _SECRET_ASSIGNMENT.sub(lambda match: match.group(1) + "***", value)
    value = re.sub(r"(?i)(--(?:password|token|secret|api-key)=\s*)[^\s]+", r"\1***", value)
    value = re.sub(r"(?i)(-D(?:password|passwd|pwd|secret|token|api[_-]?key)=\s*)[^\s]+", r"\1***", value)
    value = re.sub(r"(?i)(\s-p\s*)[^\s]+", r"\1***", value)
    value = re.sub(r"(?m)(-----BEGIN [^-]*PRIVATE KEY-----).*?(-----END [^-]*PRIVATE KEY-----)",
                   r"\1\n***\n\2", value, flags=re.DOTALL)
    return value


def _safe_feature_path(feature_dir, relative):
    root = os.path.realpath(feature_dir or "")
    if not root:
        return ""
    path = os.path.realpath(os.path.join(root, (relative or "").replace("/", os.sep)))
    try:
        if os.path.commonpath([root, path]) != root:
            return ""
    except ValueError:
        return ""
    return path


def preview_text(feature_dir, relative, max_bytes=PREVIEW_MAX_BYTES,
                 max_chars=PREVIEW_MAX_CHARS):
    """读取文本证据的安全预览；超限截断并脱敏。"""
    path = _safe_feature_path(feature_dir, relative)
    if not path or not os.path.isfile(path):
        return ""
    try:
        with io.open(path, "rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError:
        return ""
    truncated = len(raw) > max_bytes
    text = raw[:max_bytes].decode("utf-8", "replace")
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    text = redact_text(text)
    if truncated:
        text += "\n\n… 预览已截断，完整内容请打开原文件"
    return text


def file_metadata(feature_dir, relative, description=""):
    """证据文件元数据；路径越界或不存在时不给可点击链接。"""
    root = os.path.realpath(feature_dir or "")
    rel = _to_text(relative).replace("\\", "/").lstrip("/")
    path = _safe_feature_path(feature_dir, relative)
    if path and os.path.isfile(path) and root:
        rel = os.path.relpath(path, root).replace("\\", "/")
    exists = bool(path and os.path.isfile(path))
    item = {"path": rel, "description": description, "exists": exists,
            "size": 0, "sizeText": "—", "modifiedAt": "", "kind": "file",
            "url": "", "preview": "", "previewTruncated": False}
    if not exists:
        return item
    try:
        stat = os.stat(path)
    except OSError:
        return item
    suffix = os.path.splitext(rel)[1].lower()
    item["size"] = stat.st_size
    item["sizeText"] = _human_size(stat.st_size)
    item["modifiedAt"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))
    item["kind"] = "image" if suffix in _IMAGE_SUFFIXES else (
        "text" if suffix in _TEXT_SUFFIXES else "file")
    item["url"] = quote(rel, safe="/") if quote else rel
    if item["kind"] == "text" and stat.st_size <= PREVIEW_MAX_BYTES:
        item["preview"] = preview_text(feature_dir, rel)
        item["previewTruncated"] = len(item["preview"]) >= PREVIEW_MAX_CHARS
    return item


def _human_size(size):
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return "%d %s" % (int(value), unit) if unit == "B" else "%.1f %s" % (value, unit)
        value /= 1024
    return "%d B" % int(size or 0)


def evidence_catalog(feature_dir):
    """实际落盘证据文件 → 可打开、下载、预览的目录。"""
    root = os.path.realpath(feature_dir or "")
    if not root or not os.path.isdir(root):
        return []
    descriptions = {
        "PRD.md": "需求与验收标准",
        "proposal.md": "变更提案",
        "design.md": "技术设计",
        "plan.md": "实施计划",
        "flow.json": "流程记录",
        "review/review.json": "检视原始结果",
        "review/summary.json": "检视总结",
        "review/delivery.json": "宿主补写的证据",
        "review/test-targets.json": "测试目标与前置条件",
        "review/test-scope.json": "测试范围",
        "review/test-plan.md": "测试方案",
        "review/test-data.json": "测试数据前提",
        "review/evidence/data-plan.json": "声明式造数计划",
        "review/evidence/data-approval.json": "造数写入批准记录",
        "review/evidence/data-execution.json": "造数执行状态",
        "review/ab-cases.json": "版本回归测试用例",
        "review/impact-analysis.json": "修改影响分析",
        "review/browser-cases.json": "浏览器用例清单",
        "review/browser-script.spec.ts": "浏览器脚本权威副本",
        "review/browser-script.json": "浏览器脚本注册记录",
        "review/preflight-check.json": "测试前置检查",
        "review/selfcheck.json": "证据自检",
        "review/processes.json": "服务托管登记",
        "review/timeline.json": "耗时账本",
        "review/report-state.json": "报告内容指纹与更新状态",
        "review/evidence.json": "证据收编留痕",
    }
    candidates = set()
    for relative in descriptions:
        path = _safe_feature_path(feature_dir, relative)
        if path and os.path.isfile(path):
            candidates.add(relative)
    for folder in ("review/evidence", "review/logs", "summaries", "specs"):
        base = _safe_feature_path(feature_dir, folder)
        if not base or not os.path.isdir(base):
            continue
        for current, dirs, files in os.walk(base):
            dirs[:] = sorted(item for item in dirs if item not in (".git", "__pycache__"))
            for name in sorted(files):
                path = os.path.join(current, name)
                rel = os.path.relpath(path, root).replace("\\", "/")
                if _safe_feature_path(feature_dir, rel) == path:
                    candidates.add(rel)
    rows = []
    for relative in sorted(candidates):
        desc = descriptions.get(relative)
        if not desc:
            if relative.startswith("review/evidence/"):
                desc = "测试证据"
            elif relative.startswith("review/logs/"):
                desc = "命令或服务日志"
            elif relative.startswith("summaries/"):
                desc = "阶段总结"
            else:
                desc = "规格文档"
        rows.append(file_metadata(feature_dir, relative, desc))
    return rows


def _content_paths(feature_dir):
    root = os.path.realpath(feature_dir or "")
    if not root or not os.path.isdir(root):
        return []
    generated = {"review.html", "CODE_REVIEW.md", "AI_DELIVERY_REPORT.md",
                 "AI_DELIVERY_REPORT.json", "review/report-state.json",
                 "review/TIMELINE.md", "review/evidence.json"}
    paths = set()
    for name in ("PRD.md", "proposal.md", "design.md", "plan.md", "flow.json",
                 "code-review.json"):
        path = _safe_feature_path(feature_dir, name)
        if path and os.path.isfile(path):
            paths.add(path)
    for folder in ("review", "summaries", "specs"):
        base = _safe_feature_path(feature_dir, folder)
        if not base or not os.path.isdir(base):
            continue
        for current, dirs, files in os.walk(base):
            dirs[:] = sorted(item for item in dirs if item not in (".git", "__pycache__"))
            for name in files:
                # ``safewrite`` 的临时文件叫 ``<目标>.tmp-<pid>-<毫秒>`` ——
                # 后缀不是 ``.tmp``，不排除的话并发写时它会被算进指纹与证据
                # 清单，页面于是误判「内容已更新」。
                if name.endswith((".tmp", ".lock")) or ".tmp-" in name:
                    continue
                path = os.path.join(current, name)
                rel = os.path.relpath(path, root).replace("\\", "/")
                if rel not in generated and _safe_feature_path(feature_dir, rel) == path:
                    paths.add(path)
    return sorted(paths)


def content_sources(feature_dir):
    """供页面轻量探测的输入文件元数据；日志与图片不频繁 HEAD。"""
    root = os.path.realpath(feature_dir or "")
    rows = []
    for path in _content_paths(feature_dir):
        rel = os.path.relpath(path, root).replace("\\", "/")
        if rel.startswith("review/logs/") or os.path.splitext(rel)[1].lower() in _IMAGE_SUFFIXES:
            continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        rows.append({"path": rel, "size": stat.st_size,
                     "mtimeNs": int(getattr(stat, "st_mtime_ns", stat.st_mtime * 1000000000))})
    return rows


def content_fingerprint(feature_dir):
    """报告输入内容指纹；排除报告自身与派生文件，避免刷新死循环。"""
    root = os.path.realpath(feature_dir or "")
    if not root or not os.path.isdir(root):
        return ""
    digest = hashlib.sha256()
    for path in _content_paths(feature_dir):
        rel = os.path.relpath(path, root).encode("utf-8")
        digest.update(rel)
        digest.update(b"\0")
        try:
            with io.open(path, "rb") as handle:
                while True:
                    chunk = handle.read(128 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
        except OSError:
            digest.update(b"<unreadable>")
        digest.update(b"\0")
    return digest.hexdigest()


def _case_status(value):
    text = _to_text(value or "").strip().lower()
    if text in ("passed", "pass", "通过", "success", "ok"):
        return "passed"
    if text in ("skipped", "skip", "跳过", "未执行", "blocked", "pending", "not-run"):
        return "skipped"
    if text in ("failed", "fail", "failure", "error", "未通过", "失败"):
        return "failed"
    return "skipped"


def _e2e_cases(payload):
    rows = []
    if not isinstance(payload, dict):
        return rows
    raw = payload.get("cases") or payload.get("tests") or payload.get("results") or []
    if not isinstance(raw, list):
        return rows
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = _to_text(item.get("name") or item.get("title") or "").strip()
        if not name:
            continue
        rows.append({
            "name": name,
            "classname": _to_text(item.get("classname") or item.get("suite") or "").strip(),
            "status": _case_status(item.get("status") or item.get("outcome")),
            "message": _to_text(item.get("message") or item.get("reason") or "").strip(),
            "detail": _to_text(item.get("detail") or item.get("error") or "").strip(),
            "durationSeconds": item.get("durationSeconds") or item.get("duration") or "",
            "source": "E2E",
        })
    return rows


def test_case_details(feature_dir, repo_root=""):
    """本轮单测与 E2E 逐用例记录，供报告展示失败、跳过和堆栈。

    仓库里的旧 JUnit 不再作为兜底；约定目录 XML 也必须由有效的本轮
    ``unit-test.json`` 执行记录证明，否则同样按 stale 处理。
    """
    groups = []
    unit_path = os.path.join(evidence_dir(feature_dir), "unit-test.junit.xml")
    _record, reason = _current_unit_test_record(feature_dir)
    unit_cases = parse_junit_cases(_read_text(unit_path)) \
        if os.path.isfile(unit_path) and not reason else []
    if unit_cases:
        groups.append(_case_group("unit", "单元测试", unit_cases))
    e2e_cases = _e2e_cases(_read_json(os.path.join(evidence_dir(feature_dir), "e2e-results.json")))
    if e2e_cases:
        groups.append(_case_group("e2e", "E2E 测试", e2e_cases))
    browser_cases = _e2e_cases(_read_json(os.path.join(evidence_dir(feature_dir), "browser-test.json")))
    if browser_cases:
        for item in browser_cases:
            item["source"] = "浏览器 E2E"
        groups.append(_case_group("browser", "浏览器 E2E", browser_cases))
    skipped = parse_skipped_tests(_read_json(os.path.join(evidence_dir(feature_dir),
                                                          "skipped-tests.json")))
    skipped_cases = []
    for item in skipped.get("cases") or []:
        skipped_cases.append({
            "name": item.get("name") or "未命名用例",
            "classname": "", "status": "skipped",
            "message": item.get("reason") or "",
            "detail": "、".join(item.get("blockedBy") or []),
            "durationSeconds": "", "source": "未执行清单",
        })
    if skipped_cases:
        groups.append(_case_group("skipped", "未执行用例清单", skipped_cases))
    return groups


def _case_group(key, label, cases):
    counts = {"passed": 0, "failed": 0, "skipped": 0}
    for item in cases:
        counts[item.get("status") or "skipped"] += 1
    return {"key": key, "label": label, "cases": cases,
            "total": len(cases), "passed": counts["passed"],
            "failed": counts["failed"], "skipped": counts["skipped"]}


# ── 对外入口 ─────────────────────────────────────────────────────────────


def collect_evidence(feature_dir, repo_root=""):
    """收编证据，返回 ``(override, trace)``。

    ``override`` 与 ``delivery.json`` **同构** —— 报告的读取口不用改。
    ``trace`` 记录收编到了什么、从哪个文件来的、哪里解析失败（给留痕用）。
    """
    trace = {"sources": [], "failures": [], "notApplicable": {}}
    collected = {}
    try:
        from_evidence = collect_from_evidence_dir(feature_dir, trace["failures"])
    except Exception as error:
        from_evidence = {}
        trace["failures"].append(u"约定目录解析失败：%s" % error)
    for key, value in from_evidence.items():
        collected[key] = value
        trace["sources"].append({"key": key, "from": value.get("evidence")
                                 if isinstance(value, dict) else "evidence/",
                                 "source": "evidence-dir"})
    try:
        from_repo = collect_from_repo(repo_root, trace["failures"])
    except Exception as error:
        from_repo = {}
        trace["failures"].append(u"仓库报告解析失败：%s" % error)
    for key, value in from_repo.items():
        if key in collected:
            # **约定目录优先** —— 人工放在约定目录里的那份说了算。
            continue
        collected[key] = value
        trace["sources"].append({"key": key, "from": value.get("evidence"),
                                 "source": "repo"})
    try:
        not_applicable = collect_not_applicable(feature_dir)
    except Exception:
        not_applicable = {}
    if not_applicable:
        trace["notApplicable"] = not_applicable
    write_trace(feature_dir, trace)
    return collected, trace


# 留痕文件 —— 「收编到了什么、从哪个文件收的、哪里解析失败」。
#
# 报告里那一格写「未提供」，得能追到**为什么**：是没找到文件？是解析失败？
# 还是解析了但没覆盖到？留痕就是给这件事一个落点。
TRACE_NAME = "evidence.json"


def trace_path(feature_dir):
    """留痕文件的位置：``<FEATURE_DIR>/review/evidence.json``。"""
    return os.path.join(feature_dir, "review", TRACE_NAME)


def write_trace(feature_dir, trace):
    """把收编过程写盘留痕（**失败不阻塞报告**）。"""
    if not feature_dir or not os.path.isdir(feature_dir):
        return None
    payload = {
        "sources": (trace or {}).get("sources") or [],
        "failures": (trace or {}).get("failures") or [],
        "notApplicable": (trace or {}).get("notApplicable") or {},
    }
    try:
        from . import safewrite
        safewrite.atomic_write_json(trace_path(feature_dir), payload)
    except Exception:
        return None  # 留痕写不出去也不能让报告出不来
    return trace_path(feature_dir)


# ── 技术栈探测（给门禁用：告诉宿主该跑什么命令） ─────────────────────────


def detect_commands(repo_root):
    """探测仓库的构建与测试入口。

    返回 ``{"stack", "compile": [...], "unitTest": [...], "e2e": [...]}``；
    **探测不到就明说"没有可识别的构建入口"** —— 不编命令。
    """
    result = {"stack": "", "compile": [], "unitTest": [], "e2e": []}
    if not repo_root or not os.path.isdir(repo_root):
        result["stack"] = "未识别"
        return result

    def exists(name):
        return os.path.exists(os.path.join(repo_root, name))

    def package_scripts():
        payload = _read_json(os.path.join(repo_root, "package.json"))
        if isinstance(payload, dict):
            scripts = payload.get("scripts")
            if isinstance(scripts, dict):
                return scripts
        return {}

    scripts = package_scripts()

    if exists("pom.xml"):
        result["stack"] = "maven"
        result["compile"] = ["mvn -q -DskipTests compile"]
        result["unitTest"] = ["mvn -q test"]
        return result
    if exists("build.gradle") or exists("build.gradle.kts"):
        result["stack"] = "gradle"
        result["compile"] = ["./gradlew compileJava"]
        result["unitTest"] = ["./gradlew test"]
        return result
    if exists("package.json"):
        result["stack"] = "node"
        if "build" in scripts:
            result["compile"] = ["npm run build"]
        if "test" in scripts:
            result["unitTest"] = ["npm test"]
        if "e2e" in scripts:
            result["e2e"] = ["npm run e2e"]
        return result
    if exists("pytest.ini") or exists("pyproject.toml") or exists("setup.cfg"):
        result["stack"] = "python"
        result["compile"] = ["python -m compileall ."]
        result["unitTest"] = ["python -m pytest"]
        return result
    if exists("go.mod"):
        result["stack"] = "go"
        result["compile"] = ["go build ./..."]
        result["unitTest"] = ["go test ./..."]
        return result
    result["stack"] = "未识别"
    return result
