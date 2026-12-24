# -*- coding: utf-8 -*-
"""**造数与截图新门禁的真跑冒烟** —— 四个坑各造一个真实场景，逐个跑一遍。

不跑夹具、不看「单测全绿」—— **直接调真模块**，看它到底拦不拦：

1. **造 A 查 B** —— 后端配置连的是 ``db-a/hr``，``dataSources`` 写的是 ``db-b/hr``：
   造数引擎 ``plan`` 阶段应当**报错**，并把两边地址都列出来；
2. **造的值页面不用** —— 声明的 ``param`` 不在实测请求参数里：
   ``plan`` 阶段应当报错（页面上没有这个筛选项）；
3. **枚举码与中文对不上** —— ``value`` 写对了但 ``label`` 与页面显示的不一致：
   应当报错；
4. **截图没等加载 / 没滚到改动点** —— 注册脚本的静态校验应当拦下。

跑法（插件根目录）::

    py -3 scripts/smoke_data_and_shot.py
"""

import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from board_core.review import dataexec, datasource, pageprobe, preflight  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "save_browser_script", os.path.join(ROOT, "hooks", "save_browser_script.py"))
save_browser_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(save_browser_script)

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


# ── 场景夹具 ────────────────────────────────────────────────────────────


def make_backend_repo(root, host="db-a", database="hr", extra=None):
    """一个真实的后端仓库目录 —— 里面放真的 application.yml。

    ``extra`` —— 额外的配置文件 ``[(相对名, 内容)]``（测 profile 覆盖等）。
    """
    repo = os.path.join(root, "backend")
    resources = os.path.join(repo, "src", "main", "resources")
    os.makedirs(resources)
    write_text(os.path.join(resources, "application.yml"),
               u"server:\n  port: 8080\nspring:\n  datasource:\n"
               u"    url: jdbc:mysql://%s:3306/%s?useSSL=false\n"
               u"    username: app\n" % (host, database))
    for name, content in extra or []:
        write_text(os.path.join(resources, name), content)
    return repo


def scenario_datasource_in_profile():
    """数据源只写在 ``application-dev.yml`` 里 —— 必须读得到。"""
    root = tempfile.mkdtemp(prefix="smoke-ds-prof-")
    try:
        backend = make_backend_repo(
            root, host="db-a", database="hr",
            extra=[("application-dev.yml",
                    u"spring:\n  profiles:\n    active: dev\n"
                    u"  datasource:\n    url: jdbc:mysql://db-dev:3306/hr_dev\n")])
        sources = datasource.collect_backend_datasources(backend)
        hosts = [item["host"] for item in sources]
        report("数据源写在 application-dev.yml 里 → 读得到（profile 覆盖生效）",
               u"db-dev" in hosts, u"读到的主机：%s" % u"、".join(hosts) or u"（空）")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_datasource_inactive_profile():
    """**没激活**的 profile 里的库不算数 —— 那是应用根本没连的库。"""
    root = tempfile.mkdtemp(prefix="smoke-ds-inact-")
    try:
        backend = make_backend_repo(
            root, host="db-a", database="hr",
            extra=[("application-dev.yml",
                    u"spring:\n  datasource:\n    url: jdbc:mysql://db-dev:3306/hr_dev\n")])
        sources = datasource.collect_backend_datasources(backend)
        hosts = [item["host"] for item in sources]
        report("未激活 profile 里的库不算数（激活 dev 时才认 db-dev）",
               u"db-dev" not in hosts, u"读到的主机：%s" % u"、".join(hosts) or u"（空）")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_datasource_dynamic_multisource():
    """动态多数据源（``dynamic.datasource.master.url``）—— 必须读得到。"""
    root = tempfile.mkdtemp(prefix="smoke-ds-dyn-")
    try:
        backend = make_backend_repo(
            root, host="db-a", database="hr",
            extra=[("application-dynamic.yml",
                    u"spring:\n  profiles:\n    active: dynamic\n"
                    u"  datasource:\n    dynamic:\n      datasource:\n"
                    u"        master:\n          url: jdbc:mysql://db-master:3306/hr\n")])
        sources = datasource.collect_backend_datasources(backend)
        hosts = [item["host"] for item in sources]
        report("动态多数据源（dynamic.datasource.master.url）→ 读得到",
               u"db-master" in hosts, u"读到的主机：%s" % u"、".join(hosts) or u"（空）")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_datasource_multisource_same_file():
    """**同一个文件**里的多数据源（动态数据源最常见的形态）—— 都要读到。"""
    root = tempfile.mkdtemp(prefix="smoke-ds-multi-")
    try:
        backend = make_backend_repo(
            root, host="db-a", database="hr",
            extra=[("application-multi.yml",
                    u"spring:\n  profiles:\n    active: multi\n"
                    u"  datasource:\n    dynamic:\n      datasource:\n"
                    u"        master:\n          url: jdbc:mysql://db-master:3306/hr\n"
                    u"        slave:\n          url: jdbc:mysql://db-slave:3306/hr\n")])
        sources = datasource.collect_backend_datasources(backend)
        hosts = [item["host"] for item in sources]
        report("同一文件里的多数据源（master + slave）→ 都读到",
               u"db-master" in hosts and u"db-slave" in hosts,
               u"读到的主机：%s" % u"、".join(hosts) or u"（空）")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_clickhouse_port_compatible():
    """ClickHouse 8123（HTTP）与 9000（原生）是同一台服务器 —— 不能误拦。"""
    left = {"kind": "clickhouse", "host": "ch.example", "port": 9000,
            "database": "dw"}
    right = {"kind": "clickhouse", "host": "ch.example", "port": 8123,
             "database": "dw"}
    same = datasource._same_target(left, right)
    other = datasource._same_target(
        left, {"kind": "clickhouse", "host": "ch.example", "port": 9000,
               "database": "other_db"})
    report("ClickHouse 8123 与 9000 视为同一个库（但库名不同仍算不同）",
           same and not other)


