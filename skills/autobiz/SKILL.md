---
name: autobiz
description: Unified Biz-stage entry point for admission checks, workflow orchestration, child-skill routing, and critical artifact validation. All Biz work must enter through this skill.
version: v1.1.08311
---

# /autobiz — Unified Biz-stage entry point

Run every Python command in this stage and its child skills with `python -X utf8 <script.py>`.

> This is the single Biz-stage entry point. It handles workspace admission, workflow orchestration, and artifact validation.
>
> It has one child skill:
> - `/autobiz-requirement-discuss` — requirement clarification and discussion convergence

### Read state

```bash
python -X utf8 "${pluginPath}/read_state_json.py" --feature "${feature}"
```

Whenever the current checkpoint is needed, run the script above. Do not infer it from `hooks.ndjson` or any other file.

Then call the dynamic router derived from board_config:

```bash
python -X utf8 "${pluginPath}/hooks/resolve_next_skill.py" --json
```

## Workflow orchestration

Route according to `CHECKPOINT`, user intent, and the result of `resolve_next_skill.py --json`. `recommendedNextSkill` and `nextAction` come from the effective workflow in `${pluginPath}/board_core/board_config.json`; static documentation cannot override the script result.

| User intent | Current-state requirement | Route target |
|---|---|---|
| Clarify or discuss requirements, or complete or generate a PRD | No hard prerequisite | `/autobiz-requirement-discuss` |

**Execution order**

```text
/autobiz-requirement-discuss
```

Before a child skill runs, validate upstream artifacts with the script.

## Critical artifact validation

All artifact validation must run through scripts. Markdown checkboxes alone are insufficient. `biz_validate.py` also checks `.autobizdevops/state.json` checkpoint synchronization.

### Stage validation command

```bash
# After PRD completion
python -X utf8 "${pluginPath}/skills/autobiz/hooks/biz_validate.py" prd --feature "${feature}"
```

### Handling validation failure

1. **Block downstream work**: do not enter the next stage when the script exits non-zero.
2. **Show the concrete errors**: show the readable error list returned by the script.
3. **Guide repair**: identify the missing file or content that must be supplied.

## Output checklist

After a complete Biz orchestration, confirm:

- [ ] The child skill was routed and executed in the correct order.
- [ ] The corresponding `biz_validate.py` check passed after each child skill.

## Constraints

1. Do not bypass admission to call a child skill directly.
2. Do not replace script validation with Markdown checkboxes.
