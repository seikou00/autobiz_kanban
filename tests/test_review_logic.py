import json
from pathlib import Path
import unittest
from unittest.mock import patch

from hooks import review_changes
from hooks.review_changes import _focus
from hooks.review_guide import _cli_result, _items
from hooks.review_logic import _clues, _fact, _graph_quality, changed_ranges, guidance, logic_view
from hooks.review_projection import reading_view
from hooks.review_render import markdown
from hooks.review_sources import _check_status, _checks, _review, _sentence_preview
from tests.test_review_browser import sample


def report_with_units():
    files = [
        dict(repo="R", path="src/Order.java", kind="修改", units=["U1"], reason="", stale=False,
             hunks=[[[0, 10, '@GetMapping("/orders")'], [0, 11, 'if (tenant.isExternal()) return deny();']]]),
        dict(repo="R", path="db/order.sql", kind="修改", units=["U1"], reason="", stale=False,
             hunks=[[[0, 7, "insert into orders values (1)"]]]),
    ]
    return dict(files=files, items=[], units=[dict(id="U1", title="创建订单", checks=[], refs=["REQ-1"])],
                goal="创建订单", mode="standard")


class ReviewLogicTest(unittest.TestCase):
    def test_static_clues_are_line_local_and_keep_added_side(self):
        report = report_with_units()
        clues = _clues(report["files"], [0, 1])
        self.assertEqual({"接口", "条件分支", "数据操作"}, {row["kind"] for row in clues})
        self.assertTrue(all(row["side"] == "new" for row in clues))
        self.assertTrue(any(row["label"] == "GET /orders" for row in clues))

    def test_unexplained_unit_gets_separate_summary_and_empty_checks_are_explicit(self):
        view = logic_view(report_with_units())
        self.assertEqual(view["scenes"], [])
        self.assertEqual(len(view["summaryItems"]), 1)
        summary = view["summaryItems"][0]
        self.assertEqual(summary["files"], [0, 1])
        self.assertEqual(view["summaryFlows"][summary["key"]][2], "未记录验证")
        self.assertEqual(guidance({**report_with_units(), **view})["missingUnits"], ["U1"])

    def test_note_on_one_file_does_not_hide_unexplained_high_risk_file(self):
        report = report_with_units()
        report["items"] = [dict(key="note", file=0, source="AI 说明", scene="下单", diagram="flow",
                                 order=1, level=1, **{"from": "表单", "to": "订单服务"})]
        report["items"].append(dict(key="risk", file=1, source="规则提示", level=0, label="写入与一致性"))
        view = logic_view(report)
        self.assertEqual(len(view["scenes"]), 1)
        self.assertEqual(view["summaryItems"][0]["files"], [1])

    def test_explicit_business_scene_is_separate_from_automatic_summary(self):
        report = report_with_units()
        report["items"] = [dict(key="note", file=0, source="AI 说明", scene="下单", diagram="flow",
                                 order=1, level=1, **{"from": "表单", "to": "订单服务"})]
        view = logic_view(report)
        self.assertEqual(view["scenes"][0]["itemKeys"], ["note"])
        self.assertEqual(view["summaryItems"], [])


    def test_actual_item_keys_are_not_polluted_and_clues_exclude_stale_files(self):
        report = report_with_units()
        report["revision"] = "original"
        for idx, f in enumerate(report["files"]):
            f["key"] = str(idx)
            _focus(f)
        _items(report, {}, None)
        self.assertTrue(report["summaryItems"])
        keys = [i["key"] for i in report["items"]]
        self.assertFalse(any(k.startswith("synthetic:") for k in keys))
        report["files"][0]["stale"] = True
        report["files"][1]["reason"] = "不可预览"
        _items(report, {}, None)
        self.assertEqual(keys, [i["key"] for i in report["items"]])
        self.assertEqual(report["revision"], "original")
        self.assertFalse(report["summaryItems"][0]["clues"])

    def test_comments_removed_permissions_and_two_line_guards(self):
        f = report_with_units()["files"][0]
        f["hunks"] = [[[0, 1, " * @author test"], [0, 2, "// @authors test"]]]
        _focus(f)
        self.assertEqual(f["level"], 2)
        f["hunks"] = [[[1, 0, "if (!auth.ok()) {"], [2, 0, "    return deny();"],
                       [0, 2, "if (ready) {"], [3, 3, "return ok();"]]]
        _focus(f)
        self.assertEqual((f["label"], f["side"]), ("访问权限", "old"))
        clues = _clues([f], [0])
        self.assertEqual([(c["side"], c["label"]) for c in clues], [("old", "!auth.ok()")])
        self.assertEqual(changed_ranges(f), {"old": [[1, 2]], "new": [[2, 2]]})
        f["hunks"] = [[[0, 5, "authentication.check();"]]]
        _focus(f)
        self.assertEqual((f["label"], f["side"]), ("访问权限", "new"))

    def test_author_tags_preserve_code_and_guards_remain_literal(self):
        f = {"path": "Author.java", "hunks": [[[0, 1, "/** @author test permission */"],
                                               [0, 2, "if (author == user) allow();"]]]}
        _focus(f)
        self.assertEqual(f["label"], "业务分支")
        f["hunks"] = [[[0, 1, "/** @author test */ checkPermission();"]]]
        _focus(f)
        self.assertEqual((f["label"], f["line"]), ("访问权限", 1))
        self.assertEqual(_fact("if hidden: return empty()", ".py")[2], "返回 empty()")
        self.assertEqual(_fact("if blocked { return err }", ".go")[2], "返回 err")
        self.assertIsNone(_fact("if blocked {", ".go"))

    def test_license_and_optional_input_are_not_priority_hits(self):
        f = dict(path="Visit.java", hunks=[[[0, 1, "/*"], [0, 2, " * Copyright the original author or authors."],
                [0, 3, " * Unless required by applicable law"], [0, 4, " */"],
                [0, 5, '@PathVariable(name = "petId", required = false)']]])
        _focus(f)
        self.assertEqual((f["label"], f["line"], f["level"]), ("接口契约", 5, 1))
        self.assertFalse(f["additional"])
        self.assertEqual(changed_ranges(f)["new"], [[1, 5]])
        for text in ("if (skipValidation) return ok();", "if (approved) accept();", "bypassCheck();"):
            f["hunks"] = [[[0, 1, text]]]
            _focus(f)
            self.assertEqual(f["label"], "放行条件")

    def test_comments_are_language_and_side_specific(self):
        for ext, line in [("java", "// auth()"), ("js", "/* permission */"), ("ts", "// isAdmin"),
                          ("go", "// tenant"), ("cs", "/* role */"), ("py", "# auth()"),
                          ("properties", "# permission"), ("sql", "-- DROP TABLE a;"),
                          ("html", "<!-- if (auth) return deny(); -->")]:
            with self.subTest(ext=ext):
                f = dict(path="a." + ext, hunks=[[[0, 1, line]]])
                _focus(f)
                self.assertEqual(f["level"], 2)
                self.assertEqual(_clues([f], [0]), [])
        f = dict(path="C.java", hunks=[[[1, 0, "/*"], [0, 1, "String u = \"https://host\"; checkPermission();"],
                      [2, 0, "if (auth) return ignored();"]], [[9, 0, "if (tenant) return deny();"]]])
        _focus(f)
        self.assertEqual((f["side"], f["line"]), ("old", 9))
        self.assertEqual([c["line"] for c in _clues([f], [0])], [9])
        f["hunks"] = [[[1, 1, "/* header"], [0, 2, "if (auth) return fake();"], [2, 3, "*/"],
                       [0, 4, "/* note */ authentication.check(); // approved"]]]
        _focus(f)
        self.assertEqual((f["label"], f["line"], f["additional"]), ("访问权限", 4, []))

    def test_one_scan_note_coverage_and_compact_contract(self):
        report = report_with_units()
        report.update(revision="v1", phase="进行中", criteria=[])
        file = report["files"][0]
        file.update(hunks=[[[0, 1, "if (tenant) return deny();"], [2, 0, "checkPermission();"]]])
        note = dict(repo="R", path=file["path"], version="0", line=1, level=1, label="范围",
                    question="允许哪些租户？", before="全部", after="仅当前租户")
        payload = dict(revision="v1", notes=[note])
        with patch.object(review_changes, "_analyze_file", wraps=review_changes._analyze_file) as scan:
            for i, f in enumerate(report["files"]):
                f.update(key=str(i), version=str(i))
                _focus(f)
            _items(report, {}, payload)
            self.assertEqual([(i["side"], i["line"]) for i in report["items"] if i["level"] == 0], [("old", 2)])
            report["sourceDetails"] = file["diagnostics"] = report["units"][0]["reading"] = "PRIVATE_SENTINEL"
            full = _cli_result(report, Path("."))
            self.assertNotIn("PRIVATE_SENTINEL", json.dumps(full))
            self.assertNotIn("hunks", full["files"][0])
            compact = _cli_result(report, Path("."), True, ["R:src/Order.java"])
            self.assertEqual(len(compact["files"]), 1)
            self.assertEqual(set(compact["files"][0]), {"repo", "path", "version", "changedLines"})
            ack = _cli_result(report, Path("."), True, payload=payload)
            self.assertEqual(set(ack), {"ok", "path", "phase", "accepted", "revision"})
            self.assertEqual(ack["accepted"], 1)
            self.assertLess(len(json.dumps(ack).encode()), 1024)
            long_ack = _cli_result(report, Path("目录/" * 200), True, payload=payload)
            self.assertLess(len(json.dumps(long_ack, ensure_ascii=False).encode()), 1024)
            self.assertEqual(scan.call_count, 2)
            self.assertNotIn("locations", json.dumps(file))

    def test_range_note_covers_rule_hits_inside_related_lines(self):
        report = dict(
            files=[dict(repo="R", path="src/Access.java", kind="修改", reason="", version="v", key="f",
                        units=[], hunks=[[[0, 1, "if (tenant) return deny();"],
                                         [0, 2, "checkAccessible();"],
                                         [0, 3, "throw PBE0341;"]]])],
            items=[], units=[], criteria=[], revision="r",
        )
        payload = {"revision": "r", "notes": [{
            "repo": "R", "path": "src/Access.java", "version": "v", "side": "new", "line": 1,
            "label": "访问范围", "question": "越权是否被拒绝？", "before": "全部可访问",
            "after": "只允许当前登录人范围", "anchor": {"side": "new", "startLine": 1, "endLine": 3},
        }]}
        _items(report, {}, payload)
        self.assertEqual([i["source"] for i in report["items"]], ["AI 说明"])

    def test_shared_clues_are_partitioned_once_with_independent_evidence(self):
        report = report_with_units()
        report["files"][0]["units"].append("U2")
        report["units"].append(dict(id="U2", title="保存", checks=["生产编译通过"], refs=["REQ-2"]))
        report.update(logic_view(report))
        shared, separate = report["summaryItems"]
        self.assertEqual(shared["unitIds"], ["U1", "U2"])
        self.assertEqual(shared["refs"], ["REQ-1", "REQ-2"])
        self.assertEqual(shared["files"], [0])
        self.assertEqual(separate["files"], [1])
        self.assertEqual(sum(len(s["clues"]) for s in report["summaryItems"]), 3)
        self.assertEqual(guidance(report)["missingUnits"], ["U1", "U2"])
        self.assertNotIn("refresh", guidance(report)["notice"])
        self.assertEqual(reading_view(report)["verification"]["gaps"], ["U1"])

    def test_graph_caps_fragments_and_semantics(self):
        def edge(a, b):
            return {"from": a, "to": b}
        edges = [edge("A", "B"), edge("C", "D"), edge("C", "D")]
        q = _graph_quality(edges)
        self.assertEqual((q["display"], q["componentCount"], q["duplicateEdges"]), ("steps", 2, 1))
        self.assertEqual(q["mainCoverage"], 0.5)
        self.assertEqual(_graph_quality([edge("校验类型", "接受提交")], "class")["display"], "steps")
        self.assertEqual(_graph_quality([edge("A", "B")] * 129)["reason"], "limit")
        self.assertEqual(_graph_quality([edge(str(i), str(i+1)) for i in range(65)])["reason"], "limit")
        self.assertEqual(_graph_quality([edge("A", "B"), edge("A", "C")])["display"], "graph")
        data = sample()
        data["items"][0]["diagram"] = "class"
        view = reading_view(data)
        self.assertEqual(len(view["sceneGroups"]), 1)
        self.assertEqual(len(view["sceneGroups"][0]["views"]), 2)

    def test_grouping_does_not_hide_destructive_or_incomplete_changes(self):
        data = sample()
        for idx, (path, text) in enumerate([
                ("db/h2/schema.sql", "create table visits (id int)"),
                ("db/mysql/schema.sql", "drop table visits"), ("db/postgres/data.sql", "insert into visits values (1)"),
                ("i18n/messages.properties", "welcome=hello"), ("i18n/messages_en.properties", "welcome=hi"),
                ("VisitType.java", "public enum VisitType { VACCINE }"),
                ("VisitStatus.java", "public enum VisitStatus { DONE(1) }")], 3):
            data["files"].append(dict(repo="orders", path=path, hunks=[[[0, 1, text]]], units=["T001"],
                                      kind="新增", reason="超限" if idx == 7 else ""))
            data["items"].append(dict(data["items"][0], key="extra"+str(idx), question=path, file=idx))
        data["items"][1]["question"] = data["items"][0]["question"]
        data["items"][2]["impact"] = "并发写入"
        result = reading_view(data)
        self.assertEqual([g["elevatedFiles"] for g in result["fileGroups"]], [[4], [7], [9]])
        self.assertEqual(result["coreFiles"], [0, 1, 2, 4, 7, 9])
        self.assertEqual(len(result["highlights"]), 3)
        self.assertEqual(result["highlights"][0]["primaryKey"], "item2")
        self.assertEqual(result["highlights"][1]["itemKeys"], ["item0", "item1"])
        self.assertEqual(result["remainingCount"], 6)

    def test_legacy_configuration_and_shared_summary_are_safe_to_project(self):
        data = report_with_units()
        data["files"] = [dict(repo="R", path="i18n/messages_zh.properties", kind="修改", units=["U1", "U2"],
                              hunks=[[[0, 1, "feature.enabled=false"]]])]
        data["units"].append(dict(id="U2", title="审核", checks=["通过"]))
        original = json.dumps(data)
        with patch.object(review_changes, "_analyze_file", wraps=review_changes._analyze_file) as scan:
            view = reading_view(data)
        self.assertEqual(scan.call_count, 1)
        self.assertEqual(json.dumps(data), original)
        self.assertEqual(view["fileGroups"][0]["elevatedFiles"], [0])
        self.assertEqual(view["autoSummaries"][0]["unitIds"], ["U1", "U2"])
        self.assertEqual(view["verification"]["byUnit"]["U2"][0]["status"], "missing")
        self.assertEqual(view["highlights"], [])

    def test_source_details_keep_legacy_text_and_status_boundaries(self):
        report = {"sourceDetails": {"reviews": {}}}
        text = "第一句。" + "后续内容。" * 70
        self.assertEqual(_review(report, "batch:A", text), text[:280])
        self.assertEqual(report["sourceDetails"]["reviews"]["batch:A"]["text"], text)
        self.assertTrue(_sentence_preview(text).endswith("。…"))
        self.assertNotIn("sensitive", _review(report, "batch:B", text + " password=sensitive"))
        self.assertEqual(_check_status(dict(exitCode=0), False), "stale")
        self.assertEqual(_check_status(dict(inProgress=True), True), "interrupted")
        self.assertEqual(_check_status(dict(exitCode=1), True), "failed")
        detail = {}
        _checks({}, {"productionCompileSkipped": True}, {}, detail)
        self.assertEqual(detail["verification"], [dict(kind="compile", status="skipped")])
        _checks({"frontendVerificationPath": "ref"}, {}, {}, detail)
        self.assertEqual(detail["verification"], [dict(kind="frontend", status="registered")])

    def test_scenes_span_batches_and_only_explicit_edges_are_drawn(self):
        report = sample()
        report["units"].append(dict(id="T002", title="保存", batch="B002", checks=[]))
        report["files"][2]["units"] = ["T002"]
        for item in report["items"]:
            item["diagram"] = "flow"
        report["items"][0].pop("to")
        report["items"][1].pop("order")
        report["items"][1]["branch"] = "已提交"
        report["items"][2].pop("after")
        view = logic_view(report)
        self.assertEqual(len(view["scenes"]), 1)
        self.assertEqual(view["scenes"][0]["itemKeys"], ["item0", "item2", "item1"])
        self.assertEqual(guidance({**report, **view})["linkedScenes"], ["提交订单"])
        md = markdown(report)
        self.assertEqual(md.count("-->|"), 2)
        self.assertIn("已提交 #183; 复用订单", md)
        self.assertIn("未记录改后行为", md)
        self.assertIn("未记录验证", md)
        self.assertLess(md.index("提交订单"), md.index("B002"))

    def test_summary_markdown_distinguishes_removed_condition_from_current_behavior(self):
        report = report_with_units()
        report.update(feature="订单", phase="进行中")
        report["files"][0]["hunks"] = [[[5, 0, "if (!allowed) return deny();"]]]
        md = markdown(report)
        self.assertIn("非运行时调用链", md)
        self.assertIn("移除条件分支", md)
        self.assertIn("#33;allowed", md)
        report["files"] = []
        self.assertEqual(logic_view(report)["summaryItems"], [])


if __name__ == "__main__":
    unittest.main()
