"""Regression coverage for the review-owned Code-stage contract."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from tests.test_task_runner import _workspace


class CodeStageIterativeEditingTest(unittest.TestCase):
    def test_current_code_plan_has_no_batch_compile_surface(self):
        with tempfile.TemporaryDirectory() as directory:
            _, feature_dir, _ = _workspace(Path(directory))
            root = json.loads((feature_dir / "plan.json").read_text(encoding="utf-8"))
            batch = json.loads((feature_dir / "plans" / "B001" / "plan.json").read_text(encoding="utf-8"))

        self.assertEqual(root["taskValidationPolicy"]["codeGate"], "review_only")
        self.assertNotIn("compileProfiles", root)
        self.assertNotIn("compileCommand", batch)
        self.assertNotIn("batchCompile", batch)
