---
name: autodev-specs
description: Turn requirements into a concise proposal and behavior specifications organized by independently verifiable capability for design, planning, and acceptance.
version: v2.0
---

# /autodev-specs — Behavior Specs

Artifact directory: `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/`. The main session normally completes this stage.

## Inputs and evidence

- Read `PRD.md` or use the user's requirements when it is absent, plus existing proposal/specs, `IMPLEMENTATION_SCOPE.json`, and `UI_CONTEXT.json`. Treat missing scope as `full_stack`. Under `backend_only` or `frontend_only`, describe only behavior for the corresponding side of this release.
- Base requirements on the user and PRD. Search code only for concrete questions about existing behavior, conflicts, or entry points. Reuse existing evidence and stop when the facts needed for the current spec are available. Every future requirement does not need source evidence.
- Perform focused checks directly. Dispatch `Explore-autodev` only when independent search has clear value, giving 1–3 questions, relevant directories or entry points, and existing evidence. When nothing is found, retain the search scope and unknowns and continue searching only for a blocker.
- Clarify only unresolved items affecting behavior, scope, or acceptance. Read `${pluginPath}/skills/references/ask-user-question.md` before asking. Reuse confirmed content and generate directly when nothing is unresolved. Write newly aligned terms to `CONTEXT.md` according to `${pluginPath}/skills/references/domain-context.md`.
- When external material exists, inspect the `source-context.json` index and open only sources/snapshots that constrain this release. A saved snapshot counts as supplied and must not be requested again.

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint specs_in_progress
```

## Deliverables

Generate from `templates/proposal.md` and `templates/spec.md`:

- Keep Why, What Changes, Capabilities, and Impact in the proposal. Map each capability with `- capability-name: description` to `specs/<capability>/spec.md` without repeating the PRD. Divide by independently acceptable behavior.
- Write each behavior as `### Requirement REQ-NNN: title` with `#### Scenario SCN-NNN: title` and WHEN/THEN. REQ and SCN are separately unique within the Feature, use three digits, and keep existing IDs stable. Every Requirement has at least one Scenario.
- Cover the main flow and meaningful error and permission branches. Describe complete new behavior for changes and the expected result of an old entry point when removing it. Do not write implementation steps, class names, SQL, or task decomposition.
- Add a `Source References / 外部资料引用` table only when external material constrains behavior: `Source ID | Requirement / Scenario | Usage`, mapping real `SRC-NNN` IDs to REQ/SCN for Plan projection. Put real specification trade-offs in the proposal `## Decision Log` as `### DEC-NNN: title`; preserve existing DEC references.
- `UI_CONTEXT.json` is maintained by `ui_context_writer.py`. Read `${pluginPath}/skills/autobiz/references/ui-context.md` only when it must be created or changed. Derive UI scope from confirmed facts. When UI exists, link the capability to real REQ/SCN and bind VIS only to a real high-fidelity input. When no UI exists, record why. Lock `UI_CONTEXT.json` as `decisionStatus=locked` and `lockedAtCheckpoint=specs_done` at completion.

## Completion

The main session performs one self-check for missing requirements, behavior conflicts, implementation scope, and necessary source constraints. Do not generate a review report when there is no issue.

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint specs_done
```

The updater validates artifacts and rebuilds `UI_CONTEXT.md` before Plan. Fix structured failures, return real trade-offs to the user, and do not add empty tables or hand-edit state. Report a blocker if the same issue still fails after one repair. Briefly report artifacts and verification, then follow `${pluginPath}/skills/references/ui-continuation-guide.md` for stage completion.
