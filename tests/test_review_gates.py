# -*- coding: utf-8 -*-
"""**门禁判定分支的单测** —— 只测判定，不测端到端流程。

**这个文件为什么存在**：仓库原本**没有任何单测源码**（``extended_tests/`` 不存在，
``tests/`` 只剩两个无源码的 ``.pyc``），19 个冒烟脚本是唯一自动化验证 —— 但冒烟
测的是「跑得通」，门禁的**判定分支**（命中 / 豁免 / 不误伤）没有被单独钉住。
上一轮的几起事故（假绿、枚举传中文、页面步骤缺失）全都出在判定分支上。

**只加这一个文件**，按被测模块分 ``TestCase`` 类；后续新增场景**并入已有类**，
不新开文件（项目规则：单测别越来越多，跑一轮的时间会很长）。

**跑法**::

    py -3 -m unittest discover -s tests -v

不依赖网络、不依赖真实项目目录、不往仓库里写文件（临时目录用 ``tempfile``）。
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
import unittest

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PLUGIN_ROOT not in sys.path:
    sys.path.insert(0, PLUGIN_ROOT)

from board_core.review import abcompare  # noqa: E402
from board_core.review import cmdutil  # noqa: E402
from board_core.review import config_guard  # noqa: E402
from board_core.review import httpresp  # noqa: E402
from board_core.review import pageprobe  # noqa: E402
from board_core.review import postverify  # noqa: E402
from board_core.review import preflight  # noqa: E402
from board_core.review import tempconfig  # noqa: E402
from board_core.review import testdepth  # noqa: E402
from board_core.review import testexec  # noqa: E402
from board_core.review import testscope  # noqa: E402


def _load_pipeline_module():
    path = os.path.join(PLUGIN_ROOT, "hooks", "run_test_pipeline.py")
    spec = importlib.util.spec_from_file_location("run_test_pipeline_under_test",
                                                  path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_prepare_test_module():
    path = os.path.join(PLUGIN_ROOT, "hooks", "prepare_test.py")
    spec = importlib.util.spec_from_file_location("prepare_test_under_test", path)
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


def _read_text(path):
    handle = io.open(path, encoding="utf-8")
    try:
        return handle.read()
    finally:
        handle.close()


def _jwt(payload):
    """造一个 JWT（只需要 payload 能解出来，签名不做校验）。"""

    def _segment(obj):
        raw = json.dumps(obj).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    return "%s.%s.signature" % (
        _segment({"alg": "HS256", "typ": "JWT"}), _segment(payload))


def _levels(problems):
    return sorted(item.get("level") for item in problems)


class _FeatureFixture(object):
    """最小 feature 目录 —— ``<root>/F-TEST/review/...``。"""

    def __init__(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "F-TEST")

    def write(self, relative, payload):
        path = os.path.join(self.feature_dir, *relative.split("/"))
        folder = os.path.dirname(path)
        if folder and not os.path.isdir(folder):
            os.makedirs(folder)
        handle = io.open(path, "w", encoding="utf-8")
        try:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        finally:
            handle.close()
        return path

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class HttprespTests(unittest.TestCase):
    """``board_core/review/httpresp.py`` —— 响应体的机器判定。"""

    def test_jwt_expired(self):
        self.assertIs(httpresp.jwt_expired(_jwt({"exp": 100})), True)
        self.assertIs(httpresp.jwt_expired(_jwt({"exp": 4102444800})), False)
        # **判不了就是 None** —— 不能当成「没过期」。
        self.assertIsNone(httpresp.jwt_expired("not-a-jwt"))
        self.assertIsNone(httpresp.jwt_expired(""))
        self.assertIsNone(httpresp.jwt_expired(_jwt({"no": "exp"})))

    def test_unauthorized_kind(self):
        expired = _jwt({"exp": 100})
        self.assertEqual(httpresp.unauthorized_kind(u"无权限", token=expired),
                         "token-expired")
        self.assertEqual(httpresp.unauthorized_kind(u"签名校验失败"), "signature")
        self.assertEqual(httpresp.unauthorized_kind(u"令牌过期"), "token-expired")
        # **认不出就不猜** —— 归到笼统的 unauthorized。
        self.assertEqual(httpresp.unauthorized_kind(u"没有权限"), "unauthorized")

    def test_business_state(self):
        # **result 全 null 算空** —— 这是上一轮实测到的真实形态。
        state = httpresp.business_state(
            u'{"success":true,"result":{"xxx":null,"yyy":null},'
            u'"errorCode":"SUC0000"}')
        self.assertTrue(state["parsed"])
        self.assertIs(state["hasData"], False)
        self.assertEqual(state["rows"], 0)

        state = httpresp.business_state(
            u'{"success":true,"result":[{"id":1},{"id":2}]}')
        self.assertIs(state["hasData"], True)
        self.assertEqual(state["rows"], 2)

        state = httpresp.business_state(u"<html>502 Bad Gateway</html>")
        self.assertFalse(state["parsed"])
        self.assertIsNone(state["hasData"])

        # **没有结果字段** —— 判不了有没有数据，不能武断说「空」。
        state = httpresp.business_state(u'{"meta":{"page":1}}')
        self.assertTrue(state["parsed"])
        self.assertIsNone(state["hasData"])

    def test_enum_chinese_problems(self):
        hits = httpresp.enum_chinese_problems({"propType": u"月日均"})
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["field"], "propType")
        self.assertEqual(hits[0]["value"], u"月日均")

        # **嵌套容器继续往下走**。
        hits = httpresp.enum_chinese_problems({"filter": [{"cd": u"客群"}]})
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], "filter[0].cd")

        # **不误伤**：普通字段名、中文值、数字值都不算枚举传中文。
        self.assertEqual(httpresp.enum_chinese_problems({"name": u"张三"}), [])
        self.assertEqual(httpresp.enum_chinese_problems({"pageSize": 10}), [])
        self.assertEqual(httpresp.enum_chinese_problems({"propType": "monthDay"}), [])


class PreflightGateTests(unittest.TestCase):
    """``board_core/review/preflight.py`` —— 前置检查的判定分支。"""

    def setUp(self):
        self.fixture = _FeatureFixture()
        self.addCleanup(self.fixture.cleanup)

    # ── 用例的操作序列 ↔ 数据项的页面筛选项 ──

    def _data_item(self, with_page_step=True):
        entry = {"field": "dept_id", "param": "deptId", "value": "10",
                 "label": u"深圳罗湖支行"}
        if with_page_step:
            entry["pageStep"] = u"分行=深圳罗湖支行"
        return {"id": "D1", "status": u"已造", "frontendFilters": [entry]}

    def test_case_filter_sequence_hits(self):
        problems = preflight._case_filter_sequence_problems(
            u"C1", {"actions": [u"点查询"]}, self._data_item())
        self.assertEqual(len(problems), 1)
        self.assertEqual(_levels(problems), ["error"])

    def test_case_filter_sequence_matches(self):
        problems = preflight._case_filter_sequence_problems(
            u"C1",
            {"actions": [u"分行=深圳罗湖支行", u"点查询"]},
            self._data_item())
        self.assertEqual(problems, [])

    def test_case_filter_sequence_exempt_needs_reason(self):
        # **豁免必须说清为什么** —— 只写 ``true`` 是个自己给自己开的后门。
        problems = preflight._case_filter_sequence_problems(
            u"C1",
            {"actions": [u"点查询"], "dataFiltersNotUsed": True},
            self._data_item())
        self.assertEqual(len(problems), 1)
        self.assertEqual(_levels(problems), ["error"])

        problems = preflight._case_filter_sequence_problems(
            u"C1",
            {"actions": [u"点查询"], "dataFiltersNotUsed": True,
             "dataFiltersNotUsedReason": u"这条用例只用这份数据做前置准备"},
            self._data_item())
        self.assertEqual(problems, [])

    # ── 数据项有没有写页面操作序列 ──

    def _probe_record(self):
        return {"filterQuery": u"select ... where dept_id = 10",
                "filterRows": 3}

    def test_frontend_filter_page_step_missing(self):
        problems = preflight._frontend_filter_problems(
            u"D1", self._data_item(with_page_step=False), self._probe_record())
        self.assertEqual(len(problems), 1)
        self.assertEqual(_levels(problems), ["error"])

    def test_frontend_filter_page_step_present(self):
        problems = preflight._frontend_filter_problems(
            u"D1", self._data_item(), self._probe_record())
        self.assertEqual(problems, [])

    def test_frontend_filter_exempt_needs_reason(self):
        item = self._data_item(with_page_step=False)
        item["pageStepsNotApplicable"] = True
        problems = preflight._frontend_filter_problems(
            u"D1", item, self._probe_record())
        self.assertEqual(len(problems), 1)
        self.assertEqual(_levels(problems), ["error"])

        item["pageStepsNotApplicableReason"] = u"页面上没有可点的筛选项"
        problems = preflight._frontend_filter_problems(
            u"D1", item, self._probe_record())
        self.assertEqual(problems, [])

    # ── 请求体里的枚举字段传中文 ──

    def test_request_enum_values_hits(self):
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/x",
                       "body": {"propType": u"月日均"}}]})
        problems = preflight.check_request_enum_values(self.fixture.feature_dir)
        self.assertTrue(problems)
        self.assertIn("error", _levels(problems))

    def test_request_enum_values_exempt(self):
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/x",
                       "body": {"propType": u"月日均"},
                       "allowChineseEnum": True,
                       "allowChineseEnumReason": u"这个接口的枚举字段确实收中文"}]})
        self.assertEqual(preflight.check_request_enum_values(self.fixture.feature_dir),
                         [])

    def test_request_enum_values_exempt_needs_reason(self):
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/x",
                       "body": {"propType": u"月日均"},
                       "allowChineseEnum": True}]})
        problems = preflight.check_request_enum_values(self.fixture.feature_dir)
        self.assertTrue(problems)
        self.assertIn("error", _levels(problems))

    # ── 版本回归测试「空对空」是假绿 ──

    def test_ab_compare_empty_to_empty(self):
        self.fixture.write("review/evidence/differential-test.json", {
            "outcome": u"完成",
            "comparisons": [{"name": u"C1", "path": "/api/x", "bothEmpty": True}]})
        problems = preflight.check_ab_compare(self.fixture.feature_dir)
        self.assertTrue(problems)
        self.assertIn("error", _levels(problems))

    def test_ab_compare_empty_to_empty_exempt(self):
        self.fixture.write("review/evidence/differential-test.json", {
            "outcome": u"完成",
            "comparisons": [{"name": u"C1", "path": "/api/x", "bothEmpty": True,
                             "allowEmptyResult": True}]})
        self.assertEqual(preflight.check_ab_compare(self.fixture.feature_dir), [])

    # ── 版本回归测试用例参数 ↔ 数据阶段实测事实 ──

    def _write_facts(self):
        self.fixture.write("review/evidence/data-probe.json", {
            "data": [{
                "id": "D1",
                "pageRequest": {"path": "/api/person/list",
                                "params": {"propType": "monthDay"}},
                "filterOptions": {"propType": [
                    {"value": "monthDay", "label": u"月日均"},
                    {"value": "time", "label": u"时点"}]},
            }]})
        self.fixture.write("review/test-data.json", {
            "data": [{
                "id": "D1", "status": u"已造",
                "frontendFilters": [{"field": "prop_type", "param": "propType",
                                     "value": "monthDay", "label": u"月日均",
                                     "pageStep": u"指标类型=月日均"}]}]})

    def test_ab_cases_against_probe_value_mismatch(self):
        self._write_facts()
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/person/list",
                       "body": {"propType": "time"}}]})
        problems = preflight.check_ab_cases_against_probe(self.fixture.feature_dir)
        self.assertTrue(problems)
        self.assertIn("error", _levels(problems))

    def test_ab_cases_against_probe_enum_mismatch(self):
        self._write_facts()
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/person/list",
                       "body": {"propType": u"月日均"}}]})
        problems = preflight.check_ab_cases_against_probe(self.fixture.feature_dir)
        self.assertTrue(problems)
        self.assertIn("error", _levels(problems))

    def test_ab_cases_against_probe_path_not_matched(self):
        # **路径配不上不判** —— 另一个接口，别误伤。
        self._write_facts()
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/other/list",
                       "body": {"propType": "time"}}]})
        self.assertEqual(
            preflight.check_ab_cases_against_probe(self.fixture.feature_dir), [])

    def test_ab_cases_against_probe_without_facts(self):
        # **没有 data-probe.json 就是没有事实可比** —— 直接不判。
        self.fixture.write("review/ab-cases.json", {
            "cases": [{"name": u"C1", "path": "/api/person/list",
                       "body": {"propType": "time"}}]})
        self.assertEqual(
            preflight.check_ab_cases_against_probe(self.fixture.feature_dir), [])

    # ── 探针产物 ↔ 版本回归测试产物互相矛盾要机器点名 ──

    def test_contradictory_observations(self):
        self.fixture.write("review/evidence/integration.json", {
            "cases": [{"name": u"C1", "path": "/api/person/list", "status": 200,
                       "businessState": {"hasData": True}}]})
        self.fixture.write("review/evidence/differential-test.json", {
            "outcome": u"完成",
            "comparisons": [{"name": u"C1", "path": "/api/person/list",
                             "oldStatus": 401, "newStatus": 401,
                             "oldBusinessState": {"hasData": False},
                             "newBusinessState": {"hasData": False}}]})
        problems = preflight.check_contradictory_observations(
            self.fixture.feature_dir)
        # 状态码对不上 2 条（旧侧 + 新侧）、有没有业务数据对不上 2 条。
        self.assertTrue(problems)
        self.assertEqual(_levels(problems), ["warn", "warn", "warn", "warn"])

    def test_contradictory_observations_not_triggered(self):
        self.fixture.write("review/evidence/integration.json", {
            "cases": [{"name": u"C1", "path": "/api/person/list", "status": 200,
                       "businessState": {"hasData": True}}]})
        self.fixture.write("review/evidence/differential-test.json", {
            "outcome": u"完成",
            "comparisons": [{"name": u"C1", "path": "/api/person/list",
                             "oldStatus": 200, "newStatus": 200,
                             "oldBusinessState": {"hasData": True},
                             "newBusinessState": {"hasData": True}}]})
        self.assertEqual(
            preflight.check_contradictory_observations(self.fixture.feature_dir),
            [])


class TestDepthTests(unittest.TestCase):
    """``board_core/review/testdepth.py`` + 档位在门禁里的分支。

    **这一组钉的是"档位不能悄悄失效"**：取值认不出来要报出来、轻档要真放宽、
    深档要真收紧 —— 任何一条悄悄退化成"都按标准跑"，用户选的档位就白选了。
    """

    def setUp(self):
        self.fixture = _FeatureFixture()
        self.addCleanup(self.fixture.cleanup)

    def _frontend_changed(self):
        """本次改动落在前端、浏览器端到端没开 —— 标准档下这是硬错误。"""
        self.fixture.write("review/test-scope.json", {
            "backend": {"changedFiles": ["A.java"]},
            "frontend": {"changedFiles": ["src/a.js"]}})
        self.fixture.write("review/test-targets.json",
                           {"browser": {"enabled": False}})

    def test_defaults_to_standard(self):
        depth = testdepth.read(self.fixture.feature_dir)
        self.assertEqual(depth["level"], "standard")
        self.assertEqual(depth["source"], "default")

    def test_accepts_chinese_and_decorations(self):
        for raw in (u"深度", u"『深度』", u"  Deep  ", u"full"):
            self.assertEqual(testdepth.normalize(raw), "deep")
        self.assertEqual(testdepth.normalize(u"轻量"), "light")
        self.assertEqual(testdepth.normalize(u""), "")

    def test_invalid_value_is_reported(self):
        self.fixture.write("review/test-context.json", {"depth": u"中"})
        depth = testdepth.read(self.fixture.feature_dir)
        # **不猜** —— 回落到标准档，但把问题带出去，由门禁点名。
        self.assertEqual(depth["level"], "standard")
        self.assertTrue(depth.get("problem"))

    def test_invalid_value_blocks_at_finish(self):
        self.fixture.write("review/test-context.json", {"depth": u"中"})
        # **非法深度由 check_test_selection 统一报** —— check_test_depth 不再重复报一遍。
        problems = preflight.check_test_selection(self.fixture.feature_dir)
        errors = [item for item in problems if item.get("level") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn(u"深度", errors[0].get("message") or "")

    def test_light_relaxes_browser_and_ab(self):
        self._frontend_changed()
        self.fixture.write("review/test-context.json", {"depth": "light"})
        problems = (preflight.check_targets_scope(self.fixture.feature_dir)
                    + preflight.check_ab_compare(self.fixture.feature_dir)
                    + preflight.check_test_depth(self.fixture.feature_dir))
        # 前端改了但没开浏览器、也没做版本回归测试 —— 轻档都只提示，不拦。
        self.assertEqual(_levels(problems), ["note", "note"])

    def test_standard_keeps_hard_blocks(self):
        self._frontend_changed()
        self.fixture.write("review/test-context.json", {"depth": "standard"})
        problems = (preflight.check_targets_scope(self.fixture.feature_dir)
                    + preflight.check_ab_compare(self.fixture.feature_dir))
        self.assertEqual(_levels(problems), ["error", "error"])

    def test_deep_requires_extra_evidence(self):
        self.fixture.write("review/test-context.json", {"depth": "deep"})
        problems = preflight.check_test_depth(self.fixture.feature_dir)
        self.assertEqual(_levels(problems), ["error", "error", "error"])
        text = u"".join(item["message"] for item in problems)
        for name in ("changed-line-coverage.json", "test-effectiveness.json",
                     "differential-test.json"):
            self.assertIn(name, text)

    def test_deep_evidence_satisfied(self):
        self.fixture.write("review/test-context.json", {"depth": "deep"})
        self.fixture.write("review/evidence/changed-line-coverage.json",
                           {"percent": 88})
        self.fixture.write("review/evidence/differential-test.json",
                           {"cases": 5, "diffs": [], "outcome": u"完成"})
        self.fixture.write("review/evidence/test-effectiveness.json",
                           {"required": True, "outcome": "pass"})
        self.assertEqual(
            preflight.check_test_depth(self.fixture.feature_dir), [])

    def test_deep_rejects_effectiveness_off(self):
        self.fixture.write("review/test-context.json", {"depth": "deep"})
        self.fixture.write("review/evidence/changed-line-coverage.json",
                           {"percent": 88})
        self.fixture.write("review/evidence/differential-test.json",
                           {"cases": 5, "diffs": [], "outcome": u"完成"})
        self.fixture.write("review/evidence/test-effectiveness.json",
                           {"required": False})
        problems = preflight.check_test_depth(self.fixture.feature_dir)
        self.assertEqual(_levels(problems), ["error"])

    def test_deep_rejects_ab_skip_reason(self):
        """深档不接受"记原因不做" —— 标准档认的豁免在深档不认。"""
        self.fixture.write("review/test-context.json", {"depth": "deep"})
        self.fixture.write("review/evidence/skipped-tests.json",
                           {"cases": [],
                            "blockedClasses": {"abCompare": {"reason": u"没时间"}}})
        problems = preflight.check_ab_compare(self.fixture.feature_dir)
        self.assertEqual(_levels(problems), ["error"])

    def test_standard_accepts_ab_skip_reason(self):
        self.fixture.write("review/test-context.json", {"depth": "standard"})
        self.fixture.write("review/evidence/skipped-tests.json",
                           {"cases": [],
                            "blockedClasses": {"abCompare": {"reason": u"没时间"}}})
        problems = preflight.check_ab_compare(self.fixture.feature_dir)
        self.assertEqual(_levels(problems), ["warn"])

    def test_stamp_keeps_scope_depth(self):
        """refresh 时用户上下文可能没了 —— scope 里盖过的档位不能退回默认。"""
        scope = {"depth": {"level": "deep"}}
        depth = testdepth.stamp(scope, self.fixture.feature_dir)
        self.assertEqual(depth["level"], "deep")
        self.assertEqual(scope["depth"]["level"], "deep")

    def test_stamp_writes_context_depth_into_scope(self):
        self.fixture.write("review/test-context.json", {"depth": u"轻量"})
        scope = {}
        depth = testdepth.stamp(scope, self.fixture.feature_dir)
        self.assertEqual(depth["level"], "light")
        self.assertEqual(scope["depth"]["level"], "light")
        # **返回值是深度本身，不是 scope** —— 取值方不必再 ["depth"] 一次。
        self.assertIn("label", depth)

    def test_default_scope_does_not_lock_out_context(self):
        """第一次准备盖的默认档不能挡住后来补写的用户选择。"""
        self.fixture.write("review/test-scope.json",
                           {"depth": {"level": "standard",
                                      "source": "default"}})
        self.fixture.write("review/test-context.json", {"depth": "deep"})
        depth = testdepth.read(self.fixture.feature_dir)
        self.assertEqual(depth["level"], "deep")
        self.assertEqual(depth["source"], "context")

    def test_stamp_refreshes_default_scope_from_context(self):
        self.fixture.write("review/test-scope.json",
                           {"depth": {"level": "standard",
                                      "source": "default"}})
        self.fixture.write("review/test-context.json", {"depth": "light"})
        scope = {"depth": {"level": "standard", "source": "default"}}
        depth = testdepth.stamp(scope, self.fixture.feature_dir)
        self.assertEqual(depth["level"], "light")
        self.assertEqual(scope["depth"]["level"], "light")

    def test_default_scope_alone_stays_default(self):
        self.fixture.write("review/test-scope.json",
                           {"depth": {"level": "standard",
                                      "source": "default"}})
        depth = testdepth.read(self.fixture.feature_dir)
        self.assertEqual(depth["level"], "standard")
        self.assertEqual(depth["source"], "default")


class AbProbeFactsTests(unittest.TestCase):
    """``board_core/review/pageprobe.py`` —— 共享的实测事实构造。"""

    def setUp(self):
        self.fixture = _FeatureFixture()
        self.addCleanup(self.fixture.cleanup)

    def test_norm_request_path(self):
        self.assertEqual(pageprobe.norm_request_path("/api/person/list"),
                         "/api/person/list")
        self.assertEqual(pageprobe.norm_request_path("/api/person/list/?a=1"),
                         "/api/person/list")
        self.assertEqual(pageprobe.norm_request_path("/API/Person/List"),
                         "/api/person/list")
        self.assertEqual(pageprobe.norm_request_path(""), "")
        self.assertEqual(pageprobe.norm_request_path(None), "")

    def test_case_request_params(self):
        params = pageprobe.case_request_params({
            "path": "/api/person/list?deptId=10",
            "body": {"propType": "monthDay", "pageSize": 20}})
        self.assertEqual(params.get("propType"), ["monthDay"])
        self.assertEqual(params.get("pageSize"), ["20"])
        self.assertEqual(params.get("deptId"), ["10"])

    def test_ab_request_facts(self):
        self.fixture.write("review/evidence/data-probe.json", {
            "data": [
                {
                    "id": "D1",
                    "pageRequest": {"path": "/api/person/list",
                                    "params": {"propType": "monthDay"}},
                    "filterOptions": {"propType": [
                        {"value": "monthDay", "label": u"月日均"},
                        {"value": "time", "label": u"时点"}]},
                },
                {
                    "id": "D2",
                    "pageRequest": {"path": "/api/person/list",
                                    "params": {"propType": "time"}},
                },
            ]})
        self.fixture.write("review/test-data.json", {
            "data": [
                {"id": "D1", "status": u"已造",
                 "frontendFilters": [{"field": "prop_type", "param": "propType",
                                      "value": "monthDay", "label": u"月日均"}]},
                # 「不可造」的数据项**不算验证过的取值**。
                {"id": "D2", "status": u"不可造",
                 "frontendFilters": [{"field": "prop_type", "param": "propType",
                                      "value": "time", "label": u"时点"}]},
            ]})

        facts = pageprobe.ab_request_facts(self.fixture.feature_dir)
        bucket = facts.get("/api/person/list")
        self.assertIsNotNone(bucket)
        self.assertEqual(set(bucket["options"].get("propType") or []),
                         set(["monthDay", "time"]))
        self.assertEqual(set(bucket["observed"].get("propType") or []),
                         set(["monthDay", "time"]))
        self.assertEqual(set(bucket["declared"].get("propType") or []),
                         set(["monthDay"]))
        self.assertEqual(sorted(bucket["ids"]), ["D1", "D2"])

    def test_ab_request_facts_without_probe(self):
        self.assertEqual(pageprobe.ab_request_facts(self.fixture.feature_dir), {})


JUNIT_TWO_CASES = (
    u'<testsuite name="A" tests="2" failures="0" errors="0" skipped="0">'
    u'<testcase classname="A" name="a"/><testcase classname="A" name="b"/>'
    u'</testsuite>')


class TestStageEvidenceMergeTests(unittest.TestCase):
    """test 阶段并发节点的证据合并 —— 计数不能因节点组合方式而丢。"""

    @classmethod
    def setUpClass(cls):
        cls.pipeline = _load_pipeline_module()

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "F-TEST")
        self.evidence = os.path.join(self.feature_dir, "review", "evidence")
        os.makedirs(self.evidence)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _write_json(self, name, payload):
        _write_text(os.path.join(self.evidence, name),
                    json.dumps(payload, ensure_ascii=False))

    def test_mixed_nodes_keep_counts(self):
        """一个有报告、一个没报告 —— 两边计数都要留下。"""
        xml_path = os.path.join(self.evidence, "unit-test-unit-tests-2.junit.xml")
        _write_text(xml_path, JUNIT_TWO_CASES)
        self._write_json("unit-test-unit-tests-2.json", {
            "passed": 0, "failed": 0, "skipped": 0, "total": 0,
            "commands": [{"command": "mvn test", "reportFiles": [xml_path]}],
            "outcome": "passed"})
        self._write_json("unit-test-unit-tests.json", {
            "passed": 3, "failed": 0, "skipped": 0, "total": 3,
            "commands": [{"command": "pytest", "reportFiles": []}],
            "outcome": "passed"})

        path = self.pipeline._finalize_test_evidence(
            self.feature_dir, ["unit-tests", "unit-tests-2"])
        merged = json.loads(_read_text(path))
        self.assertEqual(merged.get("total"), 5)
        self.assertEqual(merged.get("passed"), 5)
        self.assertEqual(merged.get("outcome"), "passed")

    def test_shared_report_counted_once(self):
        """两个节点都看到同一份报告（共享报告目录）—— 只计一次。"""
        xml_path = os.path.join(self.evidence, "shared.junit.xml")
        _write_text(xml_path, JUNIT_TWO_CASES)
        for name, counts in (("unit-test-unit-tests.json", 9),
                             ("unit-test-unit-tests-2.json", 9)):
            self._write_json(name, {
                "passed": counts, "failed": 0, "skipped": 0, "total": counts,
                "commands": [{"command": "mvn test", "reportFiles": [xml_path]}],
                "outcome": "passed"})

        path = self.pipeline._finalize_test_evidence(
            self.feature_dir, ["unit-tests", "unit-tests-2"])
        merged = json.loads(_read_text(path))
        self.assertEqual(merged.get("total"), 2)
        self.assertEqual(merged.get("passed"), 2)

    def test_missing_node_marks_incomplete(self):
        self._write_json("unit-test-unit-tests.json", {
            "passed": 1, "failed": 0, "skipped": 0, "total": 1,
            "commands": [{"command": "pytest", "reportFiles": []}],
            "outcome": "passed"})
        path = self.pipeline._finalize_test_evidence(
            self.feature_dir, ["unit-tests", "unit-tests-2"])
        merged = json.loads(_read_text(path))
        self.assertEqual(merged.get("outcome"), "incomplete")
        self.assertEqual(merged.get("missingNodes"), ["unit-tests-2"])


class TestRunRecordMergeTests(unittest.TestCase):
    """并发节点的 ``test-runs.json`` 必须合并且结论取最坏。"""

    @classmethod
    def setUpClass(cls):
        cls.pipeline = _load_pipeline_module()

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "F-TEST")
        self.evidence = os.path.join(self.feature_dir, "review", "evidence")
        os.makedirs(self.evidence)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _write(self, name, payload):
        _write_text(os.path.join(self.evidence, name),
                    json.dumps(payload, ensure_ascii=False))

    def test_merge_counts_and_worst_outcome(self):
        self._write("test-runs-unit-tests.json", {
            "startedAt": "2026-01-01T00:00:01", "finishedAt": "2026-01-01T00:01:00",
            "budgetSeconds": 100, "outcome": "passed",
            "finishedCodeFingerprint": "abc",
            "tests": {"counts": {"passed": 2, "failed": 0, "skipped": 0, "total": 2},
                      "commands": [{"command": "a", "exitCode": 0}]}})
        self._write("test-runs-unit-tests-2.json", {
            "startedAt": "2026-01-01T00:00:02", "finishedAt": "2026-01-01T00:02:00",
            "budgetSeconds": 200, "outcome": "failed",
            "finishedCodeFingerprint": "abc",
            "tests": {"counts": {"passed": 0, "failed": 1, "skipped": 0, "total": 1},
                      "commands": [{"command": "b", "exitCode": 1}]}})
        path = self.pipeline._finalize_run_records(
            self.feature_dir, ["unit-tests", "unit-tests-2"])
        merged = json.loads(_read_text(path))
        self.assertEqual(merged.get("outcome"), "failed")
        self.assertEqual(merged.get("budgetSeconds"), 300)
        self.assertEqual(merged.get("startedAt"), "2026-01-01T00:00:01")
        self.assertEqual(merged.get("finishedAt"), "2026-01-01T00:02:00")
        self.assertEqual(merged.get("finishedCodeFingerprint"), "abc")
        self.assertEqual(merged["tests"]["counts"].get("total"), 3)
        self.assertEqual(len(merged["tests"]["commands"]), 2)

    def test_missing_node_and_fingerprint_mismatch(self):
        self._write("test-runs-unit-tests.json", {
            "outcome": "passed", "finishedCodeFingerprint": "abc",
            "tests": {"commands": []}})
        self._write("test-runs-unit-tests-2.json", {
            "outcome": "passed", "finishedCodeFingerprint": "def",
            "tests": {"commands": []}})
        path = self.pipeline._finalize_run_records(
            self.feature_dir, ["unit-tests", "unit-tests-2", "unit-tests-3"])
        merged = json.loads(_read_text(path))
        self.assertEqual(merged.get("outcome"), "incomplete")
        self.assertEqual(merged.get("missingNodes"), ["unit-tests-3"])
        # 指纹不一致 → 不能宣称证据对应当前代码。
        self.assertEqual(merged.get("finishedCodeFingerprint"), "")
        self.assertEqual(merged.get("fingerprints"), ["abc", "def"])


class TestEvidenceFileIsolationTests(unittest.TestCase):
    """编译/执行记录/日志的文件名按节点隔离。"""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.feature_dir = os.path.join(self.root, "F-TEST")
        self.evidence = os.path.join(self.feature_dir, "review", "evidence")
        os.makedirs(self.evidence)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_log_path_prefix_isolated(self):
        first = testexec._log_path(self.feature_dir, "test", 0, "npm test",
                                   prefix="unit-tests")
        second = testexec._log_path(self.feature_dir, "test", 0, "npm test",
                                    prefix="unit-tests-2")
        self.assertNotEqual(first, second)
        self.assertIn("unit-tests-2", os.path.basename(second))

    def test_run_record_name(self):
        path = testexec.write_run_record(self.feature_dir, {"outcome": "passed"},
                                         name="test-runs-unit-tests")
        self.assertEqual(os.path.basename(path), "test-runs-unit-tests.json")
        self.assertTrue(os.path.isfile(path))

    def test_single_build_node_finalizes_compile_txt(self):
        pipeline = _load_pipeline_module()
        _write_text(os.path.join(self.evidence, "compile-build.txt"),
                    u"mvn compile\nexit_code=0\n")
        path = pipeline._finalize_build_evidence(self.feature_dir, ["build"], {})
        self.assertTrue(path and os.path.isfile(path))
        text = _read_text(path)
        self.assertIn("mvn compile", text)
        self.assertTrue(text.rstrip().endswith("exit_code=0"))

    def test_run_compile_writes_per_node_evidence_and_log(self):
        command = u'%s -c "print(1)"' % sys.executable
        result = testexec.run_compile(
            self.feature_dir, self.root, commands=[command], timeout=60,
            write_evidence=True, evidence_name="compile-build",
            log_prefix="build")
        self.assertEqual(os.path.basename(result.get("path") or ""),
                         "compile-build.txt")
        logs = os.listdir(os.path.join(self.feature_dir, "review", "logs"))
        self.assertTrue(any(name.startswith("compile-build-") for name in logs))

    def test_reset_archives_cross_round_artifacts(self):
        """上一轮的版本回归测试 / 有效性 / 未执行清单不能留给本轮门禁沿用。"""
        pipeline = _load_pipeline_module()
        names = ("unit-test.json", "differential-test.json",
                 "test-effectiveness.json", "skipped-tests.json")
        for name in names:
            _write_text(os.path.join(self.evidence, name), u"{}")
        pipeline._reset_run_evidence(self.feature_dir)
        for name in names:
            self.assertFalse(os.path.exists(os.path.join(self.evidence, name)),
                             name)
        history = os.path.join(self.evidence, "history")
        stamps = os.listdir(history)
        self.assertEqual(len(stamps), 1)
        for name in names:
            self.assertTrue(os.path.isfile(
                os.path.join(history, stamps[0], name)), name)


class TestScopeCommandTests(unittest.TestCase):
    """Gradle 选择器与 Python 范围推导。"""

    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_gradle_repeats_tests_flag(self):
        commands = testscope._commands_for(
            "app", "build.gradle",
            ["app/src/test/java/A/FooTest.java",
             "app/src/test/java/A/BarTest.java"], "java",
            repo_root=self.root)
        # Gradle 的 --tests 不接受逗号分隔 —— 必须重复参数。
        self.assertEqual(commands,
                         ["./gradlew :app:test --tests FooTest --tests BarTest"])

    def test_python_module_detected_and_tests_mapped(self):
        _write_text(os.path.join(self.root, "pyproject.toml"), u"")
        _write_text(os.path.join(self.root, "app", "service.py"),
                    u"def run():\n    return 1\n")
        _write_text(os.path.join(self.root, "tests", "test_service.py"),
                    u"def test_run():\n    assert True\n")
        module, marker = testscope._module_of(self.root, "app/service.py")
        self.assertEqual((module, marker), ("", "pyproject.toml"))
        hits = testscope._test_candidates(
            "app/service.py", testscope._all_files(self.root))
        self.assertIn("tests/test_service.py", hits)
        scope = testscope.scope_for_repo(self.root, ["app/service.py"])
        self.assertEqual(scope["stack"], "python")
        self.assertEqual(scope["commands"],
                         ["python -m pytest tests/test_service.py"])

    def test_marker_chosen_by_extension(self):
        """根目录同时有 package.json 与 pyproject.toml 时按文件类型归属。"""
        _write_text(os.path.join(self.root, "package.json"), u"{}")
        _write_text(os.path.join(self.root, "pyproject.toml"), u"")
        _write_text(os.path.join(self.root, "tool.py"), u"")
        _write_text(os.path.join(self.root, "web", "app.ts"), u"")
        self.assertEqual(testscope._module_of(self.root, "tool.py"),
                         ("", "pyproject.toml"))
        self.assertEqual(testscope._module_of(self.root, "web/app.ts"),
                         ("", "package.json"))

    def test_kotlin_source_set_mapping(self):
        all_files = ["app/src/test/kotlin/A/FooTest.kt"]
        hits = testscope._test_candidates("app/src/main/kotlin/A/Foo.kt",
                                          all_files)
        self.assertEqual(hits, ["app/src/test/kotlin/A/FooTest.kt"])


class ReportDiscoveryTests(unittest.TestCase):
    """failsafe 报告与 Mocha mochaFile 都要能被发现。"""

    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_failsafe_report_matched(self):
        relative = "svc/target/failsafe-reports/TEST-com.x.FooIT.xml"
        self.assertTrue(testexec._match_pattern(
            relative, "target/failsafe-reports/TEST-*.xml"))
        _write_text(os.path.join(
            self.root, "svc", "target", "failsafe-reports",
            "TEST-com.x.FooIT.xml"),
            u'<testsuite tests="1" failures="0" errors="0" skipped="0">'
            u'<testcase name="ok"/></testsuite>')
        self.assertIn(relative, testexec._walk_report_files(self.root))

    def test_mocha_reporter_options_path(self):
        command = ("npx mocha --reporter mocha-junit-reporter "
                   "--reporter-options mochaFile=build/reports/mocha.xml,"
                   "toConsole=true")
        paths = testexec._command_report_paths(self.root, command)
        self.assertTrue(any(path.endswith(os.path.join(
            "build", "reports", "mocha.xml")) for path in paths))
        self.assertTrue(testexec._command_has_junit_report(command))

    def test_mocha_singular_reporter_option(self):
        command = ("npx mocha --reporter mocha-junit-reporter "
                   "--reporter-option=mochaFile=reports/unit.xml")
        paths = testexec._command_report_paths(self.root, command)
        self.assertTrue(any(path.endswith(os.path.join(
            "reports", "unit.xml")) for path in paths))


class BoundedOutputTests(unittest.TestCase):
    """子进程输出只保留有界尾巴，不无限占内存。"""

    def test_argv_output_bounded(self):
        original = cmdutil.OUTPUT_BUFFER_BYTES
        cmdutil.OUTPUT_BUFFER_BYTES = 64
        try:
            result = cmdutil.run_argv(
                [sys.executable, "-c", "print('x' * 5000)"],
                timeout=60, full=True)
        finally:
            cmdutil.OUTPUT_BUFFER_BYTES = original
        self.assertEqual(result["exitCode"], 0)
        self.assertGreater(result["outputBytes"], 4000)
        self.assertIn(u"前略", result["output"])
        self.assertLess(len(result["output"]), 300)

    def test_pipeline_run_cli_streams_log(self):
        pipeline = _load_pipeline_module()
        root = tempfile.mkdtemp()
        try:
            log_path = os.path.join(root, "review", "logs", "pipeline.log")
            code = "for i in range(3):\n    print('line%d' % i)\n"
            import contextlib
            with contextlib.redirect_stdout(io.StringIO()):
                result = pipeline._run_cli(["-c", code], timeout=60, cwd=root,
                                           log_path=log_path)
            self.assertTrue(result["ok"], result)
            text = _read_text(log_path)
            self.assertIn("line0", text)
            self.assertIn("line2", text)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class CoverageDiscoveryTests(unittest.TestCase):
    """变更行覆盖率要能找到多模块 / Gradle / Cobertura 报告。"""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.feature = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.feature, ignore_errors=True)

    def _evidence_dir(self):
        directory = os.path.join(self.feature, "review", "evidence")
        if not os.path.isdir(directory):
            os.makedirs(directory)
        return directory

    def _write_round_start(self, seconds_ago=60):
        """把本轮开始时间写进 runtime-state.json（管道那一轮的起点）。"""
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S",
                              time.localtime(time.time() - seconds_ago))
        _write_text(os.path.join(self._evidence_dir(), "runtime-state.json"),
                    json.dumps({"startedAt": stamp}))
        return stamp

    def _lcov(self, relative, hits=1, mtime=None):
        path = os.path.join(self.root, relative.replace("/", os.sep))
        _write_text(path, u"SF:f.py\nDA:3,%d\nend_of_record\n" % hits)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _git_repo(self):
        try:
            subprocess.check_call(["git", "init", "-q", self.root],
                                  stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("没有 git，跳过")
        git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
        _write_text(os.path.join(self.root, "f.py"), u"a = 1\nb = 2\n")
        subprocess.check_call(git + ["add", "-A"], cwd=self.root,
                              stderr=subprocess.DEVNULL)
        subprocess.check_call(git + ["commit", "-qm", "init"], cwd=self.root,
                              stderr=subprocess.DEVNULL)
        # 改动第三行 —— 这就是本次变更行。
        _write_text(os.path.join(self.root, "f.py"), u"a = 1\nb = 2\nc = 3\n")

    def test_discover_module_reports(self):
        _write_text(os.path.join(self.root, "module-a", "target", "site",
                                 "jacoco", "jacoco.xml"),
                    u'<report><package name="com/x"><sourcefile name="Foo.java">'
                    u'<line nr="3" ci="1" mi="1"/></sourcefile></package></report>')
        _write_text(os.path.join(self.root, "module-b", "build", "reports",
                                 "jacoco", "test", "jacocoTestReport.xml"),
                    u'<report><package name="com/y"><sourcefile name="Bar.java">'
                    u'<line nr="7" ci="0" mi="2"/></sourcefile></package></report>')
        _write_text(os.path.join(self.root, "service", "coverage.xml"),
                    u'<coverage><packages><package><classes>'
                    u'<class filename="service/app.py"><lines>'
                    u'<line number="10" hits="1"/></lines></class>'
                    u'</classes></package></packages></coverage>')
        _write_text(os.path.join(self.root, "node_modules", "pkg", "coverage",
                                 "coverage-final.json"), u"{}")

        found = postverify._discover_coverage_reports(self.root)
        relatives = set(item[0] for item in found)
        self.assertIn("module-a/target/site/jacoco/jacoco.xml", relatives)
        self.assertIn("module-b/build/reports/jacoco/test/jacocoTestReport.xml",
                      relatives)
        self.assertIn("service/coverage.xml", relatives)
        self.assertFalse(any(item[0].startswith("node_modules/")
                             for item in found))

    def test_parse_cobertura_lines(self):
        coverage_xml = os.path.join(self.root, "coverage.xml")
        _write_text(coverage_xml,
                    u'<coverage><packages><package><classes>'
                    u'<class filename="app/person.py"><lines>'
                    u'<line number="10" hits="2"/></lines></class>'
                    u'</classes></package></packages></coverage>')
        parsed = postverify._parse_cobertura_lines(coverage_xml, self.root)
        self.assertEqual(parsed.get("app/person.py", {}).get(10), 2)

    def test_newest_report_wins_for_same_file(self):
        """同一个文件有两份报告 —— 采信新的那份，旧的不再算数。"""
        reports = [
            {"mtime": 200, "relative": "new/lcov.info",
             "lines": {"app/person.py": {10: 0}}},
            {"mtime": 100, "relative": "old/lcov.info",
             "lines": {"app/person.py": {10: 5}}},
        ]
        lines, source = postverify._coverage_lines_for_file(reports,
                                                            "app/person.py")
        self.assertEqual(source, "new/lcov.info")
        self.assertEqual(lines.get(10), 0)

    def test_cutoff_uses_round_start(self):
        """新鲜度基线取本轮开始时间。"""
        stamp = self._write_round_start(seconds_ago=60)
        cutoff = postverify._coverage_cutoff(self.feature)
        self.assertEqual(cutoff, postverify._epoch(stamp))

    def test_cutoff_absent_without_round_record(self):
        """没有轮次记录就不设限（不猜）。"""
        self.assertIsNone(postverify._coverage_cutoff(self.feature))

    def test_stale_report_is_not_counted(self):
        """上一轮留下的报告不能给本轮充数。"""
        self._git_repo()
        self._write_round_start(seconds_ago=60)
        self._lcov("lcov.info", hits=1, mtime=time.time() - 3600)

        coverage = postverify.compute_changed_line_coverage(
            self.root, feature_dir=self.feature)
        self.assertIsNone(coverage)

    def test_fresh_report_is_counted(self):
        """本轮跑出来的报告照常算数。"""
        self._git_repo()
        self._write_round_start(seconds_ago=60)
        self._lcov("lcov.info", hits=1)

        coverage = postverify.compute_changed_line_coverage(
            self.root, feature_dir=self.feature)
        self.assertIsNotNone(coverage)
        self.assertEqual(coverage.get("percent"), 100)
        self.assertEqual(coverage.get("covered"), 1)
        self.assertEqual(coverage.get("total"), 1)

    def test_old_report_does_not_inflate_new_one(self):
        """旧报告说「覆盖了」、新报告说「没覆盖」—— 采信新的，别算成 100%。"""
        self._git_repo()
        self._write_round_start(seconds_ago=60)
        self._lcov("old/lcov.info", hits=1, mtime=time.time() - 600)
        self._lcov("lcov.info", hits=0)

        coverage = postverify.compute_changed_line_coverage(
            self.root, feature_dir=self.feature)
        self.assertIsNotNone(coverage)
        self.assertEqual(coverage.get("percent"), 0)
        self.assertEqual(coverage.get("covered"), 0)

    def test_report_older_than_source_is_ignored(self):
        """报告比它测的代码还旧 —— 测的是上一版，不能算数。"""
        self._git_repo()
        self._write_round_start(seconds_ago=600)
        source_mtime = os.path.getmtime(os.path.join(self.root, "f.py"))
        self._lcov("lcov.info", hits=1, mtime=source_mtime - 60)

        coverage = postverify.compute_changed_line_coverage(
            self.root, feature_dir=self.feature)
        self.assertIsNone(coverage)


class AbBaselineConfigTests(unittest.TestCase):
    """版本回归测试基线从 HEAD 建 —— 工作区里未提交的配置改动必须被点名。"""

    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _git_repo(self):
        try:
            subprocess.check_call(["git", "init", "-q", self.root],
                                  stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("没有 git，跳过")
        git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
        _write_text(os.path.join(self.root, "application.yml"),
                    u"auth:\n  whitelist: []\n")
        _write_text(os.path.join(self.root, "README.md"), u"readme\n")
        subprocess.check_call(git + ["add", "-A"], cwd=self.root,
                              stderr=subprocess.DEVNULL)
        subprocess.check_call(git + ["commit", "-qm", "init"], cwd=self.root,
                              stderr=subprocess.DEVNULL)

    def test_detects_uncommitted_config_changes(self):
        self._git_repo()
        _write_text(os.path.join(self.root, "application.yml"),
                    u"auth:\n  whitelist:\n    - 10.0.0.1\n")
        _write_text(os.path.join(self.root, "application-prod.yml"), u"a: 1\n")
        _write_text(os.path.join(self.root, "README.md"), u"readme changed\n")
        changes = abcompare.uncommitted_config_changes(self.root)
        files = sorted(item["file"] for item in changes)
        self.assertEqual(files, ["application-prod.yml", "application.yml"])

    def test_clean_repo_has_no_changes(self):
        self._git_repo()
        self.assertEqual(abcompare.uncommitted_config_changes(self.root), [])

    def test_non_config_file_ignored(self):
        self._git_repo()
        _write_text(os.path.join(self.root, "README.md"), u"readme changed\n")
        self.assertEqual(abcompare.uncommitted_config_changes(self.root), [])

    def test_is_config_file(self):
        self.assertTrue(abcompare.is_config_file("src/main/resources/application.yml"))
        self.assertTrue(abcompare.is_config_file("bootstrap.properties"))
        self.assertTrue(abcompare.is_config_file(".env"))
        self.assertFalse(abcompare.is_config_file("README.md"))
        self.assertFalse(abcompare.is_config_file("logback-spring.xml"))


class PrepareUserContextMergeTests(unittest.TestCase):
    """用户上下文合并：认证条目按 key 合并，重跑 prepare 不冲掉手工条目。"""

    def setUp(self):
        self.module = _load_prepare_test_module()

    def test_headers_and_signature_merge_keeps_manual_entries(self):
        targets = {"backend": {"auth": {
            "headersFromEnv": {"X-Whitelist": "WL_ENV"},
            "signature": {"algorithm": "HMAC-SHA256", "secretEnv": "OLD_SECRET"},
        }}}
        context = {"backend": {"auth": {
            "headersFromEnv": {"Authorization": "TOKEN_ENV"},
            "signature": {"secretEnv": "NEW_SECRET"},
        }}}
        applied = self.module._merge_user_context(targets, context)
        auth = targets["backend"]["auth"]
        self.assertEqual(auth["headersFromEnv"],
                         {"X-Whitelist": "WL_ENV", "Authorization": "TOKEN_ENV"})
        self.assertEqual(auth["signature"]["algorithm"], "HMAC-SHA256")
        self.assertEqual(auth["signature"]["secretEnv"], "NEW_SECRET")
        self.assertIn("backend.auth.headersFromEnv", applied)

    def test_context_overrides_same_key(self):
        targets = {"backend": {"auth": {
            "headersFromEnv": {"Authorization": "OLD_ENV"}}}}
        context = {"backend": {"auth": {
            "headersFromEnv": {"Authorization": "NEW_ENV"}}}}
        self.module._merge_user_context(targets, context)
        self.assertEqual(targets["backend"]["auth"]["headersFromEnv"]["Authorization"],
                         "NEW_ENV")

    def test_non_dict_signature_does_not_clobber(self):
        targets = {"backend": {"auth": {"signature": {"algorithm": "HMAC-SHA256"}}}}
        context = {"backend": {"auth": {"signature": "HMAC-SHA256"}}}
        self.module._merge_user_context(targets, context)
        self.assertEqual(targets["backend"]["auth"]["signature"],
                         {"algorithm": "HMAC-SHA256"})


class TemporaryConfigTests(unittest.TestCase):
    """临时配置：还原基准是**改动前的工作区文件**，不是 ``HEAD``。

    上一轮的事故：临时改认证配置后用 ``git checkout HEAD -- <配置>`` 还原，
    工作区里没提交的白名单被一起覆盖，服务随后一直 401。这里钉住判定分支：
    apply 留工作区快照 → restore 写回快照 → 用户又改过就拒绝覆盖。
    """

    WHITELIST = u"auth:\n  whitelist:\n    - 10.0.0.1\n"

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.repo = os.path.join(self.root, "repo")
        self.feature = os.path.join(self.root, "F-TEST")
        os.makedirs(self.repo)
        os.makedirs(self.feature)
        self.config = os.path.join(self.repo, "application.yml")
        _write_text(self.config, self.WHITELIST)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _temporary(self, text):
        path = os.path.join(self.root, "app.tmp.yml")
        _write_text(path, text)
        return path

    def _apply(self, approved_by=u"张三", content=None, before_file=""):
        entry = {"file": "application.yml"}
        if before_file:
            entry["beforeFile"] = before_file
        else:
            entry["newContentFile"] = content or self._temporary(
                u"auth:\n  signature: off\n")
        return tempconfig.apply(
            self.feature, self.repo, [entry],
            approved_by=approved_by, reason=u"联调证书未就绪，临时关签名")

    def _errors(self):
        return [item for item in config_guard.check(self.feature, self.repo)
                if item.get("level") == "error"]

    def _git_repo(self):
        try:
            subprocess.check_call(["git", "init", "-q", self.repo],
                                  stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("没有 git，跳过")
        git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
        # HEAD 版本：**空白名单**。
        _write_text(self.config, u"auth:\n  whitelist: []\n")
        subprocess.check_call(git + ["add", "-A"], cwd=self.repo,
                              stderr=subprocess.DEVNULL)
        subprocess.check_call(git + ["commit", "-qm", "init"], cwd=self.repo,
                              stderr=subprocess.DEVNULL)
        # 工作区：加了白名单但**没提交**。
        _write_text(self.config, self.WHITELIST)

    def test_restore_keeps_uncommitted_whitelist(self):
        """HEAD 没有白名单、工作区有 —— 还原必须写回工作区那份。"""
        self._git_repo()
        self._apply()
        result = tempconfig.restore(self.feature, self.repo)
        self.assertEqual(result["status"], tempconfig.RESTORED)
        self.assertEqual(_read_text(self.config), self.WHITELIST)
        self.assertEqual(self._errors(), [])

    def test_apply_marks_snapshot_differs_from_head(self):
        """记录里要能证明快照含 HEAD 没有的未提交改动。"""
        self._git_repo()
        change = self._apply()["changes"][0]
        self.assertTrue(change["beforeDiffersFromHead"])
        self.assertTrue(os.path.isfile(change["beforeBackup"]))
        self.assertFalse(os.path.normcase(change["beforeBackup"]).startswith(
            os.path.normcase(self.repo) + os.sep))

    def test_restore_refuses_to_overwrite_user_edit(self):
        """用户在临时改动之后又改过 —— 不覆盖，报 user-modified-after-temporary-change。"""
        self._apply()
        user = u"auth:\n  signature: off\n  whitelist:\n    - 10.0.0.2\n"
        _write_text(self.config, user)
        result = tempconfig.restore(self.feature, self.repo)
        self.assertEqual(result["status"], tempconfig.FAILED)
        self.assertEqual(_read_text(self.config), user)
        self.assertEqual(result["payload"]["failures"][0]["reason"],
                         "user-modified-after-temporary-change")
        self.assertTrue(self._errors())

    def test_reconciled_restore_passes_guard(self):
        """人工合并后交回：restoredSha256 与 afterSha256 不同，门禁通过。"""
        self._apply()
        _write_text(self.config, u"auth:\n  whitelist:\n    - 10.0.0.2\n")
        merged = os.path.join(self.root, "merged.yml")
        _write_text(merged, u"auth:\n  whitelist:\n    - 10.0.0.1\n    - 10.0.0.2\n")
        result = tempconfig.restore(self.feature, self.repo,
                                    reconciled={"application.yml": merged})
        self.assertEqual(result["status"], tempconfig.RESTORED)
        change = result["payload"]["changes"][0]
        self.assertNotEqual(change["restoredSha256"], change["afterSha256"])
        self.assertEqual(self._errors(), [])

    def test_guard_rejects_restored_sha_equal_to_after(self):
        """只写 restoredSha256 不算还原 —— 等于改后的内容仍要硬拦。"""
        self._apply()
        payload = tempconfig.read_record(self.feature)
        change = payload["changes"][0]
        change["restoredSha256"] = change["afterSha256"]
        payload["status"] = tempconfig.RESTORED
        _write_text(tempconfig.record_path(self.feature),
                    json.dumps(payload, ensure_ascii=False))
        messages = u" ".join(item["message"] for item in self._errors())
        self.assertIn("restoredSha256", messages)

    def test_legacy_record_is_accepted_with_note(self):
        """旧格式（没有 restoredSha256）仍兼容，但要提示快照来源没记录。"""
        self._apply()
        tempconfig.restore(self.feature, self.repo)
        payload = tempconfig.read_record(self.feature)
        for change in payload["changes"]:
            change.pop("restoredSha256", None)
            change.pop("afterSha256", None)
            change.pop("beforeDiffersFromHead", None)
        _write_text(tempconfig.record_path(self.feature),
                    json.dumps(payload, ensure_ascii=False))
        problems = config_guard.check(self.feature, self.repo)
        self.assertEqual([item for item in problems
                          if item.get("level") == "error"], [])
        self.assertTrue([item for item in problems
                         if item.get("level") == "note"])

    def test_register_uses_before_backup(self):
        """文件已经手工改过：补登记必须用改动前备份，还原写回备份内容。"""
        before = os.path.join(self.root, "before.yml")
        _write_text(before, self.WHITELIST)
        _write_text(self.config, u"auth:\n  signature: off\n")
        payload = self._apply(before_file=before)
        self.assertEqual(payload["status"], tempconfig.ACTIVE)
        self.assertEqual(payload["changes"][0]["beforeSource"], "backup")
        result = tempconfig.restore(self.feature, self.repo)
        self.assertEqual(result["status"], tempconfig.RESTORED)
        self.assertEqual(_read_text(self.config), self.WHITELIST)

    def test_register_requires_before_snapshot(self):
        with self.assertRaises(ValueError):
            tempconfig.apply(self.feature, self.repo,
                             [{"file": "application.yml"}],
                             approved_by=u"张三", reason=u"补登记")

    def test_apply_rejects_agent_approver(self):
        with self.assertRaises(ValueError):
            self._apply(approved_by=u"agent")

    def test_active_status_blocks(self):
        self._apply()
        messages = u" ".join(item["message"] for item in self._errors())
        self.assertIn("restored", messages)


class TestScenarioCoverageAndShotReview(unittest.TestCase):
    """多场景造数 + 被动波及页面 + 截图核对门禁。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="review-gates-cover-")
        self.feature = os.path.join(self.root, ".autobizdevops", "features", "F-1")
        os.makedirs(os.path.join(self.feature, "review", "evidence"))
        _write_text(os.path.join(self.feature, "review", "test-targets.json"),
                    json.dumps({"browser": {"enabled": True}}))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _write(self, rel, payload):
        _write_text(os.path.join(self.feature, rel),
                    json.dumps(payload, ensure_ascii=False))

    def test_shared_data_id_rejected(self):
        self._write("review/browser-cases.json", {"cases": [
            {"id": "C1", "name": u"场景一", "data": "D1"},
            {"id": "C2", "name": u"场景二", "data": "D1"}]})
        self._write("review/test-data.json", {"data": [
            {"id": "D1", "name": u"数据", "how": u"查"}]})
        self._write("review/evidence/data-probe.json", {"data": [
            {"id": "D1", "query": "select 1", "rows": 1}]})
        messages = u" ".join(
            item.get("message") or ""
            for item in preflight.check_scenario_data_coverage(self.feature))
        self.assertIn(u"共用", messages)

    def test_each_scenario_needs_own_probe_record(self):
        self._write("review/browser-cases.json", {"cases": [
            {"id": "C1", "name": u"场景一", "data": "D1"},
            {"id": "C2", "name": u"场景二", "data": "D2"}]})
        self._write("review/test-data.json", {"data": [
            {"id": "D1", "name": u"数据一", "how": u"查"},
            {"id": "D2", "name": u"数据二", "how": u"查"}]})
        self._write("review/evidence/data-probe.json", {"data": [
            {"id": "D1", "query": "select 1", "rows": 1}]})
        messages = u" ".join(
            item.get("message") or ""
            for item in preflight.check_scenario_data_coverage(self.feature))
        self.assertIn("D2", messages)
        self.assertIn(u"独立的探测/造数记录", messages)

    def test_collateral_page_requires_case_assertion_and_data(self):
        self._write("review/impact-analysis.json", {"frontend": {"affectedPages": [
            {"page": "/main", "menu": u"主菜单", "impactKind": "direct",
             "collateral": False, "source": "agent"},
            {"page": "/side", "menu": u"侧菜单", "impactKind": "collateral",
             "collateral": True, "source": "agent"}]}})
        self._write("review/browser-cases.json", {"cases": [
            {"id": "C1", "name": u"主场景", "page": "/main"}]})
        messages = u" ".join(
            item.get("message") or ""
            for item in preflight.check_impact_page_coverage(self.feature))
        self.assertIn("/side", messages)
        self.assertIn(u"没有任何端到端用例覆盖", messages)

        self._write("review/browser-cases.json", {"cases": [
            {"id": "C1", "name": u"主场景", "page": "/main"},
            {"id": "C2", "name": u"波及页面：/side", "page": "/side",
             "impactPage": "/side", "collateral": True, "criteria": [],
             "data": "", "dataIndependent": True, "dataNote": u"只截图"}]})
        messages = u" ".join(
            item.get("message") or ""
            for item in preflight.check_impact_page_coverage(self.feature))
        self.assertIn("dataIndependent", messages)

        self._write("review/browser-cases.json", {"cases": [
            {"id": "C1", "name": u"主场景", "page": "/main"},
            {"id": "C2", "name": u"波及页面：/side", "page": "/side",
             "impactPage": "/side", "collateral": True, "criteria": [],
             "data": "D2"}]})
        messages = u" ".join(
            item.get("message") or ""
            for item in preflight.check_impact_page_coverage(self.feature))
        self.assertIn(u"没写 assertion", messages)

    def test_shot_review_missing_false_and_valid(self):
        _write_text(os.path.join(self.feature, "review", "evidence",
                                 "screenshots", "a.png"), "png")
        case = {"id": "C1", "name": u"用例一", "page": "/staff/list",
                "focus": u"导出"}
        actual = {"name": u"用例一", "status": u"通过", "page": "/staff/list",
                  "shot": "screenshots/a.png", "focus": u"导出"}
        problems = preflight._shot_fit_problems(
            self.feature, u"用例一", case, actual, "screenshots/a.png")
        self.assertIn("shotReview", u" ".join(
            item.get("message") or "" for item in problems))

        review = {"case": u"用例一", "shot": "screenshots/a.png",
                  "page": "/staff/list", "scenario": u"列表展示数据",
                  "observed": u"看到 3 条记录", "matchesScenario": False}
        actual["shotReview"] = review
        messages = u" ".join(
            item.get("message") or ""
            for item in preflight._shot_fit_problems(
                self.feature, u"用例一", case, actual, "screenshots/a.png"))
        self.assertIn("matchesScenario=false", messages)
        self.assertIn(u"不得保留", messages)

        review["matchesScenario"] = True
        self.assertEqual(preflight._shot_fit_problems(
            self.feature, u"用例一", case, actual, "screenshots/a.png"), [])

    def test_skeleton_appends_collateral_case_with_criteria(self):
        module = _load_prepare_test_module()
        cases = module._case_skeleton(
            [{"page": "/main", "impactKind": "direct"},
             {"page": "/side", "impactKind": "collateral"}],
            [{"id": "AC-1", "text": u"主流程正确"}])
        self.assertEqual(len(cases), 2)
        self.assertEqual(cases[1]["criteria"], [])
        self.assertEqual(cases[1]["page"], "/side")
        self.assertTrue(cases[1]["collateral"])
        self.assertEqual(cases[1]["source"], "impact")


