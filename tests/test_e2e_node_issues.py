# -*- coding: utf-8 -*-
"""**test.e2e 节点执行问题的防复发单测** —— 只测本轮新增/变更的判定。

**来源**：``D:\\workspace\\auto\\20261210\\test.e2e 节点执行问题与原因记录.md``
里的 12 条问题。本文件只覆盖**插件侧能改的那几处判定**：

1. ``check_e2e_artifact_presence`` —— 产物齐套性（问题 11 的「6 轮返工」）；
2. ``check_engine_data`` —— 「造数流程未真正执行」不许结成环境无数据（问题 4）；
3. ``_shot_content_duplicate_problems`` —— 一图复制多份按内容哈希判（问题 8）；
4. ``check_browser_mode`` —— 新增合法回退类型 ``replay-context-no-login``（问题 2）；
5. ``datasource.compare_data_sources`` —— ``kind=http`` 不参与 jdbc 比对（问题 12）；
6. ``prune_shots.plan_prune`` —— 未决策孤儿图只报告不删（问题 9）；
7. ``record_e2e`` —— 预算暂停/恢复，等待登录不计预算（问题 1、10）；
8. ``save_browser_script.validate_script`` —— 登录态哨兵 / 截图取景 / focus 可见
   三条静态校验（问题 2、7）。

**跑法**::

    py -3 -m unittest tests.test_e2e_node_issues -v

不依赖网络、不依赖真实项目目录、不往仓库里写文件（临时目录用 ``tempfile``）。
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import datasource  # noqa: E402
from board_core.review import preflight  # noqa: E402


def _load_hook(module_name):
    path = os.path.join(PLUGIN_ROOT, "hooks", module_name + ".py")
    spec = importlib.util.spec_from_file_location(module_name + "_under_test",
                                                  path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_text(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    handle = io.open(path, "w", encoding="utf-8")
    try:
        handle.write(text)
    finally:
        handle.close()


def _write_json(path, payload):
    _write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _read_json(path):
    """读 JSON —— 用 with 关掉句柄（不留 ResourceWarning）。"""
    with io.open(path, encoding="utf-8") as handle:
        return json.loads(handle.read() or "{}")


class _FeatureCase(unittest.TestCase):
    """在临时目录里造一个 feature 目录。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="autodev-e2e-")
        self.feature = "F-1"
        self.feature_dir = os.path.join(self.root, ".autobizdevops", "features",
                                        self.feature)
        os.makedirs(os.path.join(self.feature_dir, "review", "evidence"))
        self.addCleanup(shutil.rmtree, self.root, True)

    def review(self, *parts):
        return os.path.join(self.feature_dir, "review", *parts)

    def write_cases(self, cases, name="browser-cases.json"):
        _write_json(self.review(name), {"cases": cases})

    def write_data(self, data):
        _write_json(self.review("test-data.json"), {"data": data})

    def write_probe(self, records):
        _write_json(self.review("evidence", "data-probe.json"),
                    {"data": records})

    def write_targets(self, browser=True, **extra):
        payload = {"browser": {"enabled": browser}}
        payload.update(extra)
        _write_json(self.review("test-targets.json"), payload)

    def write_mode(self, **payload):
        base = {"mode": "script", "recordingTools": True,
                "probe": "调用 inAppBrowser_list_recordings",
                "probeResult": "返回 3 条历史脚本"}
        base.update(payload)
        _write_json(self.review("evidence", "browser-mode.json"), base)


# ── 1. 产物齐套性（问题 11）─────────────────────────────────────────────

