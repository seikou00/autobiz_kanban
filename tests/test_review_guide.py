"""End-to-end review projections using the existing two delivery fixtures."""
import json
import os
import unittest
from unittest.mock import patch

import inspect_state
from hooks import code_execution_guard, review_guide as guide, rollback_stage, review_events
from hooks.stage_gate import validate_stage
from hooks.review_render import markdown
from hooks.review_changes import collect, MAX_ROWS, MAX_TOTAL
from hooks.review_anchors import effective_behavior
from hooks.runtime_artifact_guard import protected_path
from tests import test_lite_workflow as lite, test_batch_fix_integration as standard


class ReviewGroupTest(unittest.TestCase):
    def _report(self):
        files = [
            dict(repo="R01", path="a.py", kind="修改", reason="", version="a", units=["T1"],
                 oldPath="", hunks=[[[1, 1, "old"]]]),
            dict(repo="R01", path="b.py", kind="修改", reason="", version="b", units=["T2"],
                 oldPath="", hunks=[[[1, 1, "old"]]]),
            dict(repo="R01", path="c.py", kind="修改", reason="", version="c", units=["T3"],
                 oldPath="", hunks=[[[1, 1, "old"]]]),
        ]
        items = [
            dict(key="a", number=1, file=0, label="权限分支", question="跨租户会走哪条分支？", level=0,
                 source="规则提示", scene="提交订单", diagram="flow", order=1, line=1, side="new"),
            dict(key="b", number=2, file=1, label="权限分支", question="跨租户会走哪条分支？", level=0,
                 source="规则提示", scene="提交订单", diagram="flow", order=2, line=1, side="new"),
            dict(key="c", number=3, file=2, label="权限分支", question="跨租户会走哪条分支？", level=0,
                 source="AI 说明", scene="提交订单", diagram="flow", order=3, line=1, side="new",
                 before="旧", after="新", ref="REQ-1"),
        ]
        return dict(files=files, items=items)

    def test_groups_are_additive_and_require_all_high_risk_items_covered(self):
        report = self._report()
        groups = guide._groups(report)
        self.assertEqual(len(groups), 2)
        shared = next(group for group in groups if len(group["itemKeys"]) == 2)
        self.assertTrue(shared["unexplainedHighRisk"])
        self.assertFalse(shared["covered"])
        self.assertEqual({"a", "b"}, set(shared["itemKeys"]))
        self.assertEqual({"a", "b", "c"}, {item["key"] for item in report["items"]})

    def test_different_explicit_relationships_do_not_merge(self):
        report = self._report()
        report["items"][0].update({"from": "表单", "to": "接口", "relation": "提交"})
        report["items"][1].update({"from": "管理员", "to": "接口", "relation": "提交"})
        groups = guide._groups(report)
        self.assertEqual(len(groups), 3)

    def test_markdown_keeps_unexplained_group_expanded(self):
        report = self._report()
        report.update(feature="alpha", phase="进行中", mode="standard", groups=guide._groups(report),
                      warnings=[], criteria=[], units=[], goal="")
        rendered = markdown(report)
        self.assertIn("静态快照", rendered)
        self.assertIn("(#review-1)", rendered)
        first = rendered.index('<a id="review-1">')
        self.assertLess(first, rendered.index("<details>"))
        self.assertLess(first, rendered.index('<a id="review-2">'))

    def test_markdown_falls_back_for_legacy_report_and_escapes_scene(self):
        report = self._report()
        report["items"][0]["scene"] = "List<T>"
        report.update(feature="alpha", phase="进行中", mode="standard", warnings=[], criteria=[], units=[], goal="")
        rendered = markdown(report)
        self.assertIn("List&lt;T&gt;", rendered)

    def test_added_note_uses_one_sided_behavior_and_range_coverage(self):
        file = dict(repo="R", path="Search.java", kind="新增", reason="", version="v", units=[], key="file",
                    hunks=[[[0, 91, "public List<X> searchSqzt() {"],
                            [0, 92, "  checkAccessible();"],
                            [0, 93, "}"]]])
        report = dict(files=[file], items=[], units=[], criteria=[], revision="r")
        payload = {"revision": "r", "notes": [{
            "repo": "R", "path": "Search.java", "version": "v", "side": "new", "line": 91,
            "label": "访问范围", "question": "越权是否被拒绝？", "after": "新增范围校验",
            "anchor": {"side": "new", "startLine": 91, "endLine": 92, "symbol": "searchSqzt",
                       "match": "checkAccessible"},
        }]}
        cache = {}
        guide._items(report, cache, payload)
        item = report["items"][0]
        self.assertEqual(effective_behavior(item, file), "added")
        self.assertEqual((item["anchor"]["startLine"], item["anchor"]["endLine"]), (91, 92))
        self.assertEqual(item.get("before", ""), "")

    def test_legacy_note_key_ignores_inferred_behavior_and_anchor(self):
        file = dict(repo="R", path="Search.java", kind="新增", reason="", version="v", units=[], key="file",
                    hunks=[[[0, 91, "public List<X> searchSqzt() {"], [0, 92, "}"]]])
        legacy = dict(repo="R", path="Search.java", version="v", side="new", line=91,
                      label="访问范围", question="越权？", before="原有缺口", after="新增范围校验",
                      diagram="flow", order=0, level=0)
        report = dict(files=[file], items=[], units=[], criteria=[], revision="r")
        cache = {"notes": {"file": [legacy]}}
        guide._items(report, cache, None)
        key = report["items"][0]["key"]
        report["items"] = []
        guide._items(report, cache, None)
        self.assertEqual(key, report["items"][0]["key"])
        self.assertNotIn("behaviorType", report["items"][0])
        self.assertNotIn("anchor", report["items"][0])

    def test_behavior_validation_and_related_anchor_pruning(self):
        file = dict(repo="R", path="Access.java", kind="修改", reason="", version="v", units=[], key="file",
                    hunks=[[[0, 10, "if (tenant) return deny();"], [0, 11, "checkAccessible();"],
                            [0, 12, "return rows();"]]])
        report = dict(files=[file], items=[], units=[], criteria=[], revision="r")
        missing_before = {"revision": "r", "notes": [{
            "repo": "R", "path": "Access.java", "version": "v", "side": "new", "line": 10,
            "behaviorType": "changed", "label": "范围", "question": "越权？", "after": "拒绝",
        }]}
        with self.assertRaises(ValueError):
            guide._items(report, {}, missing_before)
        removed = {"revision": "r", "notes": [{
            "repo": "R", "path": "Access.java", "version": "v", "side": "new", "line": 10,
            "behaviorType": "removed", "label": "范围", "question": "越权？", "before": "允许",
        }]}
        cache = {}
        guide._items(report, cache, removed)
        self.assertEqual(effective_behavior(report["items"][0], file), "removed")
        report["items"] = []
        payload = {"revision": "r", "notes": [{
            "repo": "R", "path": "Access.java", "version": "v", "side": "new", "line": 10,
            "behaviorType": "changed", "label": "范围", "question": "越权？", "before": "允许", "after": "拒绝",
            "anchor": {"side": "new", "startLine": 10, "endLine": 11},
            "relatedAnchors": [{"side": "new", "startLine": 99, "endLine": 100},
                               {"side": "new", "startLine": 11, "endLine": 12}],
        }]}
        guide._items(report, {}, payload)
        self.assertEqual(len(report["items"][0]["relatedAnchors"]), 1)
        self.assertEqual(report["items"][0]["relatedAnchors"][0]["startLine"], 11)

    def test_added_markdown_uses_one_sided_labels(self):
        report = dict(feature="new", phase="进行中", mode="standard", revision="r", scope="",
                      files=[dict(repo="R", path="New.java", kind="新增", reason="", version="v", key="f", units=[],
                                  hunks=[[[0, 10, "public void added() {"], [0, 11, "}"]]])],
                      items=[dict(number=1, file=0, key="i", label="新行为", source="AI 说明", level=0,
                                  question="新增行为是否满足约束？", behaviorType="added", after="新增实现",
                                  line=10, side="new", diagram="flow", scene="新增", order=0)],
                      units=[], warnings=[], criteria=[], goal="")
        rendered = markdown(report)
        self.assertIn("新增行为", rendered)
        self.assertNotIn("改前", rendered)
        self.assertNotIn("改后", rendered)

    def test_markdown_context_snippet_uses_dynamic_fence(self):
        report = dict(feature="fence", phase="进行中", mode="standard", revision="r", scope="",
                      files=[dict(repo="R", path="New.java", kind="修改", reason="", version="v", key="f", units=[],
                                  hunks=[[[0, 10, "``` inside"], [0, 11, "return value;"]]])],
                      items=[dict(number=1, file=0, key="i", label="行为", source="AI 说明", level=0,
                                  question="代码块是否安全？", before="旧", after="新", trigger="触发",
                                  line=10, side="new", diagram="flow", scene="场景", order=0,
                                  anchor={"side": "new", "startLine": 10, "endLine": 10})],
                      units=[], warnings=[], criteria=[], goal="")
        rendered = markdown(report)
        self.assertIn("````text", rendered)