def make_feature(root, backend_repo, data_sources, filters, probe_extra):
    """造一个 feature 目录（造数清单 + 实测记录）。"""
    feature_dir = os.path.join(root, ".autobizdevops", "features", "F-1")
    review = os.path.join(feature_dir, "review")
    os.makedirs(review)
    write_json(os.path.join(review, "test-targets.json"), {
        "backend": {"path": backend_repo},
        "dataSources": data_sources,
    })
    write_json(os.path.join(review, "test-data.json"), {
        "data": [{
            "id": "D1",
            "name": "一条在职员工",
            "how": "先按 marker 查询，未命中则插入并核验",
            "status": "已造",
            "frontendPage": "/staff/list",
            "frontendFilters": filters,
            "execution": {
                "schemaVersion": 1,
                "managedBy": "engine",
                "target": "hr",
                "marker": {"column": "run_no", "prefix": "F1"},
                "uniqueKey": ["run_no"],
                "locate": {"kind": "sql.select", "table": "staff",
                           "columns": ["id"], "where": {"run_no": {"eq": {"ref": "marker"}}}},
                "write": {"kind": "sql.insert", "table": "staff",
                          "columns": ["run_no", "dept_id", "status"],
                          "values": [[{"ref": "marker"}, 10, "A"]]},
                "verify": {"kind": "sql.select", "table": "staff",
                           "columns": ["id"], "where": {"run_no": {"eq": {"ref": "marker"}}}},
                "cleanup": {"kind": "sql.delete", "table": "staff",
                            "where": {"run_no": {"eq": {"ref": "marker"}}}},
            },
        }],
    })
    write_json(os.path.join(review, "evidence", "data-probe.json"), {
        "data": [dict({"id": "D1", "query": "select 1", "rows": 1}, **probe_extra)],
    })
    return feature_dir


def data_sources(host="db-a", database="hr"):
    return [{
        "id": "hr", "kind": "mysql", "envName": "test",
        "host": host, "port": 3306, "user": "autodev", "database": database,
        "passwordRef": {"env": "AUTODEV_MYSQL_PWD"},
        "allowTables": ["staff"],
    }]


GOOD_PROBE = {
    "pageRequest": {"method": "GET", "path": "/api/staff/list",
                    "params": {"deptId": "10", "status": "A"}},
    "filterOptions": {"status": [{"value": "A", "label": "在职"}],
                      "deptId": [{"value": "10", "label": "研发部"}]},
    "filterQuery": "select count(*) from staff where status='A' and dept_id=10",
    "filterRows": 1,
}


# ── 场景 1：造 A 查 B ───────────────────────────────────────────────────