class TestArtifactPresence(_FeatureCase):
    def test_missing_probe_record_is_named(self):
        """声明了数据项却没留探测记录 → 点名。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/CLDD/BranchIndexAna",
                           "actions": ["点查询"], "expected": "有数据",
                           "data": "D1", "status": "未执行",
                           "reason": "环境无数据"}])
        self.write_data([{"id": "D1", "name": "一条客群数据",
                          "how": "先查后造", "status": "环境无数据"}])
        self.write_probe([])
        problems = preflight.check_e2e_artifact_presence(self.feature_dir)
        messages = u" ".join(item.get("message") or u"" for item in problems)
        self.assertIn(u"D1", messages)
        self.assertIn(u"探测/造数记录", messages)

    def test_complete_artifacts_report_nothing(self):
        """产物齐套 → 这条检查不报错。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/CLDD/BranchIndexAna",
                           "actions": ["点查询"], "expected": "有数据",
                           "data": "D1", "status": "未执行",
                           "reason": "环境无数据"}])
        self.write_data([{"id": "D1", "name": "一条客群数据",
                          "how": "先查后造", "status": "环境无数据"}])
        self.write_probe([{"id": "D1", "query": "select 1", "rows": 0,
                           "tried": "查了 8 个统计日"}])
        _write_json(self.review("evidence", "browser-test.json"),
                    {"cases": [{"name": "客群查询", "status": "未执行"}]})
        problems = preflight.check_e2e_artifact_presence(self.feature_dir)
        self.assertEqual([item for item in problems
                          if item.get("level") == preflight.ERROR], [])

    def test_missing_files_listed_together(self):
        """同时缺好几样 → 一次性列全，不是逐层暴露。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/p", "actions": ["点查询"],
                           "expected": "有数据", "data": "D1",
                           "status": "通过", "reason": ""}])
        problems = preflight.check_e2e_artifact_presence(self.feature_dir)
        messages = u" ".join(item.get("message") or u"" for item in problems)
        self.assertIn(u"端到端产物不齐", messages)
        # 数据清单 + 探测记录 + 执行结果 一次全列出来
        self.assertIn(u"test-data.json", messages)
        self.assertIn(u"data-probe.json", messages)
        self.assertIn(u"browser-test.json", messages)

    def test_missing_case_list_still_lists_other_artifacts(self):
        """**连用例清单都缺** —— 其他缺失产物也要一次列全。

        **为什么** —— 缺清单早退就又变成「补完清单才报缺数据清单」，
        逐层补要好几轮，正是问题 11 的老毛病。
        """
        self.write_targets()
        # **故意不写 browser-cases.json** —— 清单缺着。
        problems = preflight.check_e2e_artifact_presence(self.feature_dir)
        messages = u" ".join(item.get("message") or u"" for item in problems)
        self.assertIn(u"端到端产物不齐", messages)
        self.assertIn(u"test-data.json", messages)
        self.assertIn(u"data-probe.json", messages)
        self.assertIn(u"browser-test.json", messages)

    def test_batch_cases_need_probe_records(self):
        """B 批用例引用的数据项也要有独立探测记录。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/p", "actions": ["点查询"],
                           "expected": "有数据", "data": "D1",
                           "status": "未执行", "reason": "x"}])
        self.write_cases([{"id": "C2", "name": "中收查询", "menu": "中收",
                           "page": "/p", "actions": ["点查询"],
                           "expected": "有数据", "data": "D2",
                           "status": "未执行", "reason": "x"}],
                         name="browser-cases.batchB.json")
        self.write_data([{"id": "D1", "name": "d1", "how": "查",
                          "status": "环境无数据"}])
        self.write_probe([{"id": "D1", "query": "select 1", "rows": 0,
                           "tried": "试过"}])
        problems = preflight.check_e2e_artifact_presence(self.feature_dir)
        messages = u" ".join(item.get("message") or u"" for item in problems)
        self.assertIn(u"D2", messages)
        self.assertIn(u"分册清单", messages)


# ── 2. 造数流程未真正执行（问题 4）──────────────────────────────────────