def page(base):
    return (base / "review-guide/index.html").read_text(encoding="utf-8")


def md(base):
    return (base / "review-guide/INDEX.md").read_text(encoding="utf-8")


def note(report, filename, **overrides):
    row = next(f for f in report["files"] if f["path"] == filename)
    item = dict(repo=row["repo"], path=filename, version=row["version"], line=1, label="重复提交",
                before="直接写入", after="按请求编号去重", question="重试会写两次吗？", diagram="sequence",
                scene="提交订单", **{"from": "表单", "to": "订单服务"})
    return {"revision": report["revision"], "notes": [{**item, **overrides}]}


class StandardTest(unittest.TestCase):
    def setUp(self):
        self.app = standard.BatchFixIntegrationTest()
        self.addCleanup(self.app.doCleanups)
        self.app.setUp()

    def test_full_delivery_and_fix(self):
        app = self.app
        app.deliver(more=True)
        self.assertIn("a.py", md(app.base))
        self.assertIn("Reviewed", md(app.base))
        self.assertIn("跳过编译", md(app.base))
        report = guide.refresh(app.workspace, "alpha")
        self.assertEqual(len(report["files"]), 2)
        with patch.dict(os.environ, {"SESSION_ID": "superseded"}), self.assertRaises(ValueError):
            guide.refresh(app.workspace, "alpha", note(report, "a.py"))
        with patch.dict(os.environ, {"SESSION_ID": "delivery"}):
            guide.refresh(app.workspace, "alpha", note(report, "a.py"))
        self.assertIn("sequenceDiagram", md(app.base))
        original = page(app.base)
        fix = app.begin_fix()
        app.implement_fix(fix)
        self.assertEqual(original, page(app.base))
        app.publish(fix)
        self.assertNotIn("重试会写两次吗", page(app.base))
        self.assertIn(fix, page(app.base))
        self.assertIn("value = 2", page(app.base))

    def test_stale_source_and_idempotence(self):
        app = self.app
        app.deliver()
        report = guide.refresh(app.workspace, "alpha")
        first = page(app.base)
        self.assertEqual(report["phase"], "已交付")
        guide.refresh(app.workspace, "alpha")
        self.assertEqual(page(app.base), first)
        (app.repo / "a.py").write_text("value = 99\n")
        report = guide.refresh(app.workspace, "alpha")
        self.assertIn("过期", md(app.base))
        self.assertNotIn("value = 99", page(app.base))
        self.assertFalse(any(f["hunks"] for f in report["files"] if f["path"] == "a.py"))

    def test_optional_failure_does_not_block_delivery(self):
        app = self.app
        with patch.object(guide, "refresh", side_effect=OSError("unavailable")):
            app.deliver()
        self.assertFalse((app.base / "review-guide").exists())
        with patch.dict(os.environ, {"AUTOBIZ_REVIEW_GUIDE": "0"}):
            review_events.update_guide(app.workspace, "alpha")
        self.assertFalse((app.base / "review-guide").exists())
        self.assertEqual(guide.refresh(app.workspace, "alpha")["phase"], "已交付")

    def test_board_payload_exposes_review_report_on_projected_code_batch(self):
        app = self.app
        app.deliver(more=True)
        (app.base / "review-guide/index.html").write_text("<html>report</html>", encoding="utf-8")
        payload = inspect_state.build_run_payload(app.workspace, "alpha", inspect_state._load_board_config())
        node = next(item for item in payload["run"]["nodes"] if item["id"].startswith("dev.code."))
        self.assertRegex(node["id"], r"^dev\.code\.B\d+$")
        artifact = next(item for item in node["artifacts"] if item["id"] == "code_review_report")
        self.assertEqual(artifact["artifactLabel"], "代码检视报告")
        self.assertEqual(artifact["path"], ".autobizdevops/features/alpha/review-guide/index.html")
        self.assertEqual(artifact["artifactStatus"], "generated")
        shell_node = next(item for item in payload["workflow"]["nodes"] if item["id"] == node["id"])
        definition = next(item for item in shell_node["artifactDefinitions"] if item["id"] == "code_review_report")
        self.assertEqual(definition, {"id": "code_review_report", "artifactType": "file", "required": False})



