# AutoBizDevOps Kanban 验证地图

## Baseline preconditions

按[技能入口](../SKILL.md)设置 `pluginPath` 并运行只读自检。每条路径使用新的项目集合，在 `shop` 下创建标准 Feature `order-export`。无需账户、端口或业务仓库。

## Driving conventions

看板从项目和 Feature 参数进入。技能会话通过 `PLUGIN_WORKSPACE`、`PROJECT_DIR`、`FEATURE_ID` 定位同一个临时项目。每个功能页的命令一次覆盖该页全部步骤。

## Features

| 路径 | 用户操作 | 核心证据 |
| --- | --- | --- |
| [workspace](workspace.md) | 初始化项目、创建和重开 Feature | 空项目、单条记录、重名提示 |
| [board](board.md) | 从项目概览打开标准和精简 Feature，查看继续操作 | 概览、详情与会话路由一致 |
| [handoff](handoff.md) | 补齐 PRD 和 UI 范围，继续到 Specs | 缺件提示、正式产物、节点变化 |
| [skip](skip.md) | 分别通过看板和会话跳过 PRD | 预览、已跳过状态、操作日志 |
| [rollback-preview](rollback-preview.md) | 比较 Specs 回退的两种状态选择 | 目标状态、清理清单、文件快照 |

## Proof and skip reporting

按路径目录中的 `trace.jsonl` 查找功能页列出的步骤。看板证据来自本仓库的 CLI 适配器。回退只覆盖预览。失败时记录具体入口、缺少的前置条件和实际输出。