class TestEngineDataNotExecuted(_FeatureCase):
    def _engine_data(self):
        return [{
            "id": "D1", "name": "一条客群数据", "how": "先查后造",
            "status": "环境无数据", "reason": "",
            "execution": {"schemaVersion": 1, "managedBy": "engine",
                          "target": "dw", "marker": {"column": "run_no",
                                                    "prefix": "F1"}},
        }]

    def _write_plan(self):
        """写一份**哈希正确**的造数计划（引擎会校验 planHash）。"""
        from board_core.review import dataexec
        plan = {"planId": "dataplan-f362f46cecc9",
                "data": [], "items": {}}
        # **哈希只算去掉 planHash 的部分** —— 与引擎 load_plan 的口径一致。
        plan["planHash"] = dataexec._hash(plan)
        _write_json(self.review("evidence", "data-plan.json"), plan)

    def test_plan_without_run_blocks_env_missing(self):
        """有 plan、无 approvals/runs，却写成「环境无数据」→ 错误级。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/p", "actions": ["点查询"],
                           "expected": "有数据", "data": "D1",
                           "status": "无法判定", "reason": "环境无数据"}])
        self.write_data(self._engine_data())
        self.write_probe([{"id": "D1", "query": "select 1", "rows": 0,
                           "tried": "查了 8 个统计日"}])
        self._write_plan()
        problems = preflight.check_engine_data(self.feature_dir, finishing=True)
        errors = [item for item in problems if item.get("level") == preflight.ERROR]
        self.assertTrue(errors, "造数未执行却结成环境无数据，应当被拦下")
        self.assertIn(u"未真正执行", errors[0].get("message"))

    def test_handwritten_data_item_not_blocked(self):
        """手工数据项（没有 execution）不受这条约束。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/p", "actions": ["点查询"],
                           "expected": "有数据", "data": "D1",
                           "status": "无法判定", "reason": "环境无数据"}])
        self.write_data([{"id": "D1", "name": "手工数据", "how": "手工查",
                          "status": "环境无数据"}])
        self._write_plan()
        problems = preflight.check_engine_data(self.feature_dir, finishing=True)
        self.assertEqual([item for item in problems
                          if item.get("level") == preflight.ERROR], [])

    def test_no_plan_at_all_is_named(self):
        """**连计划都没生成** —— 更不能说「造不出来」。"""
        self.write_targets()
        self.write_cases([{"id": "C1", "name": "客群查询", "menu": "客群",
                           "page": "/p", "actions": ["点查询"],
                           "expected": "有数据", "data": "D1",
                           "status": "无法判定", "reason": "环境无数据"}])
        self.write_data(self._engine_data())
        self.write_probe([{"id": "D1", "query": "select 1", "rows": 0,
                           "tried": "查了 8 个统计日"}])
        # **故意不写 data-plan.json** —— 压根没跑 plan。
        problems = preflight.check_engine_data(self.feature_dir, finishing=True)
        errors = [item for item in problems if item.get("level") == preflight.ERROR]
        self.assertTrue(errors, "连计划都没生成却结成环境无数据，应当被拦下")
        self.assertIn(u"压根没开始", errors[0].get("message"))


# ── 2′ 审批后状态落盘 + HTTP 直接声明形式可用（问题 4 的前置链路）──────

class TestDataExecApprovalState(_FeatureCase):
    """**审批到底写不写盘** —— 上一轮 ``approvals: []`` 就是这里断的。

    **实测结论**（本文件即回归）：
    - 非 TTY 调 approve → 直接拒绝，**什么都不写**（防 agent 代批的硬约束）；
    - 用户在 TTY 里批准 → ``data-approval.json`` 落盘，``status`` 能读回。
    """

    def _write_http_sources(self):
        _write_json(self.review("test-targets.json"), {
            "dataSources": [{
                "id": "api", "kind": "http", "envName": "test",
                "baseUrl": "http://127.0.0.1:18081",
                "allowPaths": ["/items", "/items/{resourceId}"],
                "allowMethods": ["POST", "GET", "DELETE"],
            }],
        })
        _write_json(self.review("test-data.json"), {
            "executionBudget": {"maxItems": 1, "maxTotalRows": 1, "totalSeconds": 60},
            "data": [{
                "id": "D1", "name": "一条接口测试数据", "how": "先查后造",
                "source": "api", "status": "", "reason": "",
                "frontendPage": "/staff/list",
                "execution": {
                    "schemaVersion": 1, "managedBy": "engine", "target": "api",
                    "marker": {"column": "runNo", "prefix": "F1"},
                    "request": {"url": "/items", "body": {"name": "{{marker}}"}},
                    "verify": {"url": "/items?name={{marker}}", "countPath": "/total"},
                    "cleanup": {"url": "/items?name={{marker}}"},
                    "limits": {"maxRows": 1, "maxAttempts": 2, "timeoutSeconds": 5},
                },
            }],
        })

    def test_http_direct_form_with_verify_passes_plan(self):
        """**文档里的 HTTP 直接声明示例必须能过 plan**。

        **之前过不了** —— 核验请求带 ``countPath`` 被判「含不支持的字段」，
        不带又报「核验必须声明 countPath」，两种写法都被拒。
        """
        from board_core.review import dataexec
        self._write_http_sources()
        plan = dataexec.build_plan(self.feature_dir)
        self.assertEqual(len(plan["data"]), 1)
        self.assertEqual(plan["data"][0]["mode"], "request")

    def test_non_tty_approve_writes_nothing(self):
        """非 TTY 调 approve → 拒绝且**不落盘**（agent 代批无效）。"""
        from board_core.review import dataexec
        import hooks.test_data as test_data
        self._write_http_sources()
        plan = dataexec.build_plan(self.feature_dir)
        stdout = sys.stdout
        sys.stdout = io.StringIO()
        try:
            code = test_data.main(["--feature", self.feature, "--project-dir",
                                    self.root, "approve", "--plan-id",
                                    plan["planId"], "--operation", "seed",
                                    "--approved-by", "张三", "--reason", "复现"])
        finally:
            sys.stdout = stdout
        self.assertNotEqual(code, 0)
        self.assertFalse(os.path.isfile(
            dataexec._paths(self.feature_dir)["approval"]),
            "非 TTY 批准不该留下任何批准记录")

    def test_tty_approve_writes_state_and_status_reads_it(self):
        """TTY 审批通过 → 批准记录落盘，``status`` 能读回。"""
        from board_core.review import dataexec
        self._write_http_sources()
        plan = dataexec.build_plan(self.feature_dir)
        record = dataexec.approve(self.feature_dir, plan["planId"], "seed",
                                   "张三", "复现：用户在 TTY 里批准",
                                   900, "", interactive=lambda p, r: True)
        self.assertTrue(record["approvalId"].startswith("dataapproval-"))
        approval_path = dataexec._paths(self.feature_dir)["approval"]
        self.assertTrue(os.path.isfile(approval_path))
        payload = _read_json(approval_path)
        self.assertEqual(len(payload["approvals"]), 1)
        self.assertEqual(payload["approvals"][0]["operation"], "seed")
        # **status 读得回来** —— 这正是「用户回执 ≠ 执行成功」要复核的东西。
        status = dataexec.status(self.feature_dir)
        self.assertEqual(len(status.get("approvals") or []), 1)
        self.assertEqual(status.get("runs") or [], [])


