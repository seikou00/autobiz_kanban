# Claw 插件 UTest 最终落地方案

日期：2026-11-09。状态：待实施的设计契约；本文新增不代表测试已重新开启。

## 1. 最终决策

保留现有 Code → Review → Test → Delivery 的 Batch 架构、原生 Git Worktree、证据机制和固定 Workflow。将 UTest 改成“消费已验证模块基线的有限验证阶段”。环境首次建设独立执行，日常 Batch 不再安装框架、修改依赖版本或搜索兼容组合。

第一版部署形态为 Claw 插件 + Python Runtime + 现有 Bash 执行通道，不新增常驻服务、数据库、Docker、Kubernetes 或另一套 Agent 平台。Docker 只是未来可选执行后端。后端先上线 Maven 轻量单元测试；前端只接入已有可运行测试入口的模块；复杂 Spring/数据库集成与 E2E 各自保持独立策略。

本方案同时处理三个问题：环境重复建设、测试执行与修复过重、超时后无法收口。插件升级默认保持测试关闭，不能安装后突然改变现有交付门禁。

## 2. 已确认的现状与约束

- `plugin.json` 当前版本为 1.1.5，声明 skills、hooks 和 MCP；插件包包含 agents、workflows、hooks、board_core。
- `workflow_launcher.py` 将固定 Workflow 发布到 artifact workspace 的 `.cmbdevclaw/workflows/<feature>/`，保存 runtimeContractDigest；执行身份和代码仓库来自现有 codeWorkspaces 映射。
- 固定 Workflow 当前通过 `--skip-tests` 跳过所有 lane 的 UTest，并通过 `--skip-e2e` 跳过最终 E2E。前端禁用还存在于 stage runtime 中。恢复必须同时调整入口、提示、guard、gate 和聚合，不能只删除一个参数。
- 已有 UTest prepare/preflight/Bash/watch/record、有限修复、共享诊断、close-test 的 durable 封存/登记/释放协议，应复用。
- 环境声明和诊断主要在 feature 内共享；`ready` 主要反映依赖声明，不证明真实执行可用。
- 当前 gate 允许 test deferred 后进入未验证候选，不能直接承载 required 模式。
- 插件 Python 控制命令使用 Claw 托管后台任务并等待同一 task_id；业务编译/测试通过前台 Bash 执行。新功能遵守这一协议。
- 当前代码证明的是工具边界协作停止，不证明 Claw 能取消整个 Agent 及其进程树。JS sandbox 也不能任意使用宿主计时器；时钟、预算与状态计算继续由 Python Runtime 负责。

## 3. 职责划分

| 组件 | 职责 |
| --- | --- |
| Claw | 承载 Workflow、Agent、执行工具及生命周期；提供实际可用的中断/超时能力 |
| 固定 Workflow | 调度现有阶段、传递结构化身份与策略、接收终态、继续无依赖 Batch |
| Python Runtime | 基线注册、缓存、预算、进程监督、状态分类、Evidence、收口和 gate |
| 环境准备技能 | 在独立准备任务中选择一次兼容配置、修改测试设施、运行真实基线并发布配方 |
| Test Agent | 读取实现交接、复用/补行为测试、执行准确命令、有限修复；不建设环境 |
| 模块配置 | 声明工具链、测试入口、测试资产边界、已验证能力与结果格式 |

确定性工作集中在 Runtime。平台没有直接 command 节点时，沿用一个受限控制 Agent 调用一个 Runtime 入口，不声称实现了零模型控制调用。

## 4. 文件和数据归属

### 4.1 插件安装目录

只保存代码、schema、默认策略、技能和模板。禁止把业务配置、缓存、测试日志写进安装目录，避免重装或升级丢失。

### 4.2 业务仓库：可版本管理的测试配方

新增约定 `<repo>/.autobiz/testing.json`，以及模块内真实的测试配置、依赖与基线测试。所有路径相对仓库根，Runtime 解析到当前 Worktree；不保存机器绝对路径、私服密码或临时目录。

配方不是 Plan。Plan 继续描述业务结果、AC、testPoints 和验证意图；不要求用户为了运行测试修改 Plan 的模块或命令字段。

配方示意（新增 schema，尚非现有可执行配置）：

