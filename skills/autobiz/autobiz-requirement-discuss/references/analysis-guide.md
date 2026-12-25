---
name: analysis-guide
description: Requirement-document quality assessment and issue diagnosis
---

# Requirement assessment criteria

> **Important:** Apply these criteria strictly and output only items with an issue.

## 1. Reuse implementation scope and analysis dimensions

Requirement analysis consumes the implementation scope confirmed by the Discuss entry. Do not ask for a separate role. If scope is not confirmed, perform the main skill's scope-and-dimensions step first, use the shared `ask-user-question.md` protocol for one scope choice, then assess.

Use the valid scope in `IMPLEMENTATION_SCOPE.json` with `source=user_confirmed`, or the latest explicit conclusion in the current conversation. A missing file and compatible `legacy_default` do not count as user confirmation. Derive dimensions from the table. Add checks for extra user-requested viewpoints without changing implementation scope.

| Implementation scope | Focus dimensions |
|---|---|
| `frontend_only` | common, business, frontend: operations, page elements, permission checks, input validation, filters, boundaries. Backend APIs are external dependencies. |
| `backend_only` | common, business, backend: data sources, logic conflicts, state transitions, third-party dependencies. Pages/interactions are outside this release. |
| `full_stack` | common, business, frontend, backend, and cross-end consistency between API and page behavior |

**Key constraint:** Discuss owns scope selection. Analysis, convergence review, and resumed discussion reuse it. Do not reopen a role or the same scope choice. Point out dependencies outside scope, but do not include their implementation work in this release.

## 2. Identify requirement type

Analyze each task separately.

| Type | Characteristics |
|---|---|
| Existing-function change | Modify a current feature, page, or data structure |
| New feature | New module or independent business scenario |

## 3. General checks

- Explain in one sentence what is being built.
- Identify who uses it.
- Explain why it exists and its business value.
- For an existing-function change, state whether it enhances, replaces, or retires historical behavior.

## 4. Role-specific checks

### 4.1 Business

| Check | Issue | Recommendation |
|---|---|---|
| Business value | No value or outcome is stated | Add business goal or KPI |
| Pain-point fit | Pain point is vague and the solution may not solve it | State the user's actual difficulty and ensure the solution addresses it |
| Completeness | Business flow has a gap or no closed loop | Add the complete flow |
| Acceptance criteria | Business acceptance is unclear | Clarify and improve acceptance criteria |

For an existing-function change:

| Check | Issue | Recommendation |
|---|---|---|
| Impact of old behavior | Impact on current functions is unstated | List affected pages, functions, or modules |
| Retirement handling | Data/entry handling after retirement is unstated | Define the handling |

### 4.2 Frontend

#### 4.2.1 HTML prototype analysis

When the user provides HTML prototypes, run this analysis independently alongside the normal frontend checks:

1. Use `request_user_input` to ask for each HTML file's concrete location, not a selection.
2. Analyze **every file separately**. Record each path and open it through the local filesystem. Finish one before starting the next.
3. Check UI interaction completeness, including whether layout, flow, and operation path are clear enough to implement, and consistency between HTML and requirements, including features present only in HTML or contradictory presentation.
4. State whether frontend work is clear and identify every ambiguity or inconsistency.

#### 4.2.2 Frontend implementation checks

| Check | Issue | Recommendation |
|---|---|---|
| Operation | Vague wording such as “click to operate” omits the target | Name the exact click target |
| Permissions | Role differences lack frontend visibility and CRUD rules | Define create/read/update/delete permissions and visibility per role |
| Input validation | Inputs exist without frontend rules | Define rules, timing, and error copy |
| Filters | Filter operation lacks complete conditions | Define fields, types, and allowed values |
| Boundaries | Frontend boundary handling is undefined | Add boundary values, overflow handling, and prompt copy |

### 4.3 Backend

| Check | Issue | Recommendation |
|---|---|---|
| Data source | Business data is used but source, creation, or query is unstated | Define source and initialization requirement |
| Logic conflict | Features have contradictory logic or states | Define mutual exclusion and state rules |
| State transition | Change conditions and triggers are unclear | Define conditions and triggering events |
| Third-party dependency | External call has no document or contact | Add API-document link and contact |

## 5. Task-size assessment

The purpose is to detect an unreasonable task grain and determine whether to guide decomposition.

### 5.1 Acceptance-point count

| Standard | Rule |
|---|---|
| Reasonable | Prefer no more than **5** acceptance points per task |
| Split signal | More than **5** acceptance points |

### 5.2 Entity count

| Standard | Rule |
|---|---|
| Reasonable | Prefer no more than **2** core business entities |
| Split signal | More than **2** independent business entities |

### 5.3 Technical complexity

High-risk topics include cross-system integration, complex algorithms, data migration, performance optimization, real-time push, batch processing, and large data volume. Any one is a split signal.

### 5.4 Overall result

| Result | Recommendation |
|---|---|
| Acceptance points or entities exceed the limit | **Recommend splitting**: the task is too large and should become independent tasks |
| Technical complexity exceeds the limit | Recommend a more detailed split even when other dimensions are within limits |

### 5.5 Example

> **Original task:** Create an enterprise service list, associate the enterprise query scope, and optimize enterprise key-contact display rules for desktop and mobile.
>
> **Split:**
> - Task 4a: Create the enterprise service list and associate the query scope.
> - Task 4b: Optimize key-contact display rules.

## 6. Output rules

### 6.1 Dimension filtering

- Output issues for every confirmed analysis dimension. `full_stack` covers frontend, backend, and cross-end consistency together.
- Always assess the general checks, business checks, and task-size assessment.

Adapt wording to the role. Use business language for business readers, interaction/permission/boundary language for frontend, and data/state/logic language for backend.

### 6.2 Hard constraints

- Check every item in the confirmed dimensions. Never skip one.
- Before generating the issue list, load `${pluginPath}/skills/autobiz/autobiz-requirement-discuss/references/default-rules.md`. Do not generate an issue already covered by a default rule.

### 6.3 Concision

1. Merge like issues under one task.
2. Keep the issue list within 5 items, prioritizing P0, then P1, with at most 3 P2 items.

### 6.4 Output template

| Check | Function location | Issue | Recommendation |
|---|---|---|---|
| [Filter condition] | [Task 3 table filter] | [Specific option not listed] | [Add concrete filter categories and values] |