# ── 3. 一图复制多份（问题 8）────────────────────────────────────────────

class TestShotContentDuplicate(_FeatureCase):
    def _png(self, path, payload):
        _write_text(path, payload)

    def test_same_content_different_path_is_named(self):
        """不同路径、相同内容 → 点名（路径去重看不出来）。"""
        self.write_targets()
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        self._png(os.path.join(shots_dir, "c1-group.png"), "same-bytes")
        self._png(os.path.join(shots_dir, "c2-group.png"), "same-bytes")
        cases = [{"id": "C1", "name": "客群", "page": "/p"},
                 {"id": "C2", "name": "中收", "page": "/p"}]
        self.write_cases(cases)
        evidence = {"cases": [
            {"name": "客群", "shot": "screenshots/c1-group.png"},
            {"name": "中收", "shot": "screenshots/c2-group.png"},
        ]}
        problems = preflight._shot_content_duplicate_problems(
            self.feature_dir, cases, evidence)
        self.assertTrue(problems)
        self.assertIn(u"文件内容完全相同", problems[0].get("message"))

    def test_different_content_not_named(self):
        """内容不同 → 不报错。"""
        self.write_targets()
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        self._png(os.path.join(shots_dir, "c1.png"), "bytes-one")
        self._png(os.path.join(shots_dir, "c2.png"), "bytes-two")
        cases = [{"id": "C1", "name": "客群", "page": "/p"},
                 {"id": "C2", "name": "中收", "page": "/p"}]
        evidence = {"cases": [
            {"name": "客群", "shot": "screenshots/c1.png"},
            {"name": "中收", "shot": "screenshots/c2.png"},
        ]}
        problems = preflight._shot_content_duplicate_problems(
            self.feature_dir, cases, evidence)
        self.assertEqual(problems, [])

    def test_shared_shot_reason_waives_the_check(self):
        """**明写理由 → 豁免** —— 数据缺失时多条用例渲染出同一张空列表图。

        **为什么必须有这条路** —— 复制文件绕不过内容规则、共用路径绕不过路径规则，
        不给出口，「环境无数据」那一轮根本收不了口。
        """
        self.write_targets()
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        self._png(os.path.join(shots_dir, "c1.png"), "same-bytes")
        self._png(os.path.join(shots_dir, "c2.png"), "same-bytes")
        cases = [{"id": "C1", "name": "客群", "page": "/p", "status": "无法判定",
                  "sharedShotReason": "两条用例命中同一条空列表，画面确实完全一样"},
                 {"id": "C2", "name": "中收", "page": "/p", "status": "无法判定"}]
        self.write_cases(cases)
        evidence = {"cases": [
            {"name": "客群", "shot": "screenshots/c1.png", "status": "无法判定"},
            {"name": "中收", "shot": "screenshots/c2.png", "status": "无法判定"},
        ]}
        problems = preflight._shot_content_duplicate_problems(
            self.feature_dir, cases, evidence)
        self.assertEqual(problems, [])

    def test_passed_case_cannot_waive_with_shared_shot_reason(self):
        """**「通过」的用例不许豁免** —— 验成了还跟另一条一模一样，那是在充数。"""
        self.write_targets()
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        self._png(os.path.join(shots_dir, "c1.png"), "same-bytes")
        self._png(os.path.join(shots_dir, "c2.png"), "same-bytes")
        cases = [{"id": "C1", "name": "客群", "page": "/p", "status": "通过",
                  "sharedShotReason": "我就是想复用"},
                 {"id": "C2", "name": "中收", "page": "/p", "status": "通过"}]
        self.write_cases(cases)
        evidence = {"cases": [
            {"name": "客群", "shot": "screenshots/c1.png", "status": "通过"},
            {"name": "中收", "shot": "screenshots/c2.png", "status": "通过"},
        ]}
        problems = preflight._shot_content_duplicate_problems(
            self.feature_dir, cases, evidence)
        self.assertTrue(problems)
        self.assertIn(u"文件内容完全相同", problems[0].get("message"))

    def test_empty_shared_shot_reason_does_not_waive(self):
        """**只写 true / 空字符串不算豁免** —— 那还是拿同一张图充数。"""
        self.write_targets()
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        self._png(os.path.join(shots_dir, "c1.png"), "same-bytes")
        self._png(os.path.join(shots_dir, "c2.png"), "same-bytes")
        cases = [{"id": "C1", "name": "客群", "page": "/p",
                  "sharedShotReason": ""},
                 {"id": "C2", "name": "中收", "page": "/p"}]
        self.write_cases(cases)
        evidence = {"cases": [
            {"name": "客群", "shot": "screenshots/c1.png"},
            {"name": "中收", "shot": "screenshots/c2.png"},
        ]}
        problems = preflight._shot_content_duplicate_problems(
            self.feature_dir, cases, evidence)
        self.assertTrue(problems)
        self.assertIn(u"文件内容完全相同", problems[0].get("message"))


