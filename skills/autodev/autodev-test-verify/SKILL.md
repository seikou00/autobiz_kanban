---
name: autodev-test-verify
description: "Test 阶段验收与收口节点（dev.test）：写接口测试与数据库对账断言，逐条做验收判定、可信验证与证据自检，按节点选项 dev.test.extraEvidence 做 deep 质量加码，并按总结契约交回 dev.test 的五块总结。Use when 需要把本次改动的接口契约与落库一致性验完、把 PRD 验收标准逐条判定成通过或未通过、核对证据完整性或写最终总结。Not for: 确定测试范围与方案、生成 E2E 用例/数据、造数、起服务与跑单测、浏览器端到端执行。"
license: MIT
---

# autodev-test-verify

## 职责

**只管验收到收口**：接口到数据库的一致性验证、逐条验收判定、可信验证、证据自检、按节点选项做质量加码，以及 `dev.test` 的五块总结与最终收口。
本节点是看板节点 `dev.test`（`test_verify_in_progress` → `test_done`），必需锁定、保留两项 validator。

**不做**：不确定测试范围、不生成 E2E 用例/数据、不探测共享环境资源、不造数、不起服务、不跑单测与版本回归测试主流程、不操作浏览器。

路径约定：`<插件根目录>` 与 `<特性名>` 都是**占位符**，执行前要换成**字面值** —— `<插件根目录>` 换成插件的**字面绝对路径**（正斜杠，本文件所在目录的上两级就是插件根），`<特性名>` 换成当前 feature 名。**不要用环境变量**（`$PLUGIN_ROOT` / `$env:PLUGIN_ROOT` / `$FEATURE_ID`）：宿主会拒掉含环境变量展开的命令，实测报错 `Command forbidden: unsupported or dynamic shell syntax`。

**命令一条一条跑**（Test 节点命令不写 `cd … && …`、管道、`2>&1`；宿主会直接拒掉这种复合写法，实测报错：`Command forbidden: unsupported or dynamic shell syntax`）；流程记录 `flow.json` 用
`python -X utf8 "<插件根目录>/hooks/flow_sections.py" --feature "<特性名>"` 读，不要手写 `python -c` 猜结构。
完整规则见 `<插件根目录>/skills/references/command-execution.md`。

| 参考文档 | 内容 |
|---|---|
| `<插件根目录>/skills/autodev/autodev-test-verify/references/api-patterns.md` | 接口测试写法、Schema 断言、错误路径、认证用例 |
| `<插件根目录>/skills/autodev/autodev-test-verify/references/db-assertions.md` | 原始 SQL 约束断言、落库对账、唯一键与逻辑删除 |
| `<插件根目录>/skills/autodev/autodev-test-verify/references/test-base.md` | `TestBase` 代码、`api()` / `jdbc()` 句柄、`cleanDatabase()` |
| `<插件根目录>/skills/autodev/autodev-test-verify/references/evidence.md` | 可信验证、证据自检、验收判定与总结要求 |

## 输入与产出

| | 产物 |
|---|---|
| 只读输入 | `review/test-context.json`、前四个阶段的全部产物与 `review/evidence/` 证据 |
| 产出 | `review/evidence/verification.json`、`review/evidence/acceptance.json`、**`review/evidence/e2e-data.json`**（接口 / E2E 用例的输入 / 预期 / 实际）、`review/evidence/selfcheck.json`、`review/evidence/traceability.json`、`review/evidence/test-effectiveness.json`、`review/evidence/runtime-check.json`、`review/script/`（临时查数 / 造数脚本）、**`dev.test` 五块总结** |

判定：关联显式；机器判定需全部候选通过；高风险改动做 RED→GREEN 抽查；没有假绿。

**接口 / E2E 类的验收标准必须有三格** —— 报告 2.2「数据处理逻辑验证」逐条要
「输入 → 预期 → 实际」：把用例的入参、断言与实测结果写进
`review/evidence/e2e-data.json`（`criteria` 写验收标准编号），插件按编号自动并进
2.2；人工写进 `acceptance.json` 的优先。**只关联浏览器用例的（UI 类）不强制**。
缺三格会被自检拦下（错误级）—— 形状与写法见
`references/evidence.md`「接口 / E2E 类的数据处理记录」。

