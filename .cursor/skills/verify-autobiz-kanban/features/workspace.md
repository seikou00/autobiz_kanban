# 初始化项目与创建 Feature

项目负责人新建项目并开始一项需求，重开项目时可以继续原来的工作。

## Sub-features

- `create-project` 与 `empty` 检查新项目。
- `create-feature` 创建默认路线的 Feature。
- `reopen`、`duplicate` 与 `records` 检查已有数据和重名提示。

## How to get to it (user POV)

在项目集合新建 `shop`，进入项目新建 `order-export`，再重开项目并尝试创建同名 Feature。

## Driving it with verify.py

Preconditions: 项目集合为空，`shop` 目录已建好。

```bash
python3.7 -B -X utf8 "${pluginPath}/.cursor/skills/verify-autobiz-kanban/verify.py" workspace
```

- **初始化**　`createProject` 后，全量读取的 `workspace` 指向当前 `shop`，`records` 为空。
- **创建**　`createFeature` 后出现 `features/order-export/`，继续操作为 `autobiz-requirement-discuss`。
- **重开与重名**　再次初始化保留原数据。同名创建退出码为 1，错误包含 `已存在` 和名称。重读只见一条 `standard` 记录，仍为 `prd_in_progress`。

## Gotchas

- 缺少项目目录时，初始化会在创建 Feature 前失败。
- 同名失败需要同时核对原记录和文件快照。
