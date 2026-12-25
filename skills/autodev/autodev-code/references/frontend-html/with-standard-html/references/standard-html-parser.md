---
name: standard-html-parser
description: Handles structurally clear HTML in `/autodev-code` and converts it into maintainable pages or components for the target project's React or Vue framework. Professional rules follow frontend-policy.md. Scheduling and closeout follow the code root skill.
---

# Standard HTML parser

Enter this reference only after the upper `../SKILL.md` route has explicitly classified the current input as standard DOM or semantically clear HTML. It replaces the former thin `standard-html-parser` and is the main HTML-to-project-code skill for the `with-standard-html` route.

Frontend professional rules follow the upstream `frontend-policy.md` that has already been read. Scheduling, TASK identity, and write timing follow the code root skill.

## 1. Entry contract

Before entering this reference, complete all of the following:

1. Classify the input as `standard-html`, meaning standard DOM with clear semantics and clear form, table, flex, grid, and class rules.
2. Confirm that no mandatory absolute-positioned or design-export signal from `../../with-absolute-html/SKILL.md` matched.
3. Complete the upper `../SKILL.md` `write_todos` main flow with the route-decision checklist, page-module checklist, conversion checklist, and the Ant Design audit checklist when enabled.
4. Prepare the original HTML and target-project context.
5. Keep original HTML as the final source of visual, content, and semantic truth.
6. Carry this handoff state:

```text
routeType=standard-html
absoluteSignalsCleared=true
moduleTodosReady=true
conversionTodosReady=true
uiLibraryTarget=<project|antd|antd-mobile|native>
antdMode=<required|candidate|selected|notApplicable>
auditRequired=<true|false>
```

If `moduleTodosReady` or `conversionTodosReady` is not `true`, return to the upper route and complete the checklist before coding. If `absoluteSignalsCleared` is not `true`, return to `../../with-absolute-html/SKILL.md` for routing again.

## 2. Core position

Confirm the framework from the user's request and the target module's dependencies, configuration, and neighboring pages. Convert the original HTML into maintainable, runnable project code. React projects use existing JSX and component conventions. Vue projects use the existing Vue version and project conventions, converting to `.vue` template, script, and style with project Vue components preferred.

In the Vue branch, use project patterns for `:class`, `:style`, `@event`, `v-model`, `v-for`, and `v-if`. Preserve native `class`, `for`, and valid template comments. React-property rewrites, new React project examples, and desktop Ant Design audits below apply to the React branch. The Vue handoff uses `uiLibraryTarget=project|native`, `antdMode=notApplicable`, and `auditRequired=false`.

Always do all of the following:

- Preserve source HTML business semantics, content completeness, visual structure, and interaction intent.
- Reuse project public components, local components, and installed components that are used in real code according to the priority in `frontend-policy.md`.
- For product UI structures such as forms, tables, filters, navigation, feedback, uploads, and dialogs, prefer real project components or the component library already used by the current framework.
- For branded, editorial, marketing, unusual, and highly customized visuals, keep semantic HTML and CSS instead of forcing Ant Design.
- Complete extraction of components, data, constants, types, helpers, hooks, icon configuration, and chart configuration in this Batch before running Review in the same conversation.

## 3. Reading order

This section consumes the upper `write_todos` artifacts and does not invent another route decision. If the upper checklist is missing, complete it first.

The upper route skill has already read the HTML, project documents, and assets when present before handing off. This reference consumes those artifacts and starts component mapping and code generation.

### 3.1 Asset check and processing

Use `../../references/assets-processing-guide.md` to check the assets actually referenced by the source. Reuse confirmed matching project assets. When copying is needed, write them according to the project's current directories and import convention. When a mapping exists, reuse `.frontend/html-analysis/<task-stem>-assets-mapping.json`. Record assets used and gaps in the coding handoff.

### 3.2 Project context