```json
{
  "schemaVersion": "autodev.testing.recipe.v1",
  "modules": [{
    "id": "order-service",
    "root": "services/order",
    "runner": "maven",
    "executable": {"kind": "path", "name": "mvn"},
    "toolchain": {"javaMajor": 8},
    "capabilities": ["junit4", "mockito-instance"],
    "baselineTargets": ["OrderValidationTest"],
    "testCommand": {
      "argvPrefix": ["-B"],
      "targetOption": "-Dtest=",
      "goals": ["test"]
    },
    "testRoots": ["src/test/java"],
    "reportFormat": "surefire-junit-xml",
    "reportGlobs": ["target/surefire-reports/TEST-*.xml"],
    "externalServices": []
  }]
}
```

命令以 argv 结构生成，不对任意 shell 字符串做模板替换。目标来自当前 assignment；测试必须非 watch、非交互。Maven wrapper、reactor 依赖和 legacy JUnit 都由准备阶段验证后记录，不能假定示例适合所有项目。不要默认加 `-o`、`-am` 或忽略零用例选项。

### 4.3 Artifact workspace：策略、共享运行凭据和审计

```text
<artifact>/.autobizdevops/
  testing-policy.json
  .testing/
    repositories/<repositoryId>/
      baselines/<environmentKey>.json
      diagnostics/<diagnosticKey>.json
      claims/...
      bootstrap-runs/<bootstrapId>/...
  features/<feature>/.parallel-runs/<run>/
    manifest.json
    utest/<batch>/...
```

共享范围首先是同一 artifact workspace 中，同一物理仓库跨 feature、run、Batch。repositoryId 复用 Git common-dir 身份；同名仓库不能共用凭据。不同 artifact workspace 第一版不共享索引，不宣称机器全局复用；构建工具自身依赖缓存仍可共享。

沿用已有 feature evidence 文件，不搬迁旧记录。旧 feature 缓存只可作为提示；缺少真实基线证明的历史 ready 不迁移为 verified。

## 5. 单一策略与模式

新增 `testing-policy.json` 是交付门禁唯一权威来源；业务配方只描述执行能力，Test Agent 无权修改门禁。插件默认值为 off；模块覆盖优先于 lane 默认值，优先于全局默认值。新 Run 启动时解析并冻结完整策略与 digest；恢复保持原策略、计数和 deadline。

```json
{
  "schemaVersion": "autodev.testing.policy.v1",
  "defaultMode": "off",
  "laneDefaults": {"backend": "off", "frontend": "off"},
  "moduleOverrides": {
    "backendRepo:order-service": {"mode": "observe"}
  },
  "e2e": {"mode": "off"},
  "maxConcurrentTestCommands": 1,
  "budgets": {
    "baselineCheckSeconds": 60,
    "queueSeconds": 120,
    "firstExecutionSeconds": 300,
    "stageSeconds": 900,
    "commandSeconds": 300,
    "closureSeconds": 60,
    "testRepairs": 1,
    "sourceRepairs": 1
  }
}
```

这些是轻量、已预热单测的首轮配置，不是性能承诺。独立 bootstrap 总预算建议 20 分钟、安装命令最多 10 分钟；冷环境不占用日常 test 的预算。Claw 执行通道必须能够承载对应命令时长，否则在启动前报 capability 缺口，不通过重复重启命令规避工具时限。

| 模式 | 执行与放行 |
| --- | --- |
| off | 不启动 Test Agent，真实记录 skipped，按现有非测试门禁交付 |
| observe | 有基线才运行；测试或环境失败记录未验证问题，收口完成后允许交付；不自动启动生产修复 |
| required | 必须获得当前提交真实测试通过；失败、环境缺失、超时、零用例、未覆盖必测意图均阻断候选推广 |

多模块 Batch 对各 target 分别解析策略；任一 required target 未通过，整个 Batch 不能交付。未能定位的 required 验证不能默认为 off。模式控制是否放行，绝不改变事实结果；observe 失败仍是失败。

E2E 策略独立冻结。本期保持 off，不把“日后可能跑 E2E”作为放行 required UTest 失败的理由。重开 E2E 必须另外验证部署、数据和浏览器环境。

## 6. 独立模块环境准备流程

新增插件技能 `autodev-test-setup`，支持自然语言“准备某仓库/模块测试环境”。首次准备是一次独立工程任务，不发生在正在运行的 Batch 内。

