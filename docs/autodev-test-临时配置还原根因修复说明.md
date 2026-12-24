# 临时配置还原问题根因修复说明

## 1. 现象

执行 `dev.test` 时，用户在业务仓库的配置文件里加了白名单。测试阶段返回 401；
回头一看，**白名单那几行已经没了** —— 像是被「还原」了。

## 2. 根因

插件里**没有**任何自动还原配置的函数。还原是测试阶段 agent 按技能文档手工做的，
门禁只是事后校验。问题出在**还原基准取错了**：

| # | 环节 | 原来的写法 | 后果 |
|---|---|---|---|
| 1 | 技能文档 | 「收尾逐项还原并用 blob 与 `HEAD` 核对」 | agent 用 `git checkout HEAD -- <配置>` 还原 |
| 2 | 记录字段 | `changes[].beforeSha256` 常被写成 HEAD 版本的哈希 | 门禁把「还原成 HEAD」当成通过 |
| 3 | 版本回归测试基线 | `git worktree add --detach HEAD` | 未提交的白名单不在基线，旧实例同样 401 |

HEAD 里没有用户刚加、还没提交的白名单。用 HEAD 覆盖工作区文件，白名单就跟着
一起没了；服务按被还原后的配置启动，于是测试阶段一直 401 —— 而且从记录上看
不出来（`beforeSha256` 本来就是 HEAD 的哈希）。

## 3. 修复

### 3.1 新增 `board_core/review/tempconfig.py` + `hooks/temporary_config.py`

把 apply / restore 做成一条命令，**快照基准永远是改动前的工作区文件**：

| 子命令 | 做什么 | 关键口径 |
|---|---|---|
| `apply --file <配置> --new-content-file <内容>` | 先给当前工作区文件做快照（备份放仓库外），再写入临时内容 | `beforeSha256` 取工作区，不取 HEAD |
| `apply --file <配置> --before-file <备份>` | 文件已经手工改过了，补登记 | 必须给改动前备份，不允许拿 HEAD 版本冒充 |
| `restore` | 只在文件仍是改后的样子时写回快照，记 `restoredSha256` | 文件之后又被改过 → **拒绝覆盖** |
| `restore --reconciled <配置>=<合并后文件>` | 人工合并后交回 | 合并内容与改后内容一致时拒绝 |
| `status` | 打印记录 + 门禁判定 | 只读 |

记录仍写 `review/temporary-config.json`，新增字段：

- `afterSha256` —— 临时改动后的哈希；
- `restoredSha256` —— 还原后的哈希（`--reconciled` 时可以不等于 `beforeSha256`）；
- `beforeBackup` —— 改动前快照的仓库外路径；
- `beforeSource` —— `worktree`（apply 当场取）/ `backup`（手工补登记）；
- `beforeDiffersFromHead` —— `true` 表示快照含 HEAD 没有的工作区改动（白名单之类），
  还原不会丢。

### 3.2 `board_core/review/config_guard.py`

只读校验，**从不还原文件**：

- 新格式按 `restoredSha256` 逐文件重算，且要求 `restoredSha256 != afterSha256`
  —— 光写个字段、临时改动还在文件里，不算还原；
- `afterSha256 == beforeSha256` 视为无效记录（等于没改）；
- 旧格式（没有 `restoredSha256`）仍按 `beforeSha256` 兼容，但会出一条提示：
  旧流程可能用 HEAD 覆盖过未提交改动；
- 补登记且备份与 HEAD 一致时也提示：备份里没有工作区未提交改动，还原会丢。

### 3.3 技能文档

去掉「用 blob 与 `HEAD` 核对」的说法，改成脚本口径，并明确
**禁止 `git checkout HEAD -- <配置>`**：

- `skills/autodev/autodev-test-runtime/SKILL.md`
- `skills/autodev/autodev-test-runtime/references/runtime.md`
- `skills/autodev/autodev-test-verify/SKILL.md`（收尾顺序里先 `restore` 再 `evidence_check.py`）
- `skills/autodev/autodev-test-verify/references/evidence.md`
- `skills/autodev/autodev-test/SKILL.md`（Done When）

## 4. 回归测试

`tests/test_review_gates.py::TemporaryConfigTests` 钉住判定分支：

- HEAD 没有白名单、工作区有 → 还原后白名单还在；
- apply 记录 `beforeDiffersFromHead=true`，备份在仓库外；
- 用户在临时改动之后又改过 → 拒绝覆盖，报
  `user-modified-after-temporary-change`；
- `--reconciled` 合并后交回 → `restoredSha256 != afterSha256`，门禁通过；
- 只写 `restoredSha256 = afterSha256` → 门禁硬拦；
- 旧格式记录兼容但出提示；
- 补登记只认改动前备份；`approvedBy=agent` 被拒。

## 5. 第二批：别让未提交配置在别处再丢一次

### 5.1 版本回归测试基线看不到未提交配置

`board_core/review/abcompare.py::uncommitted_config_changes` 在版本回归测试开跑前用
`git status --porcelain` 找出工作区里**未提交的配置文件**（`application*.yml` /
`bootstrap*.properties` / `*.config.*` / `.env` 等，按文件名判断），
`hooks/ab_compare.py` 会：

- 在控制台明确提示「基线（HEAD）里没有它们」；
- 把清单写进 `review/evidence/differential-test.json` 的
  `uncommittedConfigNotInBaseline`（所有出口都带，含前置失败）。

只报事实、不改基线语义（新旧只差代码）：需要两侧都生效就先提交，或用启动覆盖参数。

### 5.2 prepare 不再整段替换认证段

`hooks/prepare_test.py::_merge_user_context` 对 `auth.signature` /
`auth.headersFromEnv` 从「整段替换」改成 `_merge_mapping` **按 key 合并**：

- 上下文里的同名 key 覆盖（用户后来改口径仍然生效）；
- `test-targets.json` 里手工加的其它条目（额外 header、白名单）保留；
- 非 dict 值不再覆盖已有 dict（避免把结构冲成字符串）。

## 6. 回归测试（第二批）

- `AbBaselineConfigTests`：未提交的 `application*.yml` 被点名、干净仓库为空、
  非配置文件忽略、文件名判定；
- `PrepareUserContextMergeTests`：headers/signature 按 key 合并、同名 key 覆盖、
  非 dict 不冲掉原结构。