class LiteTest(unittest.TestCase):
    def setUp(self):
        self.app = lite.LiteWorkflowTest()
        self.addCleanup(self.app.doCleanups)
        self.app.setUp()

    def test_components_receipts_and_rollback(self):
        app = self.app
        root = app.monorepo()
        a, b = lite.COMPONENT_A, lite.COMPONENT_B
        app.create(selection=app.select(root / a, root / b, app.repos[1]))
        app.approve("--repo", "R01:"+a, "--verify-only", "R01:"+b, "--repo", "R02")
        self.assertIn("仅验证", md(app.base))
        self.assertFalse((app.base / "plan.json").exists())
        (root / a / "a.py").write_text("if user.isAdmin: allow()\n")
        app.verify("R01", "--subdir", a)
        app.verify("R01", "--subdir", b)
        app.verify("R02")
        self.assertIn("跨租户", md(app.base))
        (root / a / "state.txt").write_text("not ok")
        result = app.verify("R01", "--subdir", a, check=False)
        self.assertFalse(result["ok"])
        self.assertIn("失败", md(app.base))
        self.assertIn("已过期", md(app.base))
        data = guide.refresh(app.project, "alpha")
        self.assertIn("通过", data["units"][-1]["checks"][0])
        (root / a / "state.txt").write_text("ok again")
        app.verify("R01", "--subdir", a)
        app.verify("R01", "--subdir", b)
        app.delivery("summarize", "--review", "人工检查边界")
        self.assertIn("已生成摘要", md(app.base))
        summary = (app.base / "DELIVERY_SUMMARY.md").read_bytes()
        app.advance("lite_code_done")
        self.assertIn("已交付", md(app.base))
        self.assertEqual(summary, (app.base / "DELIVERY_SUMMARY.md").read_bytes())
        with patch.dict(os.environ, {"AUTOBIZ_REVIEW_GUIDE": "0"}):
            self.assertTrue(validate_stage(workspace=app.project, feature="alpha", stage="lite.code").ok)
        old_html = page(app.base)
        result = rollback_stage.execute_stage_rollback(rollback_stage.prepare_stage_rollback(
            workspace=app.project, feature="alpha", stage="lite.code"))
        self.assertTrue(result.ok, result.errors)
        archived_html = (app.project / ".autobizdevops/rollback/history" / result.plan.rollback_id
                         / "artifacts/review-guide/index.html")
        self.assertEqual(archived_html.read_text(encoding="utf-8"), old_html)
        self.assertIn("已回退", md(app.base))
        self.assertNotIn("isAdmin", page(app.base))
        with patch.dict(os.environ, {"AUTOBIZ_REVIEW_GUIDE": "0"}):
            second = rollback_stage.execute_stage_rollback(rollback_stage.prepare_stage_rollback(
                workspace=app.project, feature="alpha", stage="lite.plan", state_mode="target_in_progress"))
        self.assertTrue(second.ok, second.errors)

    def test_lite_board_payload_exposes_review_report(self):
        app = self.app
        app.start_code()
        report_path = app.base / "review-guide/index.html"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text("<html>report</html>", encoding="utf-8")
        payload = inspect_state.build_run_payload(app.project, "alpha", inspect_state._load_board_config())
        node = next(item for item in payload["run"]["nodes"] if item["id"] == "lite.code")
        artifact = next(item for item in node["artifacts"] if item["id"] == "code_review_report")
        self.assertEqual(artifact["artifactLabel"], "代码检视报告")
        self.assertEqual(artifact["path"], ".autobizdevops/features/alpha/review-guide/index.html")
        self.assertEqual(artifact["artifactStatus"], "generated")

    def test_lite_scan_and_note_locators(self):
        self.app.start_code()
        repo = self.app.repos[0]
        with patch.dict(os.environ, self.app.env):
            def run(cmd):
                return code_execution_guard.guard({"tool_name": "execute", "tool_input": {"cwd": str(repo), "cmd": cmd}})
            for cmd in ["find / -name '*.jar'", "rg --files", "grep -R permission"]:
                self.assertIn("ROOT_RECURSIVE_SCAN_FORBIDDEN", run(cmd) or "")
            for cmd in ["git diff | rg permission", "find src -name '*.jar'", "ls -la", "rg keyword src"]:
                self.assertIsNone(run(cmd))
        with patch.dict(self.app.env, {"PYTHONPATH": ""}):
            cli = self.app.cli("hooks/code_execution_guard.py", check=False, payload={
                "tool_name": "execute", "tool_input": {"cwd": str(repo), "cmd": "find / -name '*.jar'"}})
        self.assertEqual(cli.returncode, 2, cli.stderr)
        self.assertIn("ROOT_RECURSIVE_SCAN_FORBIDDEN", cli.stdout)
        (repo / "a.py").write_text("def get_order():\n    return fetch()\n")
        result = json.loads(self.app.cli("hooks/review_guide.py", "refresh").stdout)
        self.assertEqual(result["files"][0]["changedLines"]["new"], [[1, 2]])
        self.assertNotIn("hunks", result["files"][0])
        self.assertIn("notice", result["logic"])
        report = guide.refresh(self.app.project, "alpha")
        result = json.loads(self.app.cli("hooks/review_guide.py", "refresh", "--notes",
                                         payload=note(report, "a.py")).stdout)
        self.assertEqual(result["logic"]["linkedScenes"], ["提交订单"])
        self.assertNotIn("notice", result["logic"])

    def test_draft_validation_and_offline_outputs(self):
        app = self.app
        app.start_code()
        root = app.repos[0]
        (root / "a.py").write_text("return '</script><img src=x>'\n")
        (root / "config.py").write_text("api_key = 'never-display-this'\n")
        (root / ".env").write_text("private-content")
        app.git(root, "status")
        (root / "state.txt").rename(root / "new.txt")
        (root / "unrelated.txt").unlink()
        (root / "file.dat").write_bytes(b"binary\0")
        report = guide.refresh(app.project, "alpha")
        self.assertTrue({"新增", "重命名", "删除"} <= {f["kind"] for f in report["files"]},
                        [(f["path"], f["kind"], f["reason"]) for f in report["files"]])
        for bad in ("</script><img", "private-content", "never-display-this"):
            self.assertNotIn(bad, page(app.base))
        for options in [{"path": "../a.py"}, {"line": 99}, {"side": "old"}, {"version": "unknown"}]:
            with self.assertRaises(ValueError):
                guide.refresh(app.project, "alpha", note(report, "a.py", **options))
        request = note(report, "a.py")
        result = app.cli("hooks/review_guide.py", "refresh", "--notes", payload=request)
        self.assertTrue(json.loads(result.stdout)["ok"])
        self.assertIn("重试会写两次吗", md(app.base))
        for diagram, syntax in (("class", "classDiagram"), ("flow", "flowchart"),
                                ("er", "erDiagram"), ("state", "stateDiagram-v2")):
            payload = note(report, "a.py", diagram=diagram, cardinality="||--o{")
            rendered = guide.refresh(app.project, "alpha", payload)
            self.assertIn(syntax, markdown(rendered))
        app.cli("hooks/review_guide.py", "rebuild")
        self.assertIn("重试会写两次吗", md(app.base))
        self.assertTrue(protected_path(str(app.base / "review-guide/index.html")))
        (root / "a.py").write_text("return 2\n")
        guide.refresh(app.project, "alpha")
        self.assertNotIn("重试会写两次吗", md(app.base))
        with patch.object(guide, "html_page", side_effect=ValueError("render")):
            guide.refresh(app.project, "alpha")
        self.assertIn("<pre>", page(app.base))
        rows = collect(root, "R01", None, {"../outside": []}, [MAX_ROWS, MAX_TOTAL])
        self.assertEqual(rows[0]["reason"], "路径不可安全读取")
