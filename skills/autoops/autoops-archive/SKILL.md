---
name: autoops-archive
description: Ops archive-stage skill.
version: v1.2.08311
author: zhangQiuFeng
---

## Missing-artifact handling

```bash
python -X utf8 "${pluginPath}/hooks/inspect_skill_contract.py" autoops-archive --feature "${feature}" --plain
```

# /autoops-archive — Feature process archive

## Goal

After the user confirms CI/CD is complete, move the current Feature's process artifacts from the active Feature directory to the archive and advance state to the terminal checkpoint.

## Recovery entry

If `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/` is absent, `.autobizdevops/archive/{slug}-iter*` exists, and `state.json` is `archived`, report that it is already archived and exit. Otherwise read the current snapshot:

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
```

Read current checkpoint only through this script. Never infer it from `hooks.ndjson` or another file.

## Paths

| Item | Path |
|---|---|
| Active Feature | `${pluginWorkspace}/${projectDir}/.autobizdevops/features/${feature}/` |
| Archive root | `${pluginWorkspace}/${projectDir}/.autobizdevops/archive/` |
| Archive target | `${pluginWorkspace}/${projectDir}/.autobizdevops/archive/{slug}-iter{N}/` |
| Global state | `${pluginWorkspace}/${projectDir}/.autobizdevops/state.json` |

Choose `iter{N}` by reading full JSON with `read_state_json.py` and using `STATE.records[${feature}].iteration` when it is a valid number. Otherwise start at 1. Increment while the target exists. Never overwrite, merge, or delete an existing archive directory.

## Procedure

Confirm the active Feature and archive root exist. Compute and show the source and target. Update state before moving the directory so the hook log is archived with the Feature:

```bash
python -X utf8 "${pluginPath}/hooks/update_checkpoint.py" --checkpoint archived --iteration "{N}"
```

Only update the current `{slug}` row. Do not delete it or modify another Feature. After `CHECKPOINT=archived`, move the entire directory to `.autobizdevops/archive/{slug}-iter{N}/` and verify that the source is absent, the target exists, and the target retains all process artifacts actually generated, such as `proposal.md`, `specs/`, stage reports, and logs.

Report:

```text
## ✓ Ops archive complete

Feature: {slug}
Archive: .autobizdevops/archive/{slug}-iter{N}/
checkpoint=archived

Retained process artifacts:
- [major files in the archive]
```

## Failure handling

Stop if the checkpoint is not a valid upstream `done` checkpoint. If state is already `archived` but the source remains, retry only the idempotent move. On target conflict, increment `iterN`. On state-update failure, stop and ask for manual inspection of `.autobizdevops/state.json`; do not delete an archive.

## Completion checklist

- [ ] `.autobizdevops/archive/{slug}-iter{N}/` exists.
- [ ] The active Feature directory is absent.
- [ ] The user received the archive path and retained-artifact list.

After completion, read and follow `${pluginPath}/skills/references/ui-continuation-guide.md`.
