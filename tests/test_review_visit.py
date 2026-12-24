"""Visit-shaped local regression. The optional snapshot reader never executes page scripts."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import unittest

from hooks.review_changes import _focus, analysis_for, digest
from hooks.review_guide import _items
from hooks.review_projection import _has_impact
from hooks.review_render import html_page, markdown
from hooks.review_sources import _review

SCENE = "新建就诊预约"
LICENSE = ["/*", " * Copyright 2012-2026 the original author or authors.",
           " * Licensed under the Apache License, Version 2.0",
           " * Unless required by applicable law or agreed to in writing, software", " */"]
DIALECTS = ("h2", "mysql", "postgres")
LANGUAGES = ("de", "en", "es", "fr", "it", "ja", "ko", "pt_BR", "ru", "zh_CN")


def visit_inputs(positive=True):
    """23 files, 21 all-priority notes and one obsolete controller-version binding."""
    paths = ["VisitController.java", "VisitValidationService.java", "Visit.java", "VisitType.java", "VisitStatus.java",
             "createOrUpdateVisitForm.html", "ownerDetails.html"]
    paths += [f"db/{db}/{part}.sql" for db in DIALECTS for part in ("schema", "data")]
    paths += [f"i18n/messages_{language}.properties" for language in LANGUAGES]
    details = dict(units={}, reviews={})
    report = dict(feature="Visit 就诊预约", phase="已交付", mode="standard", files=[], items=[], units=[],
                  scope="visit", revision="visit-v1", warnings=[], criteria=["预约需符合就诊规则"], sourceDetails=details)
    review = _review(report, "batch:B001", "已复核就诊登记和错误回显。" + "预约的边界条件仍需业务确认。" * 24 + "保留末尾说明。")
    refs = {k: [f"{prefix}-{n:02d}" for n in range(12)] for k, prefix in
            (("specRefs", "REQ"), ("designRefs", "DES"), ("decisionIds", "ADR"))}
    for uid, title, status, text in [("T001", "就诊信息", "passed", "生产编译通过 · E1"),
                                    ("T002", "就诊展示", "registered", "前端回检已登记"),
                                    ("T003", "接收预约", "passed", "生产编译通过 · E3"),
                                    ("T004", "处理校验", "missing", "无匹配的验证证据")]:
        report["units"].append(dict(id=uid, title=title, repo="R01", batch="B001", status="已交付", checks=[text],
                                    review=review, tests=["校验无效输入"], refs=sum(refs.values(), [])))
        details["units"][uid] = dict(reviewKey="batch:B001", refs=refs,
                                    verification=[dict(kind="frontend" if uid == "T002" else "compile", status=status)])
    cache = {"notes": {digest("previous-controller"): [dict(label="过期说明", side="new", line=8)]}}
    for idx, path in enumerate(paths):
        if idx == 0:
            lines = LICENSE + ['@PathVariable(name="petId", required = false)', '@GetMapping("/visits")',
                               "public String createVisit() {"] + [f"if (invalid{n}) return form{n}();" for n in range(10)]
            if positive:
                lines.append("authentication.check();")
        elif idx <= 4:
            lines = LICENSE + [["if (type == null) return invalid();", "private String type;",
                                "public enum VisitType { FIRST, RETURN }", "public enum VisitStatus { NEW, DONE }"][idx-1]]
        elif idx <= 6:
            lines = ['<input name="visitType">' if idx == 5 else '<span th:text="visit.type"></span>']
        elif idx <= 12:
            lines = ["visit_type VARCHAR(20) NOT NULL DEFAULT 'ROUTINE'," if idx % 2 else
                     "INSERT INTO visits VALUES (default, 7, '2013-01-05', 'VACCINATION', 'RABIES');"]
            if positive and idx in (7, 8):
                lines.append("DROP TABLE obsolete_visits;" if idx == 7 else "DELETE FROM visits;")
        else:
            lines = ["visit.type=Visit type " + str(idx)]
        rows = [[0, n, line] for n, line in enumerate(lines, 1)]
        f = dict(repo="R01", path=path, units=["T003", "T004"] if not idx else ["T001" if idx <= 4 else "T002"],
                 kind="修改", reason="", version=digest(lines), key=digest([path, lines]), hunks=[rows])
        report["files"].append(f)
        if not 1 <= idx <= 21:
            continue
        label = {1: "类型校验", 2: "就诊记录", 5: "预约表单", 6: "历史展示"}.get(idx, "配套修改" + str(idx))
        edge = (idx-1) % 10
        note = dict(line=6 if idx <= 4 else 1, side="new", level=0, scene=SCENE, order=idx, label=label,
                    question=label + "是否符合就诊规则？", before="未区分就诊类型", after="展示或处理就诊类型",
                    diagram="flow", relation=label, **{"from": f"入口{edge}", "to": f"结果{edge}"})
        if idx in (1, 2, 5, 6):
            note.update(impact="影响就诊记录和提交结果", branch="提交预约", trigger="创建预约", ref="REQ-01")
        elif idx in (3, 4):
            note.update(impact="枚举本身不参与持久化", after="仅供输入校验，不做 JPA 映射")
        if idx == 21:
            note.update(diagram="class", **{"from": "校验就诊类型", "to": "接受或拒绝提交"})
        cache["notes"][f["key"]] = [note]
    return report, cache


def build(inputs):
    report, cache = inputs
    for f in report["files"]:
        _focus(f)
    _items(report, cache, None)
    return report


def visible_lines(md):
    depth = 0
    visible = []
    for line in md.splitlines():
        if not depth or (depth == 1 and line.startswith("<summary>")):
            if not line.startswith("<details>"):
                visible.append(line)
        depth += line.count("<details>") - line.count("</details>")
        if depth < 0:
            raise ValueError("unbalanced details")
    if depth:
        raise ValueError("unclosed details")
    return visible


def embedded(page):
    match = re.search(r"\bconst\s+report\s*=\s*", page)
    if not match:
        raise ValueError("未找到嵌入的检视 JSON")
    data, _ = json.JSONDecoder().raw_decode(page, match.end())
    return data


def metrics(report, md, page):
    license_hits = optional_hits = 0
    for item in report["items"]:
        if item.get("source") == "AI 说明" or item.get("level") != 0:
            continue
        f = report["files"][item["file"]]
        side = 0 if item.get("side") == "old" else 1
        text = next((row[2] for h in f["hunks"] for row in h if row[side] == item["line"]), "")
        license_hits += int("original author" in text or "Unless required by" in text)
        optional_hits += int(bool(re.search(r"required\s*=\s*false", text)))
    reading = report.get("reading", {})
    scenes = [s["title"] for s in reading.get("sceneGroups", report.get("scenes", []))]
    auto = report.get("summaryItems", [])
    clues = [(c["file"], c["side"], c["line"], c["kind"], c["label"], c.get("result", ""))
             for s in auto for c in s["clues"]]
    summaries = [tuple(sorted(s["files"])) for s in auto]
    groups = Counter(g["kind"] for g in reading.get("fileGroups", []))
    by_key = {i["key"]: i for i in report["items"]}
    highlights = [Path(report["files"][by_key[h["primaryKey"]]["file"]]["path"]).name
                  for h in reading.get("highlights", [])]
    return dict(licenseHits=license_hits, optionalHits=optional_hits, duplicateScenes=len(scenes)-len(set(scenes)),
                duplicateSummaries=len(summaries)-len(set(summaries)), repeatedClues=len(clues)-len(set(clues)),
                sqlGroups=groups["sql"], i18nGroups=groups["i18n"], visibleLines=len(visible_lines(md)),
                htmlBytes=len(page.encode("utf-8")), highlights=highlights)


class VisitTest(unittest.TestCase):
    def setUp(self):
        self.report = build(visit_inputs())
        self.reading = self.report["reading"]

    def test_signals_and_decisions(self):
        self.assertEqual(len(self.report["files"]), 23)
        notes = [i for i in self.report["items"] if i["source"] == "AI 说明"]
        self.assertEqual([i["level"] for i in notes], [0]*21)
        clean = build(visit_inputs(False))
        self.assertFalse(any(i["level"] == 0 and i["source"] != "AI 说明" for i in clean["items"]))
        self.assertEqual(clean["files"][0]["level"], 1)
        high = [i for i in self.report["items"] if i["source"] != "AI 说明" and i["level"] == 0]
        self.assertEqual([(i["file"], i["line"]) for i in high], [(0, 19), (7, 2), (8, 2)])
        index = {i["key"]: i for i in notes}
        self.assertEqual([index[h["primaryKey"]]["file"] for h in self.reading["highlights"]], [1, 2, 5])
        self.assertEqual(self.reading["remainingCount"], 18)
        self.assertNotIn("过期说明", markdown(self.report))

    def test_graph_and_file_groups(self):
        scene, = self.reading["sceneGroups"]
        self.assertEqual(scene["title"], SCENE)
        flow, action = scene["views"]
        self.assertEqual((flow["nodeCount"], flow["componentCount"], flow["display"]), (20, 10, "steps"))
        self.assertTrue(action["suspiciousClass"])
        groups = {g["kind"]: g for g in self.reading["fileGroups"]}
        self.assertEqual({k: len(g["files"]) for k, g in groups.items()}, {"enum": 2, "i18n": 10, "sql": 6})
        self.assertEqual(groups["sql"]["elevatedFiles"], [7, 8])
        self.assertEqual(groups["enum"]["elevatedFiles"], [])
        self.assertEqual(set(groups["sql"]["parts"]), {"schema.sql", "data.sql"})
        self.assertTrue(all(6 not in g["files"] for g in groups.values()))
        self.assertIn(6, self.reading["coreFiles"])

    def test_routine_dialect_and_enum_notes_cannot_displace_business_decisions(self):
        report, cache = visit_inputs(False)
        for idx in (3, 4, 7, 8, 9, 10, 11, 12):
            note, = cache["notes"][report["files"][idx]["key"]]
            note.update(order=0, branch="初始化", impact=note.get("impact") or "旧记录保留默认类型")
        built = build((report, cache))
        self.assertEqual(built["reading"]["coreFiles"], [0, 1, 2, 5, 6])
        top = {h["primaryKey"] for h in built["reading"]["highlights"]}
        self.assertEqual({i["file"] for i in built["items"] if i["key"] in top}, {1, 2, 5})
        self.assertNotIn("优先核对", markdown(built))

    def test_sql_exceptions_are_local_to_value_slots_and_added_columns(self):
        def contract(text, old=False, path="schema.sql"):
            row = [1, 0, text] if old else [0, 1, text]
            return analysis_for(dict(path=path, hunks=[[row]])).contract

        default = "visit_type VARCHAR(20) NOT NULL DEFAULT 'ROUTINE',"
        for code in (default, "vaccine_code VARCHAR(20) NULL", "ALTER TABLE visits ADD COLUMN " + default[:-1],
                     "INSERT INTO visits VALUES (DEFAULT, 7);", "VALUES (1, default, 'RABIES');"):
            with self.subTest(routine=code):
                self.assertFalse(contract(code))
        self.assertFalse(contract("INSERT INTO visits VALUES (default, 7);", old=True))
        self.assertTrue(contract(default, old=True))
        for code in ("DROP TABLE visits", "TRUNCATE visits", "DELETE FROM visits", "UPDATE visits SET x=1",
                     "ALTER TABLE visits DROP COLUMN t", "ALTER TABLE visits MODIFY t TEXT",
                     "ALTER TABLE visits RENAME TO old_visits", "ALTER TABLE visits ALTER COLUMN t SET DEFAULT 1",
                     "CONSTRAINT valid_visit CHECK (id>0)", "id INT REFERENCES pets", "t TEXT UNIQUE",
                     "ON DELETE CASCADE", "GRANT SELECT ON visits TO guest", "REVOKE SELECT ON visits FROM guest",
                     "type TEXT NOT NULL", "type TEXT NOT NULL DEFAULT NULL", "permission TEXT DEFAULT 'read'",
                     "INSERT INTO visits VALUES (DEFAULT, 7); UPDATE visits SET x=1"):
            with self.subTest(risk=code):
                self.assertTrue(contract(code))
        for code in ("@Enumerated", "@Column", "@JsonProperty", "@PathVariable", "ORDINAL", "endpoint", "default"):
            with self.subTest(java=code):
                self.assertTrue(contract(code, path="Visit.java"))

    def test_negations_do_not_cancel_other_impact_or_code_evidence(self):
        for text in ("枚举本身不参与持久化", "不做 JPA 映射", "无需序列化", "不涉及权限", "非持久化",
                     "不改变兼容性", "不涉及约束，不影响接口契约"):
            self.assertFalse(_has_impact(text), text)
        for text in ("影响持久化", "破坏兼容", "不兼容", "变更权限", "@Enumerated", "ORDINAL",
                     "不参与持久化，但变更权限", "不涉及序列化，改用 JPA 映射"):
            self.assertTrue(_has_impact(text), text)
        report, cache = visit_inputs(False)
        report["files"][3]["hunks"][0].append([0, 7, "@Enumerated(EnumType.ORDINAL)"])
        report["files"][4]["reason"] = "预览不完整"
        groups = build((report, cache))["reading"]["fileGroups"]
        self.assertEqual(next(g["elevatedFiles"] for g in groups if g["kind"] == "enum"), [3, 4])

    def test_dense_scene_preserves_late_highlights_risks_and_every_anchor(self):
        report, cache = visit_inputs()
        notes = cache["notes"][report["files"][1]["key"]]
        # Early level-zero boilerplate must not push later decisions into a fold.
        for n in range(13):
            notes.append(dict(notes[0], order=0, branch="", impact="", question=f"普通检查 {n} 是否齐全？"))
        secondary, = cache["notes"][report["files"][5]["key"]]
        secondary.update(diagram="class", **{"from": "校验类型", "to": "返回结果"})
        built = build((report, cache))
        md = markdown(built)
        visible = "\n".join(visible_lines(md))
        self.assertLessEqual(len(visible_lines(md)), 160)
        self.assertNotIn("普通检查 0", visible)
        self.assertIn("普通检查 0", md)
        top = {h["primaryKey"] for h in built["reading"]["highlights"]}
        self.assertEqual({i["file"] for i in built["items"] if i["key"] in top}, {1, 2, 5})
        for i in built["items"]:
            anchor = f'<a id="review-{i["number"]}"></a>'
            self.assertEqual(md.count(anchor), 1)
            if i["key"] in top or (i["source"] == "AI 说明" and i["file"] in (7, 8)):
                self.assertIn(anchor, visible)
        self.assertIn("VisitController.java · 新 L19", visible)
        self.assertNotIn("- **优先核对**", visible.split("## 配套改动")[1])

    def test_shared_clues_review_and_payload(self):
        shared, = (s for s in self.report["summaryItems"] if 0 in s["files"])
        self.assertEqual(shared["unitIds"], ["T003", "T004"])
        self.assertEqual(len(shared["clues"]), 12)
        self.assertEqual(self.reading["verification"]["gaps"], ["T004"])
        md = markdown(self.report)
        self.assertEqual(md.count("T003、T004"), 1)
        self.assertEqual(md.count("保留末尾说明。"), 1)
        for label in ("需求依据", "设计依据", "决策依据"):
            self.assertIn(label, md)
        payload = embedded(html_page(self.report))
        review, = payload["sourceDetails"]["reviews"].values()
        self.assertGreater(len(review["text"]), 280)
        self.assertTrue(review["preview"].endswith("。…"))
        self.assertFalse(any("review" in u or "refs" in u for u in payload["units"]))
        self.assertNotIn("groups", payload)
        self.assertNotIn("scenes", payload)

    def test_markdown_hierarchy_anchors_and_budget(self):
        md = markdown(self.report)
        headings = ["先看重点", "验证情况", "规则待核对", "业务变化", "配套改动", "自动检查与实现线索", "验收依据与验证记录"]
        self.assertEqual([md.index("## " + h) for h in headings], sorted(md.index("## " + h) for h in headings))
        self.assertEqual(md.count("### " + SCENE), 1)
        self.assertNotIn("```mermaid", md)
        self.assertIn("23 个文件 · 5 Java · 2 页面 · 6 SQL · 10 国际化", md)
        self.assertLessEqual(len(visible_lines(md)), 160)
        self.assertEqual(Counter(map(int, re.findall(r'<a id="review-(\d+)">', md))),
                         Counter(i["number"] for i in self.report["items"]))
        for f in self.report["files"]:
            self.assertIn(f["path"], md.replace("\\_", "_"))
        self.assertNotIn("原先的限制是否仍适用", md)


@unittest.skipUnless(os.getenv("REVIEW_VISIT_DIR"), "set REVIEW_VISIT_DIR to replay a local Visit report")
class VisitSnapshotTest(unittest.TestCase):
    def test_snapshot(self):
        base = Path(os.environ["REVIEW_VISIT_DIR"])
        page = (base / "index.html").read_text(encoding="utf-8")
        md = (base / "INDEX.md").read_text(encoding="utf-8")
        cache = json.loads((base / ".inputs.json").read_text(encoding="utf-8"))
        data = embedded(page)
        identity = data["scope"], data["revision"]
        before = metrics(data, md, page)
        data.setdefault("criteria", [])
        data.setdefault("units", [])
        # Compact pages keep structured checks in reading only. Restore them
        # before rebuilding so a failed receipt cannot turn into a missing one.
        checks = data.get("reading", {}).get("verification", {}).get("byUnit", {})
        for uid, verification in checks.items():
            info = data.setdefault("sourceDetails", {}).setdefault("units", {}).setdefault(uid, {})
            info.setdefault("verification", verification)
        for f in data["files"]:
            self.assertIn("key", f)
        rebuilt = build((data, cache))
        new_md, new_page = markdown(rebuilt), html_page(rebuilt)
        after = metrics(rebuilt, new_md, new_page)
        print("Visit snapshot", json.dumps(dict(before=before, after=after), sort_keys=True))
        self.assertEqual(after["licenseHits"] + after["optionalHits"] + after["duplicateScenes"] +
                         after["duplicateSummaries"] + after["repeatedClues"], 0)
        self.assertLessEqual(after["visibleLines"], 160)
        self.assertEqual((after["sqlGroups"], after["i18nGroups"]), (1, 1))
        self.assertEqual(len(after["highlights"]), 3)
        business_files = {"Visit.java", "VisitValidationService.java", "VisitController.java",
                          "createOrUpdateVisitForm.html", "ownerDetails.html"}
        self.assertTrue(set(after["highlights"]) <= business_files)
        self.assertEqual(Counter(map(int, re.findall(r'<a id="review-(\d+)">', new_md))),
                         Counter(i["number"] for i in rebuilt["items"]))
        payload = embedded(new_page)
        self.assertEqual((payload["scope"], payload["revision"]), identity)
        self.assertEqual([i["key"] for i in payload["items"]], [i["key"] for i in rebuilt["items"]])
        self.assertEqual(len(payload["files"]), len(data["files"]))