1. Starting from the HTML source and target-project directories, search upward for and read `AGENT.md` and `AGENTS.md`, with the nearest rule taking precedence.
2. Read project `architecture/`, component documentation, API documentation, and similar pages.
3. Scan real source to confirm import paths, component exports, usage, style system, route structure, package manager, and installed dependencies.
4. Cross-check the page-module checklist for entry, regions, local components, reusable logic, style files, and asset scope.
5. Cross-check the conversion checklist for project components, the current framework's library, and native implementation strategy. Consume `uiLibraryTarget`.
6. When `uiLibraryTarget=antd` and `antdMode=required|candidate`, read `../references/ant-design-conversion.md`. If it does not exist, use the Ant Design rules in §7.
7. When `uiLibraryTarget=antd-mobile`, do not read the desktop Ant Design reference or run the desktop Ant Design coverage audit. Continue with project mobile rules and the technology-stack fallback in `frontend-policy.md`.
8. When YAPI or a real interface is involved, read project API helpers, existing API wrappers, or interface material supplied in this round.

## 4. Craft: coding brief

Before coding, form a short implementation brief and use it to land the work. The brief must consume upper `write_todos` and cannot skip the page-module checklist, conversion checklist, or enabled Ant Design audit checklist.

The brief must include:

1. Source HTML scope, dependencies, external resources, and available assets.
2. **Asset-processing result** when the upper route processed assets. Consume the asset mapping and directly reference copied files and icon-library mappings.
3. Target-project location, route location, and file organization.
4. Component boundaries and extraction criteria.
5. Page-module checklist covering entry, regions, local components, reusable logic, style files, and assets.
6. Mapping plan for project components, Ant Design, Ant Design Mobile, and native HTML. When `uiLibraryTarget=antd` and `antdMode=required|candidate`, include an Ant Design mapping matrix.
7. Style strategy, including CSS Modules, Less, Tailwind, plain CSS, styled-components, or the existing project strategy.
8. Interactions to retain or rebuild, including tabs, expand/collapse, form submission, pagination, filtering, dialogs, uploads, and sorting.
9. States to support, including default, loading, empty, error, disabled, hover/focus, and responsive.
10. `uiLibraryTarget`, `antdMode`, `auditRequired`, and the audit command and candidate-handling method.
11. Validation plan, including static checks, build, run, browser preview, and responsive checks.

When the user asks for pixel-level or high-fidelity migration, source HTML is the design brief. Do not normalize it into Ant Design defaults. When the user asks for engineering cleanup or a back-office product UI, map standard controls to project components or Ant Design only while retaining semantics and business hierarchy.

Use this main implementation order:

1. Implement page shell, route entry, state orchestration, data fetching, and region assembly one region at a time from the page-module checklist.
2. Connect project components or the current framework library item by item from the conversion checklist. Keep branded and high-fidelity regions in the current framework's markup and styles.
3. When `antdMode=candidate` but the matrix does not select desktop Ant Design, update `antdMode` to `notApplicable` and `auditRequired=false`. When desktop Ant Design is selected, update `antdMode` to `selected` and `auditRequired=true`.
4. When desktop Ant Design audit is enabled, process remaining candidate controls from the audit checklist. Audit exit code `1` means candidates remain and need handling.

Standard HTML conversion should preserve semantics first. Component replacement must be supported by existing source, exports, and real usage.

### 4.1 Ant Design mapping matrix

When `uiLibraryTarget=antd` and `antdMode=required|candidate`, create the matrix before coding. Keep it compact for small pages, but cover all candidate structures for complex back-office or product UI.

| Source HTML | Intent | Ant Design component | Convert? | Reason |
|---|---|---|---|---|
| `<button class="primary">` | Primary action | `Button type="primary"` | yes | Behavioral control |
| `<table>` | Record table | `Table` | yes | Structured rows and columns |
| `<select>` | Single selection | `Select` | yes | Product form control |
| 品牌视觉容器 | Custom visual layout | Native React / CSS | no | Fidelity first |

Use the matrix as the conversion checklist. Every product UI control, data surface, navigation pattern, feedback element, overlay, and form-control candidate must receive a convert or keep decision.

