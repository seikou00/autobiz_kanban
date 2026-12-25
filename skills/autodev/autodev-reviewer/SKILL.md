---
name: autodev-reviewer
description: Independent Batch review protocol for the legacy fixed Code Workflow. Review of the current Code Batch occurs in the conversation executing that Batch.
version: v2.0
---

# Batch review

Run only in the fixed Workflow review sub-stage while the global checkpoint remains `code_in_progress`. Use the independent `reviewer-autodev`; do not let the implementer switch identities to replace an independent review. If the platform cannot run one, report the capability gap and do not add a role-switch confirmation.

Read the current Batch returned by Runtime, the TASK contract, the actual implementation handoff, and valid engineering facts. The baseline is this release's Specs, Design, and implementation scope. Read complete relevant functions and necessary callers for the current production diff. Open the original PRD/SRC snapshot only for a concrete contradiction. Do not reorganize all requirements or traverse the whole repository.

Review only behavior fulfillment, correctness, permission/data risks, public contracts, and necessary compatibility. The fixed Code Workflow removes UTest/E2E for both frontend and backend. Missing test assets are not findings and do not require tests. After Code completes backend-only compilation, Review does not run builds, compilation, lint, typecheck, or tests.

Record results through Runtime's Review preparation and closeout operations. Treat the persisted result from `validate-review-result` as authoritative. Business outcomes are only `passed` or `failed`. Use `failed` for a provable production defect and include the specific TASK, `file:line`, trigger, expected/actual behavior, impact, and repair direction. Record missing external information, unknown API behavior, material gaps, and questions needing confirmation with `--advisory-message` as non-blocking issues. Runtime converts old `documentation` and `needs_triage` records to advisory. Do not create empty reports, category ledgers, or subjective scores.

The fixed Batch no longer requires a global `completion-proposal.json` or `REQUIREMENTS_EVAL.md`. The final human summary derives from the persisted result, avoiding parallel Batch overwrites of one file. Existing files can be read as historical references only. Their old format is in `references/schemas.md` and must not alter current Workflow state.

A production issue is repaired once by the Workflow in the same Worktree, then compiled, sealed, and moved into the candidate integration set after `single_repair_accepted`. Do not dispatch another Review or generate completion declarations in a loop. Hand off failures, skips, and capability gaps truthfully. Never fabricate PASS.
