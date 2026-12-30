# AI代码交付报告

**功能：新增人员分页查询接口 POST /system/person/list。**

| 项目 | 内容 |
| --- | --- |
| Feature | F-DEMO |
| 变更基线 | 未提供（本次基于工作区未提交改动，没有基线提交可比） |
| 本次代码版本 | dace704（feature/F-DEMO） |
| 证据对应版本 | dace704 |
| Verify结论 | verify_done |
| 人工审查状态 | 待审查 |
| 验证环境 | # 验证环境  - 测试库：Testcontainers MySQL 8.0 - 构建：JDK 17 / Maven 3.9 |

> 本报告只汇总需求、代码差异与检视结果，**不改变验收结论，也不代表人工批准合入**。

> **读法：** 标「本轮未覆盖」的地方是**没有规则或采集通道**，不等于没有问题；标「未提供」的地方是**证据没拿到**，不代表没做。

## PART 00 AI代码可信检测报告

### CH 00 交付速览

#### 0.1 项目信息

本次交付结论：本次交付大部分可收，但 E2E 里的越权用例失败，需修复后再上。（前置已完成：需求清洗、增量编码）

改动落在 5 个文件上；静态规则扫了 18 个文件、54 条规则，检出 5 个问题。

检出 5 个问题 —— 修完之前不能说可信；业务逻辑、并发、安全不在规则覆盖范围内，仍需人工确认。另有 9 项需要修改或加强（见下）。

**交付结论：** 检出 1 个严重问题，修复并复验前不应推进。

**下一步先做什么：** 修复越权校验并重跑 E2E，由开发同学负责。 —— 明细见 12.4。

**这次交付还差什么：** E2E-07 越权请求未被拒绝（失败），需修复越权校验后重跑 E2E。 —— 明细见 12.3。


#### 0.2 变更及验证概览

| 指标 | 结果 | 说明 |
| --- | --- | --- |
| 需求落实 | 已核对 | 验收标准 5 项：通过 1、未通过 1、手工验证 3 |
| 变更范围 | 已列出 | 改动落在 5 个文件，其中 5 个被规则扫描到；计划里写了 4 个文件，1 个不在计划内（ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java） |
| 过程受控 | 有记录 | 已记录 3 个节点的总结与本次检视结果；Hook 事件流水 4 条（涉及 biz.prd、dev.plan、dev.code、dev.delivery）—— 覆盖的是状态推进，不覆盖运行时门禁本身 |
| 验证充分性 | 部分已验证 | 静态规则 54 条 / 18 个文件；另有 编译 通过、单元测试 24 通过 / 0 失败 / 0 跳过、E2E 测试 6 通过 / 1 失败 / 0 跳过、变更行覆盖率 变更行覆盖率 87%、性能与压力测试 未执行；规则覆盖不到业务逻辑、并发与安全 |
| 遗留风险 | 1 项阻断 / 2 项重点 / 2 项待确认 | 静态检视检出 5 个问题（严重 1、高 2）；需求与流程侧另有 2 项待确认事项 |
| 证据有效性 | 无法核对 | 证据对应版本 dace704；未取到当前仓库状态，无法核对检视之后是否又有改动 |

**口径：** 指标是**分项结论**，不给「可信度 98 分」这种综合分。


#### 0.3 阻断及风险关注问题

**检视出的重要问题（严重 / 高 / 架构红线）：**

| 问题 | 位置 |
| --- | --- |
| 业务代码直接调用 Mapper 越过 Service 层 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57 |
| 用 == 比较字符串 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:91 |
| 方法过长，混合了参数校验、分页与结果拼装 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:63 |

重要问题的明细与改法见 6.3 问题清单。

**待确认事项（各阶段自述）：** 2 条 —— 明细见 13.1。

**收尾总结：** 写明 1 项遗留（见 12.3）、下一步 1 项（见 12.4）。


#### 0.4 验证覆盖一览

**口径：** 功能性 = 对本次交付的**具体功能实现**做验证（需求 → 代码 → 前端；证据既来自代码，也来自前端）；非功能性 = 对**代码本身**的判断（代码问题检查）。两者的结论不能互相替代。

