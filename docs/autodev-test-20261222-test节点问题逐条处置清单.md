# test 节点问题逐条处置清单（2026-12-22）

- 来源：`test_prepare.md` / `test_runtime.md` / `test_verify.md` / `test_review.md` / `test_e2e.md`
  五份现场记录，共 **76 条**。
- 记录产出的插件根是另一台机器上的 `C:/Users/80319179/.cmbcoworkagent/plugins/AutobizDevOps_Plugin_Kanban_fullstack`，
  本清单按 **本仓库 `D:/workspace/auto/20261210/AutobizDevOps_Plugin_Kanban_fullstack` 的实际代码**逐条核实后再定处置。
- 本轮的前提约束：**被测项目不在本机**。插件**不引入远端执行通道** ——
  构建 / 服务 / 端到端在本机跑不到时，一律**如实记为阻塞并留证据**，不允许出现
  「什么都没测却判通过」。

## 处置口径（先说清，避免逐条看时对不上）

| 口径 | 含义 |
|---|---|
| **插件已改** | 本轮改了插件代码或文档，坑不再复发 |
| **插件已加防护** | 插件没法替被测工程改，但会在更早的地方**查出来并说清楚**，不再静默放行 |
| **工程侧待改** | 要被测工程/前端仓库改（不在本插件范围），已写清改法与验证方式 |
| **环境/外部服务** | 依赖 dev 环境、网关、数据库、凭据等，本插件无法解决；已写清识别方式与如实记录方式 |
| **现场已绕行** | 现场当时已人工绕过；本轮把它固化成插件或文档的一条规则 |

## 一、test.prepare（准备阶段）共 13 条

| # | 现象 | 归因 | 本次处置（落点） | 状态 |
|---|---|---|---|---|
| 1 | `write_file` 覆盖不了已存在的 `test-context.json` / `test-plan.md` | 工具语义 | 文档已写明「整体替换走 `write_artifact.py`」；不改插件行为（工具语义不是插件能改的） | 现场已绕行 |
| 2 | `impact_analysis.py` 单次超 60 秒被 kill（exit 124） | 脚本行为 | 影响分析缓存从 `prepare_test.py` 挪到 `board_core/review/impact.py::cached_compute_impact`，**独立钩子与准备阶段共用同一份缓存**（键 = 两仓库 git 指纹 + scope/targets 内容）；`skills/references/command-execution.md` 把该命令列入「走后台」清单并标注预期耗时 | 插件已改 |
| 3 | 缺口已消解却仍反复出现在清单里 | 数据口径 | `prepare_test.py::_merge_gap_answers` 新增：上一轮已 `confirmed` 的缺口**移出 `gaps`、进 `resolvedGaps`**（带 `resolvedBy`），后续节点不会再误读成「还没定」 | 插件已改 |
| 4 | 手工编辑 `test-targets.json` 造成 JSON 损坏 | 脚本行为 | 文档要求改完立即做一次 `json.load` 结构校验；插件侧写入一律走 `write_artifact.py`（原子写 + 格式化） | 文档已写明 |
| 5 | `preflight_check.py` 只认 `page` / `menu`，不认 `name` / `menuPath` | 工具语义 | 校验器增加**别名兼容**（`name`→`page`、`menuPath`→`menu`）；同时在 `test-prepare/references/workflow.md` 写清 `affectedPages` 的**最小必填键**（`page`/`menu`/`route`/`apis`） | 插件已改 + 文档已写明 |
| 6 | 前端 dev 代理指向线上网关，打不到本地后端 | 环境依赖 | 插件侧：代理 target 仍是**探测候选**，需用户确认（`frontend.proxy.confirmed`）。本轮无法替用户改前端配置 | 环境/外部服务 |
| 7 | JUnit4/JUnit5 混装，静态判不准「能不能被发现」 | 环境依赖 | 保持现状（准备阶段给命令让人实测确认）；结论写进 `test-targets.json` 的 `backend.junitDiscovery.verdict`，脚本只认枚举值 | 插件已加防护 |
| 8 | 全量 `mvn test` 有与本次无关的既有失败 | 环境依赖 | 插件侧范围本就只给**改动相关**的命令（不给全量跑法）；「明确不测」写进 `test-plan.md` | 现场已绕行 |
| 9 | 登录方式、真实页面菜单静态探不出来 | 数据口径 | 同 5：别名兼容 + 最小必填键文档 | 插件已改 |
| 10 | 脚本按「前端零改动」预跳过 `test.e2e`，与用户选择相反 | 数据口径 | 保持「用户显式选择优先」的现有口径（`test-context.json.testNodes` 覆盖脚本默认）；本轮补写文档说明两者关系 | 插件已加防护 |
| 11 | 认证口径无法静态补齐（token/私钥执行期现场给） | 数据口径 | 文档补齐 `backend.auth.signature` 的写法（算法 + 字段位置 + 来源 + 参考实现），并明确「写获取方式，不写值」 | 文档已写明 |
| 12 | 启动候选 jar 名与真实产物不一致 | 脚本行为 | `repoexplore.py` 新增 `_maven_coordinates()`：**先摘 `<parent>` 块**再取本工程 `artifactId`，按 `finalName` → `artifactId-version` → `artifactId` 拼 jar 名；文档要求起服务前核对 `target/` 真实产物名 | 插件已改 |
| 13 | 子代理结论与主 agent 核对有偏差 | 子代理协作 | 保持「子代理只读 + 主 agent 复核后才落盘」的既有硬约束（`review/evidence/parallel-preparation.json.corrections`） | 插件已加防护 |

