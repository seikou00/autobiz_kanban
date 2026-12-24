# -*- coding: utf-8 -*-
"""场景覆盖与截图核对门禁冒烟。

覆盖本轮四个问题对应的确定性门禁：

1. 每个场景都要有独立数据项 + 独立探测/造数记录（禁止共用一份数据）；
2. 被动波及页面（collateral）必须有用例、造数和真实 assertion，不能只截图；
3. 用例骨架为波及页面补用例；
4. 每张结果截图都要写 shotReview 并核对场景/页面/文件；不符截图与孤儿截图由
   hooks/prune_shots.py 清理。
"""

import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from board_core.review import impact, preflight  # noqa: E402
from hooks import prepare_test  # noqa: E402

FAILURES = []


def report(label, ok, extra=""):
    print("  %s %s%s" % ("[OK]" if ok else "[!!]", label,
                         ("  -- " + extra) if extra else ""))
    if not ok:
        FAILURES.append(label)


def write_json(path, payload):
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def write_text(path, text):
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    with io.open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def write_png(path):
    directory = os.path.dirname(path)
    if not os.path.isdir(directory):
        os.makedirs(directory)
    width = height = 64

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body
                + struct.pack(">I", zlib.crc32(body) & 0xffffffff))

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * width for _ in range(height))
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw))
           + chunk(b"IEND", b""))
    with io.open(path, "wb") as handle:
        handle.write(png)


def feature_dir(base, feature="F-1"):
    path = os.path.join(base, ".autobizdevops", "features", feature)
    os.makedirs(os.path.join(path, "review", "evidence"))
    write_json(os.path.join(path, "review", "test-targets.json"),
               {"browser": {"enabled": True}})
    return path


def messages(problems):
    return u"；".join(item.get("message") or u"" for item in problems)


# ── 1. 影响分析 direct / collateral + 用例骨架 ───────────────────────────


def scenario_impact_kind_and_skeleton():
    print("1) 影响分析 direct/collateral 与波及页面用例骨架")
    repo = tempfile.mkdtemp(prefix="smoke-impact-kind-")
    try:
        write_text(os.path.join(repo, "src", "api", "staff.js"),
                   u"export function exportStaff(){ return request.post('/staff/export', {}); }\n")
        write_text(os.path.join(repo, "src", "views", "staff", "list.vue"),
                   u"<script>import { exportStaff } from '@/api/staff';</script>\n")
        write_text(os.path.join(repo, "src", "views", "staff", "other.vue"),
                   u"<script>import { exportStaff } from '@/api/staff';</script>\n")
        pages, _notes = impact.analyze_frontend(
            repo, ["src/views/staff/list.vue"], ["/staff/export"], contents={})
        by_file = {item.get("componentFile"): item for item in pages}
        direct = by_file.get("src/views/staff/list.vue") or {}
        other = by_file.get("src/views/staff/other.vue") or {}
        report("直接改动的页面标 impactKind=direct / collateral=false",
               direct.get("impactKind") == "direct"
               and direct.get("collateral") is False,
               str(direct.get("impactKind")))
        report("后端接口调用链带到的页面标 impactKind=collateral / collateral=true",
               other.get("impactKind") == "collateral"
               and other.get("collateral") is True,
               str(other.get("impactKind")))

        skeleton = prepare_test._case_skeleton(
            [{"page": "/main", "impactKind": "direct"},
             {"page": "/side", "impactKind": "collateral", "collateral": True}],
            [{"id": "AC-1", "text": "主流程正确"}])
        names = [case.get("name") for case in skeleton]
        report("有验收标准时仍追加被动波及页面用例",
               len(skeleton) == 2 and u"波及页面：/side" in names,
               u" | ".join(names))
        side = [case for case in skeleton if case.get("collateral")][0]
        report("波及页面用例带 criteria=[] / impactPage / collateral / source=impact",
               side.get("criteria") == [] and side.get("impactPage") == "/side"
               and side.get("collateral") is True and side.get("source") == "impact"
               and side.get("page") == "/side",
               json.dumps(side, ensure_ascii=False))
    finally:
        shutil.rmtree(repo, ignore_errors=True)