1. 解析真实仓库、模块和执行机器，读取现有构建配置、已有测试及实现约束。
2. 运行 doctor：检查 Python、Git、Bash、JDK/构建工具、目录权限、报告解析能力以及 Claw 执行限制；检查具体工具版本，不能只检查命令存在。
3. 为明确的基准 SHA 建立受管理的 bootstrap Worktree。对同仓库模块同一准备输入只允许一个有效 producer，其他调用返回已有任务位置，不启动重复 Agent。
4. 优先运行已有相关测试。缺少测试设施时，选择一种与现有工程兼容的最小方案；JUnit4 保持 JUnit4，不因模板引入 Spring Boot 或升级生产平台。
5. 测试依赖、配置、fixture、基线测试和配方作为普通可审查变更封存。旧 POM 语义 guard 可复用，新增显式 bootstrap 身份；不能伪装成活动生产 TASK 或直接写主 checkout。
6. 使用既有 Bash preflight/执行/登记机制建立 bootstrap 绑定。原接口依赖 TASK 的部分需抽出可复用命令记录层，再适配 bootstrap 身份，禁止伪造 TASK ID。
7. 至少一个真实、稳定的测试实际执行成功，记录用例数、工具版本、构建指纹、报告和日志。结果为 verified 基线能力，不能算作未来 Batch 的业务 PASS。
8. 测试基线变更通过正常仓库交付路径进入目标基线。正在运行的旧 Worktree 不自动获得这些变更；只有包含相同配方和配置的新 Worktree 才可复用。
9. 新建一个干净 Worktree 再验证一次入口，证明成功不依赖 bootstrap 工作树残留的 target/node_modules/临时文件。

前端包安装仍可能需要在每个新 Worktree 做确定性 materialize，例如基于锁文件和包缓存安装；这不是环境重新设计，但必须单独计时、受限执行。禁止共享可变 node_modules 或复制旧 target 作为当前编译证明。第一版前端恢复以这项能力实测可用为前提。

bootstrap 失败返回明确类别与日志；凭据、网络、工具版本等原因不触发无限框架替换。同一输入失败设置有限冷却，外部环境变化或显式重试才再次运行。

## 7. 基线状态、缓存与失效

基线状态独立于测试阶段：`missing → preparing → verified`；变化后为 `stale`，失败为 `failed`。原 inspector 的 ready 兼容保留为声明提示，新增 `baselineStatus` 和 `executionVerified`，gate 不读取旧 ready 当作执行证明。

environmentKey 至少覆盖：仓库身份、模块、配方、相关父 POM/BOM/锁文件/构建设置、wrapper 与插件配置、实际 JDK/构建工具版本、OS/架构、影响构建的环境设置、测试基础设施文件、基线测试及其依赖源码指纹。可先保守失效，后续再优化粒度；不能只 hash 模块 POM。

普通生产源码改动通常不需要重新下载依赖或重建测试设施，但当前测试仍必须真实编译并执行。构建配置或基础设施变化不应在普通 test 内重新 bootstrap，返回 stale，交给准备任务或声明该变更的独立基础设施交付。

共享缓存只包含可验证的环境能力、依赖诊断和只读事实；测试执行结果不跨 Batch 复用。引用工作树本地输出的 classpath 不能直接移植。SNAPSHOT、动态依赖采用 TTL/显式 dependency revision，不能永久缓存。设置摘要不包含明文凭据。

共享 producer 使用短锁、过期 claim 和 generation fencing，探测和模型工作不持锁。两次等待后仍不可用可结束当前 observe 检查；required 标记环境等待/阻塞，不重启相同准备命令。

## 8. 日常 Batch 的确定流程

```text
生产实现（保留后端 compile-only）
 → 独立 Review
 → review-checkpoint / prepare-test
     ├─ off → skipped → delivery
     ├─ 基线缺失/失效 → 记录环境结果 → 按模式 gate
     └─ 基线有效 → Test Agent
          → 复用交接与已有测试，补缺失断言
          → preflight → Bash 执行 → register
          → 有限修复或结束
 → close-test（封存 → 记录 → lease 释放）
 → gate → settle-delivery → 原候选推广流程
```

prepare-test 一次返回完整 assignment：模块、环境凭据、实际命令模板、已有测试、测试意图、源提交/内容摘要、测试资产边界、策略、剩余预算和恢复游标。不要新增“先分析整个项目”的 Agent。

日常 Test Agent 不允许改 POM、依赖锁文件、runner 配置或安装新框架，只修改分配范围的测试资产；这些变化归 bootstrap。presets 保留为已验证能力中的建议，关键词不得自动触发新的环境建设。

针对 target 执行一次准确命令；只有新改动、失败或明确未覆盖行为才扩展范围。固定命令可以包含模块测试编译，不能为了避免重复编译而跳过当前测试所需的编译。