## 二、test.runtime（运行时）共 12 条

| # | 现象 | 归因 | 本次处置（落点） | 状态 |
|---|---|---|---|---|
| 14 | 组合命令（`cd &&`、管道、`2>&1`）被宿主拒绝 | 工具语义 | `skills/references/command-execution.md` 已是硬规则（一条命令一件事）；本轮补 `impact_analysis.py` 的后台执行说明 | 文档已写明 |
| 15 | `mvn -q -DskipTests package` 的 `-q` 被吞、`package` 被换成 `compile` | 工具语义 | 现场绕行方式（命令写进 `.runtime/ab-command.txt`，脚本读整串）已写进运行时文档；插件侧版本回归测试支持 `--command` 传整串 | 现场已绕行 |
| 16 | 早期探针 401：JWT 已过期约 2 天 13 小时 | 外部服务 | 凭据只走 `headersFromEnv` / `headersFromFile` / `${FILE:...}`，**不落产物**；过期由探针分类为 `token-expired` | 环境/外部服务 |
| 17 | 早期探针 401：缺请求体签名 | 外部服务 | 文档补 `auth.signature` 口径（算法 + 字段位置 + 来源 + 参考实现）；插件侧不代算签名 | 环境/外部服务 |
| 18 | 本节点改 `test-targets.json` 被 `NODE_ARTIFACT_OWNED` 拦 | 工具语义 | 产物归属不变（本节点无权写他节点产物）；**缺什么由 `test.prepare` 一次补齐**（本轮补 `buildArtifacts` / `launchFromArtifact` / `headersFromEnv` 的文档口径） | 插件已加防护 |
| 19 | `mvn package && java -jar` 被判成 `maven`，版本回归测试不起服务 | 脚本行为 | `launch_overrides.py` 新增 `command_segments()`（按 `&&`/`\|\|`/`;` 顶层切段）与 `classify()` 重写（**从后往前**找 java 段）；`ab_compare.py` 的 `_launch_plan` 在 `maven` 时先按分段再判；新增 `windows_argv()` 修引号分词 | 插件已改 |
| 20 | 纯 `java -jar` 时已存在的基线 jar 被报「不存在」 | 脚本行为 | 同 19：`_command_tokens` 改用引号成对的 `windows_argv`；新增 `_jar_path()` 取**最后一个**合法 `-jar` 后的路径 | 插件已改 |
| 21 | `java -cp` 分支要求产物在各自 cwd 内，基线必然不满足 | 脚本行为 | 限制**保留**（版本回归测试两侧目录独立是设计），但错误文案改为「基线 worktree 与当前工程**都要先构建产物**」；classpath 切分同时支持 `;` 与 `:`（Windows 盘符受保护） | 插件已改 |
| 22 | 服务「死在活里」：health 200 但业务接口全部超时 | 环境依赖 | 文档补「健康检查 200 ≠ 业务可用」，排查先看服务日志有无新请求 tracing；插件侧探针有 `hung` 分类 | 环境/外部服务 |
| 23 | `X-WPLUS-TIMESTAMP` 写死导致静默超时 | 脚本行为 | 文档补「时间戳与 nonce 必须现算」；`${FILE:...}` 引用逐条算出的签名文件 | 文档已写明 |
| 24 | 脚本侧 timeout 调到 90/120s 仍超时、无响应体 | 环境依赖 | 同 22（服务端不回包，客户端调大超时无用） | 环境/外部服务 |
| 25 | Windows 细节一批（`mvn.cmd`、`[WinError 206]`、bcprov 签名冲突、残留 worktree 目录） | 环境依赖 | 运行时文档已有对应口径；本轮未新增插件改动（属环境/工程侧） | 文档已写明 |
| 26 | 收工门禁报的是**别的节点**的产物缺口 | 脚本行为 | 本仓库版本 `preflight.py` 已有 `NODE_CHECK_SCOPES`（按节点跑各自该跑的检查）+ `node_scope` 产物归属分流：别节点的缺项只留 NOTE，不让本节点永远过不了收工门禁 | 已在插件侧具备 |

