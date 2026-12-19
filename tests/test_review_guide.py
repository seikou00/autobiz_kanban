"""End-to-end review projections using the existing two delivery fixtures."""
import json
import os
import unittest
from unittest.mock import patch

from hooks import review_guide as guide, rollback_stage, review_events
from hooks.review_render import markdown
from hooks.review_changes import collect, MAX_ROWS, MAX_TOTAL
from hooks.runtime_artifact_guard import protected_path
from tests import test_lite_workflow as lite, test_batch_fix_integration as standard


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
        result = rollback_stage.execute_stage_rollback(rollback_stage.prepare_stage_rollback(
            workspace=app.project, feature="alpha", stage="lite.code"))
        self.assertTrue(result.ok, result.errors)
        self.assertIn("已回退", md(app.base))
        self.assertNotIn("isAdmin", page(app.base))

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
