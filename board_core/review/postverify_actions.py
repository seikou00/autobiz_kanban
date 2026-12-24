# -*- coding: utf-8 -*-
"""代码后验证的扩展动作。

在 ``postverify.py`` 的确定性检查之上补“可执行入口”：

- ``--run``：按仓库入口自动跑编译/测试并收证据；
- HTTP 联调冒烟与性能基线（只访问用户配置的 baseUrl 同源地址）；
- 依赖/密钥安全扫描（工具存在才跑，缺工具写未执行）；
- 需求追溯候选、边界/属性测试计划、复制文件候选；
- 发布记录与可观测性静态检查；
- 结构化后续动作。

所有命令都经 argv 执行、有超时和日志；不会把“没跑”写成“通过”。
只用标准库，**要求 Python 3.7+**。
"""

import difflib
import hashlib
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from . import cmdutil
from . import delivery
from . import evidence as review_evidence
from . import gate
from . import postverify
from . import safewrite
from . import scan
from . import testexec
from . import testscope
from .safewrite import to_text

AUTO_RUN_FILE = "auto-run.json"
INTEGRATION_FILE = "integration.json"
PERFORMANCE_FILE = "performance-baseline.json"
SECURITY_FILE = "security-scan.json"
TRACEABILITY_FILE = "traceability-candidates.json"
BOUNDARY_PLAN_FILE = "boundary-test-plan.json"
COPY_FILES_FILE = "copy-files.json"
RELEASE_FILE = "release-record.json"
OBSERVABILITY_FILE = "observability-check.json"
NEXT_ACTIONS_FILE = "next-actions.json"
REVIEWER_PROMPT_FILE = "independent-review.prompt.md"
RUNTIME_TEMPLATE_FILE = "runtime-check.template.json"
EFFECTIVENESS_TEMPLATE_FILE = "test-effectiveness.template.json"


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _read_json(path):
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return None


def _read_text(path, limit=2 * 1024 * 1024):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except Exception:
        return ""


def _write_json(path, payload):
    safewrite.atomic_write_json(path, payload)
    return path


def _evidence_path(feature_dir, name):
    return os.path.join(feature_dir, "review", "evidence", name)


def _review_path(feature_dir, name):
    return os.path.join(feature_dir, "review", name)


def _record_event(feature_dir, event, message="", **extra):
    """追加到现有 hooks.ndjson；失败不阻塞主流程。"""
    try:
        from . import process
        return process.append_event(feature_dir, event, message, **extra)
    except Exception:
        return None


# ── 自动编译/测试 ─────────────────────────────────────────────────────────


def _test_evidence_gaps(result):
    """与 run_tests 的门禁口径一致：列出不能记为完整通过的执行事实。"""
    if not isinstance(result, dict):
        return [u"测试结果不是有效记录"]
    gaps = []
    records = result.get("commands") or []
    if not isinstance(records, list) or not records:
        gaps.append(u"没有实际执行的测试命令")
        records = []
    for index, item in enumerate(records, 1):
        if not isinstance(item, dict):
            gaps.append(u"第 %d 条测试命令记录无效" % index)
            continue
        command = to_text(item.get("command") or u"第 %d 条命令" % index)[:120]
        if item.get("rejected"):
            gaps.append(u"命令未执行（含 shell 操作符）：%s" % command)
        if item.get("skipped"):
            gaps.append(u"命令未执行（超出预算）：%s" % command)
        if item.get("timedOut") or item.get("killed"):
            gaps.append(u"命令被终止：%s" % command)
        if item.get("zeroTests"):
            gaps.append(u"命令未执行任何测试用例：%s" % command)
        if item.get("exitCode") != 0:
            gaps.append(u"命令没有成功完成：%s" % command)
    counts = result.get("counts")
    try:
        total = int(counts.get("total") or 0) if isinstance(counts, dict) else 0
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        gaps.append(u"没有有效的测试用例计数")
    for key, label in (
            ("silentSkips", u"存在被静默跳过的测试选择"),
            ("noReportCommands", u"存在成功但未产出报告的命令"),
            ("zeroCaseCommands", u"存在零用例命令"),
            ("emptyTestRun", u"本轮测试运行结果为空")):
        if result.get(key):
            gaps.append(label)
    return gaps


def _reconcile_verification(feature_dir, checks):
    """扩展入口不得把 test-runs/unit-test 已暴露的不完整结果改写成 pass。"""
    verification = checks.get("verification") if isinstance(checks, dict) else None
    if not isinstance(verification, dict) or verification.get("outcome") != "pass":
        return checks
    gaps = []
    runs_path = _evidence_path(feature_dir, "test-runs.json")
    runs = _read_json(runs_path)
    if isinstance(runs, dict) and isinstance(runs.get("tests"), dict):
        gaps.extend(_test_evidence_gaps(runs.get("tests")))
    unit_path = _evidence_path(feature_dir, "unit-test.json")
    unit = _read_json(unit_path)
    if isinstance(unit, dict):
        if unit.get("outcome") in ("failed", "incomplete"):
            gaps.append(u"unit-test.json 的执行结论为 %s" % unit.get("outcome"))
        unit_result = {
            # 旧版 unit-test.json 可能只有计数；计数本身就是执行证据。
            "commands": unit.get("commands") or [{"exitCode": 0}],
            "counts": unit,
            "silentSkips": unit.get("silentSkips") or [],
            "noReportCommands": unit.get("noReportCommands") or [],
            "zeroCaseCommands": unit.get("zeroCaseCommands") or [],
            "emptyTestRun": unit.get("emptyTestRun"),
        }
        gaps.extend(_test_evidence_gaps(unit_result))
    if not gaps:
        return checks
    verification["outcome"] = "incomplete"
    verification["summary"] = u"证据不完整（存在零用例、零报告或静默跳过）"
    previous = to_text(verification.get("reason") or "").strip()
    verification["reason"] = u"；".join(filter(None, [previous] + gaps))
    path = ((checks.get("paths") or {}).get("verification")
            or _evidence_path(feature_dir, "verification.json"))
    _write_json(path, verification)
    return checks