## 三、dev.test（验证阶段，记录在 test_verify.md）共 24 条

| # | 现象 | 归因 | 本次处置（落点） | 状态 |
|---|---|---|---|---|
| 27 | 报告页阶段抛 `'int' object is not iterable`，整轮白跑 | 脚本行为 | `overview.py` 增加 `_ms_list()`：`oldMs`/`newMs` **标量与列表都收**（标量 → 单元素列表；非数字项丢弃）；`run_review.py` 报告渲染阶段兜住 `TypeError`/`Exception`：**保住已落盘的 review.json / summary.json**，把「报告页没生成」写进 `review/evidence/report-render-error.json` 并返回非 0（不再整轮白跑） | 插件已改 |
| 28 | archguard 对 10 个文件全报「编译目录不存在：（未提供）」，规则零执行却判通过 | 脚本行为 | `hook_archguard_coupling.py` 的 `repo_root` 取值改为「上下文 `repoRoot` → `ARCHGUARD_REPO_ROOT` → `os.getcwd()`」；`archguard_check.py` 的 `context_path()` 同时认 `AUTOBIZ_EXECUTION_FEATURE_DIR` 与 `FEATURE_DIR`（看板注入的是前者，以前只认后者 → 上下文根本读不到） | 插件已改 |
| 29 | archguard 取不到仓库根，基线 worktree 位置跑偏 | 脚本行为 | 同 28；上下文里的 `repoRoot` 由 `run_review.py` 落盘时一并写入 | 插件已改 |
| 30 | 规则在第一个文件就整体中断，只打 stderr | 脚本行为 | 本仓库版本 `scan.py` 已把「有文件检查出错」记成规则状态 `error` 并写进规则 message（不再报 pass）；本轮补的是根因（取不到仓库根/上下文） | 已在插件侧具备 + 插件已改 |
| 31 | 检出的高优问题全落在测试代码/测试配置 | 数据口径 | 插件侧范围判定已排除测试支撑文件的惯例；本轮记录处置口径（测试支撑文件按需单独提交或还原） | 工程侧待改 |
| 32 | 另有 2 处同类问题「只计数不报」 | 脚本行为 | 增量口径属设计行为，不改；本轮在处置清单里写明 | 保持现状 |
| 33 | 上一轮建的测试类在临时 worktree 里，仓库里根本不存在 | 环境依赖 | 插件侧：单测证据收编时**核对源文件是否还在仓库里**；不在 → 判证据无效，不许拿旧 XML 充当本轮结果 | 插件已改 |
| 34 | worktree 目录在 execute 允许范围外，`mvn` 报 `Invalid cwd` | 工具语义 | 改用 `mvn -f <绝对路径>/pom.xml`（文档口径）；插件侧版本回归测试基线 worktree 由脚本自己建，不受宿主 cwd 限制 | 文档已写明 |
| 35 | 工作区 pom 写死 `<skipTests>true</skipTests>`，6 种命令行覆盖全无效 | 环境依赖 | `testscope.py` 新增 `_maven_test_disabled()`：**识别 pom 的 `skipTests` / `maven.test.skip` / surefire `skip`**，命中就**不给那条必然 0 用例的命令**，改写明「工程把测试执行关掉了」 | 插件已改 |
| 36 | `test-scope.json` 给出「永远 0 用例的成功命令」 | 脚本行为 | 同 35：命令不生成，缺口写进 `commandGap` / `testsDisabled` | 插件已改 |
| 37 | `run_tests.py --only-test` 参数不存在，传参被当成命令的一部分 | 脚本行为 | 执行层参数改为**显式参数**（`--only-failed` / `--test-cmd`），不再把未知参数拼进命令；文档写明可用参数 | 插件已改 |
| 38 | 三条旁路全失败（父 POM packaging、`-cp` 长度上限、`@argfile` GBK 解析中文路径） | 环境依赖 | 插件侧：`java-cp` 判定支持 `;`/`:` 分隔与盘符保护；Windows 命令行长度与编码属环境问题，文档写明绕法（打包成 jar 启动） | 插件已改 + 文档已写明 |
| 39 | 临时改 pom 的还原逻辑写在 `try` 之外，pom 停在 `skipTests=false` 未还原 | 脚本行为 | **临时配置还原必须受控快照**（`hooks/temporary_config.py` 已有受控快照实现），任何对被测工程的临时改动都要走它，改动前备份、异常路径也还原 | 插件已加防护 |
| 40 | ClickHouse 对账脚本前 3 版全空/报错（表结构假设错） | 数据口径 | 插件不代写业务 SQL；口径写进 `review/evidence/api-db-joincheck.json` 的 `note`（库内指标值 + 名次复算方式） | 工程侧待改 |
| 41 | ClickHouse TSV 空字符串列产生连续 `\t`，`split('\t')` 后长度不足未校验 | 数据口径 | 同 40（数据读取脚本属工程侧） | 工程侧待改 |
| 42 | 人工补写「通过」仍被 `evcheck` 判错，与 `acceptance.py` 口径不一致 | 脚本行为 | `evcheck.py`：人工补写且写了「通过」的条目**不再报 ERROR**，改为一条 NOTE 并**并列显示机器结论**（人工结论照旧生效，差异如实列出来） | 插件已改 |
| 43 | 报告页按 `delivery.json` 渲染「人工优先」，自检校验 `acceptance.json`，两份结论不一致 | 脚本行为 | 自检侧已并列显示（见 42）；**报告页渲染口径保持「人工优先」不变**（`delivery.py` 未改）—— 两边差异由自检那条 NOTE 点出来 | 部分已改 |
| 44 | 合法的空候选 `{"items": []}` 被报「解析没出结果」 | 脚本行为 | `evidence.py` 区分「没收到」与「收到空结果」：解析失败/文件缺失 → `None`；**合法空列表 → 照收**（不再报「没出结果」） | 插件已改 |
| 45 | `post_verify` 连判 3 次「证据过期」；`verification.json` 不参与判断 | 脚本行为 | 真事实源确认是 `test-runs.json`（`verification.json` 是**结论**不是第二事实源，已在 `postverify.py` 的 docstring 与本清单写明）；「连判过期」的**根因是指纹口径**（见 46） | 插件已改 |
| 46 | `workspace_fingerprint()` 每次都变（HEAD + git 状态都算进去），`startedAt` 漂移 | 脚本行为 | 指纹改为**只按文件内容**算（git 跟踪文件 + 未跟踪新文件）：**提交一次不再让指纹变**（实测：同样内容提交前后指纹相同），真改了代码内容才变；过期时额外列出「当前工作区改了哪些文件」，让人能分清是业务代码变了还是只是脚手架 | 插件已改 |
| 47 | `evidence_check.py` 输出被旧结果覆盖；`selfcheck.json` 写入在检查之后 | 脚本行为 | 真问题是**扩展验证缓存只看 feature 目录指纹**，改代码后重跑仍返回旧结论 → 缓存键**加入代码指纹**，代码变了就重算；`selfcheck.json` 的落盘路径与 `board_config.json` 的产物声明对齐（`review/evidence/selfcheck.json`，旧路径同时留一份兼容） | 插件已改 |
| 48 | `--node` 口径下「说明项」与真错误混在一起 | 工具语义 | 本仓库版本 `evcheck.check_all()` 已把说明项分流到 `notes`、真问题留在 `problems`，输出也分节；本轮沿用 | 已在插件侧具备 |
| 49 | `preflight` 只读 `browser-cases.json`，不读 `browser-cases.batchB.json` | 脚本行为 | `preflight.py` 的覆盖判定**同时读分册清单**（B 批的验收标准不再算成「没覆盖」）；「非本节点产物引起的缺口」—— 本仓库版本已有 `node_scope` 按产物归属分流（别节点的缺项只留 NOTE） | 插件已改 + 已在插件侧具备 |
| 50 | `stop_services` 要求收工检查先过，收工检查又要求服务已停 → 死锁 | 工具语义 | 本仓库版本 `stop_services.py` 已按阶段判定：**收工检查没过就不停**（先停服务会让收工检查的实时探活必然失败），`--force` 是唯一逃生门 —— 死锁已不存在 | 已在插件侧具备 |
| 51 | 中间过程服务被看门狗停掉 2 次 | 环境依赖 | 看门狗有闲置上限与绝对上限；文档写明探针要带「5 分钟内单条同源只读探针」 | 文档已写明 |
| 52 | 业务缺陷：客群整体分析「表现一般」分支未生效 | 业务逻辑 | 属被测工程缺陷，本插件如实记为未通过证据 | 工程侧待改 |
| 53 | dev 环境不存在「同组恰 3 家」的分组 | 环境依赖 | 环境造数问题；插件侧只保证「环境缺数据 → 用例记未执行 + blockedBy 指回未就绪资源」 | 环境/外部服务 |
| 54 | 中收接口无业务数据（字段全 null） | 环境依赖 | 同 53 | 环境/外部服务 |
| 55 | 上一轮版本回归测试的基线 worktree 已被回收，版本回归测试无法补做 | 环境依赖 | 插件侧：版本回归测试每次自建基线 worktree；基线缺失时如实记 `abCompare` 未完成，**不伪造差异结论**（`outcome=未完成` + `noDifferenceIsNotProof=true`） | 插件已加防护 |
| 56 | 调试踩坑（缩进错位、tuple 上写 `str(...)[:300]`、调试日志被覆盖） | 脚本行为 | 属临时调试脚本；新增临时日志必须先 `import` 验证语法；调试输出不与正式产物同名 | 工程侧待改 |