# ── 4. 合法回退类型（问题 2）────────────────────────────────────────────

class TestBrowserFallbackType(_FeatureCase):
    def test_replay_context_no_login_is_legal(self):
        """回放上下文没有登录态 → 合法回退，不报 fallbackType 非法。"""
        self.write_targets()
        self.write_mode(mode="stepwise", recordingTools=True,
                        fallbackType="replay-context-no-login",
                        fallbackReason="回放上下文没有登录态，页面被重定向到 /404")
        _write_json(self.review("evidence", "browser-test.json"),
                    {"cases": [{"name": "C1", "status": "无法判定"}]})
        problems = preflight.check_browser_mode(self.feature_dir)
        messages = u" ".join(item.get("message") or u"" for item in problems)
        self.assertNotIn(u"fallbackType 不合法", messages)

    def test_illegal_fallback_type_still_blocked(self):
        """非法取值仍被拦下。"""
        self.write_targets()
        self.write_mode(mode="stepwise", recordingTools=True,
                        fallbackType="data-missing",
                        fallbackReason="数据没有")
        _write_json(self.review("evidence", "browser-test.json"),
                    {"cases": [{"name": "C1", "status": "无法判定"}]})
        problems = preflight.check_browser_mode(self.feature_dir)
        messages = u" ".join(item.get("message") or u"" for item in problems)
        self.assertIn(u"fallbackType 不合法", messages)


# ── 5. kind=http 不参与 jdbc 比对（问题 12）─────────────────────────────

class TestHttpDataSourceNotCompared(_FeatureCase):
    def test_http_target_is_not_unknown(self):
        """http 目标不进 unknown（那是误报）。"""
        result = datasource.compare_data_sources(
            [{"kind": "http", "baseUrl": "http://127.0.0.1:8080"}],
            [{"kind": "clickhouse", "host": "ch", "port": 9000,
              "database": "dw", "resolved": True}])
        self.assertEqual(result["unknown"], [])
        self.assertEqual(result["mismatched"], [])

    def test_clickhouse_mismatch_still_detected(self):
        """mysql / clickhouse 仍严格比对。"""
        result = datasource.compare_data_sources(
            [{"kind": "clickhouse", "host": "other", "port": 9000,
              "database": "dw"}],
            [{"kind": "clickhouse", "host": "ch", "port": 9000,
              "database": "dw", "resolved": True}])
        self.assertEqual(len(result["mismatched"]), 1)