| 类别 | 检查类型 | 结果 | 证据及边界 |
| --- | --- | --- | --- |
| 功能性 | 编译 | 通过 | build.log |
| 功能性 | 单元测试 | 24 通过 / 0 失败 / 0 跳过 | UNIT_TEST_REPORT.md |
| 功能性 | 变更行覆盖率 | 变更行覆盖率 87% | coverage-report.md |
| 功能性 | 质量底线（防降标） | 通过 | quality-floor.json |
| 功能性 | 完成前新鲜验证 | 通过（命令、日志与当前代码版本一致） | verification.json |
| 功能性 | 测试有效性抽查 | 通过 | test-effectiveness.json |
| 功能性 | 运行时与安全检查 | 通过 | runtime-check.json |
| 功能性 | 自动编译/测试 | 自动验证通过 | auto-run.json |
| 功能性 | 轻量性能基线 | 已采集轻量基线 | performance-baseline.json |
| 功能性 | 依赖/密钥安全扫描 | 已运行工具未发现阻断项 | security-scan.json |
| 功能性 | 可观测性静态检查 | 通过 | observability-check.json |
| 功能性 | E2E 测试 | 6 通过 / 1 失败 / 0 跳过 | E2E_REPORT.md |
| 功能性 | 浏览器端到端测试 | 2 通过 / 1 失败 / 0 跳过 | ；用户手动完成的步骤：登录（用户在宿主内置浏览器里手动完成，agent 复用会话继续） |
| 功能性 | 浏览器端到端用例清单 | 见 0.6 | 逐条：要完成的页面 / 截图 / 结论 |
| 功能性 | 真实环境联调 | 通过 | integration.json |
| 功能性 | 测试范围（按代码改动） | 后端 2 个模块 / 2 个对应测试；前端 1 个模块 / 1 个对应测试 | 后端项目：D:\workspace\demo\ruoyi-backend；前端项目：D:\workspace\demo\ruoyi-ui；有 1 处改动**没有对应测试文件**：ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonExportController.java；有 1 处改动**没有对应测试文件**：src/api/person.js；建议命令：`mvn -q -pl ruoyi-admin -am test -Dtest=PersonControllerTest`、`mvn -q -pl ruoyi-system -am test -Dtest=PersonServiceTest`、`npm test -- src/views/person/__tests__/index.test.js` |
| 功能性 | 测试前置条件 | 已提供 | 后端启动：`mvn spring-boot:run -pl ruoyi-admin -am`，地址 http://localhost:8080，jwt权限控制（用测试用户登录拿 token，不硬编码在配置里）；前端启动：`npm run dev`，地址 http://localhost:80；浏览器端到端（用宿主内置浏览器），登录由用户手动完成：登录这一步由用户在宿主内置浏览器里手动完成 |
| 功能性 | 测试方案 | 未提供 | 没有 `review/test-plan.md` —— 测试节点开始前把「测什么 / 判定标准 / 排除项 / 回归范围 / 阻塞项」写下来 |
| 非功能性 | 静态规则检查 | 检出 5 个问题 | 静态规则 54 条，扫了 18 个文件；规则覆盖不到业务逻辑、并发与安全 |
| 非功能性 | 独立代码评审 | 通过 | independent-review.json |
| 非功能性 | 性能与压力测试 | 未执行 | 本次不做生产吞吐与并发容量的结论 |



#### 0.5 本次报告对应的代码版本

**本次报告对应版本：** `dace704`（feature/F-DEMO）

**代码与证据一致性：** 检视时对应版本 `dace704`，但取不到当前仓库状态 —— 检视之后是否又有改动无法核对。

**版本怎么管** 在 11.2；这里只报本次对应哪一版。


#### 0.6 浏览器端到端用例清单

**总体结论：** 2 通过 / 1 失败 / 0 跳过

**用户手动完成的步骤：** 登录（用户在宿主内置浏览器里手动完成，agent 复用会话继续）

**1. 人员列表分页（第 2 页）**

| 项 | 内容 |
| --- | --- |
| 要完成的页面 | /staff/list?page=2 |
| 结论 | 通过 |
| 截图 | ![list-p2.png](review/evidence/screenshots/list-p2.png) |

**2. 导出人员报表**

| 项 | 内容 |
| --- | --- |
| 要完成的页面 | /staff/export |
| 结论 | 未通过 |
| 截图 | ![list-empty.png](review/evidence/screenshots/list-empty.png) |

**3. 人员详情页字段展示**

| 项 | 内容 |
| --- | --- |
| 要完成的页面 | /staff/detail/1024 |
| 结论 | 通过 |
| 截图 | 未附截图 |



#### 0.7 Test 节点执行情况

已执行但没交节点总结 3；未执行 2

| 节点 | 本轮口径 | 实际执行 | 结论与说明 |
| --- | --- | --- | --- |
| 测试准备 | 启用（必做） | 已执行但没交节点总结 | 缺产物：review/test-plan.md、review/prepare-gaps.json、review/impact-analysis.json、review/evidence/compile.txt |
| 端到端验证 | 启用（可选） | 已执行但没交节点总结 | 缺产物：review/browser-cases.json、review/test-data.json、review/evidence/data-probe.json、review/evidence/browser-mode.json |
| 代码检视 | 启用（可选） | 未执行 | 缺产物：review/review.json |
| 定向测试 | 启用（可选） | 未执行 | 缺产物：review/evidence/unit-test.json |
| 测试验收与收口 | 启用（必做） | 已执行但没交节点总结 | — |

**读法：** 「本轮口径」是这一轮打算做哪些节点；「实际执行」按磁盘上真实留下的总结与产物判定 —— 选了启用但什么都没留下的节点会显示为未执行。


## PART 01 功能性验证

> 对本次交付的具体功能实现做验证 —— 需求 → 代码 → 前端

### CH 02 需求落实与正确性验证

#### 2.1 验收标准清单

| 编号 | 验收标准 | 来源 | 机器判定 | 最终结论 | 证据 |
| --- | --- | --- | --- | --- | --- |
| FR1-1 | 传入页码与页大小能正确分页 | PRD.md · FR1 | 无证据 | 通过 | UNIT_TEST_REPORT.md · UT-01（人工补写） |
| FR1-2 | 无数据时返回空列表而非报错 | PRD.md · FR1 | 无证据 | 手工验证 | 未提供 |
| FR1-3 | 越权访问其他企业数据时拒绝并记录 | PRD.md · FR1 | 无证据 | 未通过 | E2E_REPORT.md · E2E-07（越权请求未被拒绝）（人工补写） |
| FR2-1 | 导出内容与查询结果一致 | PRD.md · FR2 | 无证据 | 手工验证 | 未提供 |
| FR2-2 | 单次导出上限 5000 条，超出时分批 | PRD.md · FR2 | 无证据 | 手工验证 | 未提供 |

