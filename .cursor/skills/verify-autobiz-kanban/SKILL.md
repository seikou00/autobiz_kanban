---
name: verify-autobiz-kanban
description: 验证 AutoBizDevOps Kanban 插件的看板 CLI 和技能会话入口。改动项目初始化、工作流模板、状态路由、PRD 交接、节点跳过或回退预览后，用它复现用户操作并留存证据。
version: v1.0.12181
---

# 验证 AutoBizDevOps Kanban

## Launch

在插件仓库内使用 Python 3.7.3 和标准库。先从空目录验证项目创建。

```bash
pluginPath="$(git rev-parse --show-toplevel)"
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" workspace
```

就绪时，`order-export` 处于 `prd_in_progress`，看板节点为 `biz.prd`，继续操作指向 `autobiz-requirement-discuss`。每条路径独立启动并退出，可并行运行。

## Doctor

异常时先在同一终端运行只读自检。核对 `ok=true`、`root`、插件版本和 `standard`、`lean` 两套节点清单。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" doctor
```

## Drive

按[功能地图](features/README.md)选择路径，覆盖对应条目的全部入口。跨路径改动运行全量验证。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" all
```

## Evidence

终端的 `evidence=` 给出本次证据目录的绝对路径，位于 `${pluginPath}/outputs/verify-autobiz-kanban/` 下。

- 用 `summary.json` 核对版本、逐项结果和 `checkpoints` 记录。按步骤在各路径的 `trace.jsonl` 中核对入口、参数、输出、错误与退出码。
- 写入后用独立查询和 `artifacts/` 中的文件复核结果。预览前后对比 `before`、`after` 的文件清单、摘要和修改时间。
- 以实际 CLI 返回和产物为证。新路径沿用公开入口，测试数据限于临时项目，模拟仅限已有的外部系统边界。
- 按「路径及入口｜通过、失败或未覆盖｜观察结果｜证据路径」汇报。前置条件缺失记为失败，附失败命令和原因。区分本地 CLI、宿主界面和外部服务的验证范围。

## Cleanup

成功和失败后均核对 `summary.json` 中的 `cleaned=true`，确认临时工作区已移除且证据仍可读。异常中断时按本次记录的 `workspace` 定位临时目录，保留运行证据。

## Helpers

[验证脚本](verify.py) 支持 `doctor`、`workspace`、`board`、`handoff`、`skip`、`rollback-preview` 和 `all`。单项示例见各功能页。