**先读 `review/test-context.json`** —— 验收判定要按用户给的**签名口径**分清
「令牌过期 / 签名不匹配 / 普通未授权」，这份口径只在用户上下文产物里。
读不到就在验收结论里写「签名口径未提供 + 需主 agent 补」，
**不许把未确认的 401 判成「签名问题」或「认证问题」**。

## 0. 节点入口与节点选项

进入节点先推进起点 checkpoint（幂等）：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_verify_in_progress
```

**先读 `review/test-scope.json` 的 `testNodes.options.dev.test.extraEvidence`**：

- 含 `changed-line-coverage` → 必须产出 `review/evidence/changed-line-coverage.json`；
- 含 `test-effectiveness` → 必须做 RED→GREEN 抽查并产出
  `review/evidence/test-effectiveness.json`，且其中 `required: true`（同步要求
  `test.runtime.ab=required`，缺版本回归测试产物会被收工门禁拦）；
- 列表为空（light/standard 预设默认）→ 不额外要求覆盖率/有效性抽查；
- 选项冲突 / 未知值由 `prepare_test.py` 与 `preflight.check_test_selection` 报错，先修正选择再执行。

`test_done` 之后按顺序刷新报告、写五块总结、最后停服务（见第 3 节）。中间节点
`test.prepare / test.runtime / test.e2e / test.review` 不写总结，五块总结只由本节点交回。

## 1. 接口到数据库验证

先检查 `.agents/qa-project-context.md` 和项目依赖，确认技术栈、认证、OpenAPI、错误格式、唯一键与逻辑删除。按下表选同一行的工具：

| 技术栈 | HTTP / Schema | 原始 SQL | 真库容器 |
|---|---|---|---|
| Java / Spring Boot | REST Assured 5 + JUnit 5；MockMvc 仅轻量降级 | JdbcTemplate | Testcontainers |
| Python | httpx + pytest + jsonschema | 裸连接 / psycopg | testcontainers-python |
| Node | Supertest 或 Playwright APIRequestContext + Ajv | pg / `$queryRaw` | testcontainers-node |

每个目标端点至少覆盖：

- CRUD 生命周期，以及 happy path + error path；
- 从 OpenAPI 抽 JSON Schema 做整体响应校验，优先 `additionalProperties: false`；
- 认证成功、错凭证、无 token、越权；token 动态获取；
- 关键 header、分页元数据/越界页/非法 page size；性能阈值先取基线。

写接口必须用返回 id 直接查库对账，不能再用 GET 当真相源。每个关键实体至少验证 UNIQUE、NOT NULL、FK 的 SQL 层拒绝、级联/孤儿记录，以及金额精度、时区和逻辑删除规则。

三层共用 TestBase：套件级真容器、数据源劫持、清库钩子。每个测试自建数据，唯一字段来自序列号；API 测试不要用 `@Transactional` 回滚，应用写入不在测试事务里。完整实现见 `<插件根目录>/skills/autodev/autodev-test-verify/references/test-base.md`、`api-patterns.md`、`db-assertions.md`。

### 1.1 应用内 API 测试的数据工厂（Factory）

**应用内 API 测试**（在测试代码里造数据、写接口再对账）与**端到端节点的声明式造数引擎**
（`test.e2e` 用 `hooks/test_data.py` 按 marker 造共享库的数据）是两套东西：
前者造的是**测试容器里的库**、跟生产代码同库同事务栈；后者造的是**共享环境里带 marker 的行**、
供浏览器页面筛选用。写接口测试时按下面这套做。

Java 没有 Fishery/FactoryBot 级别的标准库，**手写一个静态工厂类，30 行搞定，不要引入重量级框架**：

```java
package com.example.qa.factories;

import net.datafaker.Faker;

import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

public class UserFactory {

    private static final Faker faker = new Faker(new Locale("zh-CN"));
    private static final AtomicInteger seq = new AtomicInteger();