**读法：** 「机器判定」是插件按测试产物算出来的 —— 关联到的用例全过就是通过、有失败就是未通过、没有用例关联就是无证据；「最终结论」是模型 / 人工确认的结论。**两者都不是业务验收签字。**

每条的证据明细见 2.3，未落实统计见 2.4。


#### 2.2 数据处理逻辑验证

**逐条的数据处理验证记录**（验收标准原文见 2.1）：

| 编号 | 输入 | 预期 | 实际 | 结论 |
| --- | --- | --- | --- | --- |
| FR1-1 | 未提供 | 未提供 | 未提供 | 通过 |
| FR1-2 | 未提供 | 未提供 | 未提供 | 手工验证 |
| FR1-3 | 未提供 | 未提供 | 未提供 | 未通过 |
| FR2-1 | 未提供 | 未提供 | 未提供 | 手工验证 |
| FR2-2 | 未提供 | 未提供 | 未提供 | 手工验证 |

**本轮没有可自动呈现的数据处理验证记录** —— 验收标准清单拿到了（5 条），但没有一条写了输入 / 预期 / 实际。

**补齐通道：** 在 `review/evidence/acceptance.json` 的对应条目里补 `input` / `expected` / `actual` 三个字段，重跑 `hooks/refresh_report.py` 即并入本节。


#### 2.3 正确性验证详细记录

**逐条记录**（验收标准原文见 2.1）：

| 编号 | 验证证据 | 机器判定 | 最终结论 | 待确认 |
| --- | --- | --- | --- | --- |
| FR1-1 | UNIT_TEST_REPORT.md · UT-01 | 无证据 | 通过 | — |
| FR1-2 | 未提供 | 无证据 | 手工验证 | 这条还没有可引用的验证证据，报告不代判 |
| FR1-3 | E2E_REPORT.md · E2E-07（越权请求未被拒绝） | 无证据 | 未通过 | — |
| FR2-1 | 未提供 | 无证据 | 手工验证 | 这条还没有可引用的验证证据，报告不代判 |
| FR2-2 | 未提供 | 无证据 | 手工验证 | 这条还没有可引用的验证证据，报告不代判 |

**读法：** 「验证证据」列的是**显式关联到这条验收标准的测试用例**（用例名 · 结果 · 来源文件）；「机器判定」是插件按这些用例算的；「最终结论」是模型 / 人工确认的。


#### 2.4 未落实与未验证项

**未落实与未验证项（按验收标准统计）：**

| 类别 | 条数 | 编号 | 说明 |
| --- | --- | --- | --- |
| 已判定未通过 | 1 | FR1-3 | 有结论，结论是「未通过」 |
| 无任何证据 | 3 | FR1-2、FR2-1、FR2-2 | 没有用例显式关联到这条，报告不代判 |

**读法：** 条数与编号在此统计，清单原文见 2.1，逐条证据见 2.3。


### CH 03 业务场景验证

#### 3.1 业务场景清单

**业务场景清单：** 5 个场景（其中 4 个有截图证据）。

| 场景 | 预期结果 | 实际结果 | 证据 |
| --- | --- | --- | --- |
| 人员分页查询 | 返回第二页 10 条 | 返回第二页 10 条 | ![list-p2.png](review/evidence/screenshots/list-p2.png) |
| 空结果查询 | 返回空列表 | 返回空列表 | ![list-empty.png](review/evidence/screenshots/list-empty.png) |
| 人员列表分页（第 2 页） | — | 通过 | ![list-p2.png](review/evidence/screenshots/list-p2.png) |
| 导出人员报表 | — | 未通过 | ![list-empty.png](review/evidence/screenshots/list-empty.png) |
| 人员详情页字段展示 | — | 通过 | — |

**截图证据的版本：** 截图未记录拍摄时的代码版本，无法核对是否过期。


#### 3.2 操作步骤与预期结果

**操作步骤与预期结果：**

| 场景 | 操作步骤 | 预期结果 |
| --- | --- | --- |
| 人员分页查询 | 1. 打开人员列表；2. 传 pageNo=2&pageSize=10 | 返回第二页 10 条 |
| 空结果查询 | 1. 用不存在的姓名查询 | 返回空列表 |


#### 3.3 实际结果与截图证据

**实际结果与截图证据：**

| 场景 | 实际结果 | 证据 | 原因 |
| --- | --- | --- | --- |
| 人员分页查询 | 返回第二页 10 条 | ![list-p2.png](review/evidence/screenshots/list-p2.png) | — |
| 空结果查询 | 返回空列表 | ![list-empty.png](review/evidence/screenshots/list-empty.png) | — |
| 人员列表分页（第 2 页） | 通过 | ![list-p2.png](review/evidence/screenshots/list-p2.png) | — |
| 导出人员报表 | 未通过 | ![list-empty.png](review/evidence/screenshots/list-empty.png) | — |
| 人员详情页字段展示 | 通过 | — | — |

