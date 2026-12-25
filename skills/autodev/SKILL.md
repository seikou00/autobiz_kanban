---
name: autodev
description: Root router for the Autodev Dev stage. Route Specs, Design, Plan, optional detailed design, and Code by Board checkpoint, then hand Code completion to Test.
version: v1.2.0
---

## Routing principles

Run every Python command in this stage and its child skills with `python -X utf8 <script.py>`.

The only workflow sources of truth are `board_core/board_config.json` and `resolve_next_skill.py --json`. Never infer the next step from an old report, old skill description, or historical checkpoint.

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
python -X utf8 "${pluginPath}/hooks/resolve_next_skill.py" --json
```

The root router enters only nodes declared by the Board. Each Code Batch completes implementation and Review in its own conversation.

```text
prd_done → specs → design → plan → [detail design] → code → test → cicd
```

## Code stage

`/autodev-code` claims the current batch with `task_runner.py next-code-batch`, using the repositories and branch bound by Plan. It implements, compiles, and reviews in the same conversation. Repair and re-verify before recording delivery. UTest and E2E run in their own stages.

After an intermediate batch is delivered, follow the Runner's instruction to open a new conversation. Update `code_done` only after the final batch passes its completion gate. The Board then routes to `/autodev-test-prepare`, followed by `test.runtime`, optional `test.e2e`, optional `test.review`, and `dev.test`. Enter CI/CD only after `test_done`.
