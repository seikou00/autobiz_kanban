---
name: autodev-code
description: Execute one Code Batch in a normal conversation for the current repository, including compilation and same-session review.
version: v3.1
allowed-tools: execute monitor read_file grep glob write_file edit_file write_todos
---

# /autodev-code

Run one Batch per conversation. At conversation entry, call the existing TASK Runner to claim the current task. When a new Code conversation claims work, assume the previous execution conversation and its commands have stopped. The Runner takes over an undelivered Batch and reuses its TASK Run, workspace, and valid evidence.

```bash
python -X utf8 "<pluginPath>/hooks/task_runner.py" next-code-batch
```

- `execute_batch`: before calling any TASK tool, show the returned `notice` to the user, including the Batch number/name and every TASK number/name. Then follow [TASK implementation protocol](references/task-execution.md) for the returned scope.
- When `code_dialogue_already_assigned` or `code_dialogue_task_not_assigned` returns `requiredAction=next_code_batch`, run the claim command in the current conversation before following the returned action.
- When `code_dialogue_superseded`, `requiredAction=end_superseded_code_dialogue`, or the hook returns `CODE_DIALOGUE_SUPERSEDED`, the new conversation owns execution. End this turn.
- For `code_dialogue_requires_code_rollback_for_old_execution`, first use stage rollback to preserve source, reset Code, and open a new conversation.
- When a board message supplies `--expected-batch`, pass its value to the claim command. `code_batch_dispatch_changed` means the dispatch is stale. End this turn.
- `resume_delivery`: Review receipt is saved. Retry delivery registration below with the returned `batchId` and `reviewSummary`.
- `batch_done`: show the returned `notice` and end this turn. The board opens a new conversation in hosted mode. The user opens one in manual mode.
- `code_done`: all Batches passed the completion gate. End this turn.

Modify only production code in this Batch and preserve existing uncommitted edits. Do not switch branches, create worktrees, stage, commit, merge, or trigger Workflow. Report the exact compilation, verification, or permission issue on failure. Keep other Batches waiting.

Follow the bounded exploration protocol in `references/task-execution.md`. Prefer parsed task-context fragments and target modules. Combine queries and converge within two rounds. Expand once only for a specific explainable gap. Never recursively scan the whole repository.

Each TASK registration refreshes the review. Use the [code-review guide](../../references/code-review-guide.md) to submit one concise description of key behavior. Combine multiple edits to the same Batch after files stabilize. Skip purely mechanical work and do not redo work for visual or priority hints. When first readable, tell the user that `code review report` is available from the `artifacts` list under the Feature board's `Code implementation` node, and provide `review-guide/index.html` and `review-guide/INDEX.md` as local fallbacks. After every TASK in the Batch is implemented, review in this conversation. If a defect appears, start that TASK's repair, compile or re-review on the original branch, and verify the actual change. Register the real conclusion after all issues are resolved.

```bash
python -X utf8 "<pluginPath>/hooks/task_runner.py" finish-code-batch --batch-id "<batchId>" --review-summary "<actual review conclusion>"
```

After registration, report the Batch result and show the returned `notice`. For the final Batch, Runner advances `code_done` through the gate. Tell the user Code is complete, explain that `code review report` is in the `artifacts` list under `Code implementation`, provide `review-guide/index.html` and `review-guide/INDEX.md`, and list at most three items to verify. Do not repeat the Batch or paste the full diff.

After `code_done`, consult `${pluginPath}/skills/references/ui-continuation-guide.md` when the user asks for the next stage.

For a delivered-feature repair, use [`/autobizdevops-feature-fix`](../../autobizdevops-feature-fix/SKILL.md) to locate related Batches and verify the involved TASKs and repositories in one repair.