**截图证据的版本：** 截图未记录拍摄时的代码版本，无法核对是否过期。


#### 3.5 未做场景与原因

**本次业务场景验证：共 5 个场景，其中 4 个有截图证据**（清单见 3.1）。

**口径：** 状态写着「未执行」的用例不算验过 —— 空白页的截图不算证据。

**未覆盖的场景（1 个）：**

| 场景 | 状态 | 原因 |
| --- | --- | --- |
| 人员详情页字段展示 | 通过 | — |

**仍需业务操作确认的验收标准：** 下列 5 条本轮没有场景证据 —— 报告只列清单，不代业务判定：

| 编号 | 验收标准 | 本轮未覆盖原因 | 需要什么才能确认 |
| --- | --- | --- | --- |
| FR1-1 | 传入页码与页大小能正确分页 | 本轮未安排端到端覆盖 | 业务实际操作 + 截图证据 |
| FR1-2 | 无数据时返回空列表而非报错 | 本轮未安排端到端覆盖 | 业务实际操作 + 截图证据 |
| FR1-3 | 越权访问其他企业数据时拒绝并记录 | 本轮未安排端到端覆盖 | 业务实际操作 + 截图证据 |
| FR2-1 | 导出内容与查询结果一致 | 本轮未安排端到端覆盖 | 业务实际操作 + 截图证据 |
| FR2-2 | 单次导出上限 5000 条，超出时分批 | 本轮未安排端到端覆盖 | 业务实际操作 + 截图证据 |


### CH 04 需求与代码双向追溯

#### 4.1 需求条目 → 代码位置映射

**需求条目 → 代码位置映射：** 2 条（路径已逐条核对）。

| 需求条目 | 代码位置 | 验证证据 | 备注 |
| --- | --- | --- | --- |
| FR1-1 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:42 | UT-01 | — |
| FR1-2 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:58 | — | 缺回归用例 |

**补齐通道：** 需求 → 代码位置的映射写进 `review/evidence/traceability.json`（字段：`requirement` / `code` / `evidence` / `note`），重跑 `hooks/refresh_report.py` 即并入本章。


#### 4.2 需求覆盖度

**需求覆盖度（按需求 → 代码位置的映射统计）：**

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| 验收标准总数 | 5 | 清单见 2.1 |
| 映射表条目数 | 2 | 核对过路径的映射行数 |
| 其中能对上代码位置 | 2 条（40%） | 验收标准编号出现在映射表里 |
| 映射表里对不上验收标准的条目 | 0 条 | 见 4.3 |

**读法：** 这个比例来自**需求到代码位置的映射表**（路径已逐条核对存在性），不是代码改动量的自动比对。


#### 4.3 需求外内容检查

**需求外内容检查：**

**改了但没有被任何需求映射覆盖的文件：8 个** —— 这些改动在需求侧找不到对应，需要确认是不是需求外的内容：

| 文件 |
| --- |
| ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java |
| ruoyi-admin/src/main/java/com/ruoyi/web/service/system/PersonService.java |
| ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java |
| ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java |
| ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java |
| ruoyi-admin/src/main/java/com/ruoyi/web/service/system/PersonService.java |
| ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java |
| ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java |


#### 4.4 需求 → 实现 → 验证证据追溯链

**需求 → 实现 → 验证证据追溯链：**

| 需求条目 | 实现位置 | 验证证据 |
| --- | --- | --- |
| FR1-1 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:42 | UT-01；机器判定：无证据；最终结论：通过 |
| FR1-2 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:58 | 机器判定：无证据；最终结论：待人工确认 |


### CH 05 代码改动清单

#### 5.1 新增文件清单

| 路径 | 类型 | 增删行 |
| --- | --- | --- |
| ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java | 新增 | +186 / −0 |
| ruoyi-admin/src/main/java/com/ruoyi/web/service/system/PersonService.java | 新增 | +128 / −0 |
| ruoyi-system/src/main/java/com/ruoyi/system/mapper/system/PersonMapper.java | 新增 | +64 / −0 |
| ruoyi-admin/src/test/java/com/ruoyi/web/controller/system/PersonControllerTest.java | 新增 | +96 / −0 |

**备注：** 复制候选由 `copy-files.json` 单列（见 5.3）；没有候选时也不能据此断言没有复制。


#### 5.2 修改文件清单

| 路径 | 类型 | 增删行 |
| --- | --- | --- |
| ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java | 修改 | +42 / −17 |


#### 5.3 复制文件清单

**复制文件候选：1 个。**

| 来源 | 目标 | 相似度 | 检测方式 |
| --- | --- | --- | --- |
| PersonController.java | PersonExportController.java | 78.0% | content-similarity |

**读法：** 候选需人工确认，不自动改文件、也不作为需求追溯证据。


#### 5.4 删除与迁移文件清单

**本次没有删除或迁移的文件。**


#### 5.5 改动波及的入口

**① 直接受影响：改动文件里声明的入口**

未在改动文件里识别到入口方法（注解式入口：HTTP 端点、MQ 消费、定时任务、RPC 服务）。

自定义调度框架、反射注册、配置式路由等写法认不出来；间接影响见下面②。

**② 间接受影响：调用链上的入口**（改的是链路中间的方法时）

未找到「改动文件之外」的受影响入口。