def scenario_datasource_mismatch():
    root = tempfile.mkdtemp(prefix="smoke-ds-")
    try:
        backend = make_backend_repo(root, host="db-a", database="hr")
        feature_dir = make_feature(root, backend,
                                   data_sources(host="db-b", database="hr"),
                                   [{"field": "status", "param": "status",
                                     "value": "A", "label": "在职"}],
                                   GOOD_PROBE)
        try:
            dataexec.build_plan(feature_dir)
            report("造数连的库与后端实际连接的库不一致 → plan 阶段报错", False,
                   "没有报错 —— 造 A 查 B 会被放过")
        except Exception as error:
            message = str(error)
            ok = u"db-b" in message and u"db-a" in message
            report("造数连的库与后端实际连接的库不一致 → plan 阶段报错", ok, message)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_datasource_match():
    root = tempfile.mkdtemp(prefix="smoke-ds-ok-")
    try:
        backend = make_backend_repo(root, host="db-a", database="hr")
        feature_dir = make_feature(root, backend, data_sources(host="db-a"),
                                   [{"field": "status", "param": "status",
                                     "value": "A", "label": "在职"}],
                                   GOOD_PROBE)
        try:
            plan = dataexec.build_plan(feature_dir)
            report("造数连的库与后端一致 → plan 通过", bool(plan.get("planId")))
        except Exception as error:
            report("造数连的库与后端一致 → plan 通过", False, str(error))
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ── 场景 2：造的值页面不用 / 枚举码与中文对不上 ─────────────────────────


def scenario_filter_mismatch():
    root = tempfile.mkdtemp(prefix="smoke-fp-")
    try:
        backend = make_backend_repo(root)
        feature_dir = make_feature(root, backend, data_sources(),
                                   [{"field": "status", "param": "salaryLevel",
                                     "value": "A", "label": "在职"}],
                                   GOOD_PROBE)
        try:
            dataexec.build_plan(feature_dir)
            report("声明的筛选项页面上根本没有 → plan 阶段报错", False,
                   "没有报错 —— 造了页面不用的筛选项会被放过")
        except Exception as error:
            report("声明的筛选项页面上根本没有 → plan 阶段报错", True, str(error))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_label_mismatch():
    root = tempfile.mkdtemp(prefix="smoke-lb-")
    try:
        backend = make_backend_repo(root)
        feature_dir = make_feature(root, backend, data_sources(),
                                   [{"field": "status", "param": "status",
                                     "value": "A", "label": "离职"}],
                                   GOOD_PROBE)
        try:
            dataexec.build_plan(feature_dir)
            report("枚举码与页面显示的中文对不上 → plan 阶段报错", False,
                   "没有报错 —— 中文对不上会被放过")
        except Exception as error:
            report("枚举码与页面显示的中文对不上 → plan 阶段报错", True, str(error))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_value_not_observed():
    root = tempfile.mkdtemp(prefix="smoke-vl-")
    try:
        backend = make_backend_repo(root)
        feature_dir = make_feature(root, backend, data_sources(),
                                   [{"field": "status", "param": "status",
                                     "value": "Z", "label": "在职"}],
                                   GOOD_PROBE)
        try:
            dataexec.build_plan(feature_dir)
            report("造的值不是页面在用的枚举码 → plan 阶段报错", False,
                   "没有报错 —— 造了页面不用的枚举码会被放过")
        except Exception as error:
            report("造的值不是页面在用的枚举码 → plan 阶段报错", True, str(error))
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ── 场景 3：前置门禁（造数清单缺实测记录） ─────────────────────────────


