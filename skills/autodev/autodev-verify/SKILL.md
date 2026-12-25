---
name: autodev-verify
description: Retired standalone Verify-stage description. The current Code Batch completes verification and Review in the same conversation.
version: v2.0.0
---

# Standalone Verify is retired

The current Board has no `dev.verify`, `verify_in_progress`, or `verify_done` node or checkpoint. Do not call this skill to advance state, generate a standalone acceptance flow, or run a new test command.

Record current verification results in the Evidence for the relevant TASK. Keep the Review conclusion in the delivery record for the relevant Batch. After all batches pass the Code gate, advance to `code_done`.