    public static Map<String, Object> build() {
        return build(Map.of());
    }

    /** 测试只覆盖它关心的字段，其余走默认值 */
    public static Map<String, Object> build(Map<String, Object> overrides) {
        int n = seq.incrementAndGet();
        Map<String, Object> user = new HashMap<>();
        user.put("username", "user_" + n);                    // 序列号：唯一键永远不撞
        user.put("email", "user" + n + "@test.example.com");
        user.put("displayName", faker.name().fullName());     // faker 只填不参与断言的字段
        user.put("role", "USER");
        user.putAll(overrides);
        return user;
    }

    /** trait 的 Java 等价物：命名常见状态，而不是一堆 user-admin.json */
    public static Map<String, Object> admin() {
        return build(Map.of("role", "ADMIN"));
    }

    /** 批量：列表/分页接口测试用 */
    public static java.util.List<Map<String, Object>> buildList(int count) {
        java.util.List<Map<String, Object>> list = new java.util.ArrayList<>();
        for (int i = 0; i < count; i++) list.add(build());
        return list;
    }
}
```

- 序列号是双保险：即使某次 TRUNCATE 失效，唯一键也不撞，测试失败模式从「随机挂」变成「确定性挂」。
- `displayName` 这类填充字段用 faker，但**绝不让 faker 值参与断言**（每次运行结果不同，测试失去确定性）。
- 参与断言的字段（username、email、role）全部来自序列号或测试显式覆盖。
- **关联对象**：订单依赖用户时，让订单工厂自己带上用户，测试侧零装配 ——
  `user.put("user", UserFactory.build())`（工厂套工厂）。

**清库三件套**（API 级测试的默认口径）：

| 策略 | 适用 | 速度 | 说明 |
|---|---|---|---|
| `@BeforeEach` TRUNCATE | 应用内 API 测试（本技能主场景） | 快 | `TestBase.cleanDatabase()`，先子表后父表 |
| API 逆序删除 | 独立 HTTP 黑盒测试，无库直连 | 慢 | 按创建逆序调 DELETE；幂等 DELETE 可重试 |
| 事务回滚 | 纯 DB 层测试（测试自己同一连接写入） | 最快 | **不适用于 API 级测试** —— 应用用自己的连接池，测试侧事务盖不住应用的写入 |

- TRUNCATE 实现见 `<插件根目录>/skills/autodev/autodev-test-verify/references/test-base.md`
  的 `cleanDatabase()`：逆外键依赖顺序，`FOREIGN_KEY_CHECKS=0` 期间完成所有 TRUNCATE 再恢复。
- **JUnit 5 默认串行**；开了并行（`junit.jupiter.execution.parallel.enabled=true`）时
  TRUNCATE 是全局的 —— 把「插坏数据」类断言与依赖基线行数的断言分库或串行。

**幂等 Seed 脚本**（参考数据：字典、枚举、权限）必须**幂等** —— 按业务自然键 upsert，不是主键：

```sql
-- MySQL
INSERT INTO dict_order_status(code, label) VALUES ('PAID', '已支付')
ON DUPLICATE KEY UPDATE label = VALUES(label);

