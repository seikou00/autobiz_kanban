---
name: autobizdevops-feature-fix
description: Locate a delivered Feature from a defect or behavior change and run the standard repair flow across multiple Code Batches, or across multiple repositories for lite-v1.
---

# Feature repair

After a release, use the [code-review guide](../references/code-review-guide.md) to locate the latest affected files. Submit one concise explanation of the key behavior with the review entry point. After the report refreshes, tell the user that the updated `代码检视报告` is available from the `产物` list under the Feature board's `代码实现` or `多仓实现与自验` node, and provide the local `review-guide/index.html` path. Skip mechanical changes and do not redo work merely to improve diagnostic presentation. Keep the last delivered review version while staging, resolving conflicts, or recovering.

Use this skill when the user describes a defect or expected new behavior in a delivered feature. First run `hooks/batch_fix.py locate --query "<user description>"`. Add `--file` or `--ref` when a file or contract ID is supplied. By default search the injected Feature. Without an injected Feature, search the active Feature in the current project. Use `--all-features` to widen the search.

Show the matching Feature, acceptance criteria, and related artifacts. For the standard flow show the PRD, Proposal, Specs, Design, and Batch/TASK. For Lite show `LITE_SPEC.md`, repositories, and components. Distinguish the proposed edit scope from merely affected scope, then confirm scope and expected behavior through the [shared question protocol](../references/ask-user-question.md). Follow the [repair workflow](references/fix-workflow.md) with `preview`, `begin`, `stage-docs`, implementation, verification, `review`, and `finish`. The standard flow repairs a Batch delivered through the Code conversation. Parallel Worktree deliveries can be found, but they must be handled through the original delivery flow.

Under the same `fixId`, edit staged documents, modify and verify source in the original repository, then let `finish` publish the reviewed artifacts. For a Lite specification change, request approval for the `litePlanSha256` returned by this review at `finish`. At completion report the changes, acceptance evidence, and artifacts that need re-verification or synchronization. Explain that the updated `代码检视报告` can be opened from the `产物` list under the Code/Lite node and give `review-guide/index.html` as a local fallback. On continuation, call `status` first to obtain `batchFix.fixId`; use `resume` to replay an interrupted publication; use `abort` before publication to revoke source changes belonging to the Fix.