def run_auto_verify(feature_dir, repo_root, timeout=1800, budget=5400):
    """按探测到的入口跑编译和测试；只在用户显式 --run 时调用。"""
    detected = review_evidence.detect_commands(repo_root)
    compile_commands = detected.get("compile") or []
    test_commands = detected.get("unitTest") or []
    targets = testscope.read_targets(feature_dir)
    configured_coverage = targets.get("coverageCommands")
    coverage_commands = configured_coverage if isinstance(configured_coverage, list) else []
    record = {
        "startedAt": _now(), "finishedAt": "", "feature": os.path.basename(feature_dir),
        "repoRoot": repo_root, "stack": detected.get("stack") or "",
        "gitState": scan.git_state(repo_root),
        "codeFingerprint": postverify.workspace_fingerprint(repo_root),
        "compile": {"commands": []}, "tests": {"commands": []},
        "coverage": {"commands": []}, "budgetSeconds": budget,
    }
    deadline = time.time() + budget if budget else None

    def remaining():
        if not deadline:
            return None
        return max(0.0, deadline - time.time())

    if compile_commands:
        record["compile"] = testexec.run_compile(
            feature_dir, repo_root, commands=compile_commands,
            timeout=timeout, budget_seconds=remaining())
    if test_commands:
        record["tests"] = testexec.run_tests(
            feature_dir, repo_root, commands=test_commands,
            timeout=timeout, budget_seconds=remaining())
    for index, command in enumerate(coverage_commands, 1):
        if not isinstance(command, str) or not command.strip():
            continue
        log_path = os.path.join(feature_dir, "review", "logs",
                                "coverage-%d.log" % index)
        result = testexec.run_command(command.strip(), repo_root,
                                      min(timeout, remaining() or timeout),
                                      log_path=log_path)
        record["coverage"]["commands"].append(result)
    record["finishedAt"] = _now()
    record["finishedGitState"] = scan.git_state(repo_root)
    record["finishedCodeFingerprint"] = postverify.workspace_fingerprint(repo_root)
    failed = bool(record["compile"].get("failed"))
    failed = failed or bool(record["tests"].get("failedCommands"))
    failed = failed or any(item.get("exitCode") not in (None, 0)
                           or item.get("timedOut") or item.get("skipped")
                           or item.get("rejected") or item.get("killed")
                           for item in record["tests"].get("commands") or [])
    counts = record["tests"].get("counts")
    try:
        failed = failed or (isinstance(counts, dict) and int(counts.get("failed") or 0) > 0)
    except (TypeError, ValueError):
        failed = True
    incomplete = _test_evidence_gaps(record["tests"])
    record["outcome"] = "fail" if failed else ("incomplete" if incomplete else "pass")
    record["incompleteReasons"] = incomplete
    record["summary"] = {
        "pass": "自动验证通过", "fail": "自动验证未通过",
        "incomplete": "自动验证证据不完整",
    }[record["outcome"]]
    path = _evidence_path(feature_dir, AUTO_RUN_FILE)
    _write_json(path, record)
    # run_tests 的格式是新鲜验证的事实源；自动执行也写同一份记录。
    testexec.write_run_record(feature_dir, record)
    _record_event(feature_dir, "postverify.auto_run", record["summary"],
                  outcome=record["outcome"], repoRoot=repo_root)
    return {"record": record, "path": path}


# ── HTTP 联调与性能基线 ───────────────────────────────────────────────────


def run_early_http_probe(feature_dir, timeout=10):
    """服务 ready 后的单条同源只读业务探针；只写 integration.json。"""
    from . import probe
    return probe.run_early_probe(feature_dir, timeout=timeout)


def _same_origin(base, target):
    try:
        left = urllib.parse.urlparse(base)
        right = urllib.parse.urlparse(target)
        return (left.scheme, left.netloc) == (right.scheme, right.netloc)
    except Exception:
        return False


def _percentile(values, percent):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1,
                       int(math.ceil(percent / 100.0 * len(ordered))) - 1))
    return ordered[index]


