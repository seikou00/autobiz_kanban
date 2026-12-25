---
name: autodev-design
description: Generate a concise technical design from behavior specifications and required code evidence, then lock the Design-to-Plan contract.
version: v2.0
---

# /autodev-design — Technical Design

Artifact directory: `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/`. The main session normally creates `design.md` and `.design-contract.lock.json`.

## Inputs and evidence

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint design_in_progress --stage "Technical design"
```

- Read the proposal, specs, `IMPLEMENTATION_SCOPE.json`, `UI_CONTEXT.json`, and any existing design. Reuse existing code evidence. Inspect only entry points and necessary direct dependencies that could affect the current technical decision. Do not modify business code.
- The main session performs focused checks. When independent search has clear value, give `Explore-autodev` 1–3 concrete questions, directories or entry points, and existing evidence. Stop when evidence supports the design. If nothing is found, return the search scope and unknowns without expanding to a repository-wide investigation.
- Ask only about real unresolved items that affect behavior, a public contract, or an implementation path. At that point read `${pluginPath}/skills/references/ask-user-question.md`. Reuse confirmed conclusions directly. Generate without asking when there are no unresolved items. Remove an unresolved marker only after the accepted solution and information entity are recorded.
- Update the relevant Specs before adding or changing observable behavior. Resolve missing or conflicting upstream behavior first. Do not create another behavior source in Design.

## Deliverables

Use `templates/design.md` and retain changes and evidence, technical decisions, behavior coverage, and verification. Add risks only when needed. An older design may keep its existing sections and does not need a complete rewrite.

- Changes and evidence state the affected scope and real code anchors. Do not require independent EVD IDs or a fixed evidence table, and do not duplicate upstream requirements.
- Technical decisions use stable `D-NNN` table rows such as `D-001`, with a solution and rationale. Read `references/contracts.md` only when an interface or data contract uses `API-NNN` or `DATA-NNN`. When neither changes, retain `x-auto-no-http-api: true` and `x-auto-no-sql: true` with brief reasons and do not create empty tables.
- The Spec Traceability table uses `Requirement | Scenarios | Design Coverage | Verification` to relate this release's REQ/SCN to real API/DATA/D identifiers and observable verification. Plan later cites stable IDs. Specification decisions use `DEC-NNN` such as `DEC-001` and may cite only the proposal `## Decision Log`. Do not add them as technical decisions.
- Write risks, impact, and mitigation only for real risks. Do not lock the design while key interfaces, data constraints, or dependencies remain unresolved.

## Self-check and completion

The main session checks behavior omissions, solution soundness, verification approach, and key code facts once. Read `${pluginPath}/skills/references/review-protocol-design.md` only for a destructive interface, data migration, cross-repository protocol, or a user-requested independent review. Normal work does not dispatch a critic or create a fixed review report.

```bash
python -X utf8 "${pluginPath}/hooks/design_contract_lock.py" sync --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/stage_gate.py" validate --stage dev.design --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint design_done
```

Fix failures from the returned artifact and issue. Ask the user only for a real trade-off. When an artifact changes, repeat affected evidence checks and the self-check. Keep the platform Human Gate at `design_done`; do not add a text confirmation or bypass the command. Briefly report the artifact and verification result, then follow `${pluginPath}/skills/references/ui-continuation-guide.md` for stage completion.
