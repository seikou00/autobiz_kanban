# Unified clarification and `request_user_input` protocol

All skills that need a user choice, confirmation, or material supplement follow this protocol.

## Tool fields and response handling

- Each round has 1–3 `questions`. Each question contains a short `header`, stable snake_case `id`, complete `question`, and 2–3 mutually exclusive `options`. Each option has a clear label and description. Put the recommendation first and end its label with ` (Recommended)`.
- Do not add `Other` manually. The client supplies the free-text entry. Free-text questions still need 2–3 mutually exclusive options representing real outcomes. Never use empty actions such as `现在提供`, `提供路径`, or `补充说明`. Say in the question that the user may enter the concrete entity through Other.
- When the user already supplied material, absorb it and continue. Ask only for missing information that affects the current task.
- A decision that must wait for the user must not set `autoResolutionMs`. Timeout or a preselected recommendation is not a user answer. Use text fallback only when the tool is unavailable, preserving the original question and option semantics.

## Resolve open items

- Resolve only genuinely open items. Display is not a decision. Reuse confirmed conclusions. Generate `id` from decision content and do not create a new decision for repeated display.
- Resolution means writing the concrete solution or information entity into the corresponding artifact and removing the pending marker. Possession claimed is not delivery. Missing material may be removed as a dependency or paused until supplied.
- Judge deferred options by meaning, not wording. Any option that leaves the item pending is invalid in the resolution step. Do not use deferred presets such as `已准备好，稍后提供`.
- There is no “assume first”, “use the default first”, or placeholder path forward. Do not reintroduce one with different wording. Exploration's continue-discussion options cannot be reused at the decision gate.
- After decisions, self-check resolution. Do not mark an item confirmed while a key material or concrete conclusion is missing.

## Many candidates

- For more than three questions, sort by blocking impact and ask at most three per round. Apply the answer before deciding whether another round is needed.
- For more than three candidates, show the complete list before asking, put only 2–3 relevant candidates in structured options, and let Other carry the remaining values. Never silently drop a candidate.
- For many item decisions, handle at most three per round, keep IDs stable, and record confirmed items to avoid repetition.

After processing a response, explicitly continue the original task from confirmed content. If a blocker remains, ask only for the smallest unresolved set.
