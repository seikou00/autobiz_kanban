---
name: autoops
description: Root router for the Autoops Ops stage. Route CI/CD or archiving by checkpoint, enforce Ops admission, schedule skills, and identify terminal state.
version: v1.1.08311
---

# /autoops — Ops-stage root router

Run every Python command in this stage and its child skills with `python -X utf8 <script.py>`.

## Skill mapping

| Stage | Skill | Repository file |
|---|---|---|
| CI/CD | `/autoops-cicd` | `autoops/autoops-cicd/SKILL.md` |
| Archive | `/autoops-archive` | `autoops/autoops-archive/SKILL.md` |

## Workflow

```text
/autoops-cicd
   ↓
/autoops-archive
```

## Admission checks

### Parse arguments

Scan `$ARGUMENTS`:

| Flag | Meaning |
|---|---|
| `pipeline_code` | Optional pipeline identifier passed through to `/autoops-cicd` |

### Determine Feature state

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
```

Whenever the current checkpoint is needed, run the script above. Do not infer it from `hooks.ndjson` or any other file. Then call the dynamic router derived from board_config:

```bash
python -X utf8 "${pluginPath}/hooks/resolve_next_skill.py" --json
```

## Checkpoint routing

Route using `CHECKPOINT` and the result returned by `resolve_next_skill.py --json`. `recommendedNextSkill`, `allowedNextCheckpoints`, and `nextAction` all come from the effective workflow in `${pluginPath}/board_core/board_config.json`.

- When `recommendedNextSkill` is `autoops-cicd` or `autoops-archive`, call that child skill.
- When `checkpoint` is `archived`, Ops is terminal. Report the archive location when it can be located.
- When `checkpoint` is `needs_fix`, stop, read the recommendation in the latest stage report, and tell the user which stage should receive the work.
- When `ok: false` or `recommendedNextSkill` is outside the Ops skills, stop and show the script error or current checkpoint.

## Post-execution validation

After a child skill returns, the root router must:

1. Re-run `read_state_json.py` to read the current checkpoint.
2. Re-run `resolve_next_skill.py --json` and confirm that the exit remains in the legal matrix for the current profile.
3. Keep the original state and raise an alert when the exit is invalid.
4. Continue archiving when the script recommends `/autoops-archive`; end Ops after `archived`.