Update state after the matrix decision. If desktop Ant Design is selected, record `antdMode=selected` and `auditRequired=true`. If everything stays with project components, Ant Design Mobile, or native implementation, record `antdMode=notApplicable` and `auditRequired=false`. `candidate` cannot be the final post-coding state.

## 5. Parse and normalize

Prefer structured parsing, DOM observation, and project context over regex-only replacement.

For the React branch, process these framework syntax changes. The Vue branch follows the template conventions above, and both branches preserve interaction, layout, and state.

- `class` → `className`
- `for` → `htmlFor`
- HTML inline styles → React style objects or component style classes
- SVG attributes → React-compatible names
- Repeated content → data arrays plus `map` rendering
- Form controls → controlled or uncontrolled mode according to project conventions
- Inline scripts → React state, event handlers, effects, or small utility functions
- CDN scripts → replace with package dependencies or native React implementation where possible. Do not retain a third-party CDN by default
- Unsafe or outdated patterns → remove or rewrite. Avoid `dangerouslySetInnerHTML` unless the user explicitly requires it

Never silently discard:

- Copy, fields, buttons, table columns, status labels, icons, charts, pagination, tabs, overlays, and upload areas.
- Recognizable defaults, disabled and selected states, validation hints, empty and error states, and loading states from the source HTML.
- Images, fonts, SVGs, and background images. If an asset cannot be obtained, state that clearly in delivery.

## 6. Component reuse and extraction

### 6.1 Component sources

Use the source priority in `frontend-policy.md`:

1. Public component library designated by project `AGENTS.md`.
2. Project `architecture/components/`.
3. Local project `components` or `src/components`.
4. A component library installed in the current project and used in real source.
5. A fallback component library supplied by the user.
6. Similar page patterns.
7. Fidelity-only.

Without source, export, or real usage evidence, do not force a component.

### 6.2 Extraction criteria

Use the Bounded Responsibility Standard. Extract only when a component has a clear semantic responsibility and matches at least one strong signal.

Strong signals include:

- Represents a primary page region or business object.
- The same visual or semantic pattern appears at least twice, or a list has three or more items.
- Owns interaction, state, lifecycle, or accessibility logic.
- Leaving it in the parent makes the parent hard to read, usually a region with about 50 or more JSX lines or multiple unrelated responsibilities.

Keep inline when it is:

- A small one-off structure.
- Strongly coupled to the parent.
- An extraction that only passes props through a wrapper `div`.
- A visual layout shell without independent semantics.

Common extraction targets include page shell, navigation, filter, statistics, table, chart, detail, and dialog regions, as well as repeated cards, function rows, form groups, image lists, data views, large static arrays, table `columns`, option arrays, tab `items`, repeated hooks/utilities/formatters, and stable color, spacing, typography, shadow, or motion tokens.

## 7. Ant Design rules

### 7.1 When to use Ant Design

Decide in this order:

1. Follow the project rule when `AGENTS.md` or component documentation already specifies a library.
2. When the user explicitly asks for Ant Design, or the HTML is clearly a back-office, product, or management UI, use Ant Design mapping standards for standard controls.
3. In a new React project, Ant Design is a default option when HTML contains form, table, navigation, feedback, or dashboard controls.
4. If the existing project does not install Ant Design, use project components or native React/CSS and record the downgrade reason in Evidence.
5. Keep native or custom React markup for unusual visuals, marketing or editorial content, custom illustrations, and regions where Ant Design would visibly reduce fidelity.

Preserve state semantics:

- `antdMode=required`: the user explicitly requires desktop Ant Design. Create the matrix and run the desktop coverage audit after implementation.
- `antdMode=candidate`: desktop Ant Design may apply. Create the matrix, then update to `selected` or `notApplicable` before coding is complete.
- `antdMode=selected`: the matrix selected desktop Ant Design. Run the coverage audit.
- `antdMode=notApplicable`: desktop Ant Design is not used. Do not run the desktop coverage audit.
- `uiLibraryTarget=antd-mobile`: use Ant Design Mobile or project mobile components for mobile standard HTML. Do not apply this desktop matrix or audit script.

