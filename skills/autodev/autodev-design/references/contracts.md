# On-demand design contracts

Read only the relevant sections and put real content into Technical Design in `design.md`. Do not generate a section or example row for a change that does not apply. API, DATA, and D definitions still use tables whose first column contains stable IDs. Do not reorder or reuse existing IDs.

## 接口变化

Set `x-auto-no-http-api` to false and record the entry point, request, response, errors, and permission, tenant, and audit constraints. When there is no HTTP API, mark it true. A necessary public-function contract may be written as D-NNN.

| ID | Method | Path / Entry | Request | Response | Errors | Auth/Tenant/Audit |
|---|---|---|---|---|---|---|
| API-001 | POST | /orders/export | [请求] | [响应] | [失败结果] | [实际约束] |

## 数据变化

Set `x-auto-no-sql` to false and record the model, field semantics, indexes or unique constraints, migration, and rollback. When state changes, describe state transitions and historical compatibility.

| ID | Table/Model | Change | Fields | Index/Migration | Rollback |
|---|---|---|---|---|---|
| DATA-001 | [模型] | [变更] | [字段语义] | [约束与迁移] | [回滚] |

## 外部资料与风险

Cite only real `SRC-NNN` sources, usable snapshots, or contract facts that constrain the technical decisions in this release. Put them in the affected decision. Maintain behavior-to-source mapping in the Source References table of the corresponding Spec.

When there is a real risk, append `## Risks / 风险` and state its impact and mitigation. Resolve information gaps about behavior, public contracts, or implementation paths through the shared clarification protocol. Do not replace a concrete conclusion with a status word or placeholder text.