Runtime 的真实结果包含：sourceCommit、sourceDigest、testDigest、recipeDigest、environmentKey、targetIds、精确 argv/cwd、启动/完成时间、退出码、tee 退出码、当前新生成的报告、用例数和日志摘要。新鲜度不能只依赖 mtime，要绑定 attempt，并排除旧报告/不相关 suite。

PASS 必须同时满足：命令与日志捕获成功、实际目标用例执行、必测意图已有对应证据、源码/测试/环境身份一致。全跳过、零用例、未知结果、仅安装成功、仅编译成功均不算 PASS。

## 9. 失败、修复与门禁

结果事实使用明确类别：`passed / assertion_failed / test_error / environment_blocked / timed_out / execution_unknown / skipped`。生命周期另用 `pending / running / stopping / closing / closed / quarantined`，不把事实结果与调度状态混用。

| 失败 | 操作 |
| --- | --- |
| 环境缺失、依赖解析失败、基线 stale | 不重装环境；记录原因和准备任务入口 |
| 测试自身错误 | 同 target/argv 最多修一次，记录前后测试 diff，不得删断言洗绿 |
| 生产断言失败 | observe 只记录；required 经现有 validator 确认 source bug 后最多一次受控 Rework |
| 结果登记失败 | 保留原输出，重试登记；不再次启动测试 |
| 超时/执行状态未知 | 停止新工作，进入停止与收口协议 |

修复次数和总 deadline 持久化，不因 Agent 重启、lease 更新、恢复或重新 prepare 重置。生产修复会使旧源码 Evidence 失效，必须复验。沿用现有受控生产修复权限和审查契约，不在测试优化中隐式放宽。

修改 gate、candidate build/promote、settle-delivery、final verify、evidence aggregate 的全部入口，使它们读取冻结策略。新协议 Run 的旧 `--skip-tests` 参数不得覆盖 required；对不兼容调用明确拒绝。未覆盖全部 required target 的局部 PASS 不能推进交付。

observe 下只在已有资产封存且执行者退出后允许未验证交付。测试资产如果存在编译错误或无法封存，应隔离测试变更并明确记录，不悄悄丢弃或把可能破坏后续构建的文件混入交付；第一版可直接阻塞该 Batch 等待恢复，不能自动推断安全回退。

## 10. 超时与 Claw 生命周期：必须实际验证

“有 timeout 参数”不代表执行者已经停止。第一版继续复用原 Batch Worktree，因此未停止的测试 Agent 仍可能写工作树；不可一边让它运行，一边释放 lease、封存、推广或重用工作树。

启动顺序：获得测试执行配额 → 固化 attempt 和 deadline → 启动 Agent。排队有独立上限；不占用测试命令配额等待模型写测试。全局默认最多一个真实测试命令并发（非一个 Batch），同模块初始化单 producer；之后依据 CPU、内存和实测调高。配额等待超时不消耗修复次数，也不产生 PASS。

超时处理：

1. Runtime 写入 stopRequested，禁止该 attempt 新命令和新写入；记录 owner/代次、工具任务 ID、PID/进程组及进程启动身份。
2. Runtime watchdog 终止自己监督的测试进程树，保留日志、退出状态和报告；必须核验进程身份，不能只凭可能复用的 PID 杀进程。
3. Workflow 调用经实际确认的 Claw 取消/结束能力，并等待明确 stopped 结果。具体 API 由宿主适配器实现，不能在设计中假定某个 cancel 函数已经存在。
4. 确认无活动写入者后，Runtime 以受限 recovery 身份恢复已有 close-test 的封存、登记、释放，不依赖原 Agent 自觉继续工作；恢复身份只能处理该 attempt 的闭合，不能修改业务代码。
5. 封存/登记步骤持久化并幂等，超时有 60 秒独立收口预算。收口失败记 closure_pending，返回调度器，不进入无期限 task_output 等待。

如果 Claw 只能协作停止，或在期限内不能证明 stopped：记 `quarantined/execution_unknown`，保留 lease/资源隔离信息，不推广该 Batch、不删除工作树、不自动重启写入者。其他无依赖 Batch 继续；最终 Workflow 返回带恢复入口的未完成状态，不永久等候。