**边界：** 这套影响分析按方法名匹配、没有类型解析 —— 反射调用、动态代理、事件总线、跨仓库调用与配置式路由认不出来；追溯深度上限 3 层。入口清单是「改动波及范围的**下界**」，不是全部受影响面。


### CH 07 完备性

#### 7.1 代码覆盖检查

**变更行覆盖率：** 变更行覆盖率 87%（证据：coverage-report.md）

**验证是否覆盖到变更：** 没有覆盖率数据时，只能靠验收标准逐条对照（见 2.1 / 2.3）与问题清单（见 6.3）推断，**不能给出覆盖率数字**。


#### 7.2 边界条件处理

**本轮没有针对边界条件的专门规则**（空值、缺省、非法值、越界）。

**间接相关的命中：** 不可达语句与 switch 缺 break —— 它们会落在异常或分支写错上，但不等于边界处理到位。

**边界/属性测试计划：** 已生成 8 条边界/属性测试建议（未执行）（3 条建议，未执行；证据：boundary-test-plan.json）

**属性测试：** 通过 —— 500 个用例，0 处违反（证据：property-test.json）


#### 7.3 异常与错误路径

**异常与错误路径（日志规范：异常堆栈不得直接打到标准输出、不得打印未实现 toString 的对象）：本轮未检出。**

异常处理类规则本轮没有命中 —— 只说明这些规则覆盖到的写法没有问题。


#### 7.4 幂等与重复提交

**幂等与重复提交（消息 key 唯一性）：本轮未覆盖。**

这条规则本轮**没有真正扫到代码** —— 未检出不代表没问题，需要真的扫过才能下结论。

**属性测试（幂等性不变量）：** 通过 —— 500 个用例，0 处违反（证据：property-test.json）

**边界/属性测试计划（未执行）：** 已生成 8 条边界/属性测试建议（未执行）（证据：boundary-test-plan.json）


#### 7.5 死代码与未使用声明

**死代码与未使用声明：本轮未检出。**

死代码与未使用声明本轮**没有规则覆盖** —— 未检出不代表没有，只是这轮没有对应的检查规则。


#### 7.6 已知未覆盖边界

**本报告里明确标为「未覆盖」的检查项：**

| 位置 | 检查项 | 为什么没覆盖 |
| --- | --- | --- |
| CH 03 | 业务场景验证 | 整章没有采集通道 |

**读法：** 出现「未覆盖」只说明本轮没有对应规则或采集通道，**不等于没有问题**。


## PART 02 非功能性验证

> 对代码本身做判断 —— 静态规则 / 独立评审 / 性能压测

> **并发维度（线程安全、共享状态、锁与事务）与安全的三类检查（注入类、鉴权越权）本轮有**脚本规则覆盖形态**（写法层面）；语义层面的正确性仍需人工确认 —— 本篇结论不能写成「无问题」。**

### CH 06 代码质量与一致性

#### 6.1 云应用架构转型问题

**云应用架构转型问题：**

| 项 | 值 |
| --- | --- |
| 规则条数 | 54 |
| 扫描文件数 | 18 |
| 命中问题数 | 5 |

| 严重程度 | 数量 | 占比 |
| --- | --- | --- |
| 严重 | 1 | 20% |
| 高 | 2 | 40% |
| 中 | 1 | 20% |
| 低 | 1 | 20% |

**读法：** 规则只覆盖写法与结构 —— **业务逻辑、并发与大部分安全风险不在覆盖范围内**（见 7.6）。


#### 6.2 检视维度覆盖说明

**检视维度覆盖：**

| 维度 | 本次结果 | 性质 | 口径 |
| --- | --- | --- | --- |
| 代码风格 | 检出 3 个 | 不阻断合入 | 写法层面的问题：命名、格式、注释、未使用的声明、常见缺陷写法。不阻断合入，但会拖慢后续维护。 |
| 架构复杂度 | 检出 1 个 | 不阻断合入 | 结构层面的负担：方法过长、嵌套过深、重复代码块、职责混杂。不阻断合入，但会让后续改动越来越难做。 |
| 云应用架构转型 | 未检出 | 不阻断合入 | 往云上迁时必须处理的问题：配置外置、状态外置、依赖治理、可观测性、优雅停机。留在代码里就是上云时还得再来一遍的技术债。 |
| 架构红线 | 检出 1 个 | 违反即不得合入 | 违反即不得合入的硬约束：各项目编码公约里的「编码红线」表（跨项目基线 8 条，个别项目另有 1~2 条）。 |

**覆盖边界：** 云应用架构转型 本次没有检出问题；问题数为 0 不代表没有问题。



#### 6.3 问题清单

**检出 5 个问题**（严重 1、高 2、中 1、低 1）。

| 严重度 | 维度 | 位置 | 问题 | 说明 | 建议 |
| --- | --- | --- | --- | --- | --- |
| 严重 | 架构红线 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57 | 业务代码直接调用 Mapper 越过 Service 层 | Controller 里注入并直接调用了 PersonMapper，跨过了 Service 的边界。 | 把数据访问收回 Service，Controller 只做参数与返回。 |
| 高 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:91 | 用 == 比较字符串 | Java 的 == 比较的是引用。 | 改成 a.equals(b)。 |
| 高 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:63 | 方法过长，混合了参数校验、分页与结果拼装 | 单方法超过 120 行，分支超过 8 个。 | 拆成校验 / 查询 / 拼装三段。 |
| 中 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:44 | 响应字段没有用驼峰命名 | 响应 Map 里放了 user_name 这类下划线字段。 | 统一成驼峰。 |
| 低 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:12 | 定时器用完没有清理 | setInterval 没有对应的 clearInterval。 | 补上清理。 |