# ── 2. 每个场景独立数据项与独立探测记录 ──────────────────────────────────


def _coverage_fixture(base, cases, data_items, probe_items):
    path = feature_dir(base)
    write_json(os.path.join(path, "review", "browser-cases.json"),
               {"cases": cases})
    write_json(os.path.join(path, "review", "test-data.json"),
               {"data": data_items})
    write_json(os.path.join(path, "review", "evidence", "data-probe.json"),
               {"data": probe_items})
    return path


def scenario_data_coverage():
    print("2) 场景数据覆盖门禁（不得只探测/造数一种场景）")
    base = tempfile.mkdtemp(prefix="smoke-data-cover-")
    try:
        path = _coverage_fixture(
            os.path.join(base, "shared"),
            [{"id": "C1", "name": "场景一", "data": "D1"},
             {"id": "C2", "name": "场景二", "data": "D1"}],
            [{"id": "D1", "name": "数据", "how": "查"}],
            [{"id": "D1", "query": "select 1", "rows": 1}])
        problems = preflight.check_scenario_data_coverage(path)
        report("两条用例共用同一 data id → 被拦",
               any("共用" in (item.get("message") or "")
                   for item in problems),
               messages(problems))

        path = _coverage_fixture(
            os.path.join(base, "missing-probe"),
            [{"id": "C1", "name": "场景一", "data": "D1"},
             {"id": "C2", "name": "场景二", "data": "D2"}],
            [{"id": "D1", "name": "数据一", "how": "查"},
             {"id": "D2", "name": "数据二", "how": "查"}],
            [{"id": "D1", "query": "select 1", "rows": 1}])
        problems = preflight.check_scenario_data_coverage(path)
        report("第二个场景没有独立 probe 记录 → 被拦",
               any("D2" in (item.get("message") or "")
                   and "独立的探测/造数记录" in (item.get("message") or "")
                   for item in problems),
               messages(problems))

        path = _coverage_fixture(
            os.path.join(base, "ok"),
            [{"id": "C1", "name": "场景一", "data": "D1"},
             {"id": "C2", "name": "场景二", "data": "D2"},
             {"id": "C3", "name": "接口契约", "data": "",
              "dataIndependent": True}],
            [{"id": "D1", "name": "数据一", "how": "查"},
             {"id": "D2", "name": "数据二", "how": "查"}],
            [{"id": "D1", "query": "select 1", "rows": 1},
             {"id": "D2", "query": "select 2", "rows": 1}])
        problems = preflight.check_scenario_data_coverage(path)
        report("每个场景独立 data id + 独立 probe → 放行",
               not problems, messages(problems))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 3. 被动波及页面覆盖门禁 ──────────────────────────────────────────────


