# 命令写法与流程记录读取（Test 阶段硬规则）

写 / 执行命令、读流程记录之前先看这里。三条规则，都是被真实报错逼出来的：
**命令一条一条跑**，**路径写字面值**，**流程记录用脚本读**。

## 命令：一条命令一件事

宿主执行命令前会先校验命令形态。带 `cd … &&`、管道、`2>&1`、重定向或命令替换的复合写法
**会被直接拒掉**（Test 节点实测报错）：

```
Command forbidden: unsupported or dynamic shell syntax — cannot verify Git operations safely; use explicit commands
```

这不是脚本坏了，也不是路径错了 —— 是**命令形态**没过。**不要重试同一条命令**，
拆成一条条显式命令重跑。

| 会被拒的写法 | 应该怎么写 |
|---|---|
| `cd "<插件目录>" && python hooks/prepare_test.py ... 2>&1 \| tail -80` | `python "<插件绝对路径>/hooks/prepare_test.py" ...`（脚本用绝对路径调用，不 `cd`） |
| `python hooks/prepare_test.py ... \| tail -80` | 直接跑这条命令；输出长就读脚本写出的产物 JSON |
| `python a.py && python b.py` | 先跑 `a`，再单独跑 `b` |

## 路径：写字面值，**不要用环境变量**

**宿主会把含环境变量展开的命令拒掉** —— 下面这些写法**全部实测被拒**：

```
python "$<插件根目录>/hooks/prepare_test.py" --feature "$FEATURE_ID"
python "%PLUGIN_ROOT%/hooks/prepare_test.py" --feature "%FEATURE_ID%"
python 'C:\Users\...\hooks\prepare_test.py' --feature 特性名      # 反斜杠也敏感
```

规则（Test 阶段的脚本命令）：

- **尖括号里的内容是占位符，必须换成字面值**：
  - `<插件根目录>` → 插件的**实际绝对路径**（正斜杠）。插件根目录就是
    **本文件所在目录的上两级**（`skills/references/` → 上一级 `skills/` →
    上一级就是插件根）。
  - `<特性名>` → 当前特性名（feature 目录名）。
- **脚本路径一律绝对路径**，不 `cd`；换目录用执行工具自己的 `cwd` 参数。
- **要控制输出长度就读产物**：插件脚本把结果写进 feature 目录下的 JSON / Markdown，
  用读文件的方式看，不要接管道、不要重定向。
- **同一个脚本要跑多次就写多条命令**，不要自己拼 `for`、不要用 `&&` 串。
- 后端 / 前端仓库路径、feature 目录这类参数也是绝对路径直接传，不要拼进命令串。

> **插件的报错文案里给的命令已经是字面绝对路径** —— 那是插件运行时算出来的，
> 复制就能跑（`board_core/review/cmdline.py`）。

## 超过 60 秒的命令：走后台

宿主的 `execute` 工具**前台超时是 60 秒**：

```
execute tool killed the running process and terminated command after exceeding timeout 60.0s
[Command failed with exit code 124]
```

`prepare_test.py --stage scope` 首跑要 90~100 秒（扫前后端仓库 + 做 JUnit 发现分析 +
写 6 份产物），**必然超时**。长命令一律用**后台执行**再等终态：
`prepare_test.py` / `preflight_check.py` / `evidence_check.py` / `mvn test` 都算。

**`hooks/impact_analysis.py` 也在这个名单里** —— 它要对 Java 仓库做调用链反查、
页面定位、认证/代理线索扫描，单次实测超过 60 秒（曾被 kill 成 exit 124）。
现在它与准备阶段**共用同一份缓存**（键 = 两个仓库的 git 指纹 + scope/targets 内容）：
准备阶段已经算过就直接复用，没算过就照常算一次（**这次要放后台**），
算完的结果会被下一次复用。代码或口径变了缓存自动失效。

`prepare_test.py --stage scope` 里已经包含影响分析，**一般不必单独再跑**
`impact_analysis.py`；确要单独跑（只改了前端、或要刷新影响分析）时按后台执行。

## 凭据：环境变量读不到就换文件

宿主进程的环境块**不会刷新** —— `setx` 设了变量，当前会话仍然读不到
（实测：`setx` 报「成功」，脚本仍说「环境变量未设置」）。

两条路：

1. **环境变量** —— `review/test-targets.json` 里声明
   `backend.auth.headersFromEnv`（`{"authorization": "TEST_AUTH_TOKEN"}`）；
2. **凭据文件** —— 声明 `backend.auth.headersFromFile`
   （`{"authorization": "C:/Users/x/.autobiz-cases/token.txt"}`），
   值从文件读，**不落产物、不进命令行**。

清单里的请求头两种引用都认：`${VAR}`（环境变量）与 `${FILE:/绝对路径}`（文件内容）。
**动态签名**（每条用例的 body 不同）用 `${FILE:...}`：签名算完落一个文件，
清单里只写文件路径 —— 同一份 `ab-cases.json` 探针和版本回归测试**都能用**，
不用人工分阶段改写。

> **例外**：编码节点的前台编译按 `<插件根目录>/skills/autodev/autodev-code/references/task-execution.md`
> 走（那里明确用 `2>&1 | tee` 抓完整日志并记退出码）。本节说的是 Test 阶段的脚本命令。


## 流程记录：用脚本读，别手写 `python -c`

`flow.json` 在 feature 产物目录里，结构是：

```json
{
  "sections": [
    {"key": "dev.test", "label": "测试验证", "headline": "……",
     "markdown": "……", "storedAt": "2026-12-17T10:00:00", "gitHead": "abc1234"}
  ],
  "context": {},
  "requiredSections": ["dev.test"],
  "requiredSectionLabels": {"dev.test": "测试验证"}
}
```

**`sections` 是数组**（每节一个对象），不是「节名 → 对象」的对象。
按对象遍历（`.items()`）会报 `AttributeError: 'list' object has no attribute 'items'` ——
结构用错了，不是数据坏了。

想知道「已经写了哪几节、还差哪几节」，直接跑：

```bash
python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"
```

输出是 JSON：每节的 key / label / 入库时间 / 当时的 gitHead / 标题摘要，
外加 `requiredSections`（该有哪几节）与 `missingSections`（还差哪几节）。
退出码 0 = 读到了流程记录；1 = 没找到 feature 目录或 flow.json。

要查别的 JSON 字段用通用查询脚本（同样是单条命令）：

```bash
python -X utf8 "<插件根目录>/hooks/query_json_fields.py" --file "<绝对路径>" --field "sections.*.key"
```

## 节点 / checkpoint 状态：看板适配器

想知道「现在在哪个节点、哪个节点完成了」，别读 `flow.json`（那是总结记录，不是节点状态），
用看板适配器：

```bash
python -X utf8 "<插件根目录>/inspect_state.py" --workspace "<项目集合工作区>" --mode run --project "<项目名>" --feature "<特性名>"
```

输出的 `run.currentNodeId` 是当前节点，`run.nodes[]` 里每个节点带自己的状态。