# ── 6. prune_shots 未决策孤儿图（问题 9）────────────────────────────────

class TestPruneShotsPendingDecision(_FeatureCase):
    def setUp(self):
        _FeatureCase.setUp(self)
        self.prune = _load_hook("prune_shots")

    def test_undecided_orphan_is_reported_not_removed(self):
        """没有 shotReview 决策的孤儿图 → 只报告，不删。"""
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        _write_text(os.path.join(shots_dir, "现场记录.png"), "bytes")
        _write_json(self.review("evidence", "browser-test.json"),
                    {"cases": [{"name": "C1", "shot": "screenshots/other.png"}]})
        plan = self.prune.plan_prune(self.feature_dir)
        self.assertIn(u"screenshots/现场记录.png", plan.get("pendingDecision") or [])
        self.assertNotIn(u"screenshots/现场记录.png", plan.get("remove") or [])

    def test_rejected_shot_is_still_removed(self):
        """已判定不符的图仍然删。"""
        shots_dir = self.review("evidence", "screenshots")
        os.makedirs(shots_dir, exist_ok=True)
        _write_text(os.path.join(shots_dir, "bad.png"), "bytes")
        _write_json(self.review("evidence", "browser-test.json"),
                    {"cases": [{"name": "C1", "shot": "screenshots/bad.png",
                                "shotReview": {"case": "C1",
                                               "shot": "screenshots/bad.png",
                                               "scenario": "s", "observed": "o",
                                               "matchesScenario": False}}]})
        plan = self.prune.plan_prune(self.feature_dir)
        self.assertIn(u"screenshots/bad.png", plan.get("remove") or [])


# ── 7. 预算暂停/恢复（问题 1、10）───────────────────────────────────────

class TestE2EBudgetPause(_FeatureCase):
    def setUp(self):
        _FeatureCase.setUp(self)
        self.record = _load_hook("record_e2e")
        os.environ["AUTOBIZ_E2E_BUDGET_SECONDS"] = "3600"
        # **静音 hook 的 stdout** —— 它每次都吐一份 JSON，测试输出会很吵。
        self._stdout = sys.stdout
        sys.stdout = io.StringIO()
        self.addCleanup(self._restore_stdout)

    def _restore_stdout(self):
        sys.stdout = self._stdout

    def tearDown(self):
        os.environ.pop("AUTOBIZ_E2E_BUDGET_SECONDS", None)
        _FeatureCase.tearDown(self)

    def test_pause_excluded_from_elapsed(self):
        """暂停段不计入耗时与预算。"""
        self.record.main(["--feature", self.feature, "--project-dir",
                          self.root, "--start"])
        self.record.main(["--feature", self.feature, "--project-dir",
                          self.root, "--pause"])
        # 假装暂停了很久 —— 直接改计时文件里的 pausedAt
        timer_path = self.review("e2e-timer.json")
        payload = _read_json(timer_path)
        payload["pausedAt"] = payload["startedEpoch"] + 600
        _write_json(timer_path, payload)
        self.record.main(["--feature", self.feature, "--project-dir",
                          self.root, "--resume"])
        self.record.main(["--feature", self.feature, "--project-dir",
                          self.root, "--end"])
        budget = _read_json(self.review("evidence", "e2e-budget.json"))
        # 暂停了 600 秒 → 活跃耗时应远小于 600
        self.assertLess(budget["elapsedSeconds"], 60)
        self.assertGreater(budget["remainingSeconds"], 3500)


# ── 8. 脚本静态校验（问题 2、7）─────────────────────────────────────────