def scenario_preflight_missing_probe():
    root = tempfile.mkdtemp(prefix="smoke-pf-")
    try:
        backend = make_backend_repo(root)
        feature_dir = make_feature(root, backend, data_sources(),
                                   [{"field": "status", "param": "status",
                                     "value": "A", "label": "在职"}],
                                   {"query": "select 1", "rows": 1})
        problems = pageprobe.check_data_items(feature_dir)
        errors = [item for item in problems if item.get("level") == u"error"]
        ok = bool(errors) and u"pageRequest" in (errors[0].get("message") or u"")
        report("实测记录缺失 → 前置检查报错", ok,
               errors[0].get("message") if errors else u"没有报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_preflight_query_must_mention_filter():
    root = tempfile.mkdtemp(prefix="smoke-pf2-")
    try:
        backend = make_backend_repo(root)
        probe = dict(GOOD_PROBE)
        probe["filterQuery"] = "select count(*) from staff"
        feature_dir = make_feature(root, backend, data_sources(),
                                   [{"field": "status", "param": "status",
                                     "value": "A", "label": "在职"}],
                                   probe)
        problems = pageprobe.check_data_items(feature_dir)
        errors = [item for item in problems if item.get("level") == u"error"]
        ok = bool(errors) and u"filterQuery" in (errors[0].get("message") or u"")
        report("filterQuery 没带筛选条件 → 前置检查报错", ok,
               errors[0].get("message") if errors else u"没有报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


# ── 场景 4：脚本静态校验（截图前没等加载 / 没滚到改动点） ───────────────


def _script(with_ready=True, with_scroll=True):
    helper = []
    if with_ready:
        helper.append(u'  const waitDataReady = async () => { '
                      u'await page.waitForLoadState("networkidle"); };')
    if with_scroll:
        helper.append(u'  const scrollToFocus = async (focus) => { '
                      u'await page.getByText(focus).first().scrollIntoViewIfNeeded(); };')
    # **与真实模板同形** —— 两个动作在 ``run`` 里、截图之前被调用。
    calls = []
    if with_ready:
        calls.append(u"    try { await waitDataReady(); } catch (e) {}")
    if with_scroll:
        calls.append(u"    try { await scrollToFocus(\"改动点\"); } catch (e) {}")
    return u"""
import { test } from "@playwright/test";
// cmb-browser-panel-width: 1920
const EVIDENCE_DIR = "D:/x";
test("t", async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
%s
  const run = async (name, shot, fn) => {
    try { await fn(); } catch (e) {}
%s
    try { await page.screenshot({ path: EVIDENCE_DIR + "/" + shot }); } catch (e) {}
  };
  await run("a", "a.png", async () => {
    await page.goto("http://x/");
    await expect(page.getByRole("cell", { name: "张三" }).first()).toHaveText("张三");
  });
});
""" % (u"\n".join(helper), u"\n".join(calls))


def scenario_script_static_checks():
    _variables, problems = save_browser_script.validate_script(_script(False, False))
    has_ready = any(u"等数据加载完成" in item for item in problems)
    has_scroll = any(u"滚动到改动点" in item for item in problems)
    report("脚本截图前没等加载、没滚到改动点 → 注册校验拦下",
           has_ready and has_scroll, u"\n".join(problems))

    _variables, problems = save_browser_script.validate_script(_script(True, True))
    report("脚本截图前等加载 + 滚到改动点 → 注册校验放行",
           not problems, u"\n".join(problems))


# ── 场景 4′：截图时机（本轮新坑） ────────────────────────────────────────
#
# **上一轮的门禁只问「有没有一个 wait」** —— 于是下面四种写法全部放行，
# 拍出来的图都是「组件还没渲染完 / 浮层还开着」的半成品。
#
# 这一轮的门禁改判三件事：**顺序**、**失败不被吞**、**浮层已收起**。

_HEAD = u"""import { test } from "@playwright/test";
// cmb-browser-panel-width: 1920
const EVIDENCE_DIR = "D:/x";
test("t", async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
"""

_TAIL = u"""});
"""


def _shot_script(helper_body, case_body=None):
    """造一份「有 run helper + 一条用例」的脚本。

    ``helper_body`` —— ``run`` helper 的函数体（截图前的准备动作）；
    ``case_body``  —— 用例体（默认只断言一个真实文本）。
    """
    if case_body is None:
        case_body = (u'    await page.goto("http://x/");\n'
                     u'    await expect(page.getByRole("cell", { name: "张三" }).first()).toHaveText("张三");')
    return (_HEAD
            + u"  const run = async (name, shot, fn) => {\n"
            + helper_body
            + u"    await run(\"a\", \"a.png\", async () => {\n"
            + case_body + u"\n"
            + u"    });\n"
            + _TAIL)


def scenario_shot_order():
    """**截图排在等加载之前** → 必须拦下（拍到的是没加载完的画面）。"""
    script = _shot_script(
        u"    try { await fn(); } catch (e) {}\n"
        u"    try { await page.screenshot({ path: EVIDENCE_DIR + \"/\" + shot }); } catch (e) {}\n"
        u"    await page.waitForLoadState(\"networkidle\", { timeout: 8000 });\n")
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"之前" in item]
    report("截图排在「等数据加载完成」之前 → 注册校验拦下", bool(hit),
           u"；".join(hit) or u"（没拦下）")


def scenario_shot_wait_swallowed():
    """**等加载的失败被空 catch 吞掉** → 必须拦下。

    **这就是插件自己发的模板原来的写法** —— 超时后静默继续，
    组件还没渲染完就照拍。
    """
    script = _shot_script(
        u"    try { await fn(); } catch (e) {}\n"
        u"    const waitDataReady = async () => {\n"
        u"      try { await page.waitForLoadState(\"networkidle\", { timeout: 8000 }); } catch (e) {}\n"
        u"    };\n"
        u"    try { await waitDataReady(); await scrollToFocus(\"改动点\"); } catch (e) {}\n"
        u"    try { await page.screenshot({ path: EVIDENCE_DIR + \"/\" + shot }); } catch (e) {}\n")
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"吞掉" in item]
    report("「等数据加载完成」的失败被空 catch 吞掉 → 注册校验拦下", bool(hit),
           u"；".join(hit) or u"（没拦下）")