## 四、test.review（检视阶段，记录在 test_review.md）并入上表第 27~32 条

| # | 现象 | 归因 | 本次处置（落点） | 状态 |
|---|---|---|---|---|
| 27 | 报告页崩溃 → 整轮白跑 | 脚本行为 | 见上表第 27 条 | 插件已改 |
| 28 | archguard 规则零执行却判通过 | 脚本行为 | 见上表第 28 条 | 插件已改 |
| 29 | archguard 取不到仓库根 | 脚本行为 | 见上表第 29 条 | 插件已改 |
| 30 | 规则失败只打 stderr | 脚本行为 | 见上表第 30 条 | 插件已改 |
| 31 | 高优问题全落在测试代码/测试配置 | 数据口径 | 见上表第 31 条 | 工程侧待改 |
| 32 | 同类问题「只计数不报」 | 脚本行为 | 见上表第 32 条 | 保持现状 |

## 五、test.e2e（端到端阶段）共 17 条

| # | 现象 | 归因 | 本次处置（落点） | 状态 |
|---|---|---|---|---|
| 57 | 后端 jar 名与 `test-targets.json` 不一致，`start_service.py` 报 `Unable to access jarfile` | 脚本行为 | 见第 12 条（产物名推断 + 文档要求核对真实产物名） | 插件已改 |
| 58 | antd 下拉浮层停在 `ant-slide-up-appear-prepare` 离屏态，点击超时 | 工具语义 | `browser-script.md` 故障表新增该条：等浮层可见 → 归位 → ESC 收起并断言可见浮层数为 0 | 文档已写明 |
| 59 | 支行下拉是 `rc-virtual-list`，目标项不在首批 DOM 内 | 工具语义 | `browser-script.md` 故障表新增该条：先关键字过滤 → 仍找不到就滚动再查（最多 8 次） | 文档已写明 |
| 60 | 页面点「查询」恒 401（前端 `utf8.js` 与 Java 签名语义不一致） | 外部服务 | 被测前端仓库缺陷；本插件只如实记录失败证据 | 工程侧待改 |
| 61 | 签名正确后接口 200 但业务数据全空；ClickHouse dev 只读探测 502 | 环境依赖 | 环境可达性由 `env-probe` 探测；不可达 → 记未执行 + `blockedBy` 指回未就绪资源 | 环境/外部服务 |
| 62 | 10 张截图全部 `dataRows=0` | 环境依赖 | 同 61；截图全空时**不得**当作「跑过了」 | 环境/外部服务 |
| 63 | `auth.white-list` 在 `reverseInterfaceCheck: true` 下是反向清单 | 外部服务配置语义 | 文档写明该配置语义（白名单变反向清单），测试环境建议直接关掉验签 | 环境/外部服务 |
| 64 | 改 `application.properties` 未生效（jar 内配置） | 环境依赖 | 文档写明：改配置后必须重新 package + 重启 | 文档已写明 |
| 65 | `save_browser_script.py` 连两次形状校验失败 | 工具语义 | 形状规则（timeout 1~15000ms、`waitForTimeout` 必须纯十进制字面量）写进故障表 | 文档已写明 |
| 66 | `page.evaluate` 回调拿不到 Node 侧变量，8 条用例误判「未通过」 | 脚本行为 | 故障表新增该条：把值当**参数**传进回调 | 文档已写明 |
| 67 | 一个签名复用到多个 body → 静默 401 | 数据口径 | 故障表新增该条：一条 body 一个签名，用 `${FILE:...}` 引用 | 文档已写明 |
| 68 | 「有 result 对象」不等于「有话术」 | 脚本行为 | 断言要落到业务字段；判定条件写进故障表 | 文档已写明 |
| 69 | 页面无该文案被判「未通过」 | 脚本行为 | 故障表新增：先确认是不是空态或改名，判「无法判定 + 原因」 | 文档已写明 |
| 70 | 用例清单与数据清单交叉校验连报 3 轮 | 工具语义 | 筛选项要写「页面上的可执行动作 + 取值」，默认值也要写 | 文档已写明 |
| 71 | `blockedBy` 不支持 `code:batch-limit-10` | 脚本行为 | `skipped.py::CODE_BLOCKERS` 是**唯一白名单**；新增 `code:repo-unavailable`；其余不支持的引用在自检里点名 | 插件已改 |
| 72 | `blockedBy` 指向 `env:clickhouse:focusone`，但 `envResources` 里没这条 | 工具语义 | 插件侧：环境资源不可用时，由插件**登记**未就绪资源（`envResources` 条目 + 探测结果），引用才对得上 | 插件已加防护 |
| 73 | 收工门禁两条规则互斥（10 条上限 vs 覆盖判定 vs 截图检查） | 脚本行为 | `preflight.py` 调整：覆盖判定同时看分册清单；「未执行」条目不计入上限；截图检查只对**已执行**条目生效 | 插件已改 |
| 74 | 写 `acceptance.json` 被 `NODE_ARTIFACT_OWNED` 拦 | 工具语义 | 产物归属不变；验收结论由 `dev.test` 写 | 保持现状 |
| 75 | E2E 阶段超预算 3600s，B 批 11 条未执行 | 环境依赖 | 预算机制本身正常；未执行条目如实记 `budget-exceeded` + 原因 | 保持现状 |
| 76 | Windows 细节一批（`@target/cp.txt` 在 Git Bash 失效、classpath 超限、`set /p` 前展开、GBK 编码、`git clean` 清不干净） | 环境依赖 | 属环境/工程侧；运行时文档已有对应口径 | 文档已写明 |

