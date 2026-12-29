# Java 编译前自动修复

Code 阶段的检查入口是 TASK Runner 的 `prepare-compile`。在 [hooks.json](../hooks/hooks.json) 中，`PreToolUse` 对 `execute` 注册了 [java_quality_check.py](../hooks/java_quality_check.py)。`code_done` 不再重复检查。没有调用 `prepare-compile` 的流程不会触发本检查。

## 执行流程

1. 在当前 TASK 写完代码后，单独执行一次 `python -X utf8 "<pluginPath>/hooks/task_runner.py" prepare-compile --run-id <runId> --execution-cwd <module> -- mvn compile`。批次对话从 runId 定位任务与仓库。独立执行时还需提供任务 ID 和工作区。
2. Hook 解析命令，复用 Runner 的任务、工作区、批次及编译参数校验。以 TASK 启动时的源码快照为基准，只选择工作区和任务范围内新增或内容变更的生产 Java 文件。跳过删除的文件、未变更的文件及测试资产。对选中文件检查全文，历史行也可能被报告。
3. 按最近的 Maven 模块分组，通过 `spotless:apply` 和 `-DspotlessFiles` 格式化选中文件。没有 Maven 模块的 Java 文件只运行 Checkstyle。随后运行[内置 Checkstyle 9.3 规则](../tools/java/checkstyle.xml)，行号对应格式化后的源码。
4. 检查通过才由实际 Runner 命令生成 `attemptId` 和编译指纹。预检查不会登记编译。没有宿主 Hook 时 Runner 自行执行相同检查。源码指纹匹配时复用已通过的结果，变更后重新检查。

## 修复协议

Hook 拦截时返回 JSON，`decision` 为 `block`，`reason` 为下表中的代码，`systemMessage` 提供简短提示，`additionalContext` 提供当前 TASK、修复轮次、文件、行列、规则和修复指令。最多展示 20 条问题。Runner 直接调用失败时返回非零退出码和包含 `requiredAction` 的 JSON。

| reason | 当前 Agent 的处理方式 |
| --- | --- |
| `JAVA_CHECKSTYLE_REPAIR_REQUIRED` | 在当前 TASK 修复问题，保持业务行为和公共接口，再次执行同一条编译准备命令。 |
| `JAVA_CHECKSTYLE_REPAIR_STOPPED` | 连续两次得到完全相同的问题清单，或三轮修复后仍有问题，停止自动重试，向用户报告。 |
| `JAVA_QUALITY_BLOCKED` | 工具运行失败、解析不完整或检查时源码发生变化。暂停并报告原因，不占用代码修复轮次。 |

Spotless 直接改写文件。Checkstyle 提供诊断，由当前对话的 Agent 按 [TASK 协议](../skills/autodev/autodev-code/references/task-execution.md) 修复。检查失败时已经完成的格式化和配置改动会保留。工具不暂存、不提交业务文件。

Feature 目录下的 `java-checks.json` 为最近一次检查结果，`java-checks/<runId>.json` 保存各 TASK Run 的最新完整报告，`hooks.ndjson` 记录检查摘要。

## 运行环境

在可信仓库中使用 Git、JDK 和 Maven 或项目 Maven Wrapper。Spotless 复用模块或父 POM 生效的配置，缺少时将 Spotless 2.30.0 与 Eclipse 4.19.0 配置保留在模块 POM，按需补齐 `cmbcodestyle.eclipse.xml`。受限的批次返修要求已有配置。Maven 首次运行可能需要下载依赖。

在插件根目录执行包含真实工具的测试。

```bash
TEST_JAVA_POST_HOOK=1 python3 -m unittest tests.test_java_quality -v
```