class TimeoutBudgetCacheGuardTests(unittest.TestCase):
    """超时清理 / 预算继承 / 缓存失效 的回归守卫。"""

    def _pid_alive(self, pid):
        if os.name == "nt":
            try:
                out = subprocess.run(
                    ["tasklist", "/FI", "PID eq %d" % pid],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    timeout=10, check=False)
                return str(pid).encode() in (out.stdout or b"")
            except Exception:
                return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def test_run_argv_timeout_kills_grandchild_holding_pipe(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_path = os.path.join(directory, "grandchild.pid")
            script = os.path.join(directory, "parent.py")
            _write_text(script, (
                "import json, subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                "open(%s, 'w').write(str(child.pid))\n"
                "time.sleep(30)\n" % json.dumps(pid_path)))
            started = time.time()
            result = cmdutil.run_argv([sys.executable, script], cwd=directory, timeout=1)
            elapsed = time.time() - started
            grandchild = ""
            if os.path.isfile(pid_path):
                grandchild = _read_text(pid_path).strip()
        self.assertTrue(result.get("timedOut"))
        self.assertLess(elapsed, 20)
        if grandchild.isdigit():
            self.assertFalse(self._pid_alive(int(grandchild)))

    def test_e2e_run_timeout_kills_process_tree(self):
        spec = importlib.util.spec_from_file_location(
            "run_e2e_command_under_test",
            os.path.join(PLUGIN_ROOT, "hooks", "run_e2e_command.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            started = time.time()
            code, _stdout, stderr, blocked = module._run(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                __import__("pathlib").Path(directory), 1)
            elapsed = time.time() - started
        self.assertTrue(blocked)
        self.assertEqual(code, 124)
        self.assertIn(u"命令超时", stderr)
        self.assertLess(elapsed, 20)

    def test_pipeline_defaults_align_with_run_tests_and_segment_flag(self):
        pipeline = _load_pipeline_module()
        args = pipeline.parse_args(["--feature", "F"])
        self.assertEqual(args["budget"], 5400)
        self.assertEqual(args["test_timeout"], 1800)
        self.assertEqual(args["service_timeout"], 600)
        self.assertEqual(args["segment_seconds"], 1800)
        self.assertFalse(args["reset_budget"])
        self.assertTrue(pipeline.parse_args(["--reset-budget"])["reset_budget"])
        self.assertEqual(pipeline.MAX_SEGMENT_SECONDS, 1900)

    def test_pipeline_inherits_elapsed_budget_unless_reset(self):
        from unittest.mock import patch
        pipeline = _load_pipeline_module()
        states = pipeline.pipeline_state
        plan = {"schemaVersion": 1, "feature": "F",
                "nodes": [{"id": "n1", "kind": "test", "dependsOn": [],
                           "resource": "r", "timeoutSeconds": 10, "payload": {}}],
                "resources": {"r": 1}}
        fingerprint = states.plan_hash(plan)

        def run_once(reset_budget):
            with tempfile.TemporaryDirectory() as directory:
                feature_dir = os.path.join(directory, "F")
                os.makedirs(os.path.join(feature_dir, "review", "evidence"))
                states.save(feature_dir, {
                    "schemaVersion": 1, "feature": "F", "planHash": fingerprint,
                    "status": "failed", "elapsedSeconds": 3500.0, "segmentCount": 2,
                    "completedNodes": {}, "nodeResults": {}})
                args = {"feature": "F", "project_dir": directory, "repo": "",
                        "budget": 5400, "test_timeout": 1800, "test_budget": 1800,
                        "compile_timeout": 1200, "service_timeout": 600,
                        "probe_timeout": 10, "ab_budget": 900,
                        "segment_seconds": 1800, "reset_budget": reset_budget}
                plan_path = os.path.join(directory, "runtime-plan.json")
                result_path = os.path.join(directory, "runtime-result.json")
                with patch.object(pipeline.testscope, "read_targets", return_value={}), \
                        patch.object(pipeline.testscope, "read_scope", return_value={}), \
                        patch.object(pipeline, "build_plan", return_value=plan), \
                        patch.object(pipeline.testpipeline, "validate_plan", return_value=None), \
                        patch.object(pipeline, "_run_cli",
                                     return_value={"ok": False, "logPath": "x"}):
                    code = pipeline._run_pipeline(args, "F", feature_dir,
                                                  plan_path, result_path)
                saved = states.load(feature_dir)
                return code, saved

        code, saved = run_once(False)
        self.assertEqual(code, 1)
        self.assertGreaterEqual(float(saved.get("elapsedSeconds") or 0), 3500.0)
        self.assertEqual(saved.get("budgetInheritedSeconds"), 3500.0)

        code, saved = run_once(True)
        self.assertEqual(code, 1)
        self.assertLess(float(saved.get("elapsedSeconds") or 0), 100.0)
        self.assertNotIn("budgetInheritedSeconds", saved)

    def test_candidate_digest_cache_hits_and_invalidates(self):
        from unittest.mock import patch
        from hooks import candidate_digest
        with tempfile.TemporaryDirectory() as directory:
            repo = os.path.join(directory, "repo")
            os.makedirs(repo)
            _write_text(os.path.join(repo, "a.txt"), "one")
            for command in (["git", "init", "-q"],
                            ["git", "config", "user.email", "t@example.com"],
                            ["git", "config", "user.name", "t"],
                            ["git", "add", "."],
                            ["git", "commit", "-q", "-m", "init"]):
                subprocess.run(command, cwd=repo, check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            workspace = os.path.join(directory, "ws")
            feature = "F1"
            feature_dir = os.path.join(workspace, ".autobizdevops", "features", feature)
            os.makedirs(feature_dir)
            _write_text(os.path.join(feature_dir, "plan.json"),
                        json.dumps({"codeWorkspaces": {"backend": repo}}))
            first = candidate_digest.compute(workspace, feature)
            with patch.object(candidate_digest, "_compute_digest",
                              side_effect=AssertionError("cache should hit")):
                self.assertEqual(first, candidate_digest.compute(workspace, feature))
            _write_text(os.path.join(repo, "a.txt"), "two-changed")
            third = candidate_digest.compute(workspace, feature)
            self.assertNotEqual(first, third)
            with patch.object(candidate_digest, "_compute_digest",
                              side_effect=AssertionError("cache should hit")):
                self.assertEqual(third, candidate_digest.compute(workspace, feature))

    def test_report_refresh_fingerprint_ignores_outputs(self):
        from board_core.review import report
        with tempfile.TemporaryDirectory() as directory:
            _write_text(os.path.join(directory, "review", "evidence", "unit-test.json"), "{}")
            first = report._refresh_input_fingerprint(directory)
            _write_text(os.path.join(directory, report.HTML_FILE_NAME), "<html>1</html>")
            self.assertEqual(first, report._refresh_input_fingerprint(directory))
            _write_text(os.path.join(directory, "review", "review.json"), "{}")
            self.assertNotEqual(first, report._refresh_input_fingerprint(directory))

    def test_narrow_report_scan_finds_reports_in_known_layouts(self):
        with tempfile.TemporaryDirectory() as directory:
            _write_text(os.path.join(directory, "module-a", "target", "surefire-reports",
                                     "TEST-A.xml"), "<testsuite/>")
            _write_text(os.path.join(directory, "module-b", "build", "test-results",
                                     "test", "TEST-B.xml"), "<testsuite/>")
            _write_text(os.path.join(directory, "junit.xml"), "<testsuite/>")
            _write_text(os.path.join(directory, "module-c", "target", "classes", "x.xml"), "<x/>")
            found = [item[0] for item in testexec._walk_report_files_with_mtime(directory)]
        self.assertIn("module-a/target/surefire-reports/TEST-A.xml", found)
        self.assertIn("module-b/build/test-results/test/TEST-B.xml", found)
        self.assertIn("junit.xml", found)
        self.assertNotIn("module-c/target/classes/x.xml", found)


if __name__ == "__main__":
    unittest.main()