### 7.2 Version gate

Before writing Ant Design code, check:

- `package.json`, lockfiles, existing imports, and source usage.
- Ant Design major version. Only v4 and v5 are supported here.
- In v4, retain local conventions such as `antd/dist/antd.css`, Less-variable themes, and `visible`.
- In v5, prefer local conventions such as `antd/dist/reset.css`, `ConfigProvider`, theme tokens, the `App` provider, `open`, and the `items` API.
- If the project has an Ant Design wrapper, use it instead of importing bare components.
- Match `@ant-design/icons` to the project version and usage.

If the project uses another Ant Design major, ask whether to align with v4/v5, skip Ant Design conversion, or use the current project component system.

### 7.3 Common mappings

| HTML or semantic intent | React / Ant Design mapping |
|---|---|
| action button or action link | `Button`, preserving `htmlType`, `danger`, `disabled`, `loading`, and `href` |
| text/password/search/textarea | `Input`, `Input.Password`, `Input.Search`, `Input.TextArea` |
| select/radio/checkbox/switch/slider | `Select`, `Radio.Group`, `Checkbox.Group`, `Switch`, `Slider` |
| date/time/range | `DatePicker`, `TimePicker`, and the corresponding range picker |
| real form | `Form` plus `Form.Item`, with rules from HTML validation and source hints |
| upload/dropzone | `Upload`, preserving `multiple`, `accept`, list, and preview semantics |
| record table | `Table`, extracting `columns`, `dataSource`, and `rowKey` |
| simple repeated record | `List` or custom `map`. Do not wrap every item in `Card` |
| metric | `Statistic`, preserving prefix, suffix, and precision |
| status/category/chip | `Tag` or `Badge` |
| navigation/sidebar/top menu | `Menu`. Do not misconvert it to `Tabs` |
| same-page tab panels | `Tabs` with stable `key` and active/default state |
| breadcrumb/steps/pagination | `Breadcrumb`, `Steps`, and `Pagination` |
| modal/side panel/confirm | `Modal`, `Drawer`, and `Popconfirm`, using `visible` or `open` for the project version |
| accordion/timeline/tree/calendar | `Collapse`, `Timeline`, `Tree`, and `Calendar` |
| inline persistent message | `Alert` |
| loading/placeholder/progress | `Spin`, `Skeleton`, and `Progress` |
| empty/success/error result | `Empty` and `Result` |

### 7.4 Data model

Extract data before writing JSX:

- `options` for `Select`, `Radio.Group`, `Checkbox.Group`, `Segmented`, and `AutoComplete`.
- `items` for `Menu`, `Tabs`, `Breadcrumb`, `Steps`, and `Dropdown`.
- `columns` for `Table` column definitions.
- `dataSource` for table, list, and dashboard data.
- `treeData` for tree selectors, tree menus, and hierarchy.
- `initialValues` for form defaults.

Stable key priority is source `id`, `name`, `value`, `href`, `data-*`, business row ID, and tag slug. Array index is a final fallback only.

### 7.5 Coverage audit

When `uiLibraryTarget=antd` and `antdMode=required|selected`, run the desktop Ant Design coverage audit after implementation.

`audit_antd_coverage.py` is a heuristic candidate scan for JSX and TSX, not a complete AST audit. It finds possible missed native product controls. It does not replace manual matrix review and does not apply to Ant Design Mobile.

Audit JSX and TSX source, not runtime DOM. Ant Design components render native `button`, `input`, and `table` nodes themselves, so those nodes are not evidence of a missed conversion.

Check for remaining native product candidates such as `button`, `input`, `textarea`, `select`, `option`, `form`, `table`, `thead`, `tbody`, `tr`, `td`, `dialog`, `details`, `summary`, `progress`, `meter`, `tablist`, `modal`, `alert`, `pagination`, `upload`, `menu`, `filter`, and validation hints.

