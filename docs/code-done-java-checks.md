# Code 阶段的 Java 检查

标准流程和使用同一 Code 节点的自定义流程通过 `hooks/update_checkpoint.py` 触发检查。TASK Runner 的首批任务进入 `code_in_progress` 时，Hook 从当前 Feature 的 `plan.json` 读取 `codeWorkspaces`，按 Git 仓库记录提交和已有 Java 改动。目录绑定到子模块时，只检查绑定目录下的文件。

最后一个批次通过原有门禁、从 `code_in_progress` 成功写入 `code_done` 后，Hook 检查本阶段新增或修改且仍存在的 Java 文件，包括已提交、未提交和未跟踪的文件。检查以整个文件为单位。进入 Code 前已有且内容未再变化的文件会跳过。重复写入同一状态、门禁拒绝、`--dry-run` 和手工编辑状态文件都不会触发检查。Lite 使用独立的 checkpoint，本 Hook 不处理 Lite。

## 工具和业务仓库变更

- Checkstyle 9.3 使用[插件自带的规则](../tools/java/checkstyle.xml)和 JAR，检查无用导入、未使用的局部变量、空语句、空 catch、布尔表达式和方法复杂度等。
- Spotless 按 Java 文件向上查找最近的 Maven 模块，调用仓库的 Maven Wrapper 或本机 Maven，使用 `spotless:check` 检查变更文件。请只在可信仓库使用。首次运行可能需要从配置的 Maven 仓库下载依赖。
- 优先复用模块或父 POM 已生效的 Spotless 配置。缺少插件时，Hook 在模块 `pom.xml` 的 `build/plugins` 中写入 Spotless 2.30.0 和 Eclipse 4.19.0 配置，按需补齐 `cmbcodestyle.eclipse.xml`。已有格式文件保留。新增配置不绑定 Maven 生命周期。
- 即使格式检查发现问题或 Maven 失败，也会保留新增配置。Hook 不运行 `spotless:apply`，也不会暂存或提交业务代码。

## 查看结果

在 `.autobizdevops/features/<feature>/java-checks.json` 中查看基线和最终报告。检查摘要写到同目录的 `hooks.ndjson`，事件名为 `java-checks`。命令行的 `--json` 输出保持原格式，检查仅告警，不回退 checkpoint。

`CLEAN` 表示检查范围内未发现问题，`FINDINGS` 表示有发现，`SKIPPED` 表示无适用文件，`PARTIAL` 和 `BLOCKED` 表示部分或全部检查未完成。缺少仓库绑定、基线异常或检查期间文件变化时，请查看 `errors`。检查独立运行，无需安装 code-simply。

在插件根目录准备好 Git、JDK 和 Maven 后，运行包含真实工具的测试。

```bash
TEST_JAVA_POST_HOOK=1 python3 -m unittest tests.test_code_done_java_checks -v
```