这会导致有依赖的任务暂时不能继续，是正确的可见阻塞，不能承诺纯插件在缺少宿主取消能力时还能保证自动完成。若真实 Claw 中连挂起 Agent 调用都无法有界返回，该宿主不通过自动 UTest 能力验收，默认保持 off；需补宿主能力或后续采用可隔离的独立测试工作树设计。独立测试工作树不是第一版暗中引入的额外复杂度。

doctor 需要用临时任务验证：托管后台回执/同 task_id 轮询、前台 Bash 长命令、Agent timeout 是否返回、取消后是否仍写文件、子进程树终止、插件 Hook 是否覆盖写入工具。记录能力实测结果与 Claw 版本；不得只凭静态配置标记可用。

## 11. 实现文件清单

| 文件/模块 | 变更 |
| --- | --- |
| 新增 `hooks/utest_config.py`、schema | 配方、策略解析、优先级、严格校验、冻结摘要 |
| 新增 `hooks/utest_baseline.py` | doctor、inspect、bootstrap 身份、验证登记、发布、失效、共享 claim |
| 新增 `skills/autodev/autodev-test-setup/` | 独立环境准备技能及 Maven/既有前端入口参考 |
| 新增 `hooks/utest_host.py` | Claw 能力回执和宿主适配边界，不伪造平台 API |
| `utest_policy.py`、`utest_control.py` | 分阶段预算、持久计数、停止、闭合恢复与隔离 |
| `utest_runtime.py`、`run_utest_command.py` | 消费 verified 基线、结构化命令、执行配额、真实用例证明、保留原输出补登记 |
| `inspect_test_environment.py`、`utest_presets.py` | 声明与执行能力分离；只在已验证能力集合内推荐 |
| `engineering_environment.py`、缓存模块 | 复用身份/诊断逻辑，新增跨 feature 的基线索引，不改写历史 Evidence |
| `utest_assignment_router.py`、prompt augment、test-engineer | 交接完整上下文，移除日常环境建设职责 |
| `parallel_batch_stage.py` | 基于策略 prepare-test、严格 gate、结果与生命周期、幂等 close/recover |
| scheduler/dispatch/runtime/lifecycle | 排队、终态、blocked 依赖、隔离、恢复和配额回收 |
| delivery/merge train/integration/final verify/aggregate | 全部交付入口校验 required，无隐式 skip 绕过 |
| code execution / runtime artifact / test environment / deadline guards | 明确 bootstrap 与普通 test 权限；关闭状态写入阻断；受限恢复授权 |
| `workflows/code-batched-execution.workflow.js` | 恢复有条件 Test Agent 调用，统一策略，去掉新 Run 硬编码 skip，控制失败有界返回 |
| `workflow_launcher.py`、`engineering_contract.py` | 策略/能力预检、协议版本与文件摘要、旧 Run 兼容 |
| `board_core` 状态与配置/报告 | 显示模式、准备/排队/执行/收口、原因、耗时、真实覆盖及恢复入口 |
| `plugin.json`、打包脚本、文档 | 版本升级、完整性校验、同步过时说明、迁移说明 |

新增 CLI 名称属于实施目标；实现时提供 schema 和契约测试后才进入 Agent 命令目录。避免只更新 Prompt 而遗漏 Runtime 和 guards。

## 12. 升级、发布与回滚

1. 建议作为下一个插件小版本发布；源码与发布包同步包含新 skills/hooks/agents/workflow/schema。
2. 扩展 runtime_contract 覆盖新增文件。打包后解压到临时目录，验证所有入口可导入、配置 schema 可读、合同 digest 完整、Workflow 可被 sandbox 检查。
3. 在实际 Claw 安装包执行 doctor，记录插件实际路径、版本、Workflow hash、Hook 版本、Python/JDK/Maven 和宿主能力，防止运行旧包。
4. 旧 Run 缺少新协议标识时保持原跳过策略，不在中途重新开启测试；已有历史测试运行保留原 deadline/预算。新配置只影响新 Run。
5. 流水线执行期间不原地替换插件文件。优先在无活动 Run 时升级；若 Claw 支持并存不可变版本目录则绑定具体版本。发现 digest 变化应停止推进并报告版本不一致，不能混跑旧 Workflow 与新 guard。
6. 回滚新 Run 策略到 off；先停止并收口活动测试，不能通过切 off 将正在运行的 test 直接改为 skipped。保留失败、日志、测试资产和基线历史；降级插件前结束不兼容 Run。
7. 不把插件缓存或运行状态放入 ZIP，不把私服凭据打包；业务配方与基线代码独立随业务仓库交付。

