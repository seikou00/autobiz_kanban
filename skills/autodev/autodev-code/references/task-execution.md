# 当前 TASK 的实现协议

在 `next-code-batch` 返回的业务 checkout 工作。按 TASK 依赖顺序执行，保留已有源码和 Git 暂存状态。

续跑时使用 `next-code-batch` 返回的 `runId` 和 `runStatus`。已开工的 TASK 沿用原 Run 和前端 Route，检查当前源码与已有证据后继续；`implementation_recording` 从完成登记继续，`repairMode=true` 时带 `--repair-mode`。已完成实现的 TASK 直接纳入本批 Review。

1. 用 `code_task_context.py --checkout-session --task-id <TASK> --code-workspace <checkout>` 获取规格、设计和明确的实施范围。仅前端 TASK 需要先按 [Route 与回检](frontend-route.md) 做准备。
2. 用 `task_runner.py start --task-id <TASK> --code-workspace <checkout>` 开工。已有活动 Run 时先用同一 Runner 的 `inspect`，恢复本 TASK 的真实 Run ID。源码使用普通文件工具修改。
   开工后按需勘察。先读任务契约、已解析的 spec/design 片段、契约确定的目标模块和至多一处同类实现（不存在时跳过）。第一轮只定位入口、公开契约和直接调用链，第二轮只核实权限、异常、写入和兼容性。只有发现具体缺口时才做第三轮，并在交接中写明缺口。结论已能覆盖实现范围、关键分支和验证边界后立即停止。合并同类查询后批量读取，禁止无目的地全文读取知识库、PRD 或全仓库。查依赖先看目标模块的构建声明，再查精确缓存路径。禁止从文件系统根目录搜索 JAR。
3. 后端根据 `productionCompileRequired` 判断：编译型后端在同一 checkout 的实际模块目录运行生产编译，按下文登记；纯 Python 等非编译型后端（`productionCompileRequired=false`）跳过编译直接调用 `finish-implementation`。前端按现有回检脚本验证当前源码。禁止补跑 UTest/E2E 或生成测试资产。
4. 用 `task_runner.py finish-implementation --task-id <TASK> --code-workspace <checkout> --run-id <TASK runId>` 登记证据。现有代码已满足验收时同时提供 `--no-code-change-why` 和实际 `--supporting-file`，仍须完成要求的验证。
5. 按[代码检视导航](../../../references/code-review-guide.md)复用已读证据，用 `refresh --compact` 取定位，关键行为用 `refresh --notes --compact` 一次提交。同批共享文件等最终版本稳定后合并。机械改动跳过，不为展示诊断重复刷新。
6. 本批全部实现后检查实际差异和规格。发现问题时对相关 TASK 调用 `start-task-repair --prior-evidence-id <最新实现证据ID>`，修复后复验，并用新 Run ID 和 `--repair-mode` 执行 `finish-implementation`。按新版本更新相关检视点。

所有命令使用 `python -X utf8` 和插件 `hooks/` 下现有入口。编译准备与结果登记从当前对话的 TASK `--run-id` 自动定位任务和工作区。其他 TASK 命令携带当前真实 TASK ID 与 `--code-workspace`，需要时再传真实 TASK Run ID。保留平台注入的 Feature 身份。

## 后端生产编译

若当前 TASK 为纯 Python、Ruby、PHP 或纯 Node JS 等无需编译的后端（`start` / `inspect` 返回 `productionCompileRequired: false`），直接跳过以下步骤并执行 `finish-implementation`；若仍调用 `prepare-compile`，会直接返回 `status: "skipped"`，不会阻塞流程。仅编译型后端执行以下流程：

1. 用 `execute` 启动一次 `prepare-compile --run-id <TASK runId> --execution-cwd <当前模块绝对路径> -- <实际编译 argv>`。托管模式使用平台默认前台执行。直接返回成功结果时保存 `attemptId`；如果平台返回后台任务 ID，则在同一对话等待其终态，保存 `attemptId` 后继续。
2. 在模块目录前台运行同一命令，例如 `mvn -B -DskipTests compile`。为 `execute` 传入 `run_in_background: false`，用 Bash `2>&1 | tee <临时日志>` 捕获完整日志，管道后立即保存 `PIPESTATUS` 中的编译和日志退出码。
3. `record-compile --run-id <TASK runId> --attempt-id <attemptId> --exit-code <编译退出码> --log-exit-code <tee 退出码> --output-file <完整日志>`。编译失败直接修复当前 TASK 的问题，再准备并运行新一轮编译。