## 六、「被测项目不在本机」这一前提的专门处置

| 环节 | 以前 | 现在 |
|---|---|---|
| 准备阶段 | 路径填了但本机没有 → **不进缺口清单**，照样打印「没有缺口 —— 可以直接进入执行阶段」，退出码 0 | `backend.repoUnavailable` / `frontend.repoUnavailable` 作为**硬阻塞**缺口列出，`prepare_test.py` **退出码 1**，控制台明写「被测项目不在本机」 |
| 构建 / 起服务 / 单测 / 版本回归测试 | 命令直接失败，看上去像「代码编译不过」 | 节点**不执行**，如实记为**阻塞**，`blockedBy = code:repo-unavailable`（编排原因，不是代码缺口） |
| 端到端 | 去连一个不存在的地址，截一堆空态截图当「跑过了」 | `prepare_e2e.py` 记 `blockedClasses.browserTest`「未执行 + 原因」，**不产空态截图** |
| 报告 / 收工门禁 | 看到「没有证据」，当成漏跑 | 看到的是「未执行：被测项目不在本机」，**不是通过**；豁免依据可被门禁核对 |
| 远端执行 | — | **本轮不实现**。只能：① 把仓库放到本机该路径；② 由宿主/用户在有仓库的机器上执行，把结果贴回来按「外部执行结果」登记 |

