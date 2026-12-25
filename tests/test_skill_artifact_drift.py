from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from board_core.contracts import ArtifactSpec, SkillContract  # noqa: E402
from hooks.check_skill_artifact_drift import (  # noqa: E402
    CONTRACT_BEGIN_MARKER,
    CONTRACT_END_MARKER,
    detect_artifact_drift_in_content,
)


def contract() -> SkillContract:
    return SkillContract(
        node_id="dev.sample",
        label="sample",
        group="Dev",
        skill="autodev-sample",
        checkpoints=("sample_in_progress", "sample_done"),
        inputs=(),
        outputs=(ArtifactSpec(id="allowed", label="allowed", path="allowed.md"),),
        validators=(),
    )


class SkillArtifactDriftEnglishGateTests(unittest.TestCase):
    def detect(self, content: str):
        return detect_artifact_drift_in_content(
            content=content,
            contract=contract(),
            path=Path("skills/autodev/sample/SKILL.md"),
            known_artifact_paths={"allowed.md", "PLAN.md"},
        )

    def test_english_gate_line_flags_undeclared_formal_artifact(self):
        findings = self.detect("You must write PLAN.md before completion.\n")
        self.assertEqual([item.artifact for item in findings], ["PLAN.md"])

    def test_plain_english_description_does_not_flag_artifact(self):
        findings = self.detect("The design discussion mentions PLAN.md as background context.\n")
        self.assertEqual(findings, [])

    def test_existing_chinese_gate_keyword_still_flags(self):
        findings = self.detect("完成前必须写入 PLAN.md。\n")
        self.assertEqual([item.artifact for item in findings], ["PLAN.md"])

    def test_contract_marker_block_remains_excluded(self):
        content = (
            f"{CONTRACT_BEGIN_MARKER}\n"
            "You must write PLAN.md before completion.\n"
            f"{CONTRACT_END_MARKER}\n"
            "The design discussion mentions PLAN.md as background context.\n"
        )
        self.assertEqual(self.detect(content), [])

    def test_english_gate_heading_flags_artifact_reference(self):
        findings = self.detect("## Output Contract\nPLAN.md must be produced.\n")
        self.assertEqual([item.artifact for item in findings], ["PLAN.md"])

    def test_english_completion_heading_flags_artifact_reference(self):
        findings = self.detect("## Completion\nPLAN.md is required.\n")
        self.assertEqual([item.artifact for item in findings], ["PLAN.md"])


if __name__ == "__main__":
    unittest.main()
