# -*- coding: utf-8 -*-
"""**浏览器脚本回放后的确定性收尾** —— 脚本模式（1.21.0）的第 7 步。

**什么时候跑**：宿主回放完生成的浏览器脚本之后、``evidence_check.py`` 之前。

**它做三件机械活**（不靠模型自觉）：

1. **重算前对账** —— 脚本模式先校验 ``plannedCases/scriptCases/results`` 三方
   缺项、多项、重复，以及注册记录、宿主索引、执行文件、权威副本的 sha256；
   任一不一致返回非 0 且不修改证据；
2. **重算计数** —— 按 ``cases[].status`` 重算
   ``review/evidence/browser-test.json`` 的 total / passed / failed / skipped / blocked
   （通过→passed；未通过/失败→failed；无法判定/blocked→blocked；其余→skipped），
   顶层数字与用例对不上会被自检点名，这里先对齐；
3. **注入 manualSteps** —— ``test-targets.json`` 里 ``browser.manualLogin``
   为真、产物里却没记 manualSteps 时，补上
   「登录（用户在宿主内置浏览器里手动完成）」—— 不写这一句，
   报告会让人以为 agent 自己过了登录。**已有的不覆盖**。

**产物缺失不编造** —— 没跑就是没跑，只报告、不造文件。

## 用法

```bash
python hooks/finalize_browser_evidence.py --feature <feature> [--project-dir <目录>]
```

只用标准库，**要求 Python 3.7+**。
"""

import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import preflight  # noqa: E402
from board_core.review import testscope  # noqa: E402

MANUAL_LOGIN_STEP = "登录（用户在宿主内置浏览器里手动完成）"
PASSED_STATUSES = ("通过", "pass", "passed")
FAILED_STATUSES = ("未通过", "失败", "fail", "failed")
UNVERIFIABLE_STATUSES = ("无法判定", "blocked", "unverifiable")


def emit(stream, text):
    """输出。"""
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass


def emit_json(payload):
    emit(sys.stdout, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def parse_args(argv):
    parsed = {"feature": "", "project_dir": ""}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--feature" and index + 1 < len(argv):
            parsed["feature"] = argv[index + 1].strip()
            index += 2
            continue
        if token in ("--project-dir", "--project") and index + 1 < len(argv):
            parsed["project_dir"] = argv[index + 1].strip()
            index += 2
            continue
        index += 1
    return parsed


def resolve_project_dir(args):
    raw = (args.get("project_dir")
           or os.environ.get("PROJECT_DIR")
           or os.environ.get("PLUGIN_WORKSPACE") or "")
    if not raw:
        return None
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    workspace = os.environ.get("PLUGIN_WORKSPACE")
    if not workspace:
        return None
    return os.path.normpath(os.path.join(workspace, raw))


def read_json(path):
    if not os.path.isfile(path):
        return None
    try:
        handle = io.open(path, encoding="utf-8")
    except Exception:
        return None
    try:
        return json.load(handle)
    except Exception:
        return None
    finally:
        handle.close()


def recount(cases):
    passed = failed = skipped = blocked = 0
    for case in cases:
        if not isinstance(case, dict):
            skipped += 1
            continue
        status = (case.get("status") or "").strip().lower()
        if status in PASSED_STATUSES:
            passed += 1
        elif status in FAILED_STATUSES:
            failed += 1
        elif status in UNVERIFIABLE_STATUSES:
            blocked += 1
        else:
            skipped += 1
    return {"total": len(cases), "passed": passed, "failed": failed,
            "skipped": skipped, "blocked": blocked}


def validate_script_evidence(feature_dir, payload):
    """重算前校验清单/脚本/结果三方与注册 hash；只读，不改证据。"""
    metadata = read_json(os.path.join(feature_dir, "review", "browser-script.json"))
    mode = read_json(os.path.join(feature_dir, "review", "evidence",
                                  "browser-mode.json"))
    if isinstance(mode, dict) and mode.get("mode") == "stepwise":
        return []  # 合法回退保留旧脚本，但本次结果来自逐步执行。
    if metadata is None:
        if isinstance(mode, dict) and mode.get("mode") == "script":
            return ["脚本模式缺少可解析的 browser-script.json，无法核对执行结果"]
        if os.path.isfile(os.path.join(feature_dir, "review", "browser-script.json")):
            return ["browser-script.json 损坏，无法核对脚本与执行结果"]
        return []  # 纯逐步模式没有脚本注册记录，沿用原有收尾口径。
    if not isinstance(metadata, dict):
        return ["browser-script.json 不是对象，无法核对脚本与执行结果"]

    status = preflight.browser_script_status(feature_dir)
    problems = list(status["problems"])
    case_map_path = metadata.get("caseMapPath") or os.path.join(
        feature_dir, "review", "browser-script-cases.json")
    case_map = read_json(case_map_path)
    if not isinstance(case_map, dict):
        problems.append("browser-script-cases.json 不存在或不是对象")
        return problems
    planned_payload = read_json(os.path.join(feature_dir, "review",
                                             "browser-cases.json"))
    planned = planned_payload.get("cases") if isinstance(planned_payload, dict) else None
    if not isinstance(planned, list):
        problems.append("browser-cases.json 不存在或 cases 不是列表")
        planned = []
    script_cases = case_map.get("scriptCases")
    if not isinstance(script_cases, list):
        problems.append("browser-script-cases.json 的 scriptCases 不是列表")
        script_cases = []
    if script_cases != metadata.get("scriptCases"):
        problems.append("browser-script-cases.json 与 browser-script.json 的 scriptCases 不一致")
    actual_script_cases = status.get("scriptCases") or []
    script_reconciliation = preflight.reconcile_case_names(script_cases,
                                                            actual_script_cases)
    if not script_reconciliation["ok"]:
        problems.append("注册 scriptCases 与权威副本 run(...) 名称对账不一致")
    planned_map = case_map.get("plannedCases")
    if not isinstance(planned_map, list):
        problems.append("browser-script-cases.json 的 plannedCases 不是列表")
    else:
        map_reconciliation = preflight.reconcile_case_names(planned, planned_map)
        if not map_reconciliation["ok"]:
            problems.append("browser-script-cases.json 的 plannedCases 与当前清单不一致")
    results = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        problems.append("browser-test.json 的 cases 不是列表")
        results = []
    reconciliation = preflight.reconcile_case_names(planned, script_cases, results)
    if reconciliation["missing"]:
        problems.append("清单有用例未进脚本：%s" % u"、".join(reconciliation["missing"]))
    if reconciliation["extra"]:
        problems.append("脚本用例未登记清单：%s" % u"、".join(reconciliation["extra"]))
    if reconciliation["missingResults"]:
        problems.append("清单用例缺少执行结果：%s" % u"、".join(reconciliation["missingResults"]))
    if reconciliation["extraResults"]:
        problems.append("执行结果不在清单中：%s" % u"、".join(reconciliation["extraResults"]))
    if reconciliation["missingScriptResults"]:
        problems.append("脚本用例缺少执行结果：%s" % u"、".join(reconciliation["missingScriptResults"]))
    if reconciliation["extraScriptResults"]:
        problems.append("执行结果不在脚本中：%s" % u"、".join(reconciliation["extraScriptResults"]))
    labels = {"plannedCases": "清单", "scriptCases": "脚本", "resultCases": "执行结果"}
    for source, names in reconciliation["duplicates"].items():
        if names:
            problems.append("%s存在重复用例：%s" % (labels[source], u"、".join(names)))
    return problems


def main(argv):
    args = parse_args(argv)
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        emit_json({"ok": False, "reason": "没给 feature（--feature 或 FEATURE_ID）"})
        return 1
    project_dir = resolve_project_dir(args)
    if not project_dir:
        emit_json({"ok": False,
                   "reason": "认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）"})
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        emit_json({"ok": False, "reason": "feature 目录不存在：%s" % feature_dir})
        return 1

    evidence_path = os.path.join(feature_dir, "review", "evidence",
                                 "browser-test.json")
    metadata_path = os.path.join(feature_dir, "review", "browser-script.json")
    payload = read_json(evidence_path)
    mode = read_json(os.path.join(feature_dir, "review", "evidence",
                                  "browser-mode.json"))
    stepwise = isinstance(mode, dict) and mode.get("mode") == "stepwise"
    if payload is None:
        if os.path.isfile(evidence_path) or (os.path.isfile(metadata_path)
                                             and not stepwise):
            emit_json({"ok": False, "found": os.path.isfile(evidence_path),
                       "counts": None, "manualStepsInjected": False,
                       "problems": ["browser-test.json 缺失、损坏或不是可解析 JSON，"
                                    "不能重算或注入证据"],
                       "warnings": ["校验未通过，browser-test.json 未作任何修改"]})
            return 1
        emit_json({"ok": True, "found": False, "counts": None,
                   "manualStepsInjected": False,
                   "warnings": ["browser-test.json 不存在或解析不了 —— "
                                "没跑就是没跑，不编造；报告里如实写「未执行」"]})
        return 0
    # payload 形状是任何模式下的第一道门禁；非对象、非列表、空 cases、
    # 非对象条目都不许靠“重算/注入”洗成成功证据。
    shape_problems = []
    if not isinstance(payload, dict):
        shape_problems.append("browser-test.json 不是对象")
    else:
        cases = payload.get("cases")
        if not isinstance(cases, list):
            shape_problems.append("browser-test.json 的 cases 不是列表")
        elif not cases:
            shape_problems.append("browser-test.json 的 cases 为空 —— 没有执行用例，不能重算或注入证据")
        else:
            for index, case in enumerate(cases):
                if not isinstance(case, dict):
                    shape_problems.append("browser-test.json 的 cases[%d] 不是对象" % index)
    if shape_problems:
        emit_json({"ok": False, "found": True, "counts": None,
                   "manualStepsInjected": False, "problems": shape_problems,
                   "warnings": ["校验未通过，browser-test.json 未作任何修改"]})
        return 1
    # 任何三方缺项/多项/重复或 hash 不一致都必须在改动 payload 前硬拦。
    validation_problems = validate_script_evidence(feature_dir, payload)
    if validation_problems:
        emit_json({"ok": False, "found": True, "counts": None,
                   "manualStepsInjected": False,
                   "problems": validation_problems,
                   "warnings": ["校验未通过，browser-test.json 未作任何修改"]})
        return 1

    warnings = []
    cases = payload["cases"]
    counts = recount(cases)
    changed = False
    for case in cases:
        status = (case.get("status") or "").strip().lower()
        if status in ("blocked", "unverifiable"):
            case["status"] = "无法判定"
            changed = True
    for key, value in counts.items():
        if payload.get(key) != value:
            payload[key] = value
            changed = True

    conditions = testscope.read_conditions(feature_dir)
    browser = conditions.get("browser") or {}
    injected = False
    manual = payload.get("manualSteps")
    manual = manual if isinstance(manual, list) else []
    has_manual = any((item or "").strip() for item in manual
                     if isinstance(item, type("")))
    if browser.get("manualLogin") and not has_manual:
        payload["manualSteps"] = [MANUAL_LOGIN_STEP]
        injected = True
        changed = True

    if changed:
        handle = io.open(evidence_path, "w", encoding="utf-8", newline="\n")
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        finally:
            handle.close()

    emit_json({"ok": True, "found": True, "counts": counts,
               "manualStepsInjected": injected, "warnings": warnings})
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        import traceback
        emit_json({"ok": False, "reason": "收尾出错：%s" % error})
        emit(sys.stderr, traceback.format_exc())
        raise SystemExit(1)