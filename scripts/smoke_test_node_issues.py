# -*- coding: utf-8 -*-
"""**测试节点门禁的真跑冒烟** —— 每个坑造一个真实场景，逐个跑一遍。

不跑夹具、不看「单测全绿」—— **直接调真模块**，看它到底拦不拦：

1. **401 混判** —— 令牌过期与签名错误必须分成两类：
   ``401 + login_info`` → 令牌过期；``401 + signature verify error`` → 签名错误；
2. **200 + 空数据被当成通过** —— ``success=true`` 但 ``result`` 全 null：
   必须单独分类成「查询条件命不中」，不能判成认证问题；
3. **版本回归测试首轮「0 差异」假绿** —— 新旧两侧都查不到数据：
   ``diffs`` 不能是空的「一致」，必须算未完成并写清原因；
4. **版本回归测试 worktree 残留** —— 上一轮崩溃留下的未登记非空目录：
   下次应当自动清理，而不是报「拒绝覆盖」把整轮打掉；
5. **停服务时机** —— 收工检查没跑过就停服务：应当拒绝停；
   收工检查跑过之后：应当放行；
6. **日期控件直接赋值** —— ``fill('#date', ...)`` 应当被静态校验拦下；
7. **枚举字段传中文** —— ``propType: "月日均"`` 应当被静态校验拦下；
8. **页面操作序列没跨阶段传下来** —— 用例操作里没有数据项的筛选项：
   应当被点名（阶段隔离导致有效发现传递丢失）；
9. **第二轮补口的三个新门禁** —— 页面操作序列与 ``pageStep`` 从警告升到**错误级**、
   ``ab-cases.json`` 请求体里的枚举字段传中文、版本回归测试空对空在**收工**硬拦；
   每个门禁都跑「命中 / 显式豁免 / 只写 true 不写原因」三种情况 ——
   **豁免不是后门**；
10. **真实入口跑一遍** —— 用 ``hooks/preflight_check.py``（开跑前 + ``--finish``）
    在临时 feature 目录上真跑，确认新门禁确实挂在两个入口上、且不会把检查器跑挂；
    页面序列那两条还要在**启用浏览器端到端**的目录上再跑一遍 ——
    不开浏览器时 ``check_test_data`` / ``check_browser_cases`` 一条都不查；
11. **版本回归测试参数对实测事实（事前拦）** —— 用例参数要与数据阶段的 ``pageRequest`` /
    ``filterOptions`` / ``frontendFilters`` 对得上：命中、豁免、只写 true 不写原因、
    以及各种不该误伤的情况（日期参数、路径配不上、不可造数据项、没有实测记录）；
12. **前置检查入口** —— 参数齐不齐、前置不齐时退出码与落盘、``--finish`` 落
    ``finish-check.json`` 标记；两次检查写同一个文件，靠 ``runKind`` 分清是哪一轮
    （报告页也要标出来）；
13. **测试运行器入口** —— 参数校验与「认不出代码仓库就拒跑」；
    **草稿浏览器脚本不许注册**（空壳跑通了就是假绿）；
14. **验收自动化** —— 用例收集、机器判定（全通过 → 通过 / 有失败 → 未通过 /
    混跳过 → 无证据 / 无关联 → 无证据）、追溯校验与「改了却没被覆盖的文件」；
15. **探针空结果 ↔ 数据阶段结论矛盾** —— 数据阶段验证过有数据、探针却返回空 →
    **升级成错误级**（两个产物不可能同时为真）；参数对不上或没有事实可比 → 只给警告；
16. **免责性结论必须附可复现观测** —— 命中免责性措辞却不给状态码 / 退出码 /
    产物路径 → 提醒（只提醒不拒收）；
17. **探针产物 ↔ 版本回归测试产物矛盾要机器点名** —— 同一接口两处状态码或有无数据对不上 →
    点名；
18. **数据 → 端到端的传递链** —— 「某筛选项有数据」这条发现要真的一路传到端到端：
    数据项的 ``pageStep``、查数证据 ``filterRows > 0``、用例 ``actions`` 对得上、
    结果 ``dataRows >= 1`` —— 四环缺一环就断，逐环验证断点会被错误级拦下；
19. **阶段 4 的只读输入口径一致** —— 总控的阶段契约表与阶段技能自己的「只读输入」
    表必须一致（口径不一致 = 交接随机失效）；
20. **命令写法与流程记录读取** —— 宿主会拒掉 `cd … && … | tail` 这类复合语法，
    各 test 节点技能文档必须写明「一条命令一件事」；``flow.json`` 的 ``sections``
    是数组，读它必须走 ``hooks/flow_sections.py``（真跑一遍）。

跑法（插件根目录）::

    py -3 scripts/smoke_test_node_issues.py
"""

import base64
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from board_core.review import abcompare, finishgate, httpresp, probe  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "save_browser_script", os.path.join(ROOT, "hooks", "save_browser_script.py"))
save_browser_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(save_browser_script)

_spec = importlib.util.spec_from_file_location(
    "run_test_pipeline", os.path.join(ROOT, "hooks", "run_test_pipeline.py"))
run_test_pipeline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run_test_pipeline)

PASSED = []


def write_text(path, text):
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    handle = io.open(path, "w", encoding="utf-8", newline="\n")
    try:
        handle.write(text)
    finally:
        handle.close()


def write_json(path, payload):
    write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def report(name, ok, detail=""):
    PASSED.append(ok)
    print("%s %s" % ("OK " if ok else "!! ", name))
    if detail:
        for line in detail.splitlines()[:6]:
            print("      | %s" % line)


def make_jwt(exp):
    payload = base64.urlsafe_b64encode(
        json.dumps({"exp": exp}).encode("utf-8")).decode("ascii").rstrip("=")
    return "header.%s.signature" % payload


# ── 1 & 2：401 三分 + 200 空业务体 ──────────────────────────────────────


def scenario_auth_and_empty():
    # **令牌过期**：JWT 的 exp 已过。
    expired = make_jwt(int(time.time()) - 60)
    outcome, classification, blocked = probe._classify(
        401, json.dumps({"error": "login_info expired"}), "", False, 200,
        token=expired)
    report(u"401 + login_info → 令牌过期（不是签名错误）",
           classification == "token-expired" and blocked == "env:auth:token-expired",
           u"classification=%s blockedBy=%s" % (classification, blocked))

    outcome, classification, blocked = probe._classify(
        401, json.dumps({"error": "signature verify error"}), "", False, 200)
    report(u"401 + signature verify error → 签名错误",
           classification == "signature" and blocked == "env:auth:signature",
           u"classification=%s blockedBy=%s" % (classification, blocked))

    # **没有 token 也没有指纹** → 不猜。
    outcome, classification, blocked = probe._classify(
        401, json.dumps({"error": "whatever"}), "", False, 200)
    report(u"401 认不出成因 → 普通未授权（不猜是哪一类）",
           classification == "unauthorized" and blocked == "env:auth:unauthorized",
           u"classification=%s" % classification)

    # **200 + success + result 全 null** —— 业务成功但没查到数据。
    body = json.dumps({"success": True, "result": {"a": None, "b": None},
                       "errorCode": "SUC0000"})
    outcome, classification, blocked = probe._classify(200, body, "", False, 200)
    report(u"200 + result 全 null → 单独分类「空业务数据」，不判认证问题",
           outcome == "pass" and classification == "empty-result" and not blocked,
           u"outcome=%s classification=%s blockedBy=%r" % (outcome, classification, blocked))

    # **200 + 有数据** → 正常通过。
    body = json.dumps({"success": True, "result": {"comment": "表现一般"}})
    outcome, classification, blocked = probe._classify(200, body, "", False, 200)
    report(u"200 + 有真实数据 → 正常通过",
           outcome == "pass" and classification == "readonly-ok",
           u"classification=%s" % classification)


# ── 3：版本回归测试首轮「0 差异」假绿 ────────────────────────────────────────────


def scenario_ab_false_green():
    empty = json.dumps({"success": True, "result": {"a": None}})
    item = {
        "name": "客群查询", "method": "POST", "path": "/focusone/query",
        "oldStatus": 200, "newStatus": 200,
        "oldStatuses": [200], "newStatuses": [200],
        "oldSuccessCount": 3, "newSuccessCount": 3,
        "oldExpectMatched": True, "newExpectMatched": True,
        "expectStatus": 200,
        "oldError": "", "newError": "",
        "bodyDiffFields": [], "bodyDiffDetails": [], "bodyDiffTotal": 0,
        "bothEmpty": True,
        "oldBusinessState": httpresp.business_state(empty),
        "newBusinessState": httpresp.business_state(empty),
    }
    problems = abcompare._comparison_problems(item)
    hit = any(u"假绿" in text for text in problems)
    report(u"版本回归测试两侧都空数据 → 判未完成并写清「假绿」", hit,
           u"problems=%s" % u"；".join(problems))

    payload = abcompare.build_payload([item])
    report(u"版本回归测试两侧都空数据 → outcome 不是「完成」",
           payload.get("outcome") != abcompare.OUTCOME_DONE,
           u"outcome=%s" % payload.get("outcome"))

    # **有真实数据且一致** → 正常完成。
    filled = dict(item)
    filled["bothEmpty"] = False
    filled["oldBusinessState"] = httpresp.business_state(
        json.dumps({"success": True, "result": {"c": "表现一般"}}))
    filled["newBusinessState"] = filled["oldBusinessState"]
    payload = abcompare.build_payload([filled])
    report(u"版本回归测试两侧都有真实数据且一致 → 正常完成",
           payload.get("outcome") == abcompare.OUTCOME_DONE
           and not payload.get("diffs"),
           u"outcome=%s diffs=%s" % (payload.get("outcome"), payload.get("diffs")))

    # **确实没有业务数据的端点** → 显式豁免后不算假绿。
    waived = dict(item)
    waived["allowEmptyResult"] = True
    payload = abcompare.build_payload([waived])
    report(u"版本回归测试两侧都空但显式豁免 → 正常完成",
           payload.get("outcome") == abcompare.OUTCOME_DONE,
           u"outcome=%s" % payload.get("outcome"))


# ── 4：版本回归测试 worktree 残留 ─────────────────────────────────────────────────


def scenario_worktree_residue():
    base = tempfile.mkdtemp(prefix="ab-residue-")
    try:
        dest = os.path.join(base, ".autobiz-ab-F1")
        os.makedirs(dest)
        # **上一轮崩溃留下的非空残留**：目录里有 worktree 的 .git 标记文件。
        with io.open(os.path.join(dest, ".git"), "w", encoding="utf-8") as handle:
            handle.write("gitdir: %s/.git/worktrees/focusone\n"
                         % base.replace("\\", "/"))
        with io.open(os.path.join(dest, "leftover.java"), "w",
                     encoding="utf-8") as handle:
            handle.write("class LeftOver {}\n")

        cleared = abcompare._clear_stale_worktree(dest, base)
        report(u"版本回归测试未登记的非空残留目录 → 自动清理",
               cleared and not os.path.exists(dest),
               u"cleared=%s exists=%s" % (cleared, os.path.exists(dest)))

        # **不是插件落点的同名目录** → 绝不删。
        other = os.path.join(base, "not-autobiz-dir")
        os.makedirs(other)
        with io.open(os.path.join(other, ".git"), "w", encoding="utf-8") as handle:
            handle.write("gitdir: %s/.git/worktrees/other\n" % base.replace("\\", "/"))
        cleared_other = abcompare._clear_stale_worktree(other, base)
        report(u"不是插件落点的目录 → 拒绝删除（不误伤用户目录）",
               not cleared_other and os.path.exists(other),
               u"cleared=%s" % cleared_other)

        # **认不出是 worktree 的目录** → 拒绝删除。
        plain = os.path.join(base, ".autobiz-ab-plain")
        os.makedirs(plain)
        with io.open(os.path.join(plain, "data.txt"), "w", encoding="utf-8") as handle:
            handle.write("hello\n")
        cleared_plain = abcompare._clear_stale_worktree(plain, base)
        report(u"认不出是 worktree 的残留 → 拒绝删除",
               not cleared_plain and os.path.exists(plain),
               u"cleared=%s" % cleared_plain)
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 5：停服务时机 ───────────────────────────────────────────────────────


def scenario_stop_order():
    feature_dir = tempfile.mkdtemp(prefix="finish-order-")
    try:
        allowed, why = finishgate.stop_allowed(feature_dir)
        report(u"收工检查没跑过 → 不许停服务", not allowed,
               why)

        # **收工检查跑了但有错** → 仍然不许停。
        finishgate.write_marker(feature_dir, feature="F1", error_count=2)
        allowed, why = finishgate.stop_allowed(feature_dir)
        report(u"收工检查还有错 → 不许停服务", not allowed, why)

        # **收工检查通过** → 放行。
        finishgate.write_marker(feature_dir, feature="F1", error_count=0)
        allowed, why = finishgate.stop_allowed(feature_dir)
        report(u"收工检查通过 → 允许停服务", allowed, why)

        # **服务在收工检查之后才停** → 收工检查不该反过来被「服务已停」推翻。
        marker = finishgate.read_marker(feature_dir)
        service = {"status": "stopped",
                   "stoppedAt": time.strftime(
                       "%Y-%m-%dT%H:%M:%S",
                       time.localtime(time.mktime(time.strptime(
                           marker["checkedAt"], "%Y-%m-%dT%H:%M:%S")) + 60))}
        report(u"服务在收工检查之后才停 → 不算「停得太早」",
               finishgate.stopped_after_finish(feature_dir, service))

        # **服务在收工检查之前就停了** → 算停得太早。
        service["stoppedAt"] = time.strftime(
            "%Y-%m-%dT%H:%M:%S",
            time.localtime(time.mktime(time.strptime(
                marker["checkedAt"], "%Y-%m-%dT%H:%M:%S")) - 60))
        report(u"服务在收工检查之前就停 → 算「停得太早」",
               not finishgate.stopped_after_finish(feature_dir, service))

        # **服务实例对不上**（下一轮重新起的服务）→ 旧标记不算数。
        # 标记里的服务实例是从登记表取的 —— 先造一条登记再写标记。
        started = "2026-01-01T00:00:00"
        write_json(os.path.join(feature_dir, "review", "processes.json"),
                   {"schemaVersion": 1,
                    "services": [{"name": "backend", "status": "running",
                                  "pid": 4321, "startedAt": started}]})
        finishgate.write_marker(feature_dir, feature="F1", error_count=0)
        marker = finishgate.read_marker(feature_dir)
        report(u"收工标记记下了本轮服务实例",
               (marker.get("service") or {}).get("pid") == 4321,
               u"service=%s" % (marker.get("service") or {}))

        other = {"status": "stopped", "startedAt": "2026-02-02T00:00:00",
                 "stoppedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        report(u"服务实例对不上 → 旧标记不算「检查之后才停」",
               not finishgate.stopped_after_finish(feature_dir, other))

        same = {"status": "stopped", "startedAt": started,
                "stoppedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        report(u"服务实例对得上 → 算「检查之后才停」",
               finishgate.stopped_after_finish(feature_dir, same))
    finally:
        shutil.rmtree(feature_dir, ignore_errors=True)


def scenario_services_stop_gate():
    """``services.stop`` 这一层也要守住时机 —— 不只是 hook 层。"""
    from board_core.review import services

    feature_dir = tempfile.mkdtemp(prefix="stop-gate-")
    try:
        registry = {
            "schemaVersion": 1,
            "services": [{
                "name": "backend", "status": "running", "pid": os.getpid(),
                "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "lastUsedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "waitUrl": "http://127.0.0.1:19999/health",
            }],
        }
        write_json(os.path.join(feature_dir, "review", "processes.json"), registry)

        # **收工检查没过 + 测试阶段已完成** → 保留服务。
        finishgate.write_marker(feature_dir, feature="F1", error_count=1)
        stopped, message = services.stop(
            feature_dir, reason="收工停止", stage_done=True, force=False,
            finish_checked=False)
        kept_records = [item for item in services.services_of(
            services.load_registry(feature_dir))
            if item.get("status") == "running"]
        report(u"services.stop：收工检查没过 → 保留服务",
               stopped == 0 and bool(kept_records)
               and u"收工检查还没过" in message,
               u"stopped=%s message=%s" % (stopped, message))

        # **收工检查过了** → 可以停（这里用 force 只为不真杀进程）。
        finishgate.write_marker(feature_dir, feature="F1", error_count=0)
        allowed, _why = finishgate.stop_allowed(feature_dir)
        report(u"services.stop：收工检查过了 → 放行",
               allowed, u"allowed=%s" % allowed)
    finally:
        shutil.rmtree(feature_dir, ignore_errors=True)


# ── 6 & 7：浏览器脚本静态校验 ───────────────────────────────────────────


def script_with(body_lines):
    head = [
        'import { test } from "@playwright/test";',
        "// cmb-browser-panel-width: 1920",
        "test(\"case\", async ({ page }) => {",
        "  await page.setViewportSize({ width: 1920, height: 1080 });",
    ]
    tail = [
        "  await page.screenshot({ path: \"shot.png\" });",
        "});",
    ]
    return "\n".join(head + body_lines + tail) + "\n"


def scenario_script_checks():
    # **日期控件直接 fill** → 必须拦下。
    script = script_with([
        '  await run("查客群", "/x", "s.png", async () => {',
        '    await page.locator("#date").fill("2026-11-29");',
        '    await expect(page.getByRole("cell", { name: "表现一般" })).toHaveText("表现一般");',
        '    await page.locator("#date").scrollIntoViewIfNeeded();',
        '    await page.waitForSelector(".ant-table");',
        "  });",
    ])
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"日期控件" in item]
    report(u"日期控件直接 fill → 静态校验拦下", bool(hit),
           u"；".join(hit) or u"（没拦下）")

    # **写 .value + 派发 input** → 也必须拦下。
    script = script_with([
        '  await run("查客群", "/x", "s.png", async () => {',
        '    await page.locator("#date").evaluate((el) => { el.value = "2026-11-29"; });',
        '    await expect(page.getByRole("cell", { name: "表现一般" })).toHaveText("表现一般");',
        '    await page.locator("#date").scrollIntoViewIfNeeded();',
        '    await page.waitForSelector(".ant-table");',
        "  });",
    ])
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"日期控件" in item]
    report(u"日期控件写 .value → 静态校验拦下", bool(hit),
           u"；".join(hit) or u"（没拦下）")

    # **走了日历面板** → 不该被这条规则拦。
    script = script_with([
        '  await run("查客群", "/x", "s.png", async () => {',
        '    await page.locator("#date").click();',
        '    await page.locator("td[title=\\"2026-11-29\\"] .ant-picker-cell-inner").click();',
        '    await expect(page.locator("#date")).toHaveValue(/2026-11-29/);',
        '    await expect(page.getByRole("cell", { name: "表现一般" })).toHaveText("表现一般");',
        '    await page.locator("#date").scrollIntoViewIfNeeded();',
        '    await page.waitForSelector(".ant-table");',
        "  });",
    ])
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"日期控件" in item]
    report(u"走日历面板点格子 → 不被日期规则误伤", not hit,
           u"；".join(hit) or u"（没误伤）")

    # **枚举字段传中文** → 必须拦下。
    script = script_with([
        '  await run("查客群", "/x", "s.png", async () => {',
        '    await page.request.post("/focusone/query", { data: { propType: "月日均" } });',
        '    await expect(page.getByRole("cell", { name: "表现一般" })).toHaveText("表现一般");',
        '    await page.locator("#date").scrollIntoViewIfNeeded();',
        '    await page.waitForSelector(".ant-table");',
        "  });",
    ])
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"枚举码" in item or u"中文" in item]
    report(u"请求体枚举字段传中文 → 静态校验拦下", bool(hit),
           u"；".join(hit) or u"（没拦下）")

    # **传英文枚举码** → 不该被这条规则拦。
    script = script_with([
        '  await run("查客群", "/x", "s.png", async () => {',
        '    await page.request.post("/focusone/query", { data: { propType: "monthDay" } });',
        '    await expect(page.getByRole("cell", { name: "表现一般" })).toHaveText("表现一般");',
        '    await page.locator("#date").scrollIntoViewIfNeeded();',
        '    await page.waitForSelector(".ant-table");',
        "  });",
    ])
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"枚举码" in item]
    report(u"请求体传英文枚举码 → 不被枚举规则误伤", not hit,
           u"；".join(hit) or u"（没误伤）")

    # **页面文本 / 断言里的中文是正常的** → 不该被枚举规则误伤。
    script = script_with([
        '  await run("查客群", "/x", "s.png", async () => {',
        '    await expect(page.getByRole("cell", { name: "指标类型" })).toHaveText("客群");',
        '    await expect(page.getByRole("cell", { name: "话术" })).toHaveText("表现一般");',
        '    await page.locator("#date").scrollIntoViewIfNeeded();',
        '    await page.waitForSelector(".ant-table");',
        "  });",
    ])
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"枚举码" in item]
    report(u"断言里的中文 → 不被枚举规则误伤", not hit,
           u"；".join(hit) or u"（没误伤）")


# ── 8：页面操作序列跨阶段传递 ───────────────────────────────────────────


def scenario_filter_sequence():
    from board_core.review import preflight

    data_item = {
        "id": "D1", "name": "客群数据", "how": "查库",
        "status": "已定位", "frontendPage": "/focusone/group",
        "frontendFilters": [
            {"field": "stat_type_cd", "param": "dwStatType", "value": "M",
             "label": "客群", "pageStep": "指标类型=客群"},
        ],
    }
    case = {"id": "C1", "name": "客群查询", "menu": "客群管理", "page": "/focusone/group",
            "actions": ["点查询"], "expected": "有数据", "data": "D1",
            "focus": "表现一般"}
    problems = preflight._case_filter_sequence_problems("客群查询", case, data_item)
    # **级别要一起断言** —— 只断言「有没有问题」的话，把 warn 升成 error 它照样绿，
    # 升级被回退也没人发现。
    report(u"用例没体现数据项的筛选项 → 错误级拦下（原来只点名）",
           bool(problems)
           and all(item.get("level") == preflight.ERROR for item in problems),
           u"；".join(u"[%s] %s" % (item.get("level"), item.get("message"))
                     for item in problems))

    case["actions"] = ["指标类型=客群", "点查询"]
    problems = preflight._case_filter_sequence_problems("客群查询", case, data_item)
    report(u"用例写清筛选项 → 不被点名", not problems,
           u"；".join(item.get("message", "") for item in problems))

    # **显式豁免 + 原因** → 不拦。
    exempt = dict(case)
    exempt["actions"] = ["点查询"]
    exempt["dataFiltersNotUsed"] = True
    exempt["dataFiltersNotUsedReason"] = u"这条用例只用 D1 做前置准备，查询走另一组条件"
    problems = preflight._case_filter_sequence_problems("客群查询", exempt, data_item)
    report(u"写了 dataFiltersNotUsed + 原因 → 不拦", not problems,
           u"；".join(item.get("message", "") for item in problems))

    # **只写 true 不写原因** → 仍然拦（豁免不是后门）。
    half = dict(case)
    half["actions"] = ["点查询"]
    half["dataFiltersNotUsed"] = True
    problems = preflight._case_filter_sequence_problems("客群查询", half, data_item)
    report(u"只写 dataFiltersNotUsed 不写原因 → 仍然拦（豁免不是后门）",
           bool(problems)
           and all(item.get("level") == preflight.ERROR for item in problems),
           u"；".join(u"[%s] %s" % (item.get("level"), item.get("message"))
                     for item in problems))


# ── 9：第二轮补口的三个新门禁 ───────────────────────────────────────────


def _feature_dir(base, feature="F1"):
    """临时 feature 目录（``.autobizdevops/features/<feature>``）。"""
    path = os.path.join(base, ".autobizdevops", "features", feature)
    os.makedirs(os.path.join(path, "review", "evidence"))
    return path


def _browser_fixture(base, feature, with_page_step):
    """启用浏览器端到端的最小 feature 目录（数据 + 用例 + 查数记录齐）。"""
    feature_dir = _feature_dir(base, feature)
    write_json(os.path.join(feature_dir, "review", "test-targets.json"),
               {"browser": {"enabled": True}})
    filters = [{"field": "stat_type_cd", "param": "dwStatType", "value": "M",
                "label": u"客群"}]
    if with_page_step:
        filters[0]["pageStep"] = u"指标类型=客群"
    write_json(os.path.join(feature_dir, "review", "test-data.json"),
               {"data": [{"id": "D1", "name": u"客群数据", "how": u"查库",
                          "status": u"已定位", "frontendPage": "/focusone/group",
                          "frontendFilters": filters}]})
    write_json(os.path.join(feature_dir, "review", "browser-cases.json"),
               {"cases": [{"id": "C1", "name": u"客群查询", "menu": u"客群管理",
                           "page": "/focusone/group", "actions": [u"点查询"],
                           "expected": u"有数据", "data": "D1",
                           "focus": u"表现一般"}]})
    write_json(os.path.join(feature_dir, "review", "evidence", "data-probe.json"),
               {"data": [{"id": "D1", "query": "select 1 from t", "rows": 3,
                          "filterQuery": "select 1 from t where stat_type_cd='M'",
                          "filterRows": 3}]})
    return feature_dir


def _run_entry(base, feature, extra=None):
    """真跑 ``hooks/preflight_check.py`` → ``(returncode, 输出, 落盘的问题列表)``。"""
    result_path = os.path.join(base, ".autobizdevops", "features", feature,
                              "review", "preflight-check.json")
    if os.path.isfile(result_path):
        os.remove(result_path)
    process = subprocess.run(
        [sys.executable, os.path.join(ROOT, "hooks", "preflight_check.py"),
         "--feature", feature, "--project-dir", base] + list(extra or []),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = process.stdout.decode("utf-8", "replace")
    payload = {}
    if os.path.isfile(result_path):
        with io.open(result_path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    return process.returncode, output, (payload.get("problems") or [])


def scenario_entry_with_browser():
    """**启用浏览器端到端**时，pageStep 与筛选项序列两条要走真入口。

    ``check_impact_analysis`` / ``check_browser_cases`` / ``check_test_data`` 都被
    ``browser_enabled()`` 挡着 —— 不开浏览器端到端时它们一条都不查，所以只在
    「空目录」上跑入口**证明不了**这两条门禁在位。
    """
    from board_core.review import preflight

    base = tempfile.mkdtemp(prefix="entry-browser-")
    try:
        # **数据项没写 pageStep** → 入口要报。
        _browser_fixture(base, "F2", with_page_step=False)
        code, output, problems = _run_entry(base, "F2")
        errors = [item for item in problems if item.get("level") == preflight.ERROR]
        hit = [item for item in errors if u"pageStep" in item.get("message", "")]
        report(u"真实入口（开了浏览器端到端）→ 没写 pageStep 被拦下",
               code in (0, 1) and u"Traceback" not in output and bool(hit),
               u"rc=%s 错误级=%d 命中=%d" % (code, len(errors), len(hit)))

        # **写了 pageStep 但用例操作没体现** → 入口要报。
        _browser_fixture(base, "F3", with_page_step=True)
        code, output, problems = _run_entry(base, "F3")
        errors = [item for item in problems if item.get("level") == preflight.ERROR]
        hit = [item for item in errors if u"操作里没体现" in item.get("message", "")]
        report(u"真实入口（开了浏览器端到端）→ 用例操作没体现筛选项被拦下",
               code in (0, 1) and u"Traceback" not in output and bool(hit),
               u"rc=%s 错误级=%d 命中=%d" % (code, len(errors), len(hit)))

        # **两条都补齐** → 这两条不该再出现（别把门禁写成永远报）。
        feature_dir = _browser_fixture(base, "F4", with_page_step=True)
        cases_path = os.path.join(feature_dir, "review", "browser-cases.json")
        write_json(cases_path, {"cases": [
            {"id": "C1", "name": u"客群查询", "menu": u"客群管理",
             "page": "/focusone/group",
             "actions": [u"指标类型=客群", u"点查询"],
             "expected": u"有数据", "data": "D1", "focus": u"表现一般"}]})
        code, output, problems = _run_entry(base, "F4")
        noise = [item for item in problems
                 if u"pageStep" in item.get("message", "")
                 or u"操作里没体现" in item.get("message", "")]
        report(u"真实入口 → pageStep 与操作序列都补齐后不再报这两条",
               code in (0, 1) and u"Traceback" not in output and not noise,
               u"rc=%s 仍报=%d" % (code, len(noise)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _probe_fixture(base, feature="P1", status=u"已定位"):
    """带实测事实的最小 feature 目录（数据项 + 查数记录 + 页面请求与选项）。"""
    feature_dir = _feature_dir(base, feature)
    write_json(os.path.join(feature_dir, "review", "test-data.json"),
               {"data": [{"id": "D1", "name": u"客群数据", "how": u"查库",
                          "status": status, "frontendPage": "/focusone/group",
                          "frontendFilters": [
                              {"field": "stat_type_cd", "param": "dwStatType",
                               "value": "M", "label": u"客群",
                               "pageStep": u"指标类型=客群"}]}]})
    write_json(os.path.join(feature_dir, "review", "evidence", "data-probe.json"),
               {"data": [{"id": "D1", "query": "select 1 from t", "rows": 3,
                          "filterQuery": "select 1 from t where stat_type_cd='M'",
                          "filterRows": 3,
                          "pageRequest": {
                              "method": "POST", "path": "/focusone/query",
                              "params": {"dwStatType": "M",
                                         "propType": "monthDay",
                                         "dwStatDt": "2026-12-02"}},
                          "filterOptions": {
                              "propType": [{"value": "monthDay", "label": u"月日均"},
                                           {"value": "time", "label": u"时点"}],
                              "dwStatType": [{"value": "M", "label": u"客群"},
                                             {"value": "D", "label": u"日"}]}}]})
    return feature_dir


def scenario_ab_cases_against_probe():
    """**版本回归测试用例参数要对得上数据阶段的实测事实** —— 跑之前就拦。"""
    from board_core.review import preflight

    base = tempfile.mkdtemp(prefix="ab-probe-")
    try:
        feature_dir = _probe_fixture(base)
        cases_path = os.path.join(feature_dir, "review", "ab-cases.json")

        def _write(body, path="/focusone/query", extra=None):
            case = {"name": u"客群查询", "method": "POST", "path": path, "body": body}
            case.update(extra or {})
            write_json(cases_path, {"cases": [case]})

        def _messages(problems):
            return [item.get("message", "") for item in problems]

        # **取值对齐数据阶段** —— 传了页面默认值 D，数据阶段验证过的是 M。
        _write({"dwStatType": "D"})
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"版本回归测试参数用了页面默认值（数据阶段验证过的是另一个值）→ 错误级拦下",
               bool(problems)
               and all(item.get("level") == preflight.ERROR for item in problems)
               and any(u"假绿" in text for text in _messages(problems)),
               u"；".join(_messages(problems)) or u"（没拦下）")

        # **枚举合法性** —— 传了页面显示的中文，选项里只有英文枚举码。
        _write({"propType": u"月日均"})
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"版本回归测试参数传了页面显示的中文（实测选项里没有）→ 错误级拦下",
               bool(problems)
               and any(u"静默落成另一个口径" in text for text in _messages(problems)),
               u"；".join(_messages(problems)) or u"（没拦下）")

        # **路径上的查询串** 同样要核。
        _write({}, path="/focusone/query?dwStatType=D")
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"版本回归测试参数写在 path 查询串里 → 同样拦下",
               bool(problems) and any(u"dwStatType" in text
                                     for text in _messages(problems)),
               u"；".join(_messages(problems)) or u"（没拦下）")

        # **对齐实测事实** → 不报；**没有 filterOptions 的日期参数** 也不误伤。
        _write({"dwStatType": "M", "propType": "monthDay",
                "dwStatDt": "2026-11-29"})
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"参数取数据阶段验证过的值 + 无选项集合的日期参数 → 不误伤",
               not problems, u"；".join(_messages(problems)) or u"（没误伤）")

        # **另一个接口**（路径配不上）→ 不判，宁可不拦也不误报。
        _write({"dwStatType": "D"}, path="/other/api")
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"路径与实测记录配不上的用例 → 不判（不误报）", not problems,
               u"；".join(_messages(problems)) or u"（没误伤）")

        # **显式豁免 + 原因** → 不拦；**只写 true** → 仍然拦。
        _write({"dwStatType": "D"},
               extra={"allowUnverifiedFilterValues": True,
                      "allowUnverifiedFilterValuesReason": u"这条用例故意查日口径做反例"})
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"写了 allowUnverifiedFilterValues + 原因 → 不拦", not problems,
               u"；".join(_messages(problems)) or u"（没误伤）")

        _write({"dwStatType": "D"},
               extra={"allowUnverifiedFilterValues": True})
        problems = preflight.check_ab_cases_against_probe(feature_dir)
        report(u"只写 allowUnverifiedFilterValues 不写原因 → 仍然拦（豁免不是后门）",
               bool(problems)
               and all(item.get("level") == preflight.ERROR for item in problems),
               u"；".join(_messages(problems)) or u"（没拦下）")

        # **数据项标「不可造」** → 没有可对齐的取值，不拿它卡版本回归测试参数。
        other = _probe_fixture(base, "P2", status=u"不可造")
        write_json(os.path.join(other, "review", "ab-cases.json"),
                   {"cases": [{"name": u"客群查询", "method": "POST",
                               "path": "/focusone/query",
                               "body": {"dwStatType": "D"}}]})
        problems = preflight.check_ab_cases_against_probe(other)
        report(u"数据项标「不可造」→ 不拿它的声明卡版本回归测试参数", not problems,
               u"；".join(_messages(problems)) or u"（没误伤）")

        # **没有实测记录** → 没有事实可比，不判。
        empty = _feature_dir(base, "P3")
        write_json(os.path.join(empty, "review", "ab-cases.json"),
                   {"cases": [{"name": u"客群查询", "method": "POST",
                               "path": "/focusone/query",
                               "body": {"dwStatType": "D"}}]})
        problems = preflight.check_ab_cases_against_probe(empty)
        report(u"没有 data-probe.json → 没有事实可比，不判", not problems,
               u"；".join(_messages(problems)) or u"（没误伤）")

        # **真入口** 也要在位（开跑前 + 收工）—— 光有函数不够，得挂在入口上。
        _write({"dwStatType": "D"})
        for label, extra in ((u"开跑前", []), (u"收工 --finish", ["--finish"])):
            code, output, problems = _run_entry(base, "P1", extra)
            hit = [item for item in problems
                   if item.get("level") == preflight.ERROR
                   and u"假绿" in item.get("message", "")]
            report(u"真实入口 %s → 版本回归测试参数核验在位且检查器没跑挂" % label,
                   code in (0, 1) and u"Traceback" not in output and bool(hit),
                   u"rc=%s 命中=%d" % (code, len(hit)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def scenario_second_round_gates():
    from board_core.review import preflight

    # ── pageStep 缺失：错误级 ──────────────────────────────────────────
    item = {"id": "D1", "frontendFilters": [
        {"field": "stat_type_cd", "param": "dwStatType", "value": "M", "label": "客群"}]}
    record = {"filterQuery": "select 1 from t where stat_type_cd='M'", "filterRows": 3}
    problems = preflight._frontend_filter_problems("D1", item, record)
    hit = [entry for entry in problems if u"pageStep" in entry.get("message", "")]
    report(u"数据项没写 pageStep → 错误级拦下（原来只警告）",
           bool(hit) and all(entry.get("level") == preflight.ERROR for entry in hit),
           u"；".join(u"[%s] %s" % (entry.get("level"), entry.get("message"))
                     for entry in hit) or u"（没拦下）")

    exempt = dict(item)
    exempt["pageStepsNotApplicable"] = True
    exempt["pageStepsNotApplicableReason"] = u"这组条件由后端默认带上，页面上没有对应下拉框"
    problems = preflight._frontend_filter_problems("D1", exempt, record)
    report(u"写了 pageStepsNotApplicable + 原因 → 不拦",
           not [entry for entry in problems
                if u"pageStep" in entry.get("message", "")],
           u"；".join(entry.get("message", "") for entry in problems) or u"（没误伤）")

    half = dict(item)
    half["pageStepsNotApplicable"] = True
    problems = preflight._frontend_filter_problems("D1", half, record)
    hit = [entry for entry in problems if u"pageStepsNotApplicableReason" in entry.get("message", "")]
    report(u"只写 pageStepsNotApplicable 不写原因 → 仍然拦（豁免不是后门）",
           bool(hit) and all(entry.get("level") == preflight.ERROR for entry in hit),
           u"；".join(u"[%s] %s" % (entry.get("level"), entry.get("message"))
                     for entry in hit) or u"（没拦下）")

    # ── ab-cases.json 请求体枚举字段传中文 ────────────────────────────
    base = tempfile.mkdtemp(prefix="second-round-")
    try:
        feature_dir = _feature_dir(base)
        cases_path = os.path.join(feature_dir, "review", "ab-cases.json")

        write_json(cases_path, {"cases": [
            {"name": "客群查询", "method": "POST", "path": "/focusone/query",
             "body": {"propType": u"月日均", "dwStatDt": "2026-11-29"}}]})
        problems = preflight.check_request_enum_values(feature_dir)
        report(u"ab-cases 请求体枚举字段传中文 → 错误级拦下",
               bool(problems)
               and all(entry.get("level") == preflight.ERROR for entry in problems)
               and any(u"propType" in entry.get("message", "") for entry in problems),
               u"；".join(u"[%s] %s" % (entry.get("level"), entry.get("message"))
                         for entry in problems) or u"（没拦下）")

        # **传英文枚举码 / 非枚举字段的中文 / 嵌套结构** → 不误伤。
        write_json(cases_path, {"cases": [
            {"name": "客群查询", "method": "POST", "path": "/focusone/query",
             "body": {"propType": "monthDay", "remark": u"中文备注",
                      "filter": {"dwStatType": "M"},
                      "items": [{"statType": "M"}]}}]})
        problems = preflight.check_request_enum_values(feature_dir)
        report(u"英文枚举码 / 非枚举字段的中文 / 嵌套结构 → 不误伤", not problems,
               u"；".join(entry.get("message", "") for entry in problems) or u"（没误伤）")

        # **嵌套在列表里的枚举字段传中文** → 也要能揪出来。
        write_json(cases_path, {"cases": [
            {"name": "客群查询", "method": "POST", "path": "/focusone/query",
             "body": {"items": [{"propType": u"月日均"}]}}]})
        problems = preflight.check_request_enum_values(feature_dir)
        report(u"嵌套在列表里的枚举字段传中文 → 也拦下",
               bool(problems)
               and any(u"items[0].propType" in entry.get("message", "")
                       for entry in problems),
               u"；".join(entry.get("message", "") for entry in problems) or u"（没拦下）")

        # **显式豁免 + 原因** → 不拦；**只写 true** → 仍然拦。
        write_json(cases_path, {"cases": [
            {"name": "客群查询", "method": "POST", "path": "/focusone/query",
             "body": {"propType": u"月日均"},
             "allowChineseEnum": True,
             "allowChineseEnumReason": u"这个老接口的 propType 只认中文显示串"}]})
        problems = preflight.check_request_enum_values(feature_dir)
        report(u"写了 allowChineseEnum + 原因 → 不拦", not problems,
               u"；".join(entry.get("message", "") for entry in problems) or u"（没误伤）")

        write_json(cases_path, {"cases": [
            {"name": "客群查询", "method": "POST", "path": "/focusone/query",
             "body": {"propType": u"月日均"}, "allowChineseEnum": True}]})
        problems = preflight.check_request_enum_values(feature_dir)
        report(u"只写 allowChineseEnum 不写原因 → 仍然拦（豁免不是后门）",
               bool(problems)
               and all(entry.get("level") == preflight.ERROR for entry in problems),
               u"；".join(u"[%s] %s" % (entry.get("level"), entry.get("message"))
                         for entry in problems) or u"（没拦下）")

        # ── 版本回归测试空对空：收工硬拦 ───────────────────────────────────────
        ab_path = os.path.join(feature_dir, "review", "evidence",
                               "differential-test.json")
        false_green = {
            "outcome": "未完成", "reason": u"1 条用例未获得完整有效对比",
            "diffs": [], "cases": 1,
            "comparisons": [{"name": "客群查询", "bothEmpty": True,
                             "allowEmptyResult": False}],
        }
        write_json(ab_path, false_green)
        problems = preflight.check_ab_compare(feature_dir)
        hit = [entry for entry in problems if u"空对空" in entry.get("message", "")]
        report(u"版本回归测试空对空在收工 → 错误级硬拦（原来只警告）",
               bool(hit) and all(entry.get("level") == preflight.ERROR for entry in hit),
               u"；".join(u"[%s] %s" % (entry.get("level"), entry.get("message"))
                         for entry in hit) or u"（没拦下）")

        waived = json.loads(json.dumps(false_green))
        waived["comparisons"][0]["allowEmptyResult"] = True
        write_json(ab_path, waived)
        problems = preflight.check_ab_compare(feature_dir)
        report(u"版本回归测试空对空但写了 allowEmptyResult → 不再按假绿拦",
               not [entry for entry in problems if u"空对空" in entry.get("message", "")],
               u"；".join(entry.get("message", "") for entry in problems) or u"（没误伤）")

        # ── 10：真实入口跑一遍（开跑前 + 收工）────────────────────────
        write_json(cases_path, {"cases": [
            {"name": "客群查询", "method": "POST", "path": "/focusone/query",
             "body": {"propType": u"月日均"}}]})
        write_json(ab_path, false_green)
        for label, extra, keyword in ((u"开跑前", [], u"枚举"),
                                      (u"收工 --finish", ["--finish"], u"空对空")):
            code, output, problems = _run_entry(base, "F1", extra)
            errors = [entry for entry in problems
                      if entry.get("level") == preflight.ERROR]
            hit = [entry for entry in errors if keyword in entry.get("message", "")]
            report(u"真实入口 %s → 新门禁在位且检查器没跑挂" % label,
                   code in (0, 1) and u"Traceback" not in output and bool(hit),
                   u"rc=%s 错误级=%d 命中=%d" % (code, len(errors), len(hit)))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 12：前置检查入口（参数校验 + 落盘 + --finish 落标记） ─────────────────


def _run_hook(name, argv):
    """真跑 ``hooks/<name>`` → ``(退出码, 合并输出)``。"""
    process = subprocess.run(
        [sys.executable, os.path.join(ROOT, "hooks", name)] + list(argv),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return process.returncode, process.stdout.decode("utf-8", "replace")


def scenario_preflight_entry():
    """**前置检查入口**本身：参数齐不齐、结果落不落盘、``--finish`` 落不落标记。

    入口是 agent 真正会敲的那条命令 —— **入口挂了或者不落盘，里面的门禁等于没有**。
    """
    base = tempfile.mkdtemp(prefix="preflight-entry-")
    try:
        # **没给 feature** → 拒跑，不能默默放行。
        code, output = _run_hook("preflight_check.py", [])
        report(u"前置检查入口：没给 feature → 退出码 1 且说清缺什么",
               code == 1 and u"feature" in output,
               u"rc=%s 输出=%s" % (code, output.strip()[:120]))

        # **feature 目录不存在** → 拒跑。
        code, output = _run_hook("preflight_check.py",
                                 ["--feature", "NOPE", "--project-dir", base])
        report(u"前置检查入口：feature 目录不存在 → 退出码 1",
               code == 1 and u"NOPE" in output,
               u"rc=%s 输出=%s" % (code, output.strip()[:120]))

        # **目录在、前置不齐** → 退出码 1，且**结果落盘**（报告页要读它）。
        # 开了浏览器端到端却没有用例清单 → 一定有要补的。
        feature_dir = _feature_dir(base, "F5")
        write_json(os.path.join(feature_dir, "review", "test-targets.json"),
                   {"browser": {"enabled": True}})
        code, output = _run_hook("preflight_check.py",
                                 ["--feature", "F5", "--project-dir", base])
        result_path = os.path.join(base, ".autobizdevops", "features", "F5",
                                   "review", "preflight-check.json")
        payload = {}
        if os.path.isfile(result_path):
            with io.open(result_path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        report(u"前置检查入口：前置不齐 → 退出码 1 且结果落盘",
               code == 1 and bool(payload.get("problems"))
               and os.path.isfile(result_path) and u"Traceback" not in output,
               u"rc=%s 落盘问题数=%d" % (code, len(payload.get("problems") or [])))

        # **--finish** → 落收工标记（停服务的顺序门禁靠它判断「检查过了没」）。
        code, output = _run_hook("preflight_check.py",
                                 ["--feature", "F5", "--project-dir", base,
                                  "--finish"])
        marker_path = finishgate.marker_path(
            os.path.join(base, ".autobizdevops", "features", "F5"))
        report(u"前置检查入口：--finish → 落 finish-check.json 标记",
               os.path.isfile(marker_path) and u"Traceback" not in output,
               u"rc=%s 标记存在=%s" % (code, os.path.isfile(marker_path)))

        # **两次检查写同一个文件** → 靠 ``runKind`` 分清是哪一轮的结果，
        # 报告页也要标出来（否则读者会把「开跑前查过了」当成「收工也查过了」）。
        with io.open(result_path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        report(u"前置检查入口：落盘结果记清是哪一轮（runKind）",
               payload.get("runKind") == "finish",
               u"runKind=%s" % payload.get("runKind"))

        from board_core.review import overview

        view = overview._checks_view(
            os.path.join(base, ".autobizdevops", "features", "F5"), {})
        labels = [item.get("label") for item in (view.get("checks") or [])]
        report(u"报告侧：前置检查结果标出「收工」这一轮（不回归）",
               any(u"收工" in (label or u"") for label in labels)
               and bool(view.get("checks")),
               u"标签=%s" % u"、".join(labels))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 13：测试运行器入口 + 草稿脚本拒绝 ─────────────────────────────────────


def scenario_test_runner_entry():
    """**测试运行器入口**的参数校验 + **草稿脚本不许注册**。

    草稿注册进去会被回放，**空壳跑通了就是假绿** —— 比没有脚本更危险
    （没有脚本会被前置检查点名，草稿却把报警关掉了）。
    """
    base = tempfile.mkdtemp(prefix="runner-entry-")
    try:
        # **没给 feature** → 拒跑。
        code, output = _run_hook("run_tests.py", [])
        report(u"测试运行器：没给 feature → 退出码 1 且说清缺什么",
               code == 1 and u"feature" in output,
               u"rc=%s 输出=%s" % (code, output.strip()[:120]))

        # **feature 目录不存在** → 拒跑。
        code, output = _run_hook("run_tests.py",
                                 ["--feature", "NOPE", "--project-dir", base])
        report(u"测试运行器：feature 目录不存在 → 退出码 1",
               code == 1 and u"NOPE" in output,
               u"rc=%s 输出=%s" % (code, output.strip()[:120]))

        # **目录在、认不出代码仓库** → 拒跑（不能拿空仓库去编译）。
        _feature_dir(base, "F6")
        code, output = _run_hook("run_tests.py",
                                 ["--feature", "F6", "--project-dir", base])
        report(u"测试运行器：认不出代码仓库 → 退出码 1",
               code == 1 and u"仓库" in output,
               u"rc=%s 输出=%s" % (code, output.strip()[:120]))

        # **草稿脚本** → 静态校验必须点名（不许注册）。
        draft = (u"// cmb-browser-panel-width: 1920\n"
                 u"// autobizdevops:draft-script\n"
                 u"test('草稿', async ({ page }) => {\n"
                 u"  await page.goto('http://x');\n"
                 u"});\n")
        _vars, problems = save_browser_script.validate_script(draft)
        report(u"测试运行器：草稿脚本被静态校验点名（不许注册）",
               bool(problems)
               and any(u"草稿" in text for text in problems),
               u"；".join(problems) or u"（没点名）")
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 14：验收自动化（用例收集 / 机器判定 / 追溯校验） ──────────────────────


def scenario_acceptance_auto():
    """**验收自动化** —— 验收标准 × 测试用例的机器判定。

    这一块上一轮**完全没有自动化验证**（被删脚本带走了），而它决定报告里
    「验收标准清单」那一列写「通过 / 未通过 / 无证据」。
    """
    from board_core.review import acceptance

    base = tempfile.mkdtemp(prefix="acceptance-")
    try:
        feature_dir = _feature_dir(base, "F7")
        evidence_dir = os.path.join(feature_dir, "review", "evidence")

        # **用例收集** —— e2e-results.json 里的用例要能被收上来。
        write_json(os.path.join(evidence_dir, "e2e-results.json"), {
            "cases": [
                {"name": u"客群查询", "status": "passed", "criteria": ["AC-1"]},
                {"name": u"导出查询", "status": "failed", "criteria": ["AC-2"]},
                {"name": u"未跑用例", "status": "skipped", "criteria": ["AC-3"]},
                {"name": u"没有关联的用例", "status": "passed"},
            ]})
        cases = acceptance.collect_cases(feature_dir)
        names = [item.get("name") for item in cases]
        report(u"验收自动化：从 e2e-results.json 收到用例",
               len(cases) == 4 and u"客群查询" in names,
               u"收到 %d 条：%s" % (len(cases), u"、".join(names)))

        # **机器判定** —— 全通过 → 通过；有失败 → 未通过；混跳过 → 无证据；
        # 没有关联用例 → 无证据。
        facts = acceptance.build_facts(
            feature_dir,
            criteria=[{"id": "AC-1", "text": u"客群能查到数据"},
                      {"id": "AC-2", "text": u"导出能查到数据"},
                      {"id": "AC-3", "text": u"边界场景"},
                      {"id": "AC-9", "text": u"没有任何用例关联"}])
        verdicts = dict((row.get("id"), row.get("machineVerdict"))
                        for row in facts.get("criteria") or [])
        report(u"验收自动化：机器判定（全通过→通过 / 有失败→未通过 / "
               u"混跳过→无证据 / 无关联→无证据）",
               verdicts.get("AC-1") == acceptance.MACHINE_PASS
               and verdicts.get("AC-2") == acceptance.MACHINE_FAIL
               and verdicts.get("AC-3") == acceptance.MACHINE_NONE
               and verdicts.get("AC-9") == acceptance.MACHINE_NONE,
               u"判定=%s" % json.dumps(verdicts, ensure_ascii=False))

        # **追溯校验** —— 代码路径在仓库里不存在 → 不当追溯证据。
        repo = os.path.join(base, "repo")
        os.makedirs(os.path.join(repo, "src"))
        write_text(os.path.join(repo, "src", "Demo.java"), u"class Demo {}\n")
        rows = [{"requirement": "FR1-1", "code": "src/Demo.java:1"},
                {"requirement": "FR1-2", "code": "src/NoSuch.java:9"}]
        checked, problems = acceptance.verify_traceability(rows, repo_root=repo)
        report(u"验收自动化：代码路径不存在 → 标 invalid 并记问题",
               len(problems) == 1
               and checked[0].get("valid") is True
               and checked[1].get("valid") is False
               and u"不存在" in (problems[0].get("message") or ""),
               u"问题=%s" % json.dumps(problems, ensure_ascii=False))

        # **覆盖到哪些文件** —— 改了却没被任何需求覆盖的文件要能被点出来。
        uncovered = acceptance.covered_files(
            [{"requirement": "FR1-1", "code": "src/Demo.java"}],
            [{"path": "src/Demo.java"}, {"path": "src/Other.java"}])
        report(u"验收自动化：改了但没被任何需求覆盖的文件被点出来",
               uncovered == ["src/Other.java"],
               u"未覆盖=%s" % u"、".join(uncovered))
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 15：探针返回空 ↔ 数据阶段「验证过有数据」矛盾 ────────────────────────


def _probe_empty_fixture(base, feature, body, with_facts=True):
    """探针产物 + 数据阶段事实（可选）→ feature 目录。"""
    feature_dir = _feature_dir(base, feature)
    if with_facts:
        write_json(os.path.join(feature_dir, "review", "test-data.json"),
                   {"data": [{"id": "D1", "name": u"客群数据", "how": u"查库",
                              "status": u"已定位",
                              "frontendPage": "/focusone/group",
                              "frontendFilters": [
                                  {"field": "stat_type_cd", "param": "dwStatType",
                                   "value": "M", "label": u"客群",
                                   "pageStep": u"指标类型=客群"}]}]})
        write_json(os.path.join(feature_dir, "review", "evidence",
                                "data-probe.json"),
                   {"data": [{"id": "D1", "query": "select 1 from t", "rows": 3,
                              "pageRequest": {
                                  "method": "POST", "path": "/focusone/query",
                                  "params": {"dwStatType": "M"}}}]})
    write_json(os.path.join(feature_dir, "review", "ab-cases.json"),
               {"cases": [{"name": u"客群查询", "method": "POST",
                           "path": "/focusone/query", "body": body}]})
    return feature_dir


def scenario_probe_empty_result_contradiction():
    """**探针返回空 + 数据阶段说这套条件查得到数据** → 矛盾事实，升级成错误。

    上一轮就是这种矛盾没人拦：探针空、版本回归测试空对空「0 差异」，一路当成通过。
    """
    base = tempfile.mkdtemp(prefix="probe-contradiction-")
    try:
        payload = {"outcome": "pass", "classification": "empty-result",
                   "status": 200, "cases": [{"path": "/focusone/query"}]}

        # **参数与数据阶段验证过的取值一致** → 两个产物矛盾 → 错误级。
        feature_dir = _probe_empty_fixture(base, "G1", {"dwStatType": "M"})
        problems = probe._empty_result_problem(feature_dir, payload)
        report(u"探针空结果 ↔ 数据阶段验证过有数据 → 矛盾，升级成错误级",
               bool(problems)
               and all(item.get("level") == "error" for item in problems)
               and any(u"矛盾" in item.get("message", "")
                       for item in problems),
               u"；".join(item.get("message", "") for item in problems)
               or u"（没报）")

        # **参数对不上** → 是「参数该改」，不是矛盾 → 仍然只给警告。
        feature_dir = _probe_empty_fixture(base, "G2", {"dwStatType": "D"})
        problems = probe._empty_result_problem(feature_dir, payload)
        report(u"探针空结果 ↔ 参数与数据阶段对不上 → 仍然只给警告",
               bool(problems)
               and all(item.get("level") == "warn" for item in problems),
               u"；".join(item.get("message", "") for item in problems)
               or u"（没报）")

        # **没有事实可比**（没查数记录）→ 判不了就不判矛盾 → 只给警告。
        feature_dir = _probe_empty_fixture(base, "G3", {"dwStatType": "M"},
                                          with_facts=False)
        problems = probe._empty_result_problem(feature_dir, payload)
        report(u"探针空结果 ↔ 没有数据阶段事实 → 判不了矛盾，只给警告",
               bool(problems)
               and all(item.get("level") == "warn" for item in problems),
               u"；".join(item.get("message", "") for item in problems)
               or u"（没报）")
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 16：免责性结论必须附可复现观测（测试节点专属体检） ────────────────────


def scenario_test_observation_lint():
    """**免责性结论必须附一条可复现观测** —— 证据要写观测，不是推导出的机制。

    上一轮整轮最大的失误：子代理给出「后端签名与前端不一致」这类免责性结论，
    未经复核就进了交付报告，而真实观测是「HTTP 200 + result 全 null」。
    """
    from board_core.review import lint
    from board_core.summary import TEST_NODE_ID

    def _summary(markdown):
        return {"headline": u"测试完成", "keyPoints": [u"跑完了"],
                "artifacts": [], "markdown": markdown}

    # **免责性措辞、没有观测** → 提醒。
    markdown = (u"## 结论\n\n"
                u"导出功能没生效是后端签名与前端不一致，属于环境问题。\n\n"
                u"## 环境与前置\n\n"
                u"开发环境已就绪。\n")
    warnings = lint._lint_test_observations(_summary(markdown))
    report(u"免责性结论没附可复现观测 → 提醒补上",
           bool(warnings)
           and any(u"可复现观测" in text for text in warnings),
           u"；".join(warnings) or u"（没提醒）")

    # **附了 HTTP 状态码** → 不提醒。
    markdown = (u"## 结论\n\n"
                u"导出功能没生效是后端签名与前端不一致，属于环境问题。\n"
                u"实测 HTTP 502。\n")
    report(u"免责性结论附了 HTTP 状态码 → 不提醒",
           not lint._lint_test_observations(_summary(markdown)),
           u"；".join(lint._lint_test_observations(_summary(markdown)))
           or u"（没提醒）")

    # **附了命令退出码** → 不提醒。
    markdown = (u"## 结论\n\n"
                u"导出功能没生效是环境问题。\n"
                u"编译命令退出码 1。\n")
    report(u"免责性结论附了命令退出码 → 不提醒",
           not lint._lint_test_observations(_summary(markdown)),
           u"；".join(lint._lint_test_observations(_summary(markdown)))
           or u"（没提醒）")

    # **附了产物路径** → 不提醒。
    markdown = (u"## 结论\n\n"
                u"导出功能没生效是环境问题。\n"
                u"详见 review/evidence/integration.json。\n")
    report(u"免责性结论附了产物路径 → 不提醒",
           not lint._lint_test_observations(_summary(markdown)),
           u"；".join(lint._lint_test_observations(_summary(markdown)))
           or u"（没提醒）")

    # **没有免责性措辞** → 不提醒（别把门禁写成永远报）。
    markdown = (u"## 结论\n\n"
                u"导出功能正常，HTTP 200，查到 3 行数据。\n")
    report(u"没有免责性措辞 → 不提醒",
           not lint._lint_test_observations(_summary(markdown)),
           u"；".join(lint._lint_test_observations(_summary(markdown)))
           or u"（没提醒）")

    # **专属规则挂在测试节点上** —— 别的节点不查这条。
    markdown = (u"## 结论\n\n"
                u"导出功能没生效是环境问题。\n")
    warnings = lint.lint_summary(_summary(markdown), node_id=TEST_NODE_ID)
    report(u"免责性观测这条规则挂在 dev.test 上（别的节点不查）",
           any(u"可复现观测" in text for text in warnings),
           u"；".join(warnings) or u"（没提醒）")
    warnings = lint.lint_summary(_summary(markdown), node_id="dev.plan")
    report(u"非 dev.test 节点不查免责性观测这条",
           not any(u"可复现观测" in text for text in warnings),
           u"；".join(warnings) or u"（没提醒）")


# ── 17：探针产物 ↔ 版本回归测试产物互相矛盾要机器点名 ──────────────────────────────


def scenario_contradictory_observations():
    """**同一接口在探针产物与版本回归测试产物里对不上** → 点名（矛盾事实优先）。"""
    from board_core.review import preflight

    base = tempfile.mkdtemp(prefix="contradiction-")
    try:
        feature_dir = _feature_dir(base, "H1")
        evidence_dir = os.path.join(feature_dir, "review", "evidence")

        # **探针 200、版本回归测试 401** → 对不上 → 点名。
        write_json(os.path.join(evidence_dir, "integration.json"), {
            "cases": [{"name": u"客群查询", "path": "/focusone/query",
                       "status": 200,
                       "businessState": {"hasData": True}}]})
        write_json(os.path.join(evidence_dir, "differential-test.json"), {
            "outcome": u"完成",
            "comparisons": [{"name": u"客群查询", "path": "/focusone/query",
                             "oldStatus": 401, "newStatus": 401,
                             "oldBusinessState": {"hasData": False},
                             "newBusinessState": {"hasData": False}}]})
        problems = preflight.check_contradictory_observations(feature_dir)
        report(u"探针与版本回归测试产物对不上 → 机器点名（矛盾事实优先）",
               bool(problems)
               and all(item.get("level") == preflight.WARN for item in problems)
               and any(u"不可能同时为真" in item.get("message", "")
                       for item in problems),
               u"；".join(item.get("message", "") for item in problems)
               or u"（没点名）")

        # **两边一致** → 不该报（别把门禁写成永远报）。
        write_json(os.path.join(evidence_dir, "integration.json"), {
            "cases": [{"name": u"客群查询", "path": "/focusone/query",
                       "status": 200,
                       "businessState": {"hasData": True}}]})
        write_json(os.path.join(evidence_dir, "differential-test.json"), {
            "outcome": u"完成",
            "comparisons": [{"name": u"客群查询", "path": "/focusone/query",
                             "oldStatus": 200, "newStatus": 200,
                             "oldBusinessState": {"hasData": True},
                             "newBusinessState": {"hasData": True}}]})
        problems = preflight.check_contradictory_observations(feature_dir)
        report(u"探针与版本回归测试产物一致 → 不报",
               not problems,
               u"；".join(item.get("message", "") for item in problems)
               or u"（没报）")

        # **路径配不上** → 不判（另一个接口，别误伤）。
        write_json(os.path.join(evidence_dir, "integration.json"), {
            "cases": [{"name": u"客群查询", "path": "/focusone/query",
                       "status": 200,
                       "businessState": {"hasData": True}}]})
        write_json(os.path.join(evidence_dir, "differential-test.json"), {
            "outcome": u"完成",
            "comparisons": [{"name": u"别的接口", "path": "/focusone/other",
                             "oldStatus": 401, "newStatus": 401}]})
        problems = preflight.check_contradictory_observations(feature_dir)
        report(u"探针与版本回归测试的接口路径配不上 → 不判",
               not problems,
               u"；".join(item.get("message", "") for item in problems)
               or u"（没报）")
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── 18：数据 → 端到端的传递链 ──────────────────────────────────────────────


def scenario_data_to_e2e_chain():
    """**「某筛选项有数据」这条发现，要真的一路传到端到端**。

    这条链有四环，缺一环就断：

    1. 数据项写了 ``frontendFilters[].pageStep`` —— 页面上怎么点这组条件；
    2. 查数证据 ``filterQuery`` / ``filterRows > 0`` —— 这组条件**真查得到**；
    3. 用例 ``actions`` 体现了这组条件 —— 与 pageStep 对得上；
    4. 端到端结果 ``dataRows >= 1`` —— 页面真查到了数据。

    **探索到的数据和造出来的数据都走这条链** —— 区别只在第 2 环的证据形态：
    探索到的写 ``anchor``（钉住哪一行），造出来的写 ``seed`` / ``marker`` /
    ``cleanup``，但都要有 ``filterQuery`` / ``filterRows``。
    """
    from board_core.review import preflight

    page_step = u"指标类型=客群"

    def _data_item():
        return {"id": "D1", "name": u"客群数据", "how": u"查库", "status": u"已造",
                "frontendPage": "/focusone/group",
                "frontendFilters": [{"field": "stat_type_cd", "param": "dwStatType",
                                     "value": "M", "label": u"客群",
                                     "pageStep": page_step}]}

    def _record(rows=3):
        # **造完/查完必须按页面筛选项再查一次** —— 这条查询才是「这组条件查得到」
        # 的证据；没有它，下面第 2 环就断了。
        return {"id": "D1", "query": "select 1 from t", "rows": 0,
                "seed": "insert into t (stat_type_cd) values ('M')",
                "marker": u"stat_type_cd 前缀 AUTODEV-D1-",
                "cleanup": u"delete from t where name like 'AUTODEV-D1-%'",
                "filterQuery": "select 1 from t where stat_type_cd='M'",
                "filterRows": rows}

    def _case(actions=None):
        return {"id": "C1", "name": u"客群查询", "menu": u"客群管理",
                "page": "/focusone/group", "data": "D1",
                "actions": actions if actions is not None else [page_step, u"点查询"],
                "expected": u"有数据", "focus": u"表现一般"}

    # ── 正例：四环全对 ──
    problems = preflight._frontend_filter_problems("D1", _data_item(), _record())
    problems += preflight._case_filter_sequence_problems(
        u"C1", _case(), _data_item())
    problems += preflight._shot_data_problems(
        u"C1", _case(), {"status": u"通过", "dataRows": 1})
    report(u"数据 → 端到端传递链：四环全对时不报",
           not problems,
           u"；".join(item.get("message", "") for item in problems)
           or u"（没报）")

    # ── 第 2 环断：这组条件其实查不到（造完/查完才发现）──
    problems = preflight._frontend_filter_problems(
        "D1", _data_item(), _record(rows=0))
    report(u"传递链断在第 2 环：filterRows = 0 → 错误级「在页面上筛不出来」",
           bool(problems)
           and all(item.get("level") == preflight.ERROR for item in problems)
           and any(u"筛不出来" in item.get("message", "") for item in problems),
           u"；".join(item.get("message", "") for item in problems)
           or u"（没报）")

    # ── 第 3 环断：用例没体现那组条件 ──
    problems = preflight._case_filter_sequence_problems(
        u"C1", _case(actions=[u"点查询"]), _data_item())
    report(u"传递链断在第 3 环：用例操作没体现筛选项 → 错误级",
           bool(problems)
           and all(item.get("level") == preflight.ERROR for item in problems)
           and any(u"操作里没体现" in item.get("message", "")
                   for item in problems),
           u"；".join(item.get("message", "") for item in problems)
           or u"（没报）")

    # ── 第 4 环断：页面上一行数据都没有，却判了「通过」──
    problems = preflight._shot_data_problems(
        u"C1", _case(), {"status": u"通过", "dataRows": 0})
    report(u"传递链断在第 4 环：截图里没数据却判「通过」→ 错误级",
           bool(problems)
           and all(item.get("level") == preflight.ERROR for item in problems)
           and any(u"空列表" in item.get("message", "") for item in problems),
           u"；".join(item.get("message", "") for item in problems)
           or u"（没报）")

    # ── 如实记了「无法判定」→ 空截图不算充数，不该拦 ──
    problems = preflight._shot_data_problems(
        u"C1", _case(), {"status": u"无法判定", "dataRows": 0, "reason": u"数据没到位"})
    report(u"传递链第 4 环：如实记「无法判定」→ 不拦（不算拿空截图充数）",
           not problems,
           u"；".join(item.get("message", "") for item in problems)
           or u"（没报）")


# ── 19：阶段 4 的只读输入口径要一致 ────────────────────────────────────────


def scenario_browser_stage_reads_test_data():
    """**总控的阶段契约表与阶段技能自己的「只读输入」表必须一致。**

    之前这两处打架：总控说阶段 4 只读两个文件，阶段技能的「公共前置」却让子代理
    去读 ``test-data.json`` / ``data-probe.json`` —— 子代理按哪份执行，
    能不能看到「哪组条件查得到数据」就不一样。**口径不一致 = 交接随机失效。**
    """
    root = os.path.join(ROOT, "skills", "autodev")
    control_path = os.path.join(root, "autodev-test", "SKILL.md")
    stage_path = os.path.join(root, "autodev-test-e2e", "SKILL.md")

    def _read(path):
        handle = io.open(path, "r", encoding="utf-8")
        try:
            return handle.read()
        finally:
            handle.close()

    control = _read(control_path)
    stage = _read(stage_path)

    # 总控的阶段契约表里，test.e2e 那一行的「产物」段。
    # **不写死行号** —— 节点顺序会调整（端到端验证现在是 71），按技能名找更稳。
    row = ""
    for line in control.splitlines():
        if line.startswith("|") and "autodev-test-e2e" in line:
            row = line
            break
    report(u"总控阶段契约表里 test.e2e 那一行的产物含 test-data.json",
           bool(row) and "test-data.json" in row,
           row or u"（没找到 test.e2e 那一行）")

    report(u"阶段技能自己的「只读输入」表含 review/test-data.json",
           u"review/test-data.json" in stage,
           u"（阶段技能里没提到）")


# ── 20：用户上下文必须真的能被阶段子代理读到 ─────────────────────────────

STAGE_SKILLS_WITH_CONTEXT = (
    u"autodev-test-prepare",
    u"autodev-test-runtime",
    u"autodev-test-e2e",
    u"autodev-test-review",
    u"autodev-test-verify",
)


def scenario_user_context_reaches_subagents():
    """**用户在主 agent 会话里给的上下文，阶段子代理必须读得到。**

    子代理在独立上下文里作业，**拿不到主 agent 的对话** —— 所以用户给的
    签名获取方式、地址、造数要求，主 agent 必须先落成 ``review/test-context.json``，
    再把这个文件的绝对路径交给子代理。

    这条链断在哪一环都会静默失效：

    1. 总控的阶段契约表没把上下文产物列进只读输入 → 子代理不知道有这份文件；
    2. 阶段技能自己的「只读输入」表没列 → 子代理按哪份执行就不确定；
    3. 派发规则没要求给绝对路径 → 相对路径在子代理的工作目录里可能指向别处；
    4. 子代理纪律文件没写「先读它」 → 上下文就在磁盘上却没人看。

    这四条缺一条，用户口头说的签名口径就到不了阶段子代理那里，
    401 只能靠猜 —— 而「猜是哪一类」正是这轮出过事的地方。
    """
    root = os.path.join(ROOT, "skills", "autodev")

    def _read(path):
        handle = io.open(path, "r", encoding="utf-8")
        try:
            return handle.read()
        finally:
            handle.close()

    control = _read(os.path.join(root, "autodev-test", "SKILL.md"))

    # ① 总控的阶段契约表：每个测试节点都要有自己的那一行（不漏节点）。
    # **只读输入的口径现在在每个阶段技能自己的「输入与产出」表里**（见 ③），
    # 总控表不再逐行列只读输入 —— 所以这里只查「每个节点都有契约行」。
    for name in STAGE_SKILLS_WITH_CONTEXT:
        row = ""
        for line in control.splitlines():
            if line.startswith(u"| ") and name in line:
                row = line
                break
        report(u"总控阶段契约表列出了节点技能 %s" % name,
               bool(row),
               row or u"（总控表里没找到 %s 那一行）" % name)

    # ② 派发规则：必须写明给绝对路径。
    report(u"总控派发规则要求给出上下文产物的绝对路径",
           u"绝对路径" in control and u"test-context.json" in control,
           u"（派发规则里没写绝对路径）")

    # ③ 各阶段技能自己的「只读输入」表也要列。
    for name in STAGE_SKILLS_WITH_CONTEXT:
        stage = _read(os.path.join(root, name, "SKILL.md"))
        report(u"阶段技能 %s 的「只读输入」含 review/test-context.json" % name,
               u"review/test-context.json" in stage,
               u"（阶段技能里没提到）")

    # ④ 子代理纪律文件：两个都要写明先读用户上下文。
    for agent in (u"test-phase-runner.md", u"test-prepare-readonly.md"):
        body = _read(os.path.join(ROOT, "agents", agent))
        report(u"子代理 %s 要求先读用户上下文" % agent,
               u"test-context.json" in body,
               u"（子代理文件里没提到）")


def scenario_user_context_suppresses_gaps():
    """**用户说过的签名口径，不该再进缺口清单问一遍。**

    主 agent 在会话里说了签名算法与密钥来源，落进 ``test-context.json``；
    如果缺口生成仍只看 ``test-targets.json``，prepare 阶段就会**再问一遍**
    用户已经回答过的问题 —— 用户体验是「我不是说了吗」，而且问出来的答案
    可能与已落盘的上下文不一致。

    这里真跑一遍 ``prepare_test.py``：

    1. 只写 ``test-context.json``（不写 targets），签名口径齐全；
    2. 跑 prepare，看 ``backend.auth`` / ``backend.auth.signature``
       **不在**缺口清单里；
    3. 上下文与 targets 冲突时，**上下文赢**（用户后来改了说法就按新的来）。
    """
    import shutil

    _spec = importlib.util.spec_from_file_location(
        "prepare_test_ctx", os.path.join(ROOT, "hooks", "prepare_test.py"))
    prepare_test = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(prepare_test)

    tmp = tempfile.mkdtemp(prefix="ctx-gaps-")
    try:
        feature_dir = os.path.join(tmp, ".autobizdevops", "features", "F1")
        review = os.path.join(feature_dir, "review")
        os.makedirs(review)

        context = {
            "schemaVersion": 1,
            "backend": {
                "baseUrl": "http://localhost:8080",
                "auth": {
                    "enabled": True,
                    "type": "gateway-hmac",
                    "howToGet": "测试账号由宿主登录，凭据仅从环境变量注入",
                    "signature": {
                        "algorithm": "SM3-HMAC",
                        "keySource": "env:SIGNING_KEY",
                        "timestamp": "header:timestamp",
                        "nonce": "header:nonce",
                    },
                    "headersFromEnv": {"Authorization": "TEST_AUTH_TOKEN"},
                },
            },
            "notes": ["签名密钥在网关侧配置"],
        }
        write_json(os.path.join(review, "test-context.json"), context)

        # **预先写一份旧口径的 targets** —— 上下文应当覆盖它。
        write_json(os.path.join(review, "test-targets.json"), {
            "backend": {
                "baseUrl": "http://localhost:9999",
                "auth": {"enabled": True, "type": "jwt", "howToGet": "旧说法"},
            },
        })

        result = prepare_test.prepare(feature_dir, {"backend": tmp, "refresh": True})
        gap_ids = [item.get("id") for item in (result.get("gaps") or [])]

        report(u"用户上下文里的签名口径不进缺口清单",
               u"backend.auth" not in gap_ids and u"backend.auth.signature" not in gap_ids,
               u"gaps=%s" % u"、".join([str(item) for item in gap_ids]))

        report(u"用户上下文里的 baseUrl 不进缺口清单",
               u"backend.baseUrl" not in gap_ids,
               u"gaps=%s" % u"、".join([str(item) for item in gap_ids]))

        auth = ((result.get("targets") or {}).get("backend") or {}).get("auth") or {}
        report(u"上下文覆盖旧口径（签名算法取上下文）",
               (auth.get("signature") or {}).get("algorithm") == u"SM3-HMAC",
               u"signature=%s" % json.dumps(auth.get("signature"), ensure_ascii=False))

        report(u"上下文覆盖旧口径（howToGet 取上下文）",
               auth.get("howToGet") == context["backend"]["auth"]["howToGet"],
               u"howToGet=%s" % auth.get("howToGet"))

        report(u"合并结果里点名了「用户上下文已确认的口径」",
               bool((result.get("userContext") or {}).get("applied")),
               u"applied=%s" % u"、".join((result.get("userContext") or {}).get("applied") or []))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ── 21：阶段 3 的证据不许凭空消失 ────────────────────────────────────────

FAKE_JUNIT_SCRIPT = u"""# -*- coding: utf-8 -*-
import io, os, sys
folder = os.path.join(sys.argv[1], "target", "surefire-reports")
if not os.path.isdir(folder):
    os.makedirs(folder)
name = sys.argv[2]
cases = []
for index in range(15):
    cases.append('  <testcase classname="demo.%s" name="test%02d"/>' % (name, index))
text = ('<?xml version="1.0" encoding="UTF-8"?>\\n'
        '<testsuite name="demo.%s" tests="15" failures="0" errors="0" skipped="0">\\n'
        % name + "\\n".join(cases) + "\\n</testsuite>\\n")
handle = io.open(os.path.join(folder, "TEST-demo.%s.xml" % name), "w", encoding="utf-8")
handle.write(text)
handle.close()
sys.stdout.write("fake tests done\\n")
"""

FAKE_COMPILE_SCRIPT = u"""# -*- coding: utf-8 -*-
import sys
sys.stdout.write("compiling...\\n")
sys.exit(int(sys.argv[1]))
"""


def scenario_evidence_lifecycle():
    """**阶段 3 的证据不能凭空消失** —— 真跑一遍测试节点与编译节点。

    复现的是真实现场：子代理报了「15/15 通过」，复核时
    ``review/unit-test.json`` / ``review/evidence/compile.txt`` 都不在了。
    三个成因都在这里被点住：

    1. **归档不许删源文件** —— 原来复制完就删 ``unit-test.json``，
       收编器认的位置被清空，只剩「多节点收尾合并」才补得回来；
    2. **新一轮不许删旧证据** —— 原来开跑前直接删，新一轮没跑完就是空的；
    3. **没跑完不许报通过** —— 只跑了一半的节点不能被合并成「通过」。
    """
    from board_core.review import evidence as review_evidence
    from board_core.review import testscope

    tmp = tempfile.mkdtemp(prefix="evidence-life-")
    try:
        project_dir = os.path.join(tmp, "project")
        feature_dir = os.path.join(project_dir, ".autobizdevops", "features", "F1")
        evidence_dir = os.path.join(feature_dir, "review", "evidence")
        os.makedirs(evidence_dir)
        repo = os.path.join(tmp, "repo")
        os.makedirs(repo)

        # **阶段 1 的改动范围** —— 假仓库里有 git、有未提交改动。
        subprocess.run(["git", "init", "-q", repo], check=False)
        write_text(os.path.join(repo, "Demo.java"), "class Demo {}\n")
        # 报告要有对应源码 —— 否则会被当成「孤儿报告」而不计入计数。
        write_text(os.path.join(repo, "demo", "DemoTest.java"),
                   "package demo;\npublic class DemoTest {}\n")
        write_text(os.path.join(repo, "demo", "DemoTest2.java"),
                   "package demo;\npublic class DemoTest2 {}\n")
        subprocess.run(["git", "-C", repo, "add", "-A"], check=False)
        subprocess.run(["git", "-C", repo, "-c", "user.email=a@b.c",
                        "-c", "user.name=test", "commit", "-q", "-m", "init"],
                       check=False)
        write_text(os.path.join(repo, "Demo.java"), "class Demo { int x; }\n")
        changed = testscope._changed_files(repo)
        report(u"阶段 1：算得出本轮改动文件（不是「无改动文件」）",
               any("Demo.java" in item for item in changed),
               u"changed=%s" % changed)

        test_script = os.path.join(tmp, "fake_test.py")
        write_text(test_script, FAKE_JUNIT_SCRIPT)
        compile_script = os.path.join(tmp, "fake_compile.py")
        write_text(compile_script, FAKE_COMPILE_SCRIPT)
        test_cmd = '"%s" "%s" "%s" DemoTest' % (sys.executable, test_script, repo)
        test_cmd2 = '"%s" "%s" "%s" DemoTest2' % (sys.executable, test_script, repo)
        compile_ok = '"%s" "%s" 0' % (sys.executable, compile_script)
        compile_bad = '"%s" "%s" 1' % (sys.executable, compile_script)

        write_json(os.path.join(feature_dir, "review", "test-targets.json"),
                   {"backend": {"path": repo}})

        args = {"feature": "F1", "project_dir": project_dir, "repo": repo,
                "test_budget": 300, "test_timeout": 120,
                "test_cmds": [], "compile_cmds": []}
        plan_by_id = {
            "unit-tests": {"id": "unit-tests", "kind": "test", "payload": {}},
            "unit-tests-2": {"id": "unit-tests-2", "kind": "test", "payload": {}},
        }
        context = {"args": args, "feature_dir": feature_dir, "repo_root": repo,
                   "state": {"completedNodes": {}, "nodeResults": {}},
                   "plan_by_id": plan_by_id}
        json_path = os.path.join(evidence_dir, "unit-test.json")

        # ── 只跑第一个单测节点 ──
        node = {"id": "unit-tests",
                "payload": {"repoRoot": repo, "commands": [test_cmd],
                            "testCommandCount": 2, "testBudgetSeconds": 300,
                            "commandTimeoutSeconds": 120}}
        run_test_pipeline._run_test(node, context)

        report(u"跑完一个单测节点 → 收编位置就有证据文件（不是空的）",
               os.path.isfile(json_path), json_path)
        payload = {}
        if os.path.isfile(json_path):
            handle = io.open(json_path, "r", encoding="utf-8")
            try:
                payload = json.load(handle)
            finally:
                handle.close()
        report(u"只跑了一半 → 记录写清「没覆盖完」",
               list(payload.get("missingNodes") or []) == ["unit-tests-2"],
               u"missingNodes=%s coveredNodes=%s"
               % (payload.get("missingNodes"), payload.get("coveredNodes")))
        rejected = False
        try:
            review_evidence.parse_unit_test_json(payload)
        except ValueError as error:
            rejected = True
            detail = u"%s" % error
        report(u"只跑了一半 → 收编器判它不是有效通过证据", rejected,
               detail if rejected else u"（被当成通过了）")

        # ── 再跑第二个节点 ──
        node2 = {"id": "unit-tests-2",
                 "payload": {"repoRoot": repo, "commands": [test_cmd2],
                             "testCommandCount": 2, "testBudgetSeconds": 300,
                             "commandTimeoutSeconds": 120}}
        run_test_pipeline._run_test(node2, context)

        report(u"两个节点跑完 → 证据文件仍在", os.path.isfile(json_path))
        failures = []
        collected = review_evidence.collect_from_evidence_dir(feature_dir, failures)
        section = collected.get("unitTest") or {}
        report(u"两个节点跑完 → 收编拿到 30 通过 / 0 失败",
               section.get("passed") == 30 and not section.get("failed"),
               u"section=%s failures=%s" % (section, failures))
        report(u"两个节点跑完 → 结论是 passed",
               section.get("outcome") in ("pass", "passed"),
               u"outcome=%s" % section.get("outcome"))

        # ── 新一轮开跑：上一轮证据不许被删掉 ──
        run_test_pipeline._reset_run_evidence(feature_dir)
        history = os.path.join(evidence_dir, "history")
        kept = []
        for root, _dirs, names in os.walk(history):
            kept.extend(os.path.join(root, name) for name in names)
        report(u"新一轮开跑 → 上一轮证据进历史目录（没被删）",
               any(item.endswith("unit-test.json") for item in kept),
               u"kept=%s" % kept)

        # ── 编译节点：两个节点，一个成功一个失败 ──
        build_plan = {
            "build": {"id": "build", "kind": "build", "payload": {}},
            "build-2": {"id": "build-2", "kind": "build", "payload": {}},
        }
        build_context = dict(context)
        build_context["plan_by_id"] = build_plan
        compile_path = os.path.join(evidence_dir, "compile.txt")
        build_results = {}
        for node_id, command in (("build", compile_ok), ("build-2", compile_bad)):
            build_node = {"id": node_id,
                          "payload": {"builds": [{"name": "workspace",
                                                  "commands": [command],
                                                  "cwd": repo}],
                                      "repoRoot": repo, "parallel": False,
                                      "buildCommandCount": 2}}
            build_results[node_id] = run_test_pipeline._run_build(build_node, build_context)

        # **编译证据在段末统一合并** —— 段中只写各节点自己的 compile-<节点>.txt，
        # 避免「兄弟节点还没跑完就被判成缺证据、compile.txt 短暂是失败状态」。
        with run_test_pipeline._BUILD_EVIDENCE_LOCK:
            run_test_pipeline._finalize_build_evidence(
                build_context["feature_dir"], ["build", "build-2"], build_results)

        report(u"编译节点跑完 → 收编位置有 compile.txt",
               os.path.isfile(compile_path), compile_path)
        text = u""
        if os.path.isfile(compile_path):
            handle = io.open(compile_path, "r", encoding="utf-8")
            try:
                text = handle.read()
            finally:
                handle.close()
        report(u"合并后的 compile.txt 保留各节点原文（能核对）",
               text.count("compiling...") >= 2, u"text=%s" % text[-300:])
        parsed = review_evidence.parse_compile(text)
        report(u"有节点编译失败 → 末行退出码不是 0（不能报通过）",
               parsed is not None and u"失败" in (parsed or {}).get("status", u""),
               u"parsed=%s" % parsed)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def scenario_command_style_and_flow_read():
    """**命令写法与流程记录读取** —— 两个真实报错的根因都要被挡住。

    真实报错一：``cd <插件目录> && python hooks/prepare_test.py ... 2>&1 | tail -80``
    被宿主直接拒掉（``Command forbidden: unsupported or dynamic shell syntax``）——
    各 test 节点技能文档必须写明「一条命令一件事」，否则 agent 还会自己拼复合语法。

    真实报错二：agent 手写 ``python -c`` 把 ``flow.json`` 的 ``sections`` 当对象遍历，
    报 ``AttributeError: 'list' object has no attribute 'items'`` ——
    ``sections`` 是**数组**；读它必须走插件脚本 ``hooks/flow_sections.py``。
    """
    reference = os.path.join(ROOT, "skills", "references", "command-execution.md")
    report(u"共享参考 command-execution.md 存在",
           os.path.isfile(reference),
           reference)
    reference_text = ""
    if os.path.isfile(reference):
        with io.open(reference, encoding="utf-8") as handle:
            reference_text = handle.read()

    node_skills = [
        os.path.join(ROOT, "skills", "autodev", "autodev-test", "SKILL.md"),
        os.path.join(ROOT, "skills", "autodev", "autodev-test-prepare", "SKILL.md"),
        os.path.join(ROOT, "skills", "autodev", "autodev-test-runtime", "SKILL.md"),
        os.path.join(ROOT, "skills", "autodev", "autodev-test-e2e", "SKILL.md"),
        os.path.join(ROOT, "skills", "autodev", "autodev-test-verify", "SKILL.md"),
        os.path.join(ROOT, "skills", "autodev", "autodev-test-review", "SKILL.md"),
    ]
    missing_rule = []
    missing_flow = []
    for skill_path in node_skills:
        name = os.path.basename(os.path.dirname(skill_path)) + "/SKILL.md"
        if not os.path.isfile(skill_path):
            missing_rule.append(u"%s 不存在" % name)
            continue
        with io.open(skill_path, encoding="utf-8") as handle:
            text = handle.read()
        if u"Command forbidden: unsupported or dynamic shell syntax" not in text:
            missing_rule.append(u"%s 没写明宿主会拒复合语法" % name)
        if u"flow_sections.py" not in text:
            missing_flow.append(u"%s 没指向 flow_sections.py" % name)
    report(u"各 test 节点技能都写明「宿主拒复合语法」", not missing_rule,
           u"\n".join(missing_rule))
    report(u"各 test 节点技能都指向 flow_sections.py", not missing_flow,
           u"\n".join(missing_flow))
    report(u"共享参考写清 sections 是数组 + flow_sections 用法",
           (u"sections" in reference_text and u"数组" in reference_text
            and u"flow_sections.py" in reference_text),
           "")

    # 真跑 flow_sections.py：sections 是数组，能读出已写节与缺节。
    base = tempfile.mkdtemp(prefix="smoke_flow_")
    try:
        feature_dir = _feature_dir(base, "FLOW1")
        write_json(os.path.join(feature_dir, "flow.json"), {
            "sections": [
                {"key": "test.prepare", "label": u"测试准备", "headline": u"范围已定",
                 "markdown": u"正文", "storedAt": "2026-12-17T09:00:00", "gitHead": "abc1234"},
                {"key": "dev.test", "label": u"测试验证", "headline": u"用例全过",
                 "markdown": u"正文", "storedAt": "2026-12-17T10:00:00"},
            ],
            "context": {},
            "requiredSections": ["test.prepare", "dev.test", "dev.delivery"],
            "requiredSectionLabels": {"dev.delivery": u"交付总结"},
        })
        process = subprocess.run(
            [sys.executable, os.path.join(ROOT, "hooks", "flow_sections.py"),
             "--feature", "FLOW1", "--project-dir", base],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = process.stdout.decode("utf-8", "replace")
        payload = {}
        try:
            payload = json.loads(output)
        except ValueError:
            pass
        report(u"flow_sections.py 真跑成功并读出各节",
               process.returncode == 0 and isinstance(payload.get("sections"), list)
               and [item.get("key") for item in payload.get("sections") or []]
               == ["test.prepare", "dev.test"],
               output)
        report(u"flow_sections.py 报出还差哪几节",
               payload.get("missingSections") == ["dev.delivery"],
               json.dumps(payload.get("missingSections"), ensure_ascii=False))
        report(u"flow.json 的 sections 确实是数组（不是对象）",
               isinstance(payload.get("sections"), list)
               and all(isinstance(item, dict) for item in payload.get("sections") or []),
               "")

        # 第二个正确姿势：通用查询脚本也能读出同样的 key。
        query = subprocess.run(
            [sys.executable, os.path.join(ROOT, "hooks", "query_json_fields.py"),
             "--file", os.path.join(feature_dir, "flow.json"),
             "--field", "sections.*.key"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        query_text = query.stdout.decode("utf-8", "replace")
        report(u"query_json_fields.py 也能读出 sections 的 key",
               query.returncode == 0 and "test.prepare" in query_text,
               query_text)
    finally:
        shutil.rmtree(base, ignore_errors=True)


def main():
    scenario_auth_and_empty()
    scenario_ab_false_green()
    scenario_worktree_residue()
    scenario_stop_order()
    scenario_services_stop_gate()
    scenario_script_checks()
    scenario_filter_sequence()
    scenario_second_round_gates()
    scenario_ab_cases_against_probe()
    scenario_entry_with_browser()
    scenario_preflight_entry()
    scenario_test_runner_entry()
    scenario_acceptance_auto()
    scenario_probe_empty_result_contradiction()
    scenario_test_observation_lint()
    scenario_contradictory_observations()
    scenario_data_to_e2e_chain()
    scenario_browser_stage_reads_test_data()
    scenario_user_context_reaches_subagents()
    scenario_user_context_suppresses_gaps()
    scenario_evidence_lifecycle()
    scenario_command_style_and_flow_read()
    print("")
    print(u"复现结果：%d/%d 符合预期" % (sum(1 for item in PASSED if item), len(PASSED)))
    return 0 if all(PASSED) else 1


if __name__ == "__main__":
    raise SystemExit(main())