def scenario_shot_wait_failure_recorded():
    """**失败有去处（catch 里抛 UnverifiableError）** → 不该拦。

    **豁免不是后门** —— 有动作的 catch 意味着「没等到位」会被记成
    「无法判定」，这正是要的行为。
    """
    script = _shot_script(
        u"    try { await fn(); } catch (e) {}\n"
        u"    const waitDataReady = async () => {\n"
        u"      try { await page.waitForLoadState(\"networkidle\", { timeout: 8000 }); }\n"
        u"      catch (e) { throw new UnverifiableError(\"没等到位\"); }\n"
        u"    };\n"
        u"    try { await waitDataReady(); await scrollToFocus(\"改动点\"); } catch (e) {}\n"
        u"    try { await page.screenshot({ path: EVIDENCE_DIR + \"/\" + shot }); } catch (e) {}\n")
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"吞掉" in item or u"之前" in item]
    report("等加载失败有去处（抛 UnverifiableError）→ 不因吞异常被拦", not hit,
           u"；".join(hit) or u"（无相关报错）")


def scenario_shot_overlay_open():
    """**打开过浮层却没确认收起** → 必须拦下。

    **本轮现场就是它** —— 日历面板敞着压住「存量及增量」那一整块，
    拍出来的图读者根本看不到业务内容。
    """
    script = _shot_script(
        u"    try { await fn(); } catch (e) {}\n"
        u"    try { await page.waitForLoadState(\"networkidle\", { timeout: 8000 }); } catch (e) {}\n"
        u"    await scrollToFocus(\"改动点\");\n"
        u"    try { await page.screenshot({ path: EVIDENCE_DIR + \"/\" + shot }); } catch (e) {}\n",
        u'    await page.goto("http://x/");\n'
        u'    await page.locator("#date").click();\n'
        u'    await page.locator("td[title=\\"2026-11-29\\"]").click();\n'
        u'    await expect(page.getByRole("cell", { name: "张三" }).first()).toHaveText("张三");')
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"浮层" in item]
    report("打开过日历浮层、截图前没确认收起 → 注册校验拦下", bool(hit),
           u"；".join(hit) or u"（没拦下）")


def scenario_shot_overlay_closed_ok():
    """**浮层确认收起了** → 不该拦。"""
    script = _shot_script(
        u"    try { await fn(); } catch (e) {}\n"
        u"    try { await page.waitForLoadState(\"networkidle\", { timeout: 8000 }); } catch (e) {}\n"
        u"    await page.keyboard.press(\"Escape\");\n"
        u"    await page.locator(\".ant-picker-dropdown:visible\").first()\n"
        u"      .waitFor({ state: \"hidden\", timeout: 5000 });\n"
        u"    await scrollToFocus(\"改动点\");\n"
        u"    try { await page.screenshot({ path: EVIDENCE_DIR + \"/\" + shot }); } catch (e) {}\n",
        u'    await page.goto("http://x/");\n'
        u'    await page.locator("#date").click();\n'
        u'    await page.locator("td[title=\\"2026-11-29\\"]").click();\n'
        u'    await expect(page.getByRole("cell", { name: "张三" }).first()).toHaveText("张三");')
    _variables, problems = save_browser_script.validate_script(script)
    hit = [item for item in problems if u"浮层" in item]
    report("截图前确认了浮层收起 → 不因浮层被拦", not hit,
           u"；".join(hit) or u"（无相关报错）")