def scenario_collateral_coverage():
    print("3) 被动波及页面覆盖门禁")
    base = tempfile.mkdtemp(prefix="smoke-collateral-")
    try:
        path = feature_dir(base)
        write_json(os.path.join(path, "review", "impact-analysis.json"), {
            "frontend": {"affectedPages": [
                {"page": "/main", "menu": "主菜单", "impactKind": "direct",
                 "collateral": False, "source": "agent"},
                {"page": "/side", "menu": "侧菜单", "impactKind": "collateral",
                 "collateral": True, "source": "agent"},
            ]}})
        write_json(os.path.join(path, "review", "browser-cases.json"), {
            "cases": [{"id": "C1", "name": "主场景", "page": "/main",
                       "menu": "主菜单", "actions": ["点查询"],
                       "expected": "有数据", "assertion": "真实文本",
                       "focus": "改动点", "data": "D1"}]})
        problems = preflight.check_impact_page_coverage(path)
        report("波及页面完全没有用例 → 被拦",
               any("/side" in (item.get("message") or "")
                   and "没有任何端到端用例覆盖" in (item.get("message") or "")
                   for item in problems),
               messages(problems))

        write_json(os.path.join(path, "review", "browser-cases.json"), {
            "cases": [
                {"id": "C1", "name": "主场景", "page": "/main",
                 "menu": "主菜单", "actions": ["点查询"],
                 "expected": "有数据", "assertion": "真实文本",
                 "focus": "改动点", "data": "D1"},
                {"id": "C2", "name": "波及页面：/side", "page": "/side",
                 "impactPage": "/side", "collateral": True,
                 "criteria": [], "menu": "侧菜单", "actions": ["点查询"],
                 "expected": "有数据", "data": "",
                 "dataIndependent": True, "dataNote": "不想造数",
                 "focusNote": "只截图"}]})
        problems = preflight.check_impact_page_coverage(path)
        report("波及页面用例 dataIndependent 绕开造数 → 被拦",
               any("dataIndependent" in (item.get("message") or "")
                   for item in problems),
               messages(problems))

        write_json(os.path.join(path, "review", "browser-cases.json"), {
            "cases": [
                {"id": "C1", "name": "主场景", "page": "/main",
                 "menu": "主菜单", "actions": ["点查询"],
                 "expected": "有数据", "assertion": "真实文本",
                 "focus": "改动点", "data": "D1"},
                {"id": "C2", "name": "波及页面：/side", "page": "/side",
                 "impactPage": "/side", "collateral": True,
                 "criteria": [], "menu": "侧菜单", "actions": ["点查询"],
                 "expected": "有数据", "focus": "侧表字段",
                 "data": "D2"}]})
        problems = preflight.check_impact_page_coverage(path)
        report("波及页面用例没写 assertion → 被拦",
               any("没写 assertion" in (item.get("message") or "")
                   for item in problems),
               messages(problems))

        write_json(os.path.join(path, "review", "browser-cases.json"), {
            "cases": [
                {"id": "C1", "name": "主场景", "page": "/main",
                 "menu": "主菜单", "actions": ["点查询"],
                 "expected": "有数据", "assertion": "真实文本",
                 "focus": "改动点", "data": "D1"},
                {"id": "C2", "name": "波及页面：/side", "page": "/side",
                 "impactPage": "/side", "collateral": True,
                 "criteria": [], "menu": "侧菜单", "actions": ["点查询"],
                 "expected": "列表有数据", "assertion": "侧表真实字段",
                 "focus": "侧表字段", "data": "D2"}]})
        problems = preflight.check_impact_page_coverage(path)
        report("波及页面用例有独立数据与真实断言 → 放行",
               not problems, messages(problems))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 4. 截图核对与清理 ────────────────────────────────────────────────────


def _shot_fixture(base, cases, results, extra_files=()):
    path = feature_dir(base)
    write_json(os.path.join(path, "review", "browser-cases.json"),
               {"cases": cases})
    write_json(os.path.join(path, "review", "evidence", "browser-test.json"),
               {"cases": results})
    shots_dir = os.path.join(path, "review", "evidence", "screenshots")
    write_png(os.path.join(shots_dir, "a.png"))
    for rel in extra_files:
        write_png(os.path.join(path, "review", "evidence", *rel.split("/")))
    return path