**读法：** 说明与建议两列来自规则本身；「未检出」不等于没问题（见 6.2）。


#### 6.5 命名一致性

**命名一致性（API 规范：路径小写 / 短横线、响应字段驼峰）：检出 1 个。**

| 问题 | 维度 | 位置 |
| --- | --- | --- |
| 响应字段没有用驼峰命名 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:44 |


#### 6.6 配置一致性

**配置一致性（连接串必配参数、连接池探活、数据源连接规范）：检出 2 个。**

| 问题 | 维度 | 位置 |
| --- | --- | --- |
| 业务代码直接调用 Mapper 越过 Service 层 | 架构红线 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57 |
| 方法过长，混合了参数校验、分页与结果拼装 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:63 |

**口径：** 脚本规则判的是**形态**（写法上有没有这个坑），语义层面的正确性仍需人工确认。


### CH 08 并发与性能

#### 8.1 共享可变状态与线程安全

**共享可变状态与线程安全（前端副作用清理）：本轮未覆盖。**

这条规则本轮**没有真正扫到代码** —— 未检出不代表没问题，需要真的扫过才能下结论。


#### 8.2 异步与并发执行

**异步与并发执行：本轮未检出。**

并发相关的规则本轮没有命中 —— 但规则只有这 2 条，**线程安全、共享状态、锁与事务仍未验证**（见 8.1、8.3）。


#### 8.3 数据库事务与锁

**数据库事务与锁（事务边界：事务内不做外部调用）：检出 2 个。**

| 问题 | 维度 | 位置 |
| --- | --- | --- |
| 业务代码直接调用 Mapper 越过 Service 层 | 架构红线 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57 |
| 方法过长，混合了参数校验、分页与结果拼装 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:63 |

**口径：** 脚本规则判的是**形态**（写法上有没有这个坑），语义层面的正确性仍需人工确认。


#### 8.4 性能结论边界（无压测证据即写未执行）

**轻量性能基线：** 已采集轻量基线（证据：performance-baseline.json；不是压测结论）

**性能与压力测试：** 未执行（证据：本次不做生产吞吐与并发容量的结论）

**结论边界：** 没有压测数据时，报告只能写「未执行」；任何「性能没问题」的说法都不成立。


#### 8.5 本次未做的性能验证

**上述性能验证均已提供证据。**


### CH 09 安全性

#### 9.1 敏感信息处理

**敏感信息处理：本轮未检出。**

敏感信息处理本轮没有命中 —— 明文密码（配置文件）与硬编码密钥（代码）两条规则都没有命中；**其它敏感项（令牌、个人信息等）本轮没有规则覆盖**。


#### 9.2 代码安全

**代码安全（危险动态执行）：本轮未检出。**

危险动态执行检测本轮没有命中。

**注入类检查（命令注入 / SQL 拼接 / 反序列化 / 表达式注入）：检出 5 个。**

| 问题 | 维度 | 位置 |
| --- | --- | --- |
| 业务代码直接调用 Mapper 越过 Service 层 | 架构红线 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57 |
| 用 == 比较字符串 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:91 |
| 方法过长，混合了参数校验、分页与结果拼装 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:63 |
| 响应字段没有用驼峰命名 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:44 |
| 定时器用完没有清理 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:12 |

**口径：** 脚本规则判的是**形态**（写法上有没有这个坑），语义层面的正确性仍需人工确认。

**口径：** 这一节是**脚本规则**判形态（拼接、动态执行、反序列化这类写法），语义层面的可利用性仍需人工确认。


#### 9.4 鉴权与越权

**鉴权与越权：检出 3 个。**

| 问题 | 维度 | 位置 |
| --- | --- | --- |
| 用 == 比较字符串 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:91 |
| 响应字段没有用驼峰命名 | 代码风格 | ruoyi-framework/src/main/java/com/ruoyi/common/utils/StringUtils.java:44 |
| 定时器用完没有清理 | 架构复杂度 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:12 |

**口径：** 脚本规则判的是**形态**（写法上有没有这个坑），语义层面的正确性仍需人工确认。


#### 9.5 依赖与供应链

**新增 / 变更依赖核对：本轮未覆盖。**

本轮**没有依赖清单规则**（不做版本锁定、来源核对这类检查），也**不判漏洞** —— 插件没有网络，不接 SCA。

**边界：** 依赖清单与漏洞判定本轮都**没有规则覆盖**；只有在显式执行 `--security` 且本机有对应工具时，才会另有依赖/密钥扫描证据。工具未覆盖的漏洞不能据此排除。

**依赖/密钥安全扫描：** 已运行工具未发现阻断项（证据：security-scan.json）

**可观测性静态检查：** 通过（证据：observability-check.json）



#### 9.6 架构红线核对

**检出 1 个违反架构红线的问题 —— 修复并复验前不得合入：**

| 问题 | 维度 | 位置 |
| --- | --- | --- |
| 业务代码直接调用 Mapper 越过 Service 层 | 架构红线 | ruoyi-admin/src/main/java/com/ruoyi/web/controller/system/PersonController.java:57 |


