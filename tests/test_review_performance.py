"""Operation counts always run. Opt in to timings on an unloaded development host."""
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from statistics import median
import tempfile
import time
import unittest
from unittest.mock import patch

from hooks import review_changes as changes, review_guide as guide, review_logic as logic
from hooks import review_events, review_projection as projection, review_render as render
from tests.test_review_visit import build, visit_inputs


def stress_inputs():
    files = []
    for n in range(400):
        rows = [[0, j+1, f"if (!auth.check{j}()) return deny{j}();"] for j in range(12 if n < 100 else 11)]
        files.append(dict(repo="R", path=f"src/main/Report{n}.java", kind="修改", reason="", hunks=[rows],
                          units=["T003", "T004"], key=changes.digest(["k", n]), version=changes.digest(["v", n])))
    units = [dict(id=uid, title=uid, refs=[f"REQ-{n}" for n in range(32)], checks=["待验证"]) for uid in files[0]["units"]]
    return dict(feature="stress", mode="standard", phase="进行中", scope="s", revision="r",
                files=files, units=units, items=[], warnings=[], criteria=[]), {}


def compact_output(report, *args, payload=None):
    stream = StringIO()
    with patch.object(guide, "resolve_workspace", return_value=Path("/w")), \
            patch.object(guide, "resolve_feature", return_value="visit"), \
            patch.object(guide.lite, "feature_base", return_value=Path("/w/.autobizdevops/features/visit")), \
            patch.object(guide, "refresh", return_value=report), \
            patch.object(guide, "read_object_stdin", return_value=payload), redirect_stdout(stream):
        result = guide.main(["refresh", "--compact", *args])
    if result:
        raise AssertionError(stream.getvalue())
    return stream.getvalue().encode("utf-8")


class ReviewPerformanceTest(unittest.TestCase):
    def test_each_file_analyzed_once(self):
        with patch.object(changes, "_analyze_file", wraps=changes._analyze_file) as analyze:
            report = build(visit_inputs())
            guide._cli_result(report, Path("."))
            render.markdown(report)
            render.html_page(report)
            self.assertEqual(analyze.call_count, 23)
            self.assertEqual(len({c.args[0]["key"] for c in analyze.call_args_list}), 23)

    def test_shared_units_do_not_repeat_clues(self):
        with patch.object(logic, "_clues", wraps=logic._clues) as clues:
            report = build(visit_inputs())
        counts = Counter(idx for call in clues.call_args_list for idx in call.args[1])
        self.assertEqual(counts[0], 1)
        self.assertNotIn(1, counts)
        self.assertEqual(sum(len(s["clues"]) for s in report["summaryItems"]), 12)

    def test_projection_performs_no_io(self):
        report = build(visit_inputs())
        with patch("builtins.open", side_effect=AssertionError("open")), \
                patch("io.open", side_effect=AssertionError("io.open")), \
                patch("subprocess.run", side_effect=AssertionError("subprocess.run")), \
                patch("subprocess.Popen", side_effect=AssertionError("Popen")):
            self.assertEqual(projection.reading_view(report), report["reading"])

    def test_projection_built_once_for_both_renderers(self):
        with patch.object(guide, "reading_view", wraps=projection.reading_view) as compute, \
                patch.object(render, "logic_view", side_effect=AssertionError("rebuilt logic")), \
                patch.object(render, "reading_view", side_effect=AssertionError("rebuilt reading")):
            report = build(visit_inputs())
            render.markdown(report)
            render.html_page(report)
            compute.assert_called_once()

    def test_graph_complexity_is_bounded(self):
        def edges():
            for _ in range(129):
                yield {"from": "A", "to": "B"}
            raise AssertionError("read beyond limit")
        self.assertEqual(logic._graph_quality(edges())["reason"], "limit")
        self.assertEqual(logic._graph_quality([{"from": "A", "to": str(i)} for i in range(9)])["display"], "steps")

    def test_compact_cli_has_no_projection_payload(self):
        report = build(visit_inputs())
        data = json.loads(compact_output(report, "--target", "R01:Visit.java", "--target", "ownerDetails.html"))
        self.assertEqual(set(data), {"ok", "revision", "path", "phase", "scenes", "files"})
        self.assertEqual([f["path"] for f in data["files"]], ["Visit.java", "ownerDetails.html"])
        self.assertTrue(all(set(f) == {"repo", "path", "version", "changedLines"} for f in data["files"]))
        self.assertEqual(len(report["files"]), 23)

    def test_compact_anchor_candidates_are_opt_in_and_metadata_only(self):
        report = build(visit_inputs())
        default = json.loads(compact_output(report, "--target", "R01:Visit.java"))
        self.assertEqual(set(default["files"][0]), {"repo", "path", "version", "changedLines"})
        opted = json.loads(compact_output(report, "--anchors", "--target", "R01:Visit.java"))
        self.assertIn("anchorCandidates", opted["files"][0])
        for candidate in opted["files"][0]["anchorCandidates"]:
            self.assertTrue(set(candidate) <= {"side", "startLine", "endLine", "symbol", "role"})
        self.assertNotIn("authentication.check();", json.dumps(opted["files"][0]))

    def test_compact_note_ack_is_bounded(self):
        out = compact_output(build(visit_inputs()), "--notes", payload=dict(notes=[{}]*21))
        self.assertLess(len(out), 1024)
        self.assertEqual(json.loads(out)["accepted"], 21)
        self.assertEqual(set(json.loads(out)), {"ok", "path", "phase", "accepted", "revision"})

    def test_unchanged_refresh_no_atomic_writes(self):
        report = build(visit_inputs())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(guide.lite, "feature_base", return_value=root), \
                    patch.object(guide, "_build", return_value=report), patch.object(guide, "active_batch_fix", return_value=None):
                guide.refresh(root, "visit")
                with patch.object(guide, "_atomic_write_bytes") as write:
                    guide.refresh(root, "visit")
                    write.assert_not_called()

    def test_no_style_repair_instructions(self):
        report = build(visit_inputs())
        self.assertNotRegex(json.dumps(logic.guidance(report), ensure_ascii=False), r"refresh|--notes|重试|补齐|返工")
        with patch.object(guide, "refresh", return_value=report), patch("builtins.print") as output, \
                patch("hooks.json_writer_common.resolve_workspace"), patch("hooks.json_writer_common.resolve_feature"):
            review_events.update_guide("w", "visit")
            output.assert_not_called()
        reference = Path(__file__).resolve().parents[1] / "skills/references/code-review-guide.md"
        self.assertLessEqual(reference.stat().st_size, 6514)
        self.assertIn("combine the explanation after the final change stabilizes", reference.read_text(encoding="utf-8"))

    def test_scaling_with_shared_units(self):
        inputs = visit_inputs()
        report = inputs[0]
        for n in range(100):
            uid = f"shared{n}"
            report["units"].append(dict(id=uid, title=uid, checks=[], refs=[]))
            report["files"][0]["units"].append(uid)
        with patch.object(changes, "_analyze_file", wraps=changes._analyze_file) as analyze:
            built = build(inputs)
        self.assertEqual(analyze.call_count, 23)
        shared, = [s for s in built["summaryItems"] if 0 in s["files"]]
        self.assertEqual((len(shared["unitIds"]), len(shared["clues"])), (102, 12))

    def test_html_payload_has_no_duplicate_hunks(self):
        report = build(visit_inputs())
        payload = render._html_payload(report)
        data = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(data.count('"hunks"'), len(report["files"]))
        self.assertEqual(data.count('"items"'), 1)
        self.assertEqual(data.count("authentication.check();"), 1)
        self.assertEqual(data.count("保留末尾说明。"), 1)
        self.assertFalse({"summaryFlows", "groups", "scenes"} & payload.keys())
        reading = json.dumps(payload["reading"], ensure_ascii=False)
        for key in ("hunks", "before", "after", "question", "clues", "review"):
            self.assertNotIn('"' + key + '":', reading)

    def test_anchor_metadata_does_not_duplicate_hunk_source(self):
        report = build(visit_inputs())
        report["items"][0]["anchor"] = {"side": "new", "startLine": 19, "endLine": 24, "symbol": "visit"}
        payload = render._html_payload(report)
        encoded = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(encoded.count('"hunks"'), len(report["files"]))
        self.assertEqual(encoded.count("authentication.check();"), 1)