def _http_get(url, timeout):
    started = time.time()
    try:
        request = urllib.request.Request(url, method="GET",
                                         headers={"User-Agent": "AutoBizDevOps-PostVerify/1.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(1024 * 1024)
            return {
                "ok": True, "status": int(getattr(response, "status", 0) or 0),
                "durationMs": round((time.time() - started) * 1000, 2),
                "bytes": len(body), "error": "",
            }
    except urllib.error.HTTPError as error:
        return {
            "ok": False, "status": int(error.code),
            "durationMs": round((time.time() - started) * 1000, 2),
            "bytes": 0, "error": "HTTP %d" % error.code,
        }
    except Exception as error:
        return {
            "ok": False, "status": 0,
            "durationMs": round((time.time() - started) * 1000, 2),
            "bytes": 0, "error": to_text(error),
        }


def run_http_smoke(feature_dir, repeat=3, timeout=10):
    """联调冒烟 + 轻量性能基线；不是压测。"""
    conditions = testscope.read_conditions(feature_dir)
    backend = conditions.get("backend") or {}
    base_url = to_text(backend.get("baseUrl")).strip().rstrip("/")
    if not base_url:
        return {"outcome": "incomplete", "summary": "未配置 backend.baseUrl",
                "reason": "test-targets.json 里没有后端访问地址", "cases": []}
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {"outcome": "incomplete", "summary": "baseUrl 不合法",
                "reason": "只允许 http/https URL", "cases": []}
    if (backend.get("auth") or {}).get("enabled"):
        return {"outcome": "incomplete", "summary": "需要认证，未执行 HTTP 冒烟",
                "reason": "插件不持有凭据；请由宿主按 test-targets.json 的认证方式执行",
                "cases": []}

    requests = [{"name": "baseUrl", "method": "GET", "path": "/",
                 "expectStatus": 200}]
    ab_cases = _read_json(_review_path(feature_dir, "ab-cases.json"))
    if isinstance(ab_cases, dict):
        for item in ab_cases.get("cases") or []:
            if not isinstance(item, dict) or item.get("mutating"):
                continue
            method = to_text(item.get("method") or "GET").upper()
            path = to_text(item.get("path") or "")
            if method != "GET" or not path.startswith("/"):
                continue
            requests.append({"name": to_text(item.get("name") or path),
                             "method": method, "path": path,
                             "expectStatus": int(item.get("expectStatus") or 200)})

    results = []
    for spec in requests:
        url = base_url + spec["path"]
        if not _same_origin(base_url, url):
            results.append({"name": spec["name"], "path": spec["path"],
                            "ok": False, "error": "目标地址与 baseUrl 不同源，已拒绝",
                            "durations": []})
            continue
        samples = []
        statuses = []
        errors = []
        for _index in range(max(1, repeat)):
            sample = _http_get(url, timeout)
            samples.append(sample["durationMs"])
            statuses.append(sample["status"])
            if sample["error"]:
                errors.append(sample["error"])
        expected = int(spec.get("expectStatus") or 200)
        ok = not errors and statuses and all(status == expected for status in statuses)
        results.append({
            "name": spec["name"], "path": spec["path"], "ok": ok,
            "statuses": statuses, "expectedStatus": expected,
            "durations": samples, "p50Ms": round(statistics.median(samples), 2),
            "p95Ms": round(_percentile(samples, 95), 2),
            "error": "；".join(errors[:3]),
        })
    outcome = "pass" if results and all(item["ok"] for item in results) else "fail"
    integration = {
        "checkedAt": _now(), "baseUrl": base_url, "repeat": repeat,
        "cases": results, "outcome": outcome,
        "summary": "通过" if outcome == "pass" else "未通过（%d 项）" %
                   len([item for item in results if not item["ok"]]),
        "boundary": "只验证可达性与状态码，不代表完整业务联调或容量结论",
    }
    performance = {
        "checkedAt": _now(), "baseUrl": base_url, "repeat": repeat,
        "cases": [{"name": item["name"], "path": item["path"],
                   "p50Ms": item["p50Ms"], "p95Ms": item["p95Ms"],
                   "samples": item["durations"]} for item in results],
        "outcome": "pass" if outcome == "pass" else "incomplete",
        "summary": "已采集轻量基线" if outcome == "pass" else "采样不完整",
        "boundary": "小样本冒烟基线，不是压测、SLA 或生产性能结论",
    }
    _write_json(_evidence_path(feature_dir, INTEGRATION_FILE), integration)
    _write_json(_evidence_path(feature_dir, PERFORMANCE_FILE), performance)
    _record_event(feature_dir, "postverify.http_smoke", integration["summary"],
                  outcome=outcome, baseUrl=base_url)
    return {"integration": integration, "performance": performance,
            "integrationPath": _evidence_path(feature_dir, INTEGRATION_FILE),
            "performancePath": _evidence_path(feature_dir, PERFORMANCE_FILE)}


# ── 安全扫描 ──────────────────────────────────────────────────────────────


def run_security_scan(feature_dir, repo_root, timeout=180):
    """运行本机已有的依赖/密钥工具；没装就明确写未执行。"""
    candidates = []
    if os.path.isfile(os.path.join(repo_root, "package-lock.json")) or \
            os.path.isfile(os.path.join(repo_root, "pnpm-lock.yaml")):
        candidates.append(("npm-audit", "npm", ["audit", "--json"]))
    if os.path.isfile(os.path.join(repo_root, "requirements.txt")) or \
            os.path.isfile(os.path.join(repo_root, "pyproject.toml")):
        candidates.append(("pip-audit", "pip-audit", ["--format", "json"]))
    if os.path.isfile(os.path.join(repo_root, "Cargo.lock")):
        candidates.append(("cargo-audit", "cargo", ["audit", "--json"]))
    candidates.append(("gitleaks", "gitleaks",
                       ["dir", ".", "--redact", "--no-banner", "--report-format", "json"]))
    checks = []
    for name, executable, args in candidates:
        resolved = shutil.which(executable)
        if not resolved:
            checks.append({"name": name, "status": "not_run",
                           "reason": "本机没有 %s" % executable, "exitCode": None,
                           "logPath": ""})
            continue
        log_path = os.path.join(feature_dir, "review", "logs",
                                "security-%s.log" % name)
        try:
            result = cmdutil.run_argv([resolved] + args, cwd=repo_root,
                                      timeout=timeout, full=True)
            output = result.get("output") or ""
            safewrite.atomic_write_text(log_path, output)
            code = result.get("exitCode")
            if result.get("timedOut"):
                status = "incomplete"
            elif code == 0:
                status = "pass"
            elif name in ("npm-audit", "pip-audit", "cargo-audit", "gitleaks") and code == 1:
                status = "fail"
            else:
                status = "incomplete"
            checks.append({"name": name, "status": status, "exitCode": code,
                           "timedOut": bool(result.get("timedOut")),
                           "logPath": log_path, "outputTail": cmdutil.tail(output, 1200)})
        except Exception as error:
            checks.append({"name": name, "status": "incomplete",
                           "reason": to_text(error), "exitCode": None, "logPath": log_path})
    if any(item["status"] == "fail" for item in checks):
        outcome = "fail"
    elif any(item["status"] == "pass" for item in checks) and \
            all(item["status"] in ("pass", "not_run") for item in checks):
        outcome = "pass"
    else:
        outcome = "incomplete"
    payload = {
        "checkedAt": _now(), "checks": checks, "outcome": outcome,
        "summary": {"pass": "已运行工具未发现阻断项", "fail": "发现安全问题或扫描返回阻断",
                    "incomplete": "安全扫描未完整执行"}[outcome],
        "boundary": "工具只覆盖已知规则/漏洞库；未安装工具的项目不能据此声明无漏洞",
    }
    path = _evidence_path(feature_dir, SECURITY_FILE)
    _write_json(path, payload)
    _record_event(feature_dir, "postverify.security_scan", payload["summary"],
                  outcome=outcome)
    return {"record": payload, "path": path}


# ── 可观测性静态检查 ──────────────────────────────────────────────────────


_OBS_PATTERNS = {
    "structured-log": r"logger\.(?:info|warn|error|debug)\s*\(\s*\{|log\.(?:info|warn|error)\s*\(\s*\{",
    "request-id": r"request[_-]?id|trace[_-]?id|correlation[_-]?id|x-request-id",
    "metrics": r"prometheus|micrometer|opentelemetry|statsd|metrics?\.(?:counter|histogram|gauge)",
    "tracing": r"opentelemetry|jaeger|zipkin|span\(|tracer\.start",
    "timeout": r"timeout\s*[:=]|connect_timeout|read_timeout|withTimeout",
    "retry": r"retry|backoff|maxAttempts",
}
_IO_RE = re.compile(
    r"http|https|axios|fetch|resttemplate|webclient|jdbc|sql|redis|kafka|rabbit|"
    r"socket|grpc|feign|client\.|request\(|send\(|consume\(",
    re.IGNORECASE,
)


def check_observability(repo_root):
    files = scan.collect_files(repo_root)
    findings = []
    scanned = 0
    for item in files:
        if item.get("status") == "deleted":
            continue
        path = item.get("path") or ""
        if not path.lower().endswith((".py", ".java", ".ts", ".tsx", ".js", ".go", ".rs", ".cs")):
            continue
        text = _read_text(os.path.join(repo_root, path.replace("/", os.sep)))
        if not text or not _IO_RE.search(text):
            continue
        scanned += 1
        present = set()
        for name, pattern in _OBS_PATTERNS.items():
            if re.search(pattern, text, re.IGNORECASE):
                present.add(name)
        critical = ("request-id", "timeout")
        missing = [name for name in critical if name not in present]
        if missing:
            findings.append({"file": path, "missing": missing,
                             "message": "关键 I/O 改动缺少关联 ID 或超时约束"})
    payload = {
        "checkedAt": _now(), "scannedFiles": scanned, "findings": findings,
        "outcome": "fail" if findings else ("pass" if scanned else "incomplete"),
        "summary": "未通过（%d 个文件）" % len(findings) if findings else
                   ("通过" if scanned else "没有可扫描的代码文件"),
        "boundary": "静态检查只能证明具备采集/保护写法，不能证明日志、指标和追踪已真实生效",
    }
    return payload


# ── 追溯、边界计划、复制检测 ──────────────────────────────────────────────


def _criterion_keywords(text):
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_-]{2,}", to_text(text).lower())
    return set(word for word in words if word not in {
        "the", "and", "for", "with", "that", "this", "from", "into", "must", "should",
    })


def build_traceability_candidates(feature_dir, repo_root):
    prd = _read_text(os.path.join(feature_dir, "PRD.md"))
    criteria = delivery.extract_acceptance_criteria(prd)
    changed = [item for item in scan.collect_files(repo_root) if item.get("status") != "deleted"]
    rows = []
    for criterion in criteria:
        criterion_id = to_text(criterion.get("id")).strip()
        text = to_text(criterion.get("text") or criterion.get("requirement") or "")
        if not criterion_id:
            continue
        id_pattern = re.compile(re.escape(criterion_id).replace(r"\-", r"[-_]"), re.IGNORECASE)
        keywords = _criterion_keywords(text)
        for item in changed:
            path = item.get("path") or ""
            content = _read_text(os.path.join(repo_root, path.replace("/", os.sep)))
            haystack = path + "\n" + content
            if id_pattern.search(haystack):
                rows.append({"requirement": criterion_id, "code": path,
                             "evidence": "验收编号 %s 出现在改动文件" % criterion_id,
                             "note": "高置信候选：编号显式出现，仍需人工确认", "confidence": "high"})
                continue
            if keywords:
                overlap = [word for word in keywords if re.search(
                    r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(word), haystack,
                    re.IGNORECASE)]
                if len(overlap) >= 2:
                    rows.append({"requirement": criterion_id, "code": path,
                                 "evidence": "关键词：%s" % "、".join(overlap[:6]),
                                 "note": "中置信候选：按关键词匹配，需人工确认", "confidence": "medium"})
    payload = {"generatedAt": _now(), "items": rows,
               "summary": "%d 条候选映射" % len(rows),
               "boundary": "候选不是验收结论；没有显式编号或足够关键词时不猜映射"}
    path = _evidence_path(feature_dir, TRACEABILITY_FILE)
    # **已有的候选映射不被空结果覆盖** —— 手写的条目是人的劳动，
    # 脚本这轮没生成出候选（PRD 抽不出验收标准、关键词没命中）时，
    # 直接覆盖会把它们清空（实测踩过：每跑一次自检就少一批，最后变成空数组）。
    existing = _read_json(path)
    existing_items = existing.get("items") if isinstance(existing, dict) else None
    if rows:
        _write_json(path, payload)
        return {"record": payload, "path": path}
    if isinstance(existing_items, list) and existing_items:
        kept = dict(existing)
        kept["summary"] = u"%s（保留已有 %d 条；本轮脚本没生成新候选）" % (
            kept.get("summary") or u"%d 条候选映射" % len(existing_items),
            len(existing_items))
        kept["preservedFrom"] = existing.get("generatedAt") or ""
        return {"record": kept, "path": path, "preserved": True}
    _write_json(path, payload)
    return {"record": payload, "path": path}


def build_boundary_test_plan(feature_dir, repo_root):
    files = [item for item in scan.collect_files(repo_root)
             if item.get("status") != "deleted" and
             item.get("path", "").lower().endswith((".py", ".java", "ts", "tsx", "js", "go", "rs", "cs"))]
    cases = []
    for item in files:
        path = item.get("path") or ""
        text = _read_text(os.path.join(repo_root, path.replace("/", os.sep)))
        lowered = text.lower()
        scenarios = ["空值/缺省", "最小值", "最大值", "非法输入", "错误路径"]
        if any(token in lowered for token in ("insert", "save", "create", "post", "put", "update")):
            scenarios.append("重复提交/幂等")
        if any(token in lowered for token in ("thread", "async", "lock", "transaction", "concurrent")):
            scenarios.append("并发/顺序")
        if any(token in lowered for token in ("amount", "price", "decimal", "money")):
            scenarios.append("精度/舍入")
        if any(token in lowered for token in ("time", "date", "zone", "timestamp")):
            scenarios.append("时区/边界时间")
        for scenario in scenarios:
            cases.append({"file": path, "scenario": scenario, "status": "未执行",
                          "suggestedAssertion": "明确输入、可观察结果与失败原因",
                          "reason": "由改动文件静态派生，需选择合适测试层级"})
    payload = {"generatedAt": _now(), "cases": cases, "outcome": "planned",
               "summary": "已生成 %d 条边界/属性测试建议（未执行）" % len(cases),
               "boundary": "计划不是测试证据；执行后另落 property-test.json"}
    path = _evidence_path(feature_dir, BOUNDARY_PLAN_FILE)
    _write_json(path, payload)
    return {"record": payload, "path": path}


def detect_copy_files(feature_dir, repo_root):
    candidates = []
    code, summary = postverify._run_git(
        repo_root, ["diff", "--summary", "-C", "-M", "HEAD", "--"])
    if code == 0:
        for line in summary.splitlines():
            match = re.match(r"\s*copy\s+\{([^}]+)\}\s*=>\s+(.+)$", line)
            if match:
                candidates.append({"source": match.group(1), "target": match.group(2).strip(),
                                   "similarity": None, "method": "git -C -M"})
    files = scan.collect_files(repo_root)
    added = [item.get("path") for item in files
             if item.get("status") == "added" and os.path.isfile(
                 os.path.join(repo_root, (item.get("path") or "").replace("/", os.sep)))]
    code, tracked = postverify._run_git(repo_root, ["ls-files", "-z"])
    existing = [item.replace("\\", "/") for item in tracked.split("\0") if item] \
        if code == 0 else [item.get("path") for item in files if item.get("status") != "added"]
    existing = [path for path in existing if path not in added and os.path.isfile(
        os.path.join(repo_root, path.replace("/", os.sep)))]
    known = set((item["source"], item["target"]) for item in candidates)
    for target in added:
        target_text = _read_text(os.path.join(repo_root, target.replace("/", os.sep)), 400000)
        if not target_text:
            continue
        for source in existing:
            if (source, target) in known:
                continue
            source_text = _read_text(os.path.join(repo_root, source.replace("/", os.sep)), 400000)
            if not source_text or abs(len(source_text) - len(target_text)) > max(len(source_text), len(target_text)) * 0.4:
                continue
            ratio = difflib.SequenceMatcher(None, source_text, target_text).ratio()
            if ratio >= 0.72:
                candidates.append({"source": source, "target": target,
                                   "similarity": round(ratio, 3), "method": "content-similarity"})
                known.add((source, target))
    payload = {"generatedAt": _now(), "items": candidates,
               "summary": "%d 个复制候选" % len(candidates),
               "boundary": "候选需人工确认；移动、模板生成和巧合相似可能误报"}
    path = _evidence_path(feature_dir, COPY_FILES_FILE)
    _write_json(path, payload)
    return {"record": payload, "path": path}


# ── 发布记录与后续动作 ────────────────────────────────────────────────────


def collect_release_record(repo_root):
    state = scan.git_state(repo_root)
    code, commit = postverify._run_git(
        repo_root, ["show", "-s", "--format=%H%x00%an%x00%aI%x00%s", "HEAD"])
    parts = commit.strip().split("\0") if code == 0 else []
    code, tags = postverify._run_git(repo_root, ["tag", "--points-at", "HEAD"])
    payload = {
        "collectedAt": _now(), "branch": state.get("branch") or "",
        "head": state.get("head") or "", "shortHead": state.get("shortHead") or "",
        "dirty": bool(state.get("dirty")), "dirtyFiles": state.get("dirtyFiles") or 0,
        "commitAuthor": parts[1] if len(parts) > 1 else "",
        "commitTime": parts[2] if len(parts) > 2 else "",
        "commitMessage": parts[3] if len(parts) > 3 else "",
        "tags": [item for item in tags.splitlines() if item] if code == 0 else [],
        "freezeStatus": "unknown", "ciStatus": "unknown",
        "outcome": "partial", "summary": "已采集本地版本；发布冻结与 CI 状态未提供",
        "boundary": "没有接入 CI/发布平台时，不推断冻结、审批或发布状态",
    }
    return payload


def build_next_actions(feature_dir, repo_root, checks=None):
    checks = checks or {}
    actions = []
    quality = checks.get("qualityFloor") or {}
    for item in quality.get("findings") or []:
        actions.append({"action": "修复质量底线问题", "object": item.get("file") or "",
                        "detail": item.get("message") or "", "command": "",
                        "owner": "", "blockedBy": []})
    verification = checks.get("verification") or {}
    if verification.get("outcome") != "pass":
        actions.append({"action": "补齐新鲜验证", "object": "verification.json",
                        "detail": verification.get("reason") or verification.get("summary") or "",
                        "command": 'python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --stage test',
                        "owner": "", "blockedBy": []})
    try:
        required = gate.required_classes(repo_root, feature_dir)
        status = gate._evidence_status(feature_dir, repo_root)
        # **「整类不适用」与「本轮正当豁免」不用补** —— 它们的证据
        # 本来就不该有；反过来，**「已如实写明未执行」的类要补**
        # （那是交付缺口，得在后续动作里说清楚）。
        skip = gate.inapplicable_classes(feature_dir)
        skip |= set(gate._blocked_exempt(feature_dir, repo_root).keys())
        for key in required:
            if status.get(key, {}).get("present"):
                continue
            if key in skip:
                continue
            label = dict(gate.GATE_CLASSES).get(key, key)
            actions.append({"action": "补齐证据", "object": label,
                            "detail": "门禁要求该类证据且当前未通过", "command": "",
                            "owner": "", "blockedBy": []})
    except Exception:
        pass
    ab = _read_json(_evidence_path(feature_dir, "differential-test.json"))
    if isinstance(ab, dict):
        # **diffs 的形状容错** —— 手写产物写成字典时，遍历拿到的是 key
        # 字符串，直接 ``item.get(...)`` 会炸 ``'str' object has no
        # attribute 'get'``。先归一成列表再消费。
        from . import abcompare
        diff_items, _diff_problems = abcompare.normalize_diffs(ab.get("diffs"))
        for item in diff_items:
            actions.append({"action": "确认新旧实现差异", "object": item.get("name") or "",
                            "detail": item.get("detail") or "", "command": "",
                            "owner": "", "blockedBy": []})
        for item in (ab.get("timing") or {}).get("slower") or []:
            actions.append({"action": "确认性能回退", "object": item.get("name") or "",
                            "detail": "耗时回退 %.1f%%" % float(item.get("deltaPct") or 0),
                            "command": "", "owner": "", "blockedBy": []})
    integration = _read_json(_evidence_path(feature_dir, INTEGRATION_FILE))
    if isinstance(integration, dict) and integration.get("mode") == "early-http-only" \
            and integration.get("outcome") != "pass":
        from . import probe
        authorization = probe.valid_probe_authorization(feature_dir, integration)
        requires_feedback = integration.get("requiresUserFeedback") is True and not authorization
        feedback = integration.get("userFeedback") or {}
        action_text = integration.get("action") or u"等待用户确认"
        if authorization:
            action_text = u"用户 %s 已于 %s 授权继续；关联用例仍保持无法判定" % (
                authorization.get("approvedBy"), authorization.get("approvedAt"))
            feedback = {"required": False, "authorizedBy": authorization.get("approvedBy"),
                        "authorizedAt": authorization.get("approvedAt"),
                        "action": action_text}
        actions.append({
            "action": u"按用户授权继续" if authorization else u"处理早期只读探针阻塞",
            "object": integration.get("interface") or "backend.baseUrl",
            "detail": u"状态 %s；错误 %s；影响范围 %s；阻塞 %d 条。%s" % (
                integration.get("status") if integration.get("status") is not None else u"无响应",
                integration.get("error") or integration.get("reason") or u"未提供",
                u"、".join(integration.get("impactScope") or []) or u"未确定",
                int(integration.get("blockedCount") or 0), action_text),
            "command": 'python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --http-only',
            "owner": "user" if requires_feedback else "",
            "blockedBy": integration.get("blockedBy") or [],
            "requiresUserFeedback": requires_feedback,
            "userFeedback": feedback,
        })
    payload = {"generatedAt": _now(), "actions": actions,
               "summary": "%d 条后续动作" % len(actions),
               "boundary": "动作由证据缺口机械生成；责任人与业务优先级需收尾总结补充"}
    path = _evidence_path(feature_dir, NEXT_ACTIONS_FILE)
    _write_json(path, payload)
    return {"record": payload, "path": path}


def ensure_prompts(feature_dir):
    """生成 reviewer 提示词与运行时检查模板；不覆盖已有文件。"""
    prompt = _review_path(feature_dir, REVIEWER_PROMPT_FILE)
    if not os.path.exists(prompt):
        safewrite.atomic_write_text(prompt, """# 独立审查任务

你是没有作者上下文的只读 reviewer。输入只能是：
- `independent-review-package.json`
- `independent-review-diff.patch`
- 包中列出的 PRD/规格/计划
- `review/review.json` 与现有测试证据

请先判断规格/计划是否满足，再判断代码质量。重点检查遗漏、额外实现、
误解、边界、错误路径、并发、兼容性、安全、性能与测试有效性。规范没写但
合理用户会期待的行为也要审查。无法从 diff 判断的项目单列 `cannotVerify`。

输出 `review/evidence/independent-review.json`，verdict 只用
`pass/needs_fixes/blocked`；Critical/High 未解决时不得写 pass。
""")
    template = _review_path(feature_dir, RUNTIME_TEMPLATE_FILE)
    if not os.path.exists(template):
        _write_json(template, {
            "required": True, "outcome": "incomplete", "checks": [
                {"kind": "console", "status": "not_applicable", "reason": "未采集"},
                {"kind": "network", "status": "not_applicable", "reason": "未采集"},
                {"kind": "a11y", "status": "not_applicable", "reason": "未采集"},
                {"kind": "security", "status": "not_applicable", "reason": "未采集"},
                {"kind": "observability", "status": "not_applicable", "reason": "未采集"},
                {"kind": "performance", "status": "not_applicable", "reason": "未采集"},
            ],
            "note": "复制到 review/evidence/runtime-check.json 后按真实采集结果填写；模板不是证据。",
        })
    effectiveness = _review_path(feature_dir, EFFECTIVENESS_TEMPLATE_FILE)
    if not os.path.exists(effectiveness):
        _write_json(effectiveness, {
            "required": True, "outcome": "incomplete", "cases": [{
                "name": "高风险行为", "file": "src/Example.java",
                "mutation": "临时反转条件/去掉校验/改错副作用",
                "testCommand": "<仓库自己的聚焦测试命令>",
                "redObserved": False, "restored": False,
                "greenObserved": False, "greenExitCode": None,
                "evidence": "review/logs/effectiveness-red.log、review/logs/effectiveness-green.log",
            }],
            "note": "复制到 review/evidence/test-effectiveness.json；插件不自动修改业务代码，RED/恢复/GREEN 必须真实执行。",
        })
    return {"reviewerPrompt": prompt, "runtimeTemplate": template,
            "effectivenessTemplate": effectiveness}


_EXTENDED_MARKER_NAME = ".postverify-extended.json"

#: **不进指纹的文件**（相对 feature 目录）—— 它们是「上一轮结果的产物」，
#: 算进指纹会让缓存永远不命中。
_FINGERPRINT_EXCLUDED = frozenset((
    "review/selfcheck.json",
    "review/.report-refresh.json",
))


def _extended_fingerprint(feature_dir):
    """收口验证输入指纹 —— feature 目录下除缓存标记/锁/临时文件外的文件。

    **自检产物不进指纹** —— ``review/selfcheck.json`` 是**自检跑完之后**
    才写的，把它算进指纹会让下一次的指纹永远对不上（缓存次次不命中），
    于是「缓存」既不省时间，又每次重算并覆盖一批产物。
    """
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(feature_dir):
        dirs[:] = sorted(name for name in dirs if name not in (".git",))
        for name in sorted(files):
            if name == _EXTENDED_MARKER_NAME or name.endswith((".tmp", ".lock")):
                continue
            path = os.path.join(root, name)
            relative = os.path.relpath(path, feature_dir).replace("\\", "/")
            if relative in _FINGERPRINT_EXCLUDED:
                continue
            try:
                stat = os.stat(path)
            except OSError:
                continue
            digest.update(relative.encode("utf-8", "surrogateescape"))
            digest.update(("%d:%d" % (int(stat.st_size), int(stat.st_mtime_ns))).encode("ascii"))
    return digest.hexdigest()


def run_extended_checks(feature_dir, repo_root, run=False, http=False,
                        security=False, repeat=3, timeout=1800, budget=5400,
                        stage="test", write_coverage=True):
    """统一入口：生成分析证据，并按开关执行外部动作。

    **幂等** —— 不带 ``run/http/security`` 且输入指纹与上次完成后一致时
    直接返回上次结果，不再重算追溯候选、边界计划、发布/可观测性与质量底线。
    """
    marker_path = _evidence_path(feature_dir, _EXTENDED_MARKER_NAME)
    cacheable = not (run or http or security)
    params_key = "%s|%s" % (stage, bool(write_coverage))
    if cacheable:
        try:
            before = _extended_fingerprint(feature_dir)
            with io.open(marker_path, encoding="utf-8") as handle:
                marker = json.load(handle)
            # **代码指纹也要在缓存键里** —— 以前只按 feature 目录的文件指纹判，
            # 于是「改了仓库代码、重跑 post_verify」仍命中旧缓存，
            # 输出还是上一次的「新鲜验证：通过」—— 改完代码却拿到旧结论。
            # 现在代码内容变了就重算。
            code_fingerprint = ""
            try:
                from . import postverify
                code_fingerprint = postverify.workspace_fingerprint(repo_root)
            except Exception:
                code_fingerprint = ""
            if (isinstance(marker, dict) and marker.get("fingerprint") == before
                    and marker.get("paramsKey") == params_key
                    and marker.get("codeFingerprint") == code_fingerprint
                    and isinstance(marker.get("result"), dict)):
                return marker["result"]
        except (IOError, OSError, ValueError):
            pass
    result = {"paths": {}, "records": {}}
    result["records"]["traceability"] = build_traceability_candidates(feature_dir, repo_root)
    result["records"]["boundaryPlan"] = build_boundary_test_plan(feature_dir, repo_root)
    result["records"]["copyFiles"] = detect_copy_files(feature_dir, repo_root)
    result["records"]["release"] = collect_release_record(repo_root)
    result["records"]["observability"] = check_observability(repo_root)
    for key, item in result["records"].items():
        if item.get("path"):
            result["paths"][key] = item["path"]
    release_path = _evidence_path(feature_dir, RELEASE_FILE)
    _write_json(release_path, result["records"]["release"])
    result["paths"]["release"] = release_path
    observability_path = _evidence_path(feature_dir, OBSERVABILITY_FILE)
    _write_json(observability_path, result["records"]["observability"])
    result["paths"]["observability"] = observability_path
    result["prompts"] = ensure_prompts(feature_dir)

    if run:
        result["records"]["autoRun"] = run_auto_verify(
            feature_dir, repo_root, timeout=timeout, budget=budget)
        result["paths"]["autoRun"] = result["records"]["autoRun"]["path"]
    if http:
        result["records"]["http"] = run_http_smoke(feature_dir, repeat=repeat)
        result["paths"].update(result["records"]["http"])
    if security:
        result["records"]["security"] = run_security_scan(feature_dir, repo_root)
        result["paths"]["security"] = result["records"]["security"]["path"]

    base_checks = postverify.run_checks(feature_dir, repo_root, stage=stage,
                                        write_coverage=write_coverage)
    base_checks = _reconcile_verification(feature_dir, base_checks)
    result["records"]["base"] = base_checks
    result["paths"].update(base_checks["paths"])
    result["records"]["nextActions"] = build_next_actions(
        feature_dir, repo_root, base_checks)
    result["paths"]["nextActions"] = result["records"]["nextActions"]["path"]
    _record_event(feature_dir, "postverify.extended", "扩展代码后验证完成",
                  traceability=len(result["records"]["traceability"]["record"].get("items") or []),
                  boundaryCases=len(result["records"]["boundaryPlan"]["record"].get("cases") or []),
                  copyCandidates=len(result["records"]["copyFiles"]["record"].get("items") or []))
    if cacheable:
        try:
            after = _extended_fingerprint(feature_dir)
            code_fingerprint = ""
            try:
                from . import postverify
                code_fingerprint = postverify.workspace_fingerprint(repo_root)
            except Exception:
                code_fingerprint = ""
            temp = marker_path + ".tmp"
            with io.open(temp, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "fingerprint": after,
                    "paramsKey": params_key,
                    "codeFingerprint": code_fingerprint,
                    "result": result,
                }, ensure_ascii=False))
            os.replace(temp, marker_path)
        except (IOError, OSError, ValueError, TypeError):
            pass
    return result