Every remaining candidate must either be converted to a project or Ant Design component or have a clear documented reason for retaining native/custom markup, such as custom visual design, editing content, accessibility/fidelity constraints, or unavailable project dependencies.

Run from the plugin root or code skill root:

```bash
python -X utf8 skills/autodev/autodev-code/references/frontend-html/with-standard-html/scripts/audit_antd_coverage.py <target-react-project-or-src> --format markdown
# Or from the autodev-code skill root:
python -X utf8 references/frontend-html/with-standard-html/scripts/audit_antd_coverage.py <target-react-project-or-src> --format markdown
```

The script scans only `.tsx` and `.jsx` source. Exit code `0` means no candidates. Exit code `1` means possible missed Ant Design conversions and should become a work list for conversion or explanation, not a script failure.

When native implementation must remain, add an `antd-audit-ignore` comment nearby and state the reason. This route does not require a new JSON or HTML-analysis preparation script.

### 7.6 Misuse forbidden

- Do not convert every region to `Card`.
- Do not use `Space` or `Flex` as a replacement for page-level layout.
- Do not convert route navigation to `Tabs`.
- Do not force simple marketing or editorial content into Ant Design Typography.
- Do not convert a simple static comparison table into a complex `Table` unless it is a record data table.
- Do not reduce source HTML visual structure or business hierarchy for “componentization”.
- After Ant Design conversion, do not leave native product controls or data surfaces without an audit or explanation.

## 8. Icons and charts

### 8.1 Icons

Icon source, fallback, and reporting follow `frontend-policy.md`. Additional rules:

- When shape or semantics are clear, first match the project icon system or an installed icon library used in real code.
- Real `svg`, `symbol`, `use`, and `path` in standard HTML can guide the match.
- Keep original SVG only when a small icon has no sufficiently close real component.
- Treat `sparkline`, miniature trend lines, and miniature area charts as charts, never as icons.
- Add `Tooltip` and `aria-label` to icon-only buttons.

### 8.2 Charts

Chart source, capability gaps, anti-degradation rules, and delivery follow the chart-source order in `frontend-policy.md`.

Whenever requirements or HTML semantics indicate a chart, use a real chart library or project chart component by default. Do not degrade it to static SVG, CSS gradient, fake structural chart, progress bar, or statistic card.

## 9. Layout

Preserve the source HTML's spatial hierarchy. Unless the user asks for a visual redesign, do not turn standard HTML into another visual system.

Layout requirements:

- Use semantic landmarks and accessible structure.
- Match the project's style system, such as CSS Modules, Less, Tailwind, styled-components, plain CSS, or the existing convention.
- Express component-level behavior with Ant Design props, component layout, and theme tokens. Complete page composition and brand visuals with project styles.
- Prefer flex, grid, container constraints, stable breakpoints, and explicit spacing for responsive layout.
- Text must not overflow buttons, cards, navigation items, or fixed panels.
- Keep number plus unit, amount plus currency, percentage plus `%`, and primary value plus short suffix on one visual line.
- Make large pages and modules stretchable instead of hard-coding dimensions at every level.
- Preserve source branding, fonts, colors, spacing, and visual rhythm. Move toward project defaults only when the user asks for product-UI cleanup or source styles are incomplete.

## 10. Write project code

### 10.1 Existing project

- Match project import aliases, file naming, route structure, component organization, style system, tests, and formatting habits.
- Avoid unrelated refactoring.
- Preserve existing user changes.
- If the target page exists, read it first and compare HTML differences. Change only what changed.
- For incremental pages, use the boundary between existing target files and original HTML rather than rewriting the full page from the complete module checklist.
- Make page shell, data orchestration, and local-component splits match existing project patterns.

### 10.2 New React project

When the task explicitly requires a new React project, Vite plus React plus TypeScript may be used, with explicit user requirements taking priority. For a new Vue project, follow the user and project conventions and use the normal Vue entry.

New-project basics:

