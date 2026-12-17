# Code Workflow 各节点子 Agent 卡死故障分析报告

## 摘要

固定 Code Workflow 的多个节点反复出现子 Agent 长时间无终态，导致部分 Batch 未能跑完，整轮 Workflow 有时也无法生成最终报告。按当前仓库代码和本地受控复现，**已确认的共性风险是 Workflow 直接等待宿主的子 Agent 调用。调用持续挂起时，结果校验、失败重试和状态收尾都无法开始。** 卡在 Batch 执行节点会占住 worker，卡在共享调度查询会一起拖住等待该查询的 worker，卡在同步或汇总节点则可能发生在 Batch 已经合并之后。

11 月 19 日的截图是该问题的一个样本。它显示平台当时缺少有效结构化结果，随后仍有工具执行记录。其他节点也发生过卡死来自现场反馈。各次故障的触发点仍需按实际运行日志核定。本报告依据仓库提交 `0ff30be` 分析当前实现。截图早于 11 月 20 日的前端检查修复和 11 月 25 日的重试、自愈变更，现场安装的插件和宿主版本需要从对应运行的部署回执确认。见 [Workflow 模板](../workflows/code-batched-execution.workflow.js)和[部署与只读诊断](engineering-context.md#查看缓存与只读诊断)。

## 现场样本与故障判定

截图时间为 2026 年 11 月 19 日 16:19。子 Agent 先搜索、读取了 `T001` 的前端回检报告，并在过程文字中推测 Vue 代码触发了 React/JSX 检查规则。之后平台提示尚未收到有效结构化结果，要求提交符合 JSON Schema 的 `structured_output`。该提示下方另有一条命令记录，界面显示 `OK`。该样本能确认**提示出现时，宿主仍缺少可供 Workflow 消费的 Agent 终态**。判断命令是否已退出、阶段是否已落盘、后续结构化结果是否被接受，需要查同一次运行的日志和回执。

| 可能的卡点 | 判定所需证据 | 对 Workflow 的影响 |
| --- | --- | --- |
| 命令仍在执行，或后台工具未交回终态 | 同一个 `task_id` 的启动、轮询和终态记录，进程退出码及最后一条有效输出 | Agent 可能继续等命令。需要查实际进程、锁等待或工具回执。 |
| 命令已结束，Agent 仍在生成或补交结构化结果 | 工具退出记录早于最后一次 Schema 校验，随后缺少宿主调用终态。记录首次校验错误和重试次数 | 命令可能已经产生结果或完成写入。Workflow 仍停在 Agent 调用处。 |
| 子 Agent 已回传数据，Workflow 拒绝该结果 | 父级收到回执后，记录了 `unparsedStructuredOutput`、缺失字段、绑定错误或非零退出码 | 通常能进入失败处理。若随后无进展，继续查重试登记、派发收尾或共享状态查询。 |
| 插件已写入终态，返回途中丢失 | `manifest.json` 或阶段回执已记录有效状态，但父级收不到返回。比对提交 SHA、派发代次和事件时间 | 已落盘结果通常可以复用。盲目重跑会增加重复写入或重复交付的风险。 |
| 节点正常等待前置条件 | 调度诊断返回依赖未合并、并发满、资源冲突或交付排队，且仍有状态刷新 | 需要定位阻塞它的上游节点。单个下游 Batch 等待可以是正常调度行为。 |

前端 `must-fix` 是该样本需要排查的业务回检分支。报告中确有阻断项时，任务应保留失败状态并定向返修。若要确认是否误报，应按现场 checker 版本、规则项、目标文件和源码复验。当前前端回检会按目标和原稿逐条运行检查，脚本的 `--timeout` 约束单次子进程，整轮回检和 Agent 回执另外计时。11 月 20 日的提交补过 Vue 和 React 误拦截场景，同样的提示在其他节点出现时，仍需检查各自的命令和回执链路。见 [前端回检实现](../hooks/frontend_verification.py#L438)、[前端回归测试](../tests/test_frontend_review_runner.py)和[回检返修协议](../skills/autodev/autodev-code/references/frontend-route.md)。

## 共性原因与阻塞传播

**1. 各节点共用同一种 Agent 等待方式。** `workflowAgent()` 向宿主调用 `agent()` 并直接等待返回。JSON 解析、Schema 后置检查和 `catch` 处理都依赖等待结束。编码节点还要求 Agent 同时处理 TASK 实现、前端回检、封存和最终回传。固定调度命令同样经过子 Agent 执行及回传，由此增加了命令已经处理完、父级还在等待回执的窗口。没有回执时，宿主的模型调用、工具调用和结构化结果提交都需要单独核查。见 [Agent 公共入口](../workflows/code-batched-execution.workflow.js#L879)、[结果读取与错误识别](../workflows/code-batched-execution.workflow.js#L573)和[编码指令及回执契约](../workflows/code-batched-execution.workflow.js#L2437)。

**2. 现有时间限制覆盖不同的等待对象。** 公共后台协议用同一个 `task_id` 调用 `task_output(timeout:60000)`，60 秒是单次轮询，轮询超时后会继续等。当前 launcher 默认 Batch 超时配置为 4 小时，供调度和部分节点使用。工作树创建显式传 `timeoutMs` 为 5 分钟，候选交付也传了 `timeoutMs`。编码、常规 Review、共享调度查询、同步、证据汇总和完成登记等调用点没有显式传入该参数。固定模板在这些调用点依赖宿主行为。即使调度器能识别过期派发或租约，该状态变化也不会直接结束原来挂起的 Agent 等待。宿主能否按期限返回、退出后工具进程是否仍运行，需要在现场版本上实测。见 [后台轮询约定](../workflows/code-batched-execution.workflow.js#L879)、[launcher 默认值](../hooks/workflow_launcher.py#L53)、[工作树创建和编码](../workflows/code-batched-execution.workflow.js#L2458)、[交付调用](../workflows/code-batched-execution.workflow.js#L2285)和[租约失效判定](../hooks/parallel_batch_scheduler.py#L114)。

**3. 重试和局部熔断处理的是已有失败信号。** 当前分支对已返回的错误有分类、有限重试和人工升级。部分瞬时失败按首次执行加两次重试处理，派发登记还有自己的重试上限。只要第一次等待尚未结束，常规重试就无法进入下一轮。Review 已登记但回执缺失时有持久化检查点可接续，当前代码也需要先从原 Review 调用返回或抛错，才会执行该检查。重试次数和单次等待上限都需要落实。见 [批次失败分类](../hooks/parallel_batch_scheduler.py#L475)、[派发操作重试](../workflows/code-batched-execution.workflow.js#L2740)和[Review 回执恢复](../workflows/code-batched-execution.workflow.js#L1690)。

**4. 局部等待可沿依赖、共享调用或最终汇总传播。** Batch worker 领取后等待整个生命周期，随后才登记派发完成和释放本地槽位。有空位且最新调度状态可用时，独立 Batch 可以继续。上游 Batch 必须真正合并并写入 `mergeCommitSha`，其依赖方才能启动。多个 worker 共用 `schedulerReadInFlight`，一次调度查询挂起后，后续请求会继续等同一次查询。重试恢复也复用在途请求。同仓库候选交付串行，同一个仓库队首卡住时，后续交付会等待。Worker 池退出后，最终结果还要等工作区同步队列和最终校验返回。见 [Batch 依赖判定](../hooks/parallel_runtime.py#L861)、[共享状态查询](../workflows/code-batched-execution.workflow.js#L1383)、[共享恢复](../workflows/code-batched-execution.workflow.js#L1064)、[仓库交付队列](../workflows/code-batched-execution.workflow.js#L2264)、[worker 收尾](../workflows/code-batched-execution.workflow.js#L2994)和[最终汇总入口](../workflows/code-batched-execution.workflow.js#L3683)。

## 逐节点影响与恢复依据

| 节点 | 卡住后会影响什么 | 现场首先核对什么 |
| --- | --- | --- |
| [准备](../workflows/code-batched-execution.workflow.js#L948) | 部署校验、`ensure` 或恢复调用不返回时，后续 worker 尚未启动。界面显示未开始时，run 仍可能已创建。 | 部署回执、准备台账、原 run 是否已创建、最后一次命令退出情况。已创建时检查能否复用原 run。 |
| [调度与派发](../workflows/code-batched-execution.workflow.js#L1383) | 共享查询挂起会影响等待最新快照的 worker。领取响应丢失时，已有派发可能已占槽位。完成登记挂起时，本地 worker 可能无法收尾。 | `dispatch_claimed`、`dispatch_finished`、`dispatch_deferred` 事件，`requestId`、派发代次和最新调度版本。对已落盘的领取使用原请求身份核对结果。 |
| [工作树创建与 Batch 实现](../workflows/code-batched-execution.workflow.js#L2447) | 当前 Batch 占住 worker。TASK 可能停在业务命令、前端回检、封存或最终回执。未合并时有依赖的 Batch 也会等。 | 工作树是否已存在、TASK run 是否仍活动、回检报告和封存提交，最后一次工具运行和 Agent 回执。 |
| [Review 与登记](../workflows/code-batched-execution.workflow.js#L1679) | 评审回执未确认时无法推进该 Batch 交付。评审结果可能已经持久化。 | 当前封存提交对应的 Review 阶段状态、证据 ID 和 `review-checkpoint`。校验已有有效结论后接续交付。 |
| [候选集成与交付](../workflows/code-batched-execution.workflow.js#L2264) | 同仓库交付队首挂起时，后续交付也会等待。相应提交尚未合并时，依赖方不能进入下一步。 | 仓库队列的阻塞 Batch、`operationId`、候选 SHA、合并 SHA 和持久化交付回执。先确认已合并、冲突待解、仍运行或仅回执丢失。 |
| [工作区同步](../workflows/code-batched-execution.workflow.js#L2065) | Batch 可能已合并，但成果仍未同步到用户目录。同步任务持续在途时，最终汇总仍会等待。 | 按仓库核对同步队列、`jobId`、`attemptId` 和待同步提交。仅恢复对应同步任务。 |
| [最终证据汇总](../workflows/code-batched-execution.workflow.js#L3738)、[完成登记](../workflows/code-batched-execution.workflow.js#L3804)和[清理](../workflows/code-batched-execution.workflow.js#L3852) | 各 Batch 可能已经交付，但界面仍显示 Workflow 运行中。报告、`code_done` 和清理可分别处于不同状态。 | 最终状态快照、证据汇总结果、`code_done` 状态及清理待办。按已完成回执定位仍需收口的步骤。 |

## 本地验证结果

在 Node.js 中加载当前 Workflow 的实际函数，用可控的挂起 Promise 模拟宿主等待。调度返回和业务执行使用测试替身，验证的是 Workflow 在收到、未收到和延迟收到结果时的控制流。CMBDevClaw 的现场超时、取消和进程退出语义仍需单独联调。

| 注入位置 | 实际结果 |
| --- | --- |
| 共享调度查询一直不返回 | 两个调用方复用一次 Agent 请求并共同等待。注入拒绝后，失败才被记录，共享请求才清空。 |
| Batch A 的 Agent 调用挂起，独立 Batch B 可派发 | B 先登记完成，A 保留其 worker 槽位，整个 worker 池的等待仍未结束。释放 A 的挂起结果后才结束。 |
| 同一仓库 Batch A 的交付挂起 | 同仓库 B 的交付未启动，另一仓库的 C 完成。A 返回后 B 才开始。 |
| 工作区同步一直在途 | 最终同步等待未结束。模拟同步返回后才完成。 |

相关回归运行了 106 个 Node.js 测试，全部通过。Python 运行了 85 个用例，其中 1 个 UTest 阶段恢复用例报 `parallel_batch_stage_unknown:B001:test`，其余通过。该用例在启动 `test` 阶段时失败，覆盖状态需单独核对。见 [调度轮询测试](../tests/test_workflow_scheduler_poll.mjs)、[Review 恢复测试](../tests/test_workflow_review_recovery.mjs)、[交付测试](../tests/test_workflow_delivery_control.mjs)、[同步测试](../tests/test_workflow_workspace_queue.mjs)和[UTest 恢复用例](../tests/test_parallel_dispatch.py#L237)。

## 现场取证与恢复步骤

1. **为每次卡死建立一条记录。** 保留宿主版本和插件版本、实际 Workflow 脚本或部署摘要、`feature`、`runId`、`workflowInvocationId`、节点 `label`。有 Batch 时加上 Batch、TASK、派发代次。命令阶段补充工具 `task_id` 和退出码。对齐最后一次有效进展、命令退出、结构化校验、父级返回、持久化落盘五个时间点，缺失项标为待确认。多次样本按节点和实际缺失的回执对照，才能识别是否有共同触发条件。
2. **先读取运行现场。** 产物工作区的 `.autobizdevops/features/<feature>/.parallel-runs/<runId>/` 下有 `manifest.json` 和 `events.jsonl`。用 `dispatch_claimed`、`batch_stage_started`、`batch_stage_completed`、`batch_stage_failed`、`dispatch_finished` 还原先后关系。仓库提供的 `engineering_context.py inspect` 是只读入口，可查看各阶段、派发状态和部署回执。调度器的 CLI `status` 会进入调度和状态对账，因此取证优先用只读入口。见 [只读检查实现](../hooks/engineering_diagnostics.py#L24)、[CLI status 调用](../hooks/parallel_batch_scheduler.py#L3202)和[运行事件路径](../hooks/parallel_runtime.py#L550)。
3. **先对账，再续跑。** 核对现有阶段回执、提交、派发代次与执行者状态。已有有效成果且原执行者已结束时，通过原 Workflow 启动入口续跑同一 run。仍有写入进程或停止状态未知时，保留工作树和租约现场，避免并发复用。已升级人工处理时，解除实际阻塞后按最终报告的入口重开对应 Batch、候选、同步或汇总步骤。见 [Workflow 中断恢复](workflow-resume.md)。

## 修复优先级与验收

1. **P0 为所有 Workflow 节点建立可验证的等待上限。** 分开设置命令执行、Agent 回执和取消收口的预算。每个调用记录开始、工具完成、结构化校验、父级收到结果和退出原因。超时应由宿主向 Workflow 返回明确结果，使重试与汇总可以继续。宿主还应返回实际停止状态。仍可能写入时保留受影响资源的占用，禁止在旧工作树启动第二个写入者。其他依赖和资源都独立的 Batch 在有可用执行槽位时继续。
2. **P0 给共享查询和收尾动作独立的故障出口。** 共享查询到期后结束本次等待，允许受控重试，并校验迟到响应的调度版本。调度不可用时应在有限时间内使用最后可信状态生成带诊断的未完成报告，标明快照的新鲜度。派发登记、同步和最终汇总也要能在预算耗尽后以可恢复状态结束。仅让父级结束等待会留下宿主执行者，其写入权限和资源占用仍需单独处理。
3. **P1 缩短固定命令到持久化回执的路径。** 在宿主支持直接执行的前提下，优先把调度查询、派发登记、阶段对账等固定操作交给受控执行器，返回退出码和机器可读结果。保留原有请求身份、派发代次和提交校验。对于实现、Review 等需要 Agent 判断的节点，阶段先登记可核对的回执，返回失败时保留执行错误和恢复位置。报告按真实状态列出已合并、依赖受阻、仍在执行、待同步和待汇总项。

| 验收场景 | 通过条件 |
| --- | --- |
| A 编码或 Review 悄无声息挂起，B 可独立执行，C 依赖 A | A 达到约定期限后出现在未完成报告里，B 有空位时交付，C 可看到具体阻塞来自 A。同一工作树始终只有授权写入者。 |
| 人为丢失 claim、Review 或交付的返回 | 同一请求或阶段回执可重新核对。继续正确阶段，Git 交付及状态变更保持幂等。 |
| 共享状态查询或重试恢复始终不返回 | 等待方在约定时间内收到可识别的故障。有界恢复尝试结束后能生成未完成报告，旧结果无法覆盖较新的调度状态。 |
| 命令已结束，结构化回执连续校验失败 | 日志指出 Schema 错误及对应阶段，保留退出码和可用产物。到达预算后给出失败终态和恢复入口。 |
| 所有 Batch 已合并，某仓库同步或最终登记卡住 | 报告保留实际交付结果，指出同步、证据汇总或登记的待办。再次启动只接续相应步骤。 |
| Agent 超时后原进程仍可能写入 | 真实宿主联调能够观察取消、进程退出及权限撤销。确认停止前保留隔离，旧代次的迟到回写被拒绝。 |