def scenario_ready_evidence_gate():
    """**产物里的就绪凭据** —— 判「通过」却没有凭据 → 前置检查要报错。"""
    root = tempfile.mkdtemp(prefix="smoke-ready-")
    try:
        feature_dir = _cases_feature_dir(root, [{
            "id": "C1", "name": "用例一", "menu": "菜单", "page": "/staff/list",
            "actions": ["点击"], "expected": "有结果", "assertion": "有结果",
            "data": "D1", "status": "通过", "focus": "导出"}])
        _write_shot(feature_dir)
        # **产物里没有 readyEvidence** —— 截图时到底渲没渲染完，没人证明。
        write_json(os.path.join(feature_dir, "review", "evidence",
                                 "browser-test.json"), {
            "cases": [{"name": "用例一", "status": "通过", "page": "/staff/list",
                       "shot": "screenshots/a.png", "dataRows": 3}]})
        problems = preflight.check_e2e_scope_alignment(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"readyEvidence" in (item.get("message") or u"")]
        report("判「通过」却没写 readyEvidence → 前置检查报错", bool(errors),
               errors[0].get("message") if errors else u"没有报错")

        # **补上凭据且三项都为 true** → 不该报错。
        write_json(os.path.join(feature_dir, "review", "evidence",
                                 "browser-test.json"), {
            "cases": [{"name": "用例一", "status": "通过", "page": "/staff/list",
                       "shot": "screenshots/a.png", "dataRows": 3,
                       "readyEvidence": {"ready": True, "overlayClosed": True,
                                         "focusReached": True}}]})
        problems = preflight.check_e2e_scope_alignment(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"readyEvidence" in (item.get("message") or u"")]
        report("凭据齐全（ready/overlayClosed/focusReached 都为 true）→ 放行",
               not errors, u"；".join(item.get("message") or u"" for item in errors))

        # **凭据写「没就绪」却判「通过」** —— 自相矛盾，要报错。
        write_json(os.path.join(feature_dir, "review", "evidence",
                                 "browser-test.json"), {
            "cases": [{"name": "用例一", "status": "通过", "page": "/staff/list",
                       "shot": "screenshots/a.png", "dataRows": 3,
                       "readyEvidence": {"ready": False, "overlayClosed": True,
                                         "focusReached": True}}]})
        problems = preflight.check_e2e_scope_alignment(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"false" in (item.get("message") or u"")]
        report("凭据写「没就绪」却判「通过」→ 前置检查报错", bool(errors),
               errors[0].get("message") if errors else u"没有报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_ready_evidence_exempt():
    """**显式豁免** —— 老产物没有凭据时，写清原因就能过。"""
    root = tempfile.mkdtemp(prefix="smoke-ready-exempt-")
    try:
        feature_dir = _cases_feature_dir(root, [{
            "id": "C1", "name": "用例一", "menu": "菜单", "page": "/staff/list",
            "actions": ["点击"], "expected": "有结果", "assertion": "有结果",
            "data": "D1", "status": "通过", "focus": "导出",
            "readyEvidenceNotApplicable": True,
            "readyEvidenceNotApplicableReason": "本轮之前拍的旧图，无法补记"}])
        _write_shot(feature_dir)
        write_json(os.path.join(feature_dir, "review", "evidence",
                                 "browser-test.json"), {
            "cases": [{"name": "用例一", "status": "通过", "page": "/staff/list",
                       "shot": "screenshots/a.png", "dataRows": 3}]})
        problems = preflight.check_e2e_scope_alignment(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"readyEvidence" in (item.get("message") or u"")]
        report("写明豁免原因的旧产物 → 前置检查放行", not errors,
               u"；".join(item.get("message") or u"" for item in errors))

        # **只写 true 不写原因** —— 豁免必须有理由（清单层就拦）。
        feature_dir2 = _cases_feature_dir(root, [{
            "id": "C2", "name": "用例二", "menu": "菜单", "page": "/staff/list",
            "actions": ["点击"], "expected": "有结果", "assertion": "有结果",
            "data": "D1", "status": "通过", "focus": "导出",
            "readyEvidenceNotApplicable": True}])
        problems = preflight.check_browser_cases(feature_dir2)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"readyEvidenceNotApplicableReason" in (item.get("message") or u"")]
        report("只写豁免 true 不写原因 → 前置检查报错", bool(errors),
               errors[0].get("message") if errors else u"没有报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_case_missing_focus():
    root = tempfile.mkdtemp(prefix="smoke-focus-")
    try:
        feature_dir = os.path.join(root, ".autobizdevops", "features", "F-1")
        review = os.path.join(feature_dir, "review")
        os.makedirs(review)
        write_json(os.path.join(review, "test-targets.json"),
                   {"browser": {"enabled": True}})
        write_json(os.path.join(review, "browser-cases.json"), {
            "cases": [{"id": "C1", "name": "用例一", "menu": "菜单",
                       "page": "/staff/list", "actions": ["点击"],
                       "expected": "有结果", "assertion": "有结果",
                       "data": "D1", "status": "通过"}],
        })
        problems = preflight.check_browser_cases(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"focus" in (item.get("message") or u"")]
        report("用例没写 focus（改动点位置）→ 前置检查报错", bool(errors),
               errors[0].get("message") if errors else u"没有报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _cases_feature_dir(root, cases):
    feature_dir = os.path.join(root, ".autobizdevops", "features", "F-1")
    review = os.path.join(feature_dir, "review")
    if not os.path.isdir(review):
        os.makedirs(review)
    write_json(os.path.join(review, "test-targets.json"),
               {"browser": {"enabled": True}})
    write_json(os.path.join(review, "browser-cases.json"), {"cases": cases})
    return feature_dir


def _write_shot(feature_dir, name="a.png"):
    """造一张**真的 PNG 截图文件**。

    **为什么必须造真的** —— 前置检查里「截图文件在不在磁盘上」
    这一关过不去时，后面所有针对截图内容的检查都被短路。
    """
    import struct
    import zlib
    shots = os.path.join(feature_dir, "review", "evidence", "screenshots")
    if not os.path.isdir(shots):
        os.makedirs(shots)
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
    path = os.path.join(shots, name)
    handle = io.open(path, "wb")
    try:
        handle.write(png)
    finally:
        handle.close()
    return path


def scenario_independent_case_focus_note():
    """**纯接口契约用例改写 focusNote** —— 不再被逼着写假的 focus。"""
    root = tempfile.mkdtemp(prefix="smoke-focusnote-")
    try:
        feature_dir = _cases_feature_dir(root, [{
            "id": "C1", "name": "接口契约用例", "menu": "菜单",
            "page": "/staff/list", "actions": ["调用接口"],
            "expected": "返回体含字段 msg", "assertion": "返回体含字段 msg",
            "data": "", "dataIndependent": True,
            "dataNote": "纯接口契约用例，不依赖业务数据",
            "focusNote": "改动只在接口响应里，页面上没有对应改动点",
            "status": "通过"}])
        problems = preflight.check_browser_cases(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"focus" in (item.get("message") or u"")]
        report("独立用例改写 focusNote（不写 focus）→ 前置检查放行",
               not errors,
               errors[0].get("message") if errors
               else u"没有关于 focus 的报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_independent_case_needs_focus_note():
    """独立用例既不写 focus 也不写 focusNote → 仍然要拦（不能什么都不说）。"""
    root = tempfile.mkdtemp(prefix="smoke-focusnote2-")
    try:
        feature_dir = _cases_feature_dir(root, [{
            "id": "C1", "name": "接口契约用例", "menu": "菜单",
            "page": "/staff/list", "actions": ["调用接口"],
            "expected": "返回体含字段 msg", "assertion": "返回体含字段 msg",
            "data": "", "dataIndependent": True,
            "dataNote": "纯接口契约用例，不依赖业务数据",
            "status": "通过"}])
        problems = preflight.check_browser_cases(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"focusNote" in (item.get("message") or u"")]
        report("独立用例既不写 focus 也不写 focusNote → 前置检查报错",
               bool(errors),
               errors[0].get("message") if errors else u"没有报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_independent_case_focus_counts():
    """**独立用例写了 focus 就算数** —— 不用再补一份 focusNote。"""
    root = tempfile.mkdtemp(prefix="smoke-focusnote3-")
    try:
        feature_dir = _cases_feature_dir(root, [{
            "id": "C1", "name": "接口契约用例", "menu": "菜单",
            "page": "/staff/list", "actions": ["调用接口"],
            "expected": "返回体含字段 msg", "assertion": "返回体含字段 msg",
            "data": "", "dataIndependent": True,
            "dataNote": "纯接口契约用例，不依赖业务数据",
            "focus": "导出", "status": "通过"}])
        problems = preflight.check_browser_cases(feature_dir)
        errors = [item for item in problems
                  if item.get("level") == u"error"
                  and u"focus" in (item.get("message") or u"")]
        report("独立用例写了 focus（页面确有改动点）→ 前置检查放行",
               not errors,
               errors[0].get("message") if errors
               else u"没有关于 focus 的报错")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def scenario_script_no_scroll_for_independent():
    """**独立用例没有改动点可滚** —— 脚本静态校验不再要求它滚动。"""
    _variables, problems = save_browser_script.validate_script(
        _script(True, False), no_scroll_cases=["a"])
    has_scroll = any(u"滚动到改动点" in item for item in problems)
    report("独立用例（清单里没写 focus）→ 脚本不要求滚动动作",
           not has_scroll, u"\n".join(problems))

    # **普通用例漏写 focus 的，照旧要拦** —— 放宽只给独立用例。
    _variables, problems = save_browser_script.validate_script(
        _script(True, False))
    has_scroll = any(u"滚动到改动点" in item for item in problems)
    report("普通用例（没声明独立）→ 脚本仍要求滚动动作", has_scroll,
           u"\n".join(problems))


def scenario_no_scroll_case_names():
    """**只有「声明了独立且没写 focus」的用例才进豁免名单**。"""
    planned = [
        {"name": "普通用例", "focus": "", "dataIndependent": False},
        {"name": "独立用例没写focus", "focus": "", "dataIndependent": True},
        {"name": "独立用例写了focus", "focus": "导出", "dataIndependent": True},
        {"name": "独立用例字符串true", "focus": "",
         "dataIndependent": "true"},
    ]
    names = save_browser_script.no_scroll_case_names(planned)
    report("豁免名单只含「独立且没写 focus」的用例",
           names == ["独立用例没写focus", "独立用例字符串true"],
           u"名单：%s" % u"、".join(names))


def scenario_doc_template_passes():
    """**文档里的正式模板必须能过注册校验** —— 否则文档与校验会各说各话。

    故障表里的片段本来就不是完整脚本（缺 test 包装），不参与这项检查；
    **只认第一个完整模板块**。
    """
    # **技能合并后的现行路径** —— 原来的 ``autodev-test-browser`` 目录已并入
    # ``autodev-test-e2e``（见 docs/autodev-test-节点拆分方案.md），
    # 冒烟脚本还指着老路径，于是直接 FileNotFoundError ——
    # 检查没跑 ≠ 检查通过，必须把路径跟到现行位置。
    doc_path = os.path.join(ROOT, "skills", "autodev", "autodev-test-e2e",
                            "references", "browser-script.md")
    handle = io.open(doc_path, encoding="utf-8")
    try:
        doc = handle.read()
    finally:
        handle.close()
    blocks = re.findall(r"```ts\n(.*?)```", doc, re.DOTALL)
    if not blocks:
        report("文档里的正式模板能过注册校验", False, u"没找到 ts 代码块")
        return
    _variables, problems = save_browser_script.validate_script(blocks[0])
    report("文档里的正式模板能过注册校验", not problems, u"\n".join(problems))


def main():
    scenario_datasource_mismatch()
    scenario_datasource_match()
    scenario_datasource_in_profile()
    scenario_datasource_inactive_profile()
    scenario_datasource_dynamic_multisource()
    scenario_datasource_multisource_same_file()
    scenario_clickhouse_port_compatible()
    scenario_filter_mismatch()
    scenario_value_not_observed()
    scenario_label_mismatch()
    scenario_preflight_missing_probe()
    scenario_preflight_query_must_mention_filter()
    scenario_script_static_checks()
    scenario_shot_order()
    scenario_shot_wait_swallowed()
    scenario_shot_wait_failure_recorded()
    scenario_shot_overlay_open()
    scenario_shot_overlay_closed_ok()
    scenario_ready_evidence_gate()
    scenario_ready_evidence_exempt()
    scenario_case_missing_focus()
    scenario_independent_case_focus_note()
    scenario_independent_case_needs_focus_note()
    scenario_independent_case_focus_counts()
    scenario_script_no_scroll_for_independent()
    scenario_no_scroll_case_names()
    scenario_doc_template_passes()
    print(u"\n通过 %d / %d" % (sum(1 for item in PASSED if item), len(PASSED)))
    return 0 if all(PASSED) else 1


if __name__ == "__main__":
    raise SystemExit(main())