## 13. 分批实施与验证

### A. 先建立配置与真实基线，测试仍关闭

实现配置/schema、共享目录、doctor、bootstrap、基线真实执行和干净 Worktree 复验。选择一个实际后端业务模块，确认一次准备后可以复用；不使用临时假 Maven 脚本来证明真实业务环境可用。

### B. 恢复单模块 observe

接入 prepare-test → Test Agent → close-test；实现预算、报告、暂停/失败终态和宿主停止适配。先最大一个测试命令并发，所有其他模块 off，E2E off。

### C. 必测门禁与恢复可靠性

实现 required 的所有交付入口约束、source repair、重启恢复、配额和 lease fencing。真实 Claw 停止能力验收通过后，该模块切 required。

### D. 扩大覆盖

按模块逐个建立基线；前端优先已有 runner，验证锁文件安装与 Worktree materialize。复杂静态依赖、Spring 集成、数据库与 E2E 分批建设，不在第一阶段同时开启。

每个阶段都可交付独立插件版本，未完成能力保持关闭；不先全面恢复再补停止和门禁。

### 必须通过的验收

| 场景 | 期望 |
| --- | --- |
| 同仓库多个 feature/Batch，配方环境未变 | 复用 verified 能力，不重复设计/安装框架；实际当前测试照常执行 |
| 新 Worktree | 不依赖旧 target/临时文件；入口在干净目录可运行 |
| 工具链/父 POM/锁文件/测试配置变化 | 基线失效；不错误命中 |
| 环境缺失/私服不可达 | 明确 environment_blocked；无版本矩阵搜索；observe/required 按策略处理 |
| 用例为零/全跳过/旧报告/仅构建成功 | 不能 PASS |
| 测试失败、测试修复耗尽 | 有界结束；required 不允许任何候选入口绕过 |
| 登记失败后恢复 | 仅登记原输出，不重复执行 Maven |
| 超时且进程带子进程 | 实际停止进程树；日志和超时事实保留 |
| Claw 不能确认 Agent 退出 | quarantine，禁止封存推广/重用目录；其他独立 Batch 可继续 |
| close-test 中断于每个持久化边界 | 可恢复，无重复执行，无丢失资产或重复交付 |
| 并发准备/旧 token/插件升级 | 单 producer、旧 owner 无权写终态、版本冲突明确可见 |
| off / observe / required 与混合模块 | 结果真实性与 gate 矩阵一致 |
| Windows Git Bash、中文/空格路径 | cwd、argv、tee、退出码、PID 映射和杀树均真实验证 |

回归覆盖现有 UTest runtime、stage、scheduler、guard、delivery、merge、evidence 与 launcher 测试。模拟测试验证状态协议；真实 Claw + 实际业务模块验证宿主和环境能力，两者不可互相替代。

首轮试点指标：至少 10 次覆盖正常/失败/恢复的运行；环境未变时重复 bootstrap 为 0；所有运行在预算内结束或进入明确隔离终态；已预热轻量模块首次测试目标在 5 分钟内开始。分别统计排队、环境检查、写测试、编译/执行、收口、模型调用数和缓存命中率，不用一个总耗时掩盖瓶颈。

## 14. 交付物与完成定义

最终交付包括：升级插件包、模块测试配方 schema 与策略 schema、独立准备技能、真实业务模块基线变更、按模式恢复的 Workflow、可恢复执行与收口、准确看板/报告、升级回滚说明、插件回归结果、真实 Claw 验收记录。

完成标准是实际业务模块能够在 Claw 内稳定复用基线，测试失败和超时也能有界返回且不错误放行；不能只以 Python/Node 回归全绿或新增一个 Test Agent 作为完成。

## 15. 参考依据

- Aider 固定测试命令和可选自动测试：https://aider.chat/docs/usage/lint-test.html
- SWE-agent 将环境配置简化为预装依赖镜像：https://swe-agent.com/latest/installation/migration/
- mini-SWE-agent 的局部复现/修改/验证循环：https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/config/default.yaml
- OpenHands 自定义执行环境：https://github.com/OpenHands/docs/blob/main/openhands/usage/advanced/custom-sandbox-guide.mdx
- SWE-bench 独立评测和真实测试结果判定：https://www.swebench.com/SWE-bench/api/harness/

上述是设计借鉴。本文的数据结构、权限、门禁、预算和 Claw 适配均是针对本插件提出的实施方案，不宣称来源项目已提供可直接复制的插件实现。