class TestScriptStaticRules(unittest.TestCase):
    def setUp(self):
        self.save = _load_hook("save_browser_script")
        self.base = self._script()

    def _script(self, extra_helper="", screenshot="fullPage: true"):
        return (
            u'import { test } from "@playwright/test";\n'
            u'// cmb-browser-panel-width: 1920\n'
            u'const EVIDENCE_DIR = "D:/proj/review/evidence";\n'
            u'test("t", async ({ page }) => {\n'
            u'  const fs = await import("node:fs");\n'
            u'  await page.setViewportSize({ width: 1920, height: 1080 });\n'
            u'  fs.mkdirSync(EVIDENCE_DIR + "/screenshots", { recursive: true });\n'
            u'  class UnverifiableError extends Error {\n'
            u'    constructor(message) { super(message); this.name = "UnverifiableError"; }\n'
            u'  }\n'
            u'  const assertLoginState = async () => {\n'
            u'    if (await page.getByText("无权限").count() > 0) {\n'
            u'      throw new UnverifiableError("回放上下文没有登录态");\n'
            u'    }\n'
            u'  };\n'
            u'  const waitDataReady = async () => {\n'
            u'    await expect(page.locator(".ant-spin-spinning").first())\n'
            u'      .toBeHidden({ timeout: 8000 });\n'
            u'  };\n'
            u'  const run = async (name, shot, fn, focus) => {\n'
            u'    await fn();\n'
            u'    await waitDataReady();\n'
            u'    await page.getByText(focus, { exact: false }).first()\n'
            u'      .scrollIntoViewIfNeeded({ timeout: 5000 });\n'
            u'    await expect(page.getByText(focus).first()).toBeVisible();\n'
            u'    await page.screenshot({ path: EVIDENCE_DIR + "/" + shot, '
            + screenshot + u' });\n'
            u'  };\n'
            u'  await run("C1", "screenshots/a.png", async () => {\n'
            u'    await assertLoginState();\n'
            u'    await page.goto("http://localhost:8000/x", '
            u'{ waitUntil: "domcontentloaded", timeout: 15000 });\n'
            u'    await expect(page.getByRole("cell", { name: "张三" }).first())'
            u'.toHaveText("张三");\n'
            u'  }, "张三");\n'
            u'});\n' + extra_helper)

    def test_script_with_sentinel_and_fullpage_passes(self):
        """合规脚本（哨兵 + fullPage + focus 可见）→ 这几条不报。"""
        _variables, problems = self.save.validate_script(self.base)
        messages = u" ".join(problems)
        self.assertNotIn(u"登录态哨兵", messages)
        self.assertNotIn(u"只拍当前视口", messages)
        self.assertNotIn(u"没有断言改动点可见", messages)

    def test_missing_login_sentinel_is_named(self):
        """脚本没有登录态哨兵 → 点名。"""
        script = self.base.replace(
            u'    if (await page.getByText("无权限").count() > 0) {\n'
            u'      throw new UnverifiableError("回放上下文没有登录态");\n'
            u'    }\n', u"")
        _variables, problems = self.save.validate_script(script)
        messages = u" ".join(problems)
        self.assertIn(u"登录态哨兵", messages)

    def test_login_wall_without_unverifiable_is_named(self):
        """提到无权限但没抛 UnverifiableError → 点名（会误判成未通过）。"""
        script = self.base.replace(
            u'      throw new UnverifiableError("回放上下文没有登录态");',
            u'      throw new Error("无权限");')
        _variables, problems = self.save.validate_script(script)
        messages = u" ".join(problems)
        self.assertIn(u"没有抛 UnverifiableError", messages)

    def test_viewport_only_screenshot_is_named(self):
        """截图只拍当前视口 → 点名。"""
        script = self.base.replace(u", fullPage: true", u"")
        _variables, problems = self.save.validate_script(script)
        messages = u" ".join(problems)
        self.assertIn(u"只拍当前视口", messages)

    def test_missing_focus_visibility_assertion_is_named(self):
        """滚动了但没断言改动点可见 → 点名。"""
        script = self.base.replace(
            u'    await expect(page.getByText(focus).first()).toBeVisible();\n',
            u"")
        _variables, problems = self.save.validate_script(script)
        messages = u" ".join(problems)
        self.assertIn(u"没有断言改动点可见", messages)

    def test_in_viewport_assertion_satisfies_framing(self):
        """``toBeInViewport()`` 也算满足取景要求。"""
        script = self.base.replace(u", fullPage: true", u"")
        script = script.replace(
            u'    await expect(page.getByText(focus).first()).toBeVisible();\n',
            u'    await expect(page.getByText(focus).first()).toBeInViewport();\n')
        _variables, problems = self.save.validate_script(script)
        messages = u" ".join(problems)
        self.assertNotIn(u"只拍当前视口", messages)


if __name__ == "__main__":
    unittest.main()