-- PostgreSQL
INSERT INTO dict_order_status(code, label) VALUES ('PAID', '已支付')
ON CONFLICT (code) DO UPDATE SET label = EXCLUDED.label;
```

- 验收：连测试库跑两遍，行数不变、退出码 0。
- 严禁 `DELETE` 后 `INSERT` 的「重置式 seed」—— 断外键、自增 ID 乱跳。
- 环境分级可用 `SEED_ENV` 切换：test（2-3 条）、staging（50+ 条）、demo（精选）。
- **边界场景数据**由工厂顺手提供，不要每个测试手写：超长字符串（VARCHAR 上限 +1）、空串、纯空白、
  极值金额（0、负数、超大 `BigDecimal`）、边界日期（1970-01-01、9999-12-31、闰日）、
  特殊字符（emoji、RTL 控制符、单引号）。

## 2. 可信验证、验收与收口

`test_done` 前执行：

```bash
python "<插件根目录>/hooks/temporary_config.py" restore --feature "<特性名>"
python "<插件根目录>/hooks/post_verify.py" --feature "<特性名>" --stage test
python "<插件根目录>/hooks/acceptance_facts.py" --feature "<特性名>"
python "<插件根目录>/hooks/evidence_check.py" --feature "<特性名>"
```

- 本轮动过临时配置（认证/签名/代理）就先 `restore`：它按**改动前的工作区快照**还原并记 `restoredSha256`；文件在临时改动之后又被改过会拒绝覆盖，先把用户改动与备份合并，再用 `--reconciled <配置>=<合并后文件>` 交回。**不要 `git checkout HEAD -- <配置>`**，那会把未提交的白名单一起还原掉。
- 统一编排或定向测试完成后不再调用 `post_verify.py --run`，避免重复编译和测试；`--http` 做轻量同源冒烟，`--security` 只检查已有审计工具，缺工具必须写未执行。
- 代码测试后又改过，`verification.json` 会失效；重新验证后再刷新报告。
- **临时查数 / 造数脚本一律写 `<特性目录>/review/script/`，不要落进代码仓库** ——
  仓库里的新文件会改掉工作区指纹，`verification.json` 每次都被判「验证之后代码又变了」，
  于是要反复重跑验证。落盘命令见
  `<插件根目录>/skills/autodev/autodev-test-e2e/references/data-execution.md`
  的「临时查数 / 造数脚本放哪」。
- 鉴权、金额、状态迁移、并发、事务、边界等高风险改动，至少做一次真实 RED → 恢复 → GREEN 抽查并写 `test-effectiveness.json`；当 `dev.test.extraEvidence`（或 deep 预设）要求 `test-effectiveness` 时这是硬要求，不能写 `required: false`。
- 当 `dev.test.extraEvidence` 含 `changed-line-coverage` 时，补 `review/evidence/changed-line-coverage.json`；缺任一选项要求的证据会被 `preflight.check_test_depth / check_test_selection` 点名。
- 前端、鉴权/输入、外部调用或关键服务改动写 `runtime-check.json`，不适用项也要写原因。
- 用 `acceptance_facts.py` 取事实底稿，逐条写 `evidence/acceptance.json`，状态只用 `通过 / 未通过 / 待人工确认`。
- 关联必须是显式的：浏览器用例 `criteria`，或测试用例名/类名含验收编号；无关联就是无证据。机器判定必须所有关联候选全部通过才判「通过」；任一失败判「未通过」，任一跳过/无法判定都不能被其他通过掩盖。
- 需求到代码映射写 `evidence/traceability.json`，`code` 必须是真实存在的路径。
- 自检只报事实、不改证据。先修复缺口或如实记录未执行，再标记完成：

```bash
python "<插件根目录>/hooks/update_checkpoint.py" --feature "<特性名>" --checkpoint test_done
```

`test_done` 返回的 `reviewRequired` 可能要求继续运行 `refresh_report.py`；**按返回值执行，出最终版报告**。

## 3. 收工顺序（**服务活到收工检查之后才停**）

```
跑探针 → 跑测试/版本回归测试 → 刷新探针 → preflight_check --finish（0 处要改）
→ 刷新报告 → 最后才停服务
```

**收工检查（`--finish`）要实时复核服务是否还活着**（早期探针门禁会发请求）。
先停服务 → 收工检查必然失败 → Stop hook 反过来报「服务登记状态为 stopped，
不是可用的 running」→ 被拦两次。插件已把这个顺序做成机器门禁：
**收工检查没跑过（或还有错）时 `stop_services.py` 不停服务**。

```bash
python "<插件根目录>/hooks/preflight_check.py" --feature "<特性名>" --finish
python "<插件根目录>/hooks/refresh_report.py" --feature "<特性名>"
python "<插件根目录>/hooks/stop_services.py" --feature "<特性名>"
```

## 4. 结论要能被复核

- **前序阶段的结论要亲自复核一次再进产物** —— 阶段之间只靠磁盘产物传递，
  子代理在独立上下文里作业，**未经交叉检验的结论会把错的判断一路带进交付报告**。
  尤其「**环境缺陷**」「**不是本次改动的问题**」这类**免责性结论**必须亲自验证；
  已验证的写进产物，没验证的标注「未验证」。
- **证据要写「可复现的观测」，不是「推导出的机制」** —— 写「HTTP 200 + 响应体
  `{"success":true,"result":{...全 null}}`」，不写「后端签名不一致」。
- **矛盾的事实优先于看起来自洽的解释** —— 两个观测不可能同时为真
  （例如「直连拿到 200」与「页面报 401」），当场查清，不要在错误前提上继续深挖。
- **判定的顺序固定**：HTTP 状态码 → 业务数据是否为空 → 最后才怀疑认证。
  「200 + 数据为空」是查询条件命不中，不是签名问题。

## 5. 交回 dev.test 五块总结

按 `<插件根目录>/skills/SUMMARY-CONTRACT.md` 的 `dev.test` 交回五块总结：**测了什么、结果、没测到什么、环境与前置、结论**。

- 数字与证据一致；未执行逐条写原因；人工步骤写清楚。
- 结论只来自产物文件里的证据，**不靠推测补齐**，也不把未执行写成通过。
- 总结由本阶段交回；前面的阶段技能不写总结。
- 收口、最终版报告、五块总结与停服务全部完成后，按 `${pluginPath}/skills/references/ui-continuation-guide.md`
  处理阶段完成：输出结论与产物，提醒用户回到项目 UI、打开当前 Feature，按看板下一步提示新建对话
  进入下一阶段；**不得在当前对话中直接调用下一技能**。

## 5.1 同时交 `dev.delivery` 交付总结（**别只交五块**）

**五块总结 ≠ 全部收尾** —— 收口时**还要交一节 `dev.delivery` 交付总结**，
否则 Stop hook 会以「缺总结：交付总结」把这一轮拦下，白跑一轮。

**什么时候要交**（口径：`board_core/summary.py` 的 `delivery_required` / `required_sections`）：

| 情况 | 交不交 | 怎么写 |
|---|---|---|
| `test.review` **未被跳过**且已经跑过检视 | **要交** | 基于 `review/review.json` / `review/summary.json` 与报告页写 |
| `test.review` **被跳过**（准备阶段选了跳过） | **仍然要交** | 整节写明「**本轮未做代码检视**」+ 跳过原因（`workflowSkipReasons["test.review"]` 或 `testNodes.test.review.reason`） |
| 检视**该做却没做**（既没跳过、也没有检视结果） | 不要求 | 没有依据，写出来只会变成没根据的结论 |

**写在哪 / 怎么写**：

- 文件：`<FEATURE_DIR>/summaries/dev.delivery.json`（`FEATURE_DIR` = `<项目目录>/.autobizdevops/features/<feature>`）。
- 形状与四块写法见 `<插件根目录>/skills/SUMMARY-CONTRACT.md` 的 `dev.delivery` 一节：
  `## 结论`（能不能收、还差什么）/ `## 风险与遗留`（检视之外的风险与刻意没做的事）/
  `## 待用户确认`（要用户拍板的事）/ `## 下一步`（先做什么、**谁来做**）。
  **四块一个都不能少**；少写「待用户确认」会被提醒但不拒收，四块全没有会被拒收。
- 只写报告里拿不到的东西 —— 问题清单、覆盖率这些**报告自己会写**（6.3 / 7.1），不要复述。
- 写完入库（一条命令）：

  ```bash
  python "<插件根目录>/hooks/collect_summary.py" --feature "<特性名>" --node dev.delivery
  ```

- **入库后再停服务**：`preflight_check --finish` → 刷新报告 → **交完 `dev.delivery` 并入库** → 最后停服务。

## 本技能不覆盖的事

不确定测试范围与测试方案、不生成 E2E 用例/数据、不探测共享环境资源、不造数、不起服务、不跑定向单测与版本回归测试主流程、不做浏览器端到端执行。需要时交给 `test.prepare` / `test.runtime` / `test.e2e` / `test.review` 节点技能，或在总结中明确写「本轮未覆盖 + 原因」。