@unittest.skipUnless(os.environ.get("REVIEW_BENCHMARK") == "1", "set REVIEW_BENCHMARK=1 to time rendering")
class ReviewBenchmarkTest(unittest.TestCase):
    def measure(self, factory, projection_budget, total_budget):
        # Exclude fixture construction, imports and disk access. Never reuse a prior scan.
        template = Path(render.__file__).with_name("review_guide.html").read_text(encoding="utf-8")
        totals, projections = [], []
        with patch.object(Path, "read_text", return_value=template):
            for i in range(22):
                inputs = factory()
                start = time.perf_counter_ns()
                report = build(inputs)
                render.markdown(report)
                page = render.html_page(report)
                end = time.perf_counter_ns()
                projection.reading_view(report)
                elapsed = time.perf_counter_ns() - end
                if i:
                    totals.append((end-start)/1e6)
                    projections.append(elapsed/1e6)
        targets = [f["path"] for f in report["files"][:5]]
        cli = guide._cli_result(report, Path("review-guide"), True, targets)
        cli_bytes = len((json.dumps(cli, ensure_ascii=False, separators=(",", ":"))+"\n").encode())
        p95, total95 = sorted(projections)[19], sorted(totals)[19]
        count = len(report["files"])
        rows = sum(len(h) for f in report["files"] for h in f["hunks"])
        print(f"files={count} rows={rows} projection P50/P95={median(projections):.2f}/{p95:.2f}ms "
              f"total P50/P95={median(totals):.2f}/{total95:.2f}ms HTML={len(page.encode())}B compact(5)={cli_bytes}B")
        if count == 400:
            self.assertEqual(rows, 4500)
            self.assertEqual(sum(len(s["clues"]) for s in report["summaryItems"]), 4500)
        self.assertLessEqual(p95, projection_budget)
        self.assertLessEqual(total95, total_budget)

    def test_visit(self):
        self.measure(visit_inputs, 3, 8)

    def test_stress(self):
        self.measure(stress_inputs, 25, 180)