def scenario_shot_review_and_prune():
    print("4) 截图核对（shotReview）与 prune_shots 清理")
    base = tempfile.mkdtemp(prefix="smoke-shot-review-")
    try:
        case = {"id": "C1", "name": "用例一", "menu": "菜单",
                "page": "/staff/list", "actions": ["点击"], "expected": "有结果",
                "assertion": "真实文本", "data": "D1", "status": "通过",
                "focus": "导出"}
        base_result = {"name": "用例一", "status": "通过",
                       "page": "/staff/list", "shot": "screenshots/a.png",
                       "focus": "导出", "dataRows": 3,
                       "readyEvidence": {"ready": True, "overlayClosed": True,
                                         "focusReached": True}}
        valid_review = {"case": "用例一", "shot": "screenshots/a.png",
                        "page": "/staff/list", "scenario": "列表显示真实数据",
                        "observed": "表格里看到 3 条真实业务记录",
                        "matchesScenario": True}

        path = _shot_fixture(os.path.join(base, "missing"),
                             [case], [dict(base_result)])
        problems = preflight.check_e2e_scope_alignment(path)
        report("结果有截图却没写 shotReview → 被拦",
               any("shotReview" in (item.get("message") or "")
                   and "没有 shotReview" in (item.get("message") or "")
                   for item in problems),
               messages(problems))

        wrong_case = dict(valid_review)
        wrong_case["case"] = "别的用例"
        path = _shot_fixture(os.path.join(base, "wrong-case"),
                             [case],
                             [dict(base_result, shotReview=wrong_case)])
        problems = preflight.check_e2e_scope_alignment(path)
        report("shotReview.case 与本用例对不上 → 被拦",
               any("对不上" in (item.get("message") or "")
                   for item in problems), messages(problems))

        wrong_page = dict(base_result)
        wrong_page["page"] = "/other/page"
        path = _shot_fixture(os.path.join(base, "wrong-page"),
                             [case],
                             [dict(base_result, page="/other/page",
                                   shotReview=valid_review)])
        problems = preflight.check_e2e_scope_alignment(path)
        report("结果 page 与用例清单不一致 → 被拦",
               any("page=/other/page" in (item.get("message") or "")
                   and "不一致" in (item.get("message") or "")
                   for item in problems), messages(problems))

        wrong_focus = dict(base_result)
        wrong_focus["focus"] = "另一个字段"
        path = _shot_fixture(os.path.join(base, "wrong-focus"),
                             [case],
                             [dict(base_result, focus="另一个字段",
                                   shotReview=valid_review)])
        problems = preflight.check_e2e_scope_alignment(path)
        report("结果 focus 与用例清单不一致 → 被拦",
               any("focus=" in (item.get("message") or "")
                   and "不一致" in (item.get("message") or "")
                   for item in problems), messages(problems))

        rejected = dict(valid_review)
        rejected["matchesScenario"] = False
        path = _shot_fixture(os.path.join(base, "rejected"),
                             [case], [dict(base_result, shotReview=rejected)])
        problems = preflight.check_e2e_scope_alignment(path)
        report("matchesScenario=false → 被拦并要求清理",
               any("不符" in (item.get("message") or "")
                   and "不得保留" in (item.get("message") or "")
                   for item in problems), messages(problems))

        orphan_path = _shot_fixture(
            os.path.join(base, "orphan"), [case],
            [dict(base_result, shotReview=valid_review)],
            extra_files=("screenshots/orphan.png",))
        problems = preflight.check_e2e_scope_alignment(orphan_path)
        report("未被引用的孤儿截图 → 被拦",
               any("没有被任何用例结果引用" in (item.get("message") or "")
                   for item in problems), messages(problems))

        duplicate_case = {"id": "C2", "name": "用例二", "menu": "菜单",
                          "page": "/staff/list", "actions": ["点击"],
                          "expected": "有结果", "assertion": "真实文本",
                          "data": "D2", "status": "通过", "focus": "导出"}
        dup_result = {"name": "用例二", "status": "通过",
                      "page": "/staff/list", "shot": "screenshots/a.png",
                      "focus": "导出", "dataRows": 3,
                      "readyEvidence": {"ready": True, "overlayClosed": True,
                                        "focusReached": True},
                      "shotReview": {"case": "用例二",
                                     "shot": "screenshots/a.png",
                                     "page": "/staff/list",
                                     "scenario": "列表显示真实数据",
                                     "observed": "看到 3 条记录",
                                     "matchesScenario": True}}
        path = _shot_fixture(os.path.join(base, "dup"), [case, duplicate_case],
                             [dict(base_result, shotReview=valid_review),
                              dup_result])
        problems = preflight.check_e2e_scope_alignment(path)
        report("两条用例共用同一张截图 → 被拦",
               any("共用同一张截图" in (item.get("message") or "")
                   for item in problems), messages(problems))

        valid_path = _shot_fixture(
            os.path.join(base, "valid"), [case],
            [dict(base_result, shotReview=valid_review)],
            extra_files=("explore/01.png",))
        problems = preflight.check_e2e_scope_alignment(valid_path)
        report("shotReview 齐全且一致 → 截图核对放行",
               not any("shotReview" in (item.get("message") or "")
                       or "截图" in (item.get("message") or "")
                       and "孤儿" in (item.get("message") or "")
                       for item in problems),
               messages(problems))

        # prune：清理孤儿 + explore，保留被有效用例引用的截图；dry-run 不删。
        before = set(os.listdir(os.path.join(valid_path, "review", "evidence",
                                             "screenshots")))
        # valid_path = <project>/.autobizdevops/features/F-1
        project = os.path.dirname(valid_path)  # .../features
        project = os.path.dirname(project)     # .../.autobizdevops
        project = os.path.dirname(project)     # <project>
        result = subprocess.run(
            [sys.executable, os.path.join(ROOT, "hooks", "prune_shots.py"),
             "--feature", "F-1", "--project-dir", project, "--dry-run"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        ok = result.returncode == 0 and b"explore/01.png" in result.stdout
        after_dry = set(os.listdir(os.path.join(
            valid_path, "review", "evidence", "screenshots")))
        report("--dry-run 只列出待清理项、不删除文件",
               ok and after_dry == before,
               result.stdout.decode("utf-8", "replace"))

        result = subprocess.run(
            [sys.executable, os.path.join(ROOT, "hooks", "prune_shots.py"),
             "--feature", "F-1", "--project-dir", project],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        explore_gone = not os.path.exists(os.path.join(
            valid_path, "review", "evidence", "explore", "01.png"))
        shot_kept = os.path.exists(os.path.join(
            valid_path, "review", "evidence", "screenshots", "a.png"))
        report("prune_shots 清理 explore 截图并保留有效引用截图",
               result.returncode == 0 and explore_gone and shot_kept,
               result.stdout.decode("utf-8", "replace"))

    finally:
        shutil.rmtree(base, ignore_errors=True)


def scenario_prune_rejected_exact():
    print("5) prune_shots 删除 matchesScenario=false 截图（保持产物不变）")
    base = tempfile.mkdtemp(prefix="smoke-prune-rej-")
    try:
        case = {"id": "C1", "name": "用例一", "menu": "菜单",
                "page": "/staff/list", "actions": ["点击"], "expected": "有结果",
                "assertion": "真实文本", "data": "D1", "status": "通过",
                "focus": "导出"}
        result = {"name": "用例一", "status": "通过", "page": "/staff/list",
                  "shot": "screenshots/a.png", "focus": "导出", "dataRows": 3,
                  "readyEvidence": {"ready": True, "overlayClosed": True,
                                    "focusReached": True},
                  "shotReview": {"case": "用例一",
                                 "shot": "screenshots/a.png",
                                 "page": "/staff/list", "scenario": "列表有数据",
                                 "observed": "实际是空页面", "matchesScenario": False}}
        path = _shot_fixture(base, [case], [result],
                             extra_files=("screenshots/orphan.png",))
        shot_path = os.path.join(path, "review", "evidence", "screenshots",
                                 "a.png")
        orphan_path = os.path.join(path, "review", "evidence", "screenshots",
                                   "orphan.png")
        process = subprocess.run(
            [sys.executable, os.path.join(ROOT, "hooks", "prune_shots.py"),
             "--feature", "F-1", "--project-dir", base],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = process.stdout.decode("utf-8", "replace")
        browser_test = os.path.join(path, "review", "evidence",
                                    "browser-test.json")
        with io.open(browser_test, "r", encoding="utf-8") as handle:
            after_payload = json.load(handle)
        report("prune_shots 删除不符截图与孤儿截图",
               process.returncode == 0 and not os.path.exists(shot_path)
               and not os.path.exists(orphan_path),
               output)
        report("prune_shots 不改 browser-test.json（仍保留指向以便门禁点名）",
               after_payload.get("cases") == [result],
               json.dumps(after_payload, ensure_ascii=False)[:160])
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main():
    scenario_impact_kind_and_skeleton()
    scenario_data_coverage()
    scenario_collateral_coverage()
    scenario_shot_review_and_prune()
    scenario_prune_rejected_exact()
    print("")
    if FAILURES:
        print("FAILED %d: %s" % (len(FAILURES), u"；".join(FAILURES)))
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