### CH 10 风险与阻断控制

#### 10.1 风险控制与阻断项

**本次阻断项：** 有未解决阻断项 —— 结论与处理要求见 0.1（项目信息）。

**风险分布：**

| 等级 | 数量 | 处理要求 |
| --- | --- | --- |
| 严重 | 1 | 见 0.1（项目信息） |
| 高 | 2 | 见 6.3 问题清单 —— 合入前必须处理 |
| 其余 | 2 | 见 6.3 问题清单 |

**要人拿主意的条目：** 重点问题见 6.3，待确认事项见 13.1。


## PART 03 证据与差异

### CH 11 可审计性与证据索引

#### 11.1 代码溯源

| 项 | 值 |
| --- | --- |
| 检视运行 ID | demo-run-001 |
| 检视开始时间 | 2026-11-16T18:20:11 |
| 检视结束时间 | 2026-11-16T18:21:02 |
| 检视时版本 | dace704 |
| 检视时分支 | feature/F-DEMO |
| 当前 HEAD | 本次未检视 |
| 变更文件数 | 5 |


#### 11.2 版本管理

**版本口径：** 证据必须绑定到具体版本 —— 检视时的版本与当前 HEAD 不一致时，受影响的证据标「可能失效」。

| 项 | 值 |
| --- | --- |
| 当前分支 | 未提供 |
| 工作区未提交文件数 | 0 |

**检视时版本与当前 HEAD 的对比见 11.1**（结论口径见 0.5）。

**版本记录：** 已采集本地版本；发布冻结与 CI 状态未提供（分支 feature/F-DEMO；HEAD dace704；tag —；证据：release-record.json）

**发布冻结 / CI：** unknown / unknown —— 没有接入发布平台时保持 unknown。


#### 11.3 证据索引