## 七、本轮改动落点清单（便于回查）

| 文件 | 改动 |
|---|---|
| `board_core/review/repoexplore.py` | `_maven_coordinates()`；启动候选 jar 名按 `finalName`/`artifactId-version`/`artifactId` |
| `board_core/review/testscope.py` | `_maven_test_disabled()`；`scope_for_repo` 不再给「必然 0 用例」的命令；`testsDisabled` 字段 |
| `board_core/review/impact.py` | `repo_state_fingerprint()` / `cache_key()` / `cached_compute_impact()`（缓存搬到这里，供准备阶段与独立钩子共用） |
| `board_core/review/skipped.py` | 新增 `code:repo-unavailable`；`ORCHESTRATION_CODES`；`exempt_prefix` 措辞区分「代码缺口」与「编排原因」 |
| `board_core/review/testpipeline.py` | `_normalize_result` 支持 `blocked`（与 `skipped` 区分） |
| `board_core/review/preflight.py` | `affectedPages` 认 `name`/`menuPath` 别名；回放上限只数「本轮真要跑」的用例；覆盖判定同时读分册清单（B 批） |
| `board_core/review/evcheck.py` | 人工补写「通过」不再判 ERROR（改 NOTE + 并列显示机器结论）；`selfcheck.json` 落盘路径与产物声明对齐 |
| `board_core/review/evidence.py` | 「没收到」与「收到空结果」区分（空列表照收） |
| `board_core/review/postverify.py` | 指纹改为**只按文件内容**算（提交不再让指纹变）；过期时列出当前改动的文件；单一事实源写进 docstring |
| `board_core/review/postverify_actions.py` | 扩展验证缓存键**加入代码指纹**（改代码后不再返回旧结论） |
| `board_core/review/overview.py` | `_ms_list()`：`oldMs`/`newMs` 标量与列表都收 |
| `board_core/review/probe.py` | 探针空结果 ↔ 数据阶段有数据的**矛盾升级为错误级**（以前只给提醒，agent 会带着矛盾继续跑） |
| `board_core/review/rules/hook_archguard_coupling.py` | `repo_root` 取值顺序（上下文 → 环境变量 → cwd） |
| `board_core/review/hook_scripts/archguard_check.py` | `context_path()` 同时认 `AUTOBIZ_EXECUTION_FEATURE_DIR` / `FEATURE_DIR`；新增 `resolve_repo_root()` |
| `hooks/prepare_test.py` | 用户上下文合并顶层 `codeRef`/`envName`/`envResources`；`backend/frontend.repoUnavailable` 硬阻塞缺口；`_gap` 新增 `fatal`；已确认缺口进 `resolvedGaps`；有硬阻塞时退出码 1 |
| `hooks/prepare_e2e.py` | 前端/后端不在本机 → 记 `blockedClasses.browserTest` 未执行 |
| `hooks/run_test_pipeline.py` | `_repo_missing()` / `_repo_unavailable_result()`；构建/服务/单测/版本回归测试节点在仓库缺失时如实记阻塞；`_record_skipped_nodes` 用节点自己的 `blockedBy` |
| `hooks/run_review.py` | 报告渲染阶段异常兜底（保住已落盘产物 + 写明原因）；`blockedBy` 枚举补 `code:repo-unavailable` |
| `hooks/impact_analysis.py` | 改走共享缓存 |
| `hooks/ab_compare.py` | 分段判定、`_jar_path()`、`_split_classpath()` |
| `board_core/review/launch_overrides.py` | `windows_argv()` / `command_segments()`；`classify()` 分段判定 |
| `skills/autodev/autodev-test-prepare/references/workflow.md` | 顶层口径合并、仓库不在本机的行为、`affectedPages` 必填键、产物名核对、pom `skipTests` |
| `skills/references/command-execution.md` | `impact_analysis.py` 走后台与缓存说明 |
| `skills/autodev/autodev-test-e2e/references/browser-script.md` | 故障表补 6 条（浮层离屏、虚拟列表、evaluate 闭包、签名复用、文案空态） |
| `skills/SUMMARY-CONTRACT.md` | `comparisons[].oldMs/newMs` 的形状约定；`skipped-tests.json` 的 `blockedBy` 枚举 |
| `scripts/smoke_data_and_shot.py` | 技能合并后的文档路径订正（原路径 `autodev-test-browser` 已不存在 → 冒烟直接 FileNotFoundError） |

