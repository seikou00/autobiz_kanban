---
name: autobizdevops-batch-fix
description: 按需修复标准流程中已交付的 Code Batch 或其中的 TASK，并同步相关规格、设计和计划。
---

# /autobizdevops-batch-fix

用户明确要求修复已交付批次时使用。按既有状态读取协议确定 Feature。接手续做时，运行 `hooks/batch_fix.py status` 获取当前修复的 `batchFix.fixId`，用同一 `--fix-id` 继续或恢复。开启修复前，使用 `hooks/batch_fix.py list` 查看可修复批次。用户已明确指定的范围直接进入 `preview`。范围有歧义时，先阅读 [共享提问协议](../references/ask-user-question.md)，再确认 Batch、TASK 和验收条件。

展示 Runner 返回的范围、已有交付和预期同步的产物。接口、规格或验收要求变化时，先确认具体差异。按 [修复流程](references/fix-workflow.md) 开工、验证，Review 通过后交付。按实际回执汇报修复结果、Review 结论、复验建议和产物同步状态。