| 产物 | 内容 | 状态 |
| --- | --- | --- |
| PRD.md | 需求与验收标准 | 存在 |
| proposal.md | 变更提案 | 缺失 |
| specs/*/spec.md | 行为规格 | 缺失 |
| design.md | 技术设计 | 缺失 |
| plan.md | 实施计划与任务依赖 | 存在 |
| flow.json | 各节点总结的本地流程记录 | 缺失 |
| review/review.json | 本次检视的原始结果 | 缺失 |
| review/summary.json | 检视总结 | 缺失 |
| review/delivery.json | 宿主补写的证据（验收、场景、追溯、评审、测试） | 存在 |
| review/test-targets.json | 本次测试的前/后端项目路径（技能交互时问用户） | 存在 |
| review/test-scope.json | 按代码改动算出的测试范围（模块、对应测试、没测到的改动） | 存在 |
| review/independent-review-package.json | 独立语义审查包 | 缺失 |
| review/evidence/auto-run.json | 自动编译/测试执行记录 | 存在 |
| review/evidence/integration.json | 真实环境联调冒烟 | 存在 |
| review/evidence/performance-baseline.json | 轻量性能基线 | 存在 |
| review/evidence/security-scan.json | 依赖/密钥安全扫描 | 存在 |
| review/evidence/traceability-candidates.json | 需求→代码候选追溯 | 存在 |
| review/evidence/boundary-test-plan.json | 边界/属性测试计划 | 存在 |
| review/evidence/copy-files.json | 复制文件候选 | 存在 |
| review/evidence/release-record.json | 本地版本与发布记录 | 存在 |
| review/evidence/observability-check.json | 可观测性静态检查 | 存在 |
| review/evidence/next-actions.json | 结构化后续动作 | 存在 |
| UNIT_TEST_REPORT.md | 单元测试报告 | 存在 |
| E2E_REPORT.md | 端到端测试报告 | 存在 |
| build.log | 构建日志 | 存在 |
| coverage-report.md | 覆盖率报告 | 存在 |
| VERIFY_REPORT.md | 验证结论 | 存在 |
| REQUIREMENTS_EVAL.md | 需求实现评估 | 存在 |
| hooks.ndjson | 看板状态推进流水 | 存在 |
| CODE_REVIEW.md | 交付总览 | 本次生成 |
| AI_DELIVERY_REPORT.md | AI 代码交付报告 | 本次生成 |
| AI_DELIVERY_REPORT.json | 交付报告的机器可读版本 | 本次生成 |

**读法：** 状态为「缺失」的产物，对应结论在报告里只能写到「未提供」或「未覆盖」。


#### 11.4 开发过程记录

| 阶段 | 关键事件 | 处理与结果 |
| --- | --- | --- |
| 需求清洗 | 澄清了人员分页查询的入参与越权口径。 | 页大小上限待定 |
| 增量编码 | 新增人员分页查询接口 POST /system/person/list。 | 新增 8 个文件；既有用户列表接口零改动 |
| 交付总结 | 本次交付大部分可收，但 E2E 里的越权用例失败，需修复后再上。 | 分页查询与导出已实现；E2E-07 越权用例失败，待修复 |

**各阶段总结正文：**

**需求清洗**

### 结论
口径已澄清。

### 澄清
- 页大小上限按 100 封顶，需产品确认。

产物：PRD.md

**增量编码**

### 结论
做完了。

### 待用户确认
- 权限初始化脚本授权给哪个角色，需在实施阶段确定。
- 导出上限 5000 条是否需要可配置，需产品确认。

产物：PRD.md、plan.md

**交付总结**

### 结论

分页查询与批量导出已实现，编译、单元测试与变更行覆盖率证据齐备；E2E 有一例失败（越权请求未被拒绝），修复后再上。

### 风险与遗留

- E2E-07 越权请求未被拒绝（失败），需修复越权校验后重跑 E2E。

### 待用户确认

- 导出上限 5000 条是否需要可配置，需产品确认。

### 下一步

- 修复越权校验并重跑 E2E，由开发同学负责。

**Hook 事件流水（状态推进记录）：** 4 条。

| 从 | 到 |
| --- | --- |
| draft | spec |
| spec | plan |
| plan | dev |
| dev | review |

**读法：** 流水覆盖的是**看板状态推进**，不是运行时门禁本身 —— 它能说明流程走到了哪一步，不能替这次交付的验证结果背书。


### CH 12 差异清单与遗留

#### 12.1 需求与实现的差异

**需求与实现的差异（按验收标准统计）：**

| 差异类别 | 条数 | 详见 |
| --- | --- | --- |
| 需求里有、实现状态未确认 | 3 条 | 2.4（逐条证据见 2.3） |

**读法：** 未落实与未验证项的统计在 2.4，清单原文见 2.1。

**需求外内容检查**（代码里有、需求里没有的）本轮没有覆盖—— 依赖 4.1 的映射结果（见 4.3）。


#### 12.2 与既有实现的差异

**波及面：**

| 范围 | 入口数 | 清单 |
| --- | --- | --- |
| 改动文件里声明的入口 | 0 | 见 5.5 |
| 调用链上间接波及的入口 | 0 | 见 5.5 |

**既有实现的影响判定：** 按方法名匹配、没有类型解析 —— 反射、动态代理、事件总线与跨仓库调用认不出来（边界见 5.5）。

**差分测试（旧实现 vs 新实现）：** 未通过 —— 3 个用例，1 处与旧实现不一致（证据：differential-test.json）

**逐接口对比**（旧 = 基线 `HEAD` / `dace704`；新 = 当前工作区）：

| 接口 | 状态码 旧→新 | 响应体 | 旧耗时（中位数） | 新耗时（中位数） | Δ% |
| --- | --- | --- | --- | --- | --- |
| GET /api/staff | 200 → 200 | 不一致（字段 name） | 18 ms | 20 ms | +11.1% |
| GET /api/slow | 200 → 200 | 一致 | 32 ms | 76 ms | +137.5% |

**耗时回退点名**（超过 20% 阈值）：「慢接口」32 ms → 76 ms（+137.5%）。

**口径边界**：耗时是同一次调用窗口内的新旧相对比较（各重复若干次取中位数），**不是性能压测结论**；压测与基准见 8.4 / 8.5。


#### 12.3 遗留项

**本轮遗留（这次交付没做完的部分）：**

| 遗留类别 | 在哪看 | 说明 |
| --- | --- | --- |
| 收尾结论写明的遗留 | 本节 | E2E-07 越权请求未被拒绝（失败），需修复越权校验后重跑 E2E。 |

**读法：** 最后一类来自收尾总结（`dev.delivery` 的「风险与遗留」）—— 是**检视之外**的风险；前两类是工具判定的证据缺口。


#### 12.4 后续动作

**后续动作：**

| 动作 | 对象 | 说明 |
| --- | --- | --- |
| 收尾结论给出的下一步 | 修复越权校验并重跑 E2E，由开发同学负责。 | 先做这件事 —— 谁来做由收尾总结指明 |
| 修复越权校验 | E2E-07 | 越权请求未被拒绝；责任人：开发同学；命令：`mvn -q -Dtest=PersonControllerTest test` |
| 确认复制候选 | PersonExportController.java | 与 PersonController.java 相似度 78%；责任人：评审人 |
| 核对验收标准 | 3 项 | 清单见 2.1 —— 验收结论由业务判定 |


### CH 13 用户澄清与确认记录

#### 13.1 待用户确认事项

**待用户确认事项：**

| 来源 | 事项 |
| --- | --- |
| 收尾结论（收尾总结给出的待办） | 导出上限 5000 条是否需要可配置，需产品确认。 |
| 其他阶段自述 | 权限初始化脚本授权给哪个角色，需在实施阶段确定。 |

**读法：** 收尾总结给出的待办直通，不走关键词筛选；其余条目由各阶段自述。收尾总结的「风险与遗留」「下一步」分别在 12.3 与 12.4，不在这里重复。


#### 13.2 澄清记录

| 阶段 | 澄清事项 |
| --- | --- |
| 需求清洗 | 页大小上限按 100 封顶，需产品确认。 |


#### 13.3 未答复事项及影响

**未答复事项及影响：**

| 事项 | 影响 |
| --- | --- |
| 导出上限 5000 条是否需要可配置，需产品确认。 | 这条没有答复，相关结论在报告里只能写到「待确认」 |
| 权限初始化脚本授权给哪个角色，需在实施阶段确定。 | 这条没有答复，相关结论在报告里只能写到「待确认」 |

**读法：** 与 13.1 是同一份清单 —— 那里列「有哪几条要拍板」，这里说明「没答复会怎样」。