- Keep `src/main.tsx`, `src/App.tsx`, or the route entry clear.
- Put components under `src/components` or the established structure.
- Put static assets under `public` or `src/assets` according to import needs.
- For a new page, land the complete page-module checklist so entry, regions, local components, reusable logic, styles, and assets each have a clear owner.
- Use real source HTML content and do not fill unrelated placeholders.
- When Ant Design is needed, use only necessary configuration and do not perform a broad theme rewrite.

## 11. Validation

Run project-available validation before delivery:

- Use the controlled unified review from `frontend-route.md`. When needed, choose one existing typecheck or build. Do not install dependencies or run behavior tests.
- Delegate browser checks and project validation to `frontend_verification.py`. Do not start background processes or repeat builds directly in the parser.
- Check desktop and mobile viewports for overflow, clipping, text overlap, button compression, and table horizontal scroll.
- In desktop Ant Design cases, check styles, version API, Form defaults and validation, Radio/Checkbox/Select/Tabs states, table `rowKey`, Modal/Drawer open/close, and feedback provider context.
- When `uiLibraryTarget=antd` and `antdMode=required|selected`, run `python -X utf8 references/frontend-html/with-standard-html/scripts/audit_antd_coverage.py <target-react-project-or-src> --format markdown` for coverage. Inspect JSX/TSX source only. Leave no native product control, table, form control, dialog, feedback, pagination, upload, or navigation without an audit or explanation.
- When `uiLibraryTarget=antd-mobile`, do not run the desktop coverage audit. Use mobile component rules and available validation commands to confirm interactions, styles, and states.
- Check icon and chart source levels and accessibility.
- Recheck page regions, fields, headings, buttons, table columns, tabs, expand/collapse regions, icons, charts, and obvious interactions for additions, omissions, or loss.

## 12. Report format

After the main path is complete, report:

- Page name and location.
- Changed files.
- Project component, Ant Design, Ant Design Mobile, and native/custom mappings.
- Final `uiLibraryTarget`, `antdMode`, and `auditRequired`. `antdMode=candidate` cannot be final delivery state.
- Ant Design mapping matrix and coverage-audit conclusion only when `uiLibraryTarget=antd` and `antdMode=required|selected`.
- Icon source level and key mappings.
- Chart source level, type mapping, whether ECharts fallback triggered, and new dependencies.
- Integration state for real interfaces, YAPI, API helpers, and mocks.
- Validation commands and results.
- Skipped steps and reasons.
- New dependencies.
- Remaining risks.
- Unified frontend-review input with `target=<generated/modified source file or directory>`, `sourceHtml=<original HTML path>`, `analysis=none`, `plan=<PLAN.md or none>`, `uiLibraryTarget=<...>`, `antdMode=<...>`, and `auditRequired=<true|false>`.

Then return to `/autodev-code`, run `frontend_verification.py` according to `frontend-route.md`, handle findings, and return to the code root skill for closeout. Do not start an independent review choice or call or reference removed internal review routes.

## 13. Prohibited actions

- Deliver code that fits the target React or Vue project structure.
- Do not route absolute-positioned or Figma exports through this reference. When a strong signal matches, return to `../../with-absolute-html/SKILL.md`.
- Do not add dependencies. When a component, icon, or chart library is missing, reuse existing capability or native implementation and record the downgrade. Do not ask the user to confirm.
- Do not leave obvious back-office or mobile product controls as bare HTML when project, Ant Design, or Ant Design Mobile components can express them, unless fidelity or project rules require native markup.
- After desktop Ant Design conversion, do not leave native product controls, forms, tables, dialogs, feedback, pagination, uploads, navigation, or data surfaces without audit or explanation.
- Do not force custom visual content into Ant Design.
- Do not lose assets, fields, states, interactions, or data columns.
- Do not use unstable index keys unless no stable source exists.
- Do not use `any` without evidence.
- Do not treat the main-path summary as code-node completion. Return to `/autodev-code` and advance to `code_done`.
