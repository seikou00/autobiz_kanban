from __future__ import annotations

import unittest
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "skills"
PROTOCOL = SKILLS / "references" / "ask-user-question.md"
DISCUSS_SKILL = SKILLS / "autobiz" / "autobiz-requirement-discuss" / "SKILL.md"
DESIGN_SKILL = SKILLS / "autodev" / "autodev-design" / "SKILL.md"
SPECS_SKILL = SKILLS / "autodev" / "autodev-specs" / "SKILL.md"
PRD_SKILL = DISCUSS_SKILL

# plan 的裁定门是三处里被绕过后逐条补厚的那一处，prd/specs 按它对齐。
#
# 钉机制不钉字面：每条列若干可接受写法，命中任一即算在场。措辞由人把关，
# 测试只保证「这条约束还在」——门的构成要素少一个就会被最低成本解释绕过，
# 但换个说法表达同一个意思不该让测试变红。
SHARED_ADJUDICATION_RULES = (
    ("a claim of possession is not delivery", ("Possession claimed is not delivery",)),
    ("missing material may pause", ("Missing material may be removed as a dependency or paused until supplied",)),
    ("deferred options are judged by meaning", ("Judge deferred options by meaning, not wording",)),
    (
        "there is no placeholder path forward",
        ("There is no “assume first”, “use the default first”, or placeholder path forward",),
    ),
    ("the placeholder path must not be reintroduced", ("Do not reintroduce one with different wording",)),
    (
        "exploration options cannot be reused at the decision gate",
        ("Exploration's continue-discussion options cannot be reused at the decision gate",),
    ),
    ("self-check resolution before producing artifacts", ("After decisions, self-check resolution",)),
    ("display is not a decision", ("Display is not a decision",)),
    (
        "an option that leaves an item pending is invalid",
        ("Any option that leaves the item pending is invalid in the resolution step",),
    ),
)


def missing_rules(content: str, extra: tuple = ()) -> list[str]:
    """共享规则由被引用的协议提供；技能只保留阶段差异。"""
    if "ask-user-question.md" in content:
        content += "\n" + PROTOCOL.read_text(encoding="utf-8")
    missing = [
        name
        for name, variants in SHARED_ADJUDICATION_RULES
        if not any(v in content for v in variants)
    ]
    missing += [phrase for phrase in extra if phrase not in content]
    return missing


class RequestUserInputProtocolTest(unittest.TestCase):
    def test_shared_protocol_documents_native_tool_contract(self) -> None:
        content = PROTOCOL.read_text(encoding="utf-8")

        for required_rule in (
            "Each round has 1–3 `questions`",
            "2–3 mutually exclusive `options`",
            "stable snake_case `id`",
            " (Recommended)",
            "Do not add `Other` manually",
            "`autoResolutionMs`",
            "text fallback",
            "Free-text questions still need 2–3 mutually exclusive options",
            "Never use empty actions such as `现在提供`, `提供路径`, or `补充说明`",
            "When the user already supplied material, absorb it and continue",
        ):
            self.assertIn(required_rule, content)

    def test_discuss_routes_free_text_through_other_without_follow_up(self) -> None:
        content = DISCUSS_SKILL.read_text(encoding="utf-8")

        for required_rule in (
            "Merge new issues supplied through client Other / `其他` into the list without asking for another explanation",
            "do not offer empty actions such as `现在提供` or `补充说明`",
            "Free-text supplements still need two preset options",
            "Absorb substantive free replies without repeating the same choice",
        ):
            self.assertIn(required_rule, content)

        self.assertNotIn("**选项2**：补充其他问题", content)
        self.assertNotIn("引导用户补充说明", content)

    def test_design_adjudication_gate_forbids_placeholder_options(self) -> None:
        content = DESIGN_SKILL.read_text(encoding="utf-8")

        missing = missing_rules(content, extra=("Resolution means writing the concrete solution", "information entity"))
        self.assertEqual(missing, [], "design 裁定门缺少条款: " + ", ".join(missing))

        self.assertNotIn("「以假设固化：<假设>」", content)

        protocol = PROTOCOL.read_text(encoding="utf-8")
        self.assertIn("Any option that leaves the item pending is invalid in the resolution step", protocol)

    def test_design_completion_does_not_ask_for_plan_entry_confirmation(self) -> None:
        content = DESIGN_SKILL.read_text(encoding="utf-8")

        self.assertIn("--checkpoint design_done", content)
        self.assertIn("design_contract_lock.py\" sync", content)
        self.assertNotIn("整体确认门", content)
        self.assertNotIn("确认设计，进入 PLAN 生成", content)
        self.assertIn("do not add a text confirmation or bypass the command", content)
        self.assertLess(content.rindex('design_contract_lock.py" sync'), content.rindex("--checkpoint design_done"))

    def test_prd_and_specs_gates_match_plan_strictness(self) -> None:
        for skill in (PRD_SKILL, SPECS_SKILL):
            content = skill.read_text(encoding="utf-8")
            missing = missing_rules(content)
            self.assertEqual(
                missing,
                [],
                f"{skill.name} 裁定门缺少与 plan 对齐的条款: " + ", ".join(missing),
            )

    def test_prd_gate_does_not_number_pending_items(self) -> None:
        content = PRD_SKILL.read_text(encoding="utf-8")

        # 裁定逐条进行，条目自身不再编号；`id` 由内容概括而来。
        self.assertNotIn("PRD-001", content)
        self.assertIn("ask at most three items per round, use a short snake_case `id`", content)
        self.assertIn("Only a recorded concrete decision removes the pending item", content)

    def test_every_usage_loads_the_shared_protocol(self) -> None:
        missing: list[str] = []

        for path in sorted(SKILLS.rglob("*.md")):
            if path == PROTOCOL:
                continue
            content = path.read_text(encoding="utf-8")
            calls_tool = any("request_user_input" in line
                             and not re.search(r"(?:不得|禁止|不能|不允许).*request_user_input", line)
                             for line in content.splitlines())
            if calls_tool and "ask-user-question.md" not in content:
                missing.append(str(path.relative_to(ROOT)))

        self.assertEqual([], missing, f"未加载共享提问协议: {missing}")


if __name__ == "__main__":
    unittest.main()
