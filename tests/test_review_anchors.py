import unittest

from hooks.review_anchors import (
    anchor_locations,
    context_bounds,
    covered_locations,
    effective_behavior,
    infer_anchor_range,
    validate_anchor,
)
from hooks.review_changes import _Analysis


class ReviewAnchorsTest(unittest.TestCase):
    def test_behavior_fallback_is_file_kind_aware(self):
        self.assertEqual(effective_behavior({"before": "旧", "after": "新"}, {"kind": "新增"}), "added")
        self.assertEqual(effective_behavior({"before": "旧"}, {"kind": "删除"}), "removed")
        self.assertEqual(effective_behavior({"before": "旧", "after": "新"}, {"kind": "修改"}), "changed")
        self.assertEqual(effective_behavior({"behaviorType": "changed"}, {"kind": "新增"}), "changed")

    def test_range_coverage_suppresses_lines_inside_primary_and_related(self):
        note = {
            "anchor": {"side": "new", "startLine": 91, "endLine": 96},
            "relatedAnchors": [{"side": "new", "startLine": 100, "endLine": 102}],
        }
        info = _Analysis(locations={("new", n) for n in range(91, 103)})
        self.assertIn(("new", 94), covered_locations(note, info))
        self.assertIn(("new", 101), covered_locations(note, info))
        self.assertEqual(len(anchor_locations(note)), 9)

    def test_match_is_unverified_when_visible_hunk_cannot_verify_it(self):
        anchor = validate_anchor(
            {"side": "new", "startLine": 91, "endLine": 108, "match": "PBE0341"},
            {("new", 91)},
            [],
        )
        self.assertTrue(anchor["unverified"])
        with self.assertRaises(ValueError):
            validate_anchor(
                {"side": "new", "startLine": 91, "endLine": 91, "match": "PBE0341"},
                {("new", 91)},
                [[0, 91, "checkAccessible();"]],
            )

    def test_inference_stays_inside_one_hunk_and_finds_method_block(self):
        file = {
            "hunks": [
                [[0, 91, "public List<X> searchSqzt() {"],
                 [0, 92, "  if (missing) throw PBE0340;"],
                 [0, 93, "  checkAccessible();"],
                 [0, 94, "}"],
                 [0, 95, "outside();"]],
                [[0, 120, "public void other() {"], [0, 121, "}"], [0, 122, "tail();"]],
            ]
        }
        anchor = infer_anchor_range(file, 91, "new")
        self.assertEqual((anchor["startLine"], anchor["endLine"], anchor["role"]), (91, 94, "method"))
        branch = infer_anchor_range(file, 92, "new")
        self.assertEqual(branch["role"], "branch")
        self.assertEqual(branch["startLine"], 92)
        self.assertLessEqual(branch["endLine"], 95)

    def test_multiline_method_signature_includes_opening_and_closing_brace(self):
        file = {"hunks": [[
            [0, 10, "public List<X>"],
            [0, 11, "searchSqzt(final String srlId)"],
            [0, 12, "{"],
            [0, 13, "  checkAccessible();"],
            [0, 14, "}"],
            [0, 15, "after();"],
        ]]}
        anchor = infer_anchor_range(file, 10, "new")
        self.assertEqual((anchor["startLine"], anchor["endLine"], anchor["symbol"]),
                         (10, 14, "searchSqzt"))

    def test_context_bounds_reports_real_omissions(self):
        rows = [[0, line, "line"] for line in range(1, 40)]
        bounds = context_bounds({"side": "new", "startLine": 18, "endLine": 30}, rows, padding=2, maximum=24)
        self.assertEqual((bounds["startLine"], bounds["endLine"]), (16, 32))
        self.assertEqual(bounds["omittedBefore"], 15)
        self.assertTrue(bounds["truncated"])


if __name__ == "__main__":
    unittest.main()
