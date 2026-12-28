# autobizdevops

## Code 阶段的 Java 静态检查

插件在 [update_checkpoint.py](hooks/update_checkpoint.py) 成功写入状态后调用 [Java 检查 Hook](hooks/code_done_java_checks.py)。无需安装或调用 `code-simply`。原有的编译检查继续独立运行。

- 进入 `code_in_progress` 时，根据 `.autobizdevops/modules_compile.json` 的模块路径，记录每个 Git 仓库的提交和已有 Java 改动。
- 从 `code_in_progress` 进入 `code_done` 时，检查本阶段变更且仍存在的 Java 文件，包含已提交、未提交和未跟踪的文件。按文件检查完整内容，已有改动且本阶段未再变化的文件不参加检查。
- 重复写入相同状态、校验失败或使用 `--dry-run` 时跳过。直接手工修改状态文件不会触发检查。

| 工具 | 检查范围 |
| --- | --- |
| [Checkstyle 9.3](tools/java/checkstyle.xml) | 未使用或冗余的导入、未使用的局部变量、多变量声明、单行多语句、空语句、空 catch、字符串字面量比较、可简化的布尔表达式和返回分支 |
| Checkstyle 复杂度 | 圈复杂度超过 10、方法超过 60 行、参数超过 7 个、同类 if 或 for 嵌套到第 3 层、try 嵌套到第 2 层 |
| [Spotless](tools/java/spotless.xml) | 仅对 Maven 模块执行 `spotless:check`，遵循项目的 Java 格式和文件范围。未声明 Spotless 时，临时使用 [Eclipse 格式配置](tools/java/cmbcodestyle.eclipse.xml)，包括 4 空格缩进、150 列折行目标和 CRLF 换行。不会执行自动格式化或改写原 POM。 |

每个 Feature 的报告位于 `.autobizdevops/features/<feature>/java-checks.json`，摘要写入同目录的 `hooks.ndjson`，事件名为 `java-checks`。普通命令行会显示摘要，`--json` 保持原有输出格式。检查结果仅作提示，不会回退已写入的 checkpoint。

`CLEAN` 表示工具在其检查范围内未发现问题，`FINDINGS` 表示发现问题，`SKIPPED` 表示无适用文件，`PARTIAL` 和 `BLOCKED` 表示部分或全部检查未能完成。基线或模块清单异常时请查看报告中的 `errors`。

需要 Python 3.9+、Git 和 Java。Checkstyle 已随插件打包。Spotless 使用业务仓库的 Maven Wrapper 或本机 Maven，离线环境需提前缓存插件、格式化器和构建依赖。仅在可信业务仓库中运行 Maven。

在插件根目录运行包含真实工具的测试。

```bash
TEST_JAVA_POST_HOOK=1 python3 -m unittest discover -s tests -p 'test_code_done_java_checks.py' -v
```