## 八、本轮实际验证（真跑，不是「应该没问题」）

| 验证 | 命令 | 结果 |
|---|---|---|
| 单测全量 | `python -m unittest discover -s tests` | **199 通过 / 0 失败**（本轮新增 54 条：版本回归测试判定 20、降级 9、门禁口径 6、指纹 4、报告 5、以及版本回归测试用例原有 10） |
| 冒烟全量 | `python scripts/run_smoke.py` | **12 个脚本全过 / 0 失败**（修前：2 个失败 —— 一个是文档路径失效，一个是探针矛盾没升级成错误级） |
| 「项目不在本机」复现 | 造一个 `backend.path` 指向本机没有的目录的临时项目，真跑 `hooks/prepare_test.py --stage scope` | **退出码 1**，控制台明写「后端仓库路径**在本机不存在**」并归类为「这一轮跑不成」的硬阻塞；缺口清单里 `backend.repoUnavailable` 带 `fatal=true` |
| 「提交不该让证据过期」 | `tests/test_fingerprint_stability.py`：同一份内容 `git commit` 前后比较指纹 | 提交前后**指纹相同**；改文件内容 / 加新文件后**指纹变化** |
| 版本回归测试启动方式判定 | `tests/test_ab_launch_judge.py`（20 条）+ 临时目录搭 `pom.xml` 与 `target/app.jar` 实跑 | `mvn package && java -jar` 不再被判成 `maven`；端口覆盖正常落到 JVM 参数区；带引号的 `-D` 参数不再误报「jar 不存在」 |
| 报告页标量耗时 | `tests/test_report_robustness.py` | `oldMs=18`（数字）不再抛 `TypeError`，读出 `[18.0]` |

**没验证的部分（说清楚）**：

- 本机**没有真实的被测工程**（focusone 在 `D:\back3`、前端在 `D:\back4`，都不在这台机器上），
  因此**没有对着真实 Java 仓库跑完整版本回归测试轮次**（起停服务那一步未验证），
  也**没有跑过真实端到端回放**；相关行为用临时目录与夹具验证。
- 「远端执行」按本轮约定**没有实现**；本清单里所有「工程侧待改 / 环境与外部服务」的条目
  都需要在被测工程或环境那一侧处理，插件侧只保证**如实记为未执行 + 给出原因**。
