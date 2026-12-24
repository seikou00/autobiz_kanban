#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""E2E 节点（``test.e2e``）的准备入口：用例骨架 / 脚本计划草稿 / E2E 缺口。

从旧的 ``prepare_test.py`` 全量流程中抽出（旧入口默认 ``--stage all`` 仍
保持原行为）。``test.e2e`` 节点进入后调用本脚本（或
``prepare_test.py --stage e2e``）即可拿到：

- ``review/browser-cases.json``（按 PRD 验收标准 / 受影响页面派生骨架，已有不覆盖）
- ``review/browser-script-plan.json`` 与 ``review/browser-script-draft.spec.ts``
- ``review/prepare-gaps-e2e.json``（只含 E2E 类缺口）

本脚本只做静态准备：不编译、不起服务、不操作浏览器、不造数。
"""

import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
for _path in (ROOT, HOOKS_DIR):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from board_core.review import safewrite  # noqa: E402
from board_core.review import testselection  # noqa: E402
from board_core.review import uservisible  # noqa: E402
from board_core.review import skipped as review_skipped  # noqa: E402

try:
    import prepare_test as pt
except Exception:  # pragma: no cover
    from hooks import prepare_test as pt

E2E_GAP_IDS = {
    "browser-cases", "browser-cases.fields", "browser-cases.assertion",
    "browser-cases.focus", "test-data", "impact.menu",
    "browser.userVisibleOutput",
}
GAPS_E2E_NAME = "prepare-gaps-e2e.json"


def parse_args(argv):
    parsed = {"feature": "", "project_dir": "", "repo": "",
              "backend": "", "frontend": "", "refresh": False}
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
        if token == "--repo" and index + 1 < len(argv):
            parsed["repo"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--backend" and index + 1 < len(argv):
            parsed["backend"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--frontend" and index + 1 < len(argv):
            parsed["frontend"] = argv[index + 1].strip()
            index += 2
            continue
        if token == "--refresh":
            parsed["refresh"] = True
            index += 1
            continue
        index += 1
    return parsed


def _existing(feature_dir, *parts):
    return os.path.isfile(os.path.join(feature_dir, *parts))


def _record_browser_blocked(feature_dir, detail):
    """把「浏览器端到端没跑」写进 ``review/evidence/skipped-tests.json``。

    **为什么必须写** —— 不写的话，收工门禁看到「没有浏览器端到端证据」
    会当成漏跑，报告页也会显示成「未提供」；写清楚之后，报告里就是
    「未执行：被测项目不在本机」，这是事实，不是缺口。

    ``browserTest`` 不是门禁必需类，**只要写清原因**（门禁那套
    可核对的豁免依据只对门禁类别要求）；但仍带上 ``blockedBy``，
    方便后续节点一眼看出是「环境不满足」而不是「忘了跑」。
    """
    path = os.path.join(feature_dir, "review", "evidence", "skipped-tests.json")
    payload = {}
    try:
        with io.open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            payload = loaded
    except (IOError, OSError, ValueError):
        payload = {}
    blocked = payload.get("blockedClasses")
    blocked = dict(blocked) if isinstance(blocked, dict) else {}
    record = blocked.get("browserTest")
    record = dict(record) if isinstance(record, dict) else {}
    record["reason"] = u"端到端未执行 —— %s" % detail
    refs = record.get("blockedBy")
    refs = list(refs) if isinstance(refs, list) else []
    ref = "code:%s" % review_skipped.REPO_UNAVAILABLE
    if ref not in refs:
        refs.append(ref)
    record["blockedBy"] = refs
    blocked["browserTest"] = record
    payload["blockedClasses"] = blocked
    cases = payload.get("cases")
    payload["cases"] = cases if isinstance(cases, list) else []
    try:
        safewrite.atomic_write_json(path, payload)
    except Exception:
        return False
    return True


def prepare_e2e(feature_dir, args):
    """E2E 节点静态准备 → 结果字典（可测）。"""
    refresh = bool(args.get("refresh"))
    prepared = []
    skipped = []
    targets = pt.load_targets(feature_dir)
    scope_path = os.path.join(feature_dir, "review", pt.SCOPE_NAME)
    scope = pt._read_json(scope_path)
    scope = scope if isinstance(scope, dict) else {}
    impact_path = os.path.join(feature_dir, "review", pt.IMPACT_NAME)
    impact = pt._read_json(impact_path)
    impact = impact if isinstance(impact, dict) else {}
    explored = targets.get("detected") if isinstance(targets.get("detected"), dict) else {}

    frontend_part = impact.get("frontend") if isinstance(impact.get("frontend"), dict) else {}
    pages = frontend_part.get("affectedPages") or []
    scope_backend = scope.get("backend") if isinstance(scope.get("backend"), dict) else {}
    scope_frontend = scope.get("frontend") if isinstance(scope.get("frontend"), dict) else {}
    backend_files = [item for item in (scope_backend.get("changedFiles") or [])
                     if isinstance(item, str)]
    frontend_changed = bool([item for item in (scope_frontend.get("changedFiles") or [])
                             if isinstance(item, str)])
    backend_repo = ((pt._target_path(targets, "backend") or {}).get("path") or "").strip()
    frontend_repo = ((pt._target_path(targets, "frontend") or {}).get("path") or "").strip()

    gaps_prev = pt._read_json(os.path.join(feature_dir, "review", pt.GAPS_NAME))
    uv_result = gaps_prev.get("userVisibleOutput") if isinstance(gaps_prev, dict) else None
    if not isinstance(uv_result, dict):
        uv_result = uservisible.detect(backend_repo, backend_files)
    browser = targets.get("browser") if isinstance(targets.get("browser"), dict) else {}
    has_e2e = frontend_changed or browser.get("userVisibleOutput") is True \
        or uv_result.get("visible") is True

    cases = []
    cases_path = os.path.join(feature_dir, "review", pt.CASES_NAME)
    if os.path.isfile(cases_path):
        skipped.append(u"%s（已有，不覆盖）" % pt.CASES_NAME)
        payload = pt._read_json(cases_path)
        cases = ((payload or {}).get("cases") or []) if isinstance(payload, dict) else []
    elif not has_e2e:
        skipped.append(u"%s（前端零改动且没有用户可见输出，这次没有端到端）" % pt.CASES_NAME)
    else:
        criteria = pt._acceptance_criteria(feature_dir)
        cases = pt._case_skeleton(pages, criteria)
        payload = {
            "note": u"自动生成的骨架 —— menu / actions / expected / data 要补；"
                    u"status 跑完再写。",
            "cases": cases,
        }
        if criteria:
            payload["note"] = (
                u"**按 PRD 的 %d 条验收标准派生**（不是按页面）—— "
                u"每条验收标准一条用例，断言要落到真实文本。"
                u"menu / actions / expected / data 要补；status 跑完再写。"
                % len(criteria))
        pt._write_text(cases_path, json.dumps(payload, ensure_ascii=False,
                                              indent=2, sort_keys=True) + u"\n")
        prepared.append(u"%s（骨架%s）" % (
            pt.CASES_NAME, u"，按 %d 条验收标准派生" % len(criteria)
            if criteria else u""))

    plan_paths = {}
    if _existing(feature_dir, "review", pt.PLAN_FILE) and not refresh:
        skipped.append(u"%s（已有，不覆盖）" % pt.PLAN_FILE)
    elif _existing(feature_dir, "review", pt.DRAFT_FILE) and not refresh:
        skipped.append(u"%s（已有，不覆盖）" % pt.DRAFT_FILE)
    else:
        plan_paths = pt._write_script_plan(
            feature_dir, cases, pages, frontend_repo, targets, explored)
        if plan_paths:
            prepared.append(u"%s（脚本计划）" % pt.PLAN_FILE)
            prepared.append(u"%s（脚本草稿）" % pt.DRAFT_FILE)

    selection = testselection.read(feature_dir)
    impact_backend = impact.get("backend") if isinstance(impact.get("backend"), dict) else {}
    impact_frontend = impact.get("frontend") if isinstance(impact.get("frontend"), dict) else {}
    auth_clues = impact_backend.get("authClues")
    if not isinstance(auth_clues, dict):
        auth_clues = gaps_prev.get("authClues") if isinstance(gaps_prev, dict) else None
    proxy_clues = impact_frontend.get("proxyClues")
    if not isinstance(proxy_clues, dict):
        proxy_clues = gaps_prev.get("proxyClues") if isinstance(gaps_prev, dict) else None
    all_gaps = pt.collect_gaps(
        targets, explored, scope, cases, uv_result,
        auth_clues=auth_clues, proxy_clues=proxy_clues,
        depth=scope.get("depth"), selection=selection, include_e2e=True,
    )
    gaps = [item for item in all_gaps
            if isinstance(item, dict) and item.get("id") in E2E_GAP_IDS]

    # ── 前端/后端不在本机 → 端到端如实记「未执行」 ────────────────────────
    #
    # **端到端需要真的把页面跑起来** —— 前端服务得起、后端要通、数据要连。
    # 被测项目不在本机时这些都做不到。与其让脚本去连一个不存在的地址、
    # 然后截出一堆空态截图当「跑过了」，不如**现在就如实记未执行**。
    unavailable = []
    for section, label in (("frontend", u"前端"), ("backend", u"后端")):
        path = (pt._target_path(targets, section) or {}).get("path") or ""
        path = path.strip()
        if path and not os.path.isdir(path):
            unavailable.append((section, label, path))
    if unavailable:
        detail = u"；".join(u"%s仓库不在本机（%s）" % (label, path)
                            for _, label, path in unavailable)
        _record_browser_blocked(feature_dir, detail)
        prepared.append(u"skipped-tests.json（记 browserTest 未执行）")
        skipped.append(u"端到端未执行 —— %s" % detail)

    gaps_payload = {
        "preparedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "feature": args.get("feature") or u"",
        "stage": "e2e",
        "prepared": prepared,
        "skipped": skipped,
        "gaps": gaps,
        "userVisibleOutput": uv_result,
        "testNodesSummary": testselection.summary(selection),
        "notes": [
            u"E2E 准备只生成用例/脚本骨架与 E2E 缺口；用例定稿、数据探索/造数、"
            u"模式探测、脚本回放与截图证据都在 test.e2e 节点内完成。",
        ],
    }
    gaps_path = os.path.join(feature_dir, "review", GAPS_E2E_NAME)
    safewrite.atomic_write_json(gaps_path, gaps_payload)
    prepared.append(GAPS_E2E_NAME)
    return {
        "stage": "e2e",
        "targets": targets,
        "explored": explored,
        "scope": scope,
        "impact": impact,
        "cases": cases,
        "gaps": gaps,
        "selection": selection,
        "userVisibleOutput": uv_result,
        "prepared": prepared,
        "skipped": skipped,
        "paths": {"gaps": gaps_path},
    }


def main(argv=None):
    args = parse_args(list(sys.argv[1:] if argv is None else argv))
    feature = args.get("feature") or os.environ.get("FEATURE_ID") or ""
    if not feature:
        sys.stderr.write("[prepare_e2e] 没给 feature（--feature 或 FEATURE_ID）\n")
        return 1
    project_dir = pt.resolve_project_dir(args)
    if not project_dir:
        sys.stderr.write("[prepare_e2e] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）\n")
        return 1
    feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
    if not os.path.isdir(feature_dir):
        sys.stderr.write("[prepare_e2e] feature 目录不存在：%s\n" % feature_dir)
        return 1
    result = prepare_e2e(feature_dir, args)
    sys.stdout.write("E2E 准备完成（没跑任何测试）：\n")
    for item in result.get("prepared") or []:
        sys.stdout.write(u"  · %s\n" % item)
    for item in result.get("skipped") or []:
        sys.stdout.write(u"  · %s\n" % item)
    gaps = result.get("gaps") or []
    if gaps:
        sys.stdout.write(u"\n还差 %d 处 E2E 要补：\n" % len(gaps))
        for item in gaps:
            sys.stdout.write(u"  · %s\n" % (item.get("ask") or u""))
    sys.stdout.write(u"\nE2E 缺口已落盘：%s\n" % (result.get("paths") or {}).get("gaps"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
