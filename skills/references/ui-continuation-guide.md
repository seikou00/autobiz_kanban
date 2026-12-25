# Unified handling after a stage skill completes

## When it applies

Use only after the current skill meets its completion conditions, artifact validation passes, and the checkpoint reaches that skill's terminal state. Legal terminal states include the corresponding `*_done`, `needs_fix`, and `archived`.

If the skill is still running, waiting for confirmation, has unfinished work, or validation has not passed, continue the current skill when the user says “continue”. Do not send the user away.

## Completion

First report the stage result, artifacts, verification, and risks from the current skill. For `archived`, state that the workflow is finished and do not ask for a new conversation. For every other legal terminal state, remind the user:

> 当前技能已完成处理。请回到项目 UI，打开当前 Feature，根据看板上的下一步提示新建对话。UI 会自动带入正确的技能和上下文，这个对话先停在这里。

Never call the next skill in the current conversation.

## Continuation intent after completion

After a skill completes, expressions such as `继续`, `下一步`, `继续推进`, `开始下一阶段`, `接着做`, `往下进行`, or similar mean that the user wants to advance. Do not call the next skill. Read the current Feature state and tell the user to return to the project page and create a new conversation. This intent is explicit and does not need another confirmation.

## Compute the next step

```bash
python -X utf8 "${pluginPath}/hooks/resolve_next_skill.py" --json
```

Use the script's checkpoint and route result. Do not infer from prior conversation, static flow text, or memory. Do not read `/autobiz`, `/autodev`, `/autoops`, or another parent/root `SKILL.md` to infer the next step.

## Normal continuation

When the script returns a normal next stage, prefer `nextAction.dialogTips`. If none exists, summarize `recommendedNextSkill`:

> 当前阶段已经完成，下一步是「{下一阶段说明}」。
> 请回到项目界面，打开当前 Feature，根据看板上的下一步提示新建对话。会自动带入正确的技能和上下文，这个对话先停在这里。

Do not call `recommendedNextSkill` or execute the next stage.

## Blocked and terminal states

For `needs_fix`, tell the user:

> 当前 Feature 还有需要处理的问题，暂时不能直接进入下一阶段。请回到项目 UI 查看阻断节点和相关报告，再根据看板提示选择回流阶段并新建修复对话。

For `archived`, tell the user:

> 当前 Feature 已经归档，流程已全部结束，不需要再创建下一步对话。

For `ok: false`, show the concise error and tell the user:

> 暂时无法确认下一步，当前 Feature 的流程状态可能需要处理。请回到项目界面检查状态或阻断信息，修复后再从看板继续。

When the script fails, do not guess the next skill or force progress from the normal flow.
