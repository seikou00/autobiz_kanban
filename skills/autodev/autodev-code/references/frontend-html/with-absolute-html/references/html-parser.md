---
name: html-parser
description: The single owner for restoring full-page high-fidelity absolute-positioned HTML, classifying structure, replacing local component slots, and writing directly into the project target directory. Prefer public components documented in project architecture, then local components and installed project libraries. When capability is missing, follow frontend-policy.md, use existing capability, and record the exact gap.
---

# HTML parser

Frontend professional rules follow the upstream `frontend-policy.md` that has already been read. Scheduling, TASK identity, and write timing follow the code root skill.
This file may be entered only when handed off by `../SKILL.md`. It is the sole core dependency for the absolute-positioned high-fidelity HTML path that owns full-page restoration, local component replacement, and code writes.

## 1. Entry contract

| Item | Rule |
|---|---|
| Allowed entry | Enter only through `../SKILL.md` |
| TASK start | Upstream successfully ran `task_runner.py start` for the current TASK and saved the real `runId`. Repair or resume reuses the correct active run. Analysis artifacts, assets, and code writes all happen inside that run. Do not start again at the parser entry |
| `task-stem` | Upstream passes it through `--task-stem`. `<task-stem>` and `use-detail-1` below mean its concrete value |
| `hasManifest=true` | `.frontend/html-analysis/<task-stem>.md` and `<task-stem>.json` already exist. Later steps may read the script artifacts |
| `hasManifest=false` | Stage 1 failed or used a fallback. Continue with the original HTML as the only visual source |
| Meaning | `hasManifest=true` does not mean the script is more trustworthy. Script artifacts only help understanding |
| Conflict rule | When original HTML conflicts with the manifest, handoff, or checklist, the original HTML wins |

## 2. Optional references

| File | Read when |
|---|---|
| `../references/page-archetypes.md` | A detail, list-table, report, or other page archetype must be fixed first |
| `../references/interaction-contracts.md` | The page has a `+N` overlay, toolbar grouping, compact form, standalone preview HTML, or another special interaction |
| `../references/components-match-rules.md` | Region semantics must be mapped to project components |
| `../references/component-slot-map.md` | Component slots and high-risk replacement errors need a quick check |
| `../references/html-templates/pure-div-core.md` | The input is pure div, Figma, or absolute-positioned HTML |
| `../references/html-templates/pure-div-converter.md` | Heavier coordinate, boundary, required-star, or raw-layer suppression rules are needed |
| `../references/html-templates/llm-prompt-template.md` | A single local region is being handed to an external model for conversion |

## 3. General rules

### 3.1 HTML visual contract

| Item | Rule |
|---|---|
| Visual priority | When the user supplies high-fidelity HTML, use its font, size, color, background, border, radius, shadow, gradient, opacity, and alignment relationships |
| Token role | Add only interaction states and default-component details that the HTML does not specify |
| Conflict handling | HTML wins. Do not change the source visual result to make it “more like Ant Design”, “more engineered”, or “neater” |

### 3.2 Output convention

| HTML type | Primary output |
|---|---|
| Framework/component HTML that maps directly | Target project page/component file plus style file |
| Native semantic HTML | Target project page/component file plus style file |
| Pure `div`, absolute-positioned, or Figma export | Phased analysis result plus target project page/component file and style file |
| Local fragment | Local code change in the target project plus a description of missing regions |

| Additional constraint | Rule |
|---|---|
| File writes | Write directly to the project target directory by default. Do not default to `output/transfer/<task-stem>.tsx` or `output/transfer/<task-stem>.less` |
| Page-level extraction | Page-level generation must include maintainability work on the main path |
| Multiple fragments on one page | Unify page-level regions first, then implement one main page and local components in the same directory |
| Main-path boundary | Complete the above work in the current Batch, then run the Review in the same conversation |

| `write_todos` page-module checklist | Rule |
|---|---|
| Module pre-check | Before writing, list visible modules and confirm every page/module is in scope |
| Page-module decomposition | The checklist must include at least the main page entry, every region, local components, reusable functions/constants/types/hooks, and style files |
| Omission protection | Cross-check every item against original HTML, manifest, and current-source evidence so that visual restoration does not omit a module |
| Multiple HTML fragments | Merge fragments into a page-level module checklist before writing files |
| Delivery requirement | The final delivery must show which modules were generated, which remain page shells, and which still need follow-up |
| Script checklist | List `prepare_html_analysis.py` parameter confirmation, execution, artifact checks, and fallback handling separately. Do not merge them into the page-module checklist |

## 4. Read inputs

| Source | Reading strategy |
|---|---|
| User-provided HTML | Must read |
| Formal specs, design, and PLAN returned by `code_task_context` | Read the exact references for the current TASK. Do not load unrelated upstream artifacts |
| Current target files | Read for incremental changes |
| Project `architecture/` documents | Read when structure, stack, API, or components require them |
| Project component source | Read only when evidence is needed |
| HTML URL | If actual content cannot be obtained, stop and request the HTML |

### 4.1 Asset processing

Run the complete process defined in `../../references/assets-processing-guide.md`:

1. Check and scan the assets directory.
2. Extract every asset reference from the HTML and process only referenced files.
3. Apply the four-level priority decision to each referenced asset.
4. Create the assets usage mapping and write `.frontend/html-analysis/<task-stem>-assets-mapping.json`.
5. Copy required assets into the project directory.
6. Output the asset-processing summary.

**Mapping location:** `.frontend/html-analysis/<task-stem>-assets-mapping.json`

The asset-processing summary is input to the pre-coding handoff. The mapping records each asset's decision, replacement option, and reason.

### 4.2 Script and manifest meaning

| Item | Rule |
|---|---|
| Script role | Run the script first by default after entering this route |
| Script position | It accelerates analysis and is not the final visual judge |
| Main uses | Inventory content, assist regioning, aggregate fragments, identify component candidates and replacement slots |
| Artifact use | Handoff, checklist, and JSON inventory content, mark candidate regions, and expose icon, chart, interaction, and component signals |
| Boundary | A manifest inventories and identifies. It does not replace original HTML for the final visual judgment |
| Wrong classification | If the manifest is clearly wrong about page semantics, rail boundaries, icons, charts, or component slots, downgrade it to an auxiliary lookup |
| Conservative mode | If `summary.componentizationMode.mode=conservative`, use script artifacts only for whole-section retention, omission checks, and local candidate hints. They must not drive large structural rewrites |

## 5. Confirm the technology stack

| Step | Rule |
|---|---|
| 1 | Prefer the stack description in project `architecture/` |
| 2 | Existing stack-scan results in the contract or project context may be read as supporting evidence |
| 3 | If no result exists, scan the real project |
| Scan commands | `rg '"(react|vue|antd|antd-mobile|element-plus|@ant-design/pro-components|@ant-design/icons|ahooks|@tanstack/react-query)"' package.json` / `rg --files -g "*.tsx" -g "*.jsx" -g "*.vue" src` |
| React output | `.tsx` or `.jsx` plus the project's actual style system |
| Vue output | `.vue` plus the project's actual style system |
| Fallback | If unknown, use React plus `antd` for desktop and React plus `antd-mobile` for mobile, but do not output preview HTML only |

## 6. Classify HTML

| Type | Recognition signal | Default handling |
|---|---|---|
| Framework/component HTML | Clear AntD, Element, or component-style tags | Preserve structure and map to project components |
| Utility-class high-fidelity HTML | Obvious `w-[...]`, `h-[...]`, `flex`, `gap-*`, `rounded`, and similar classes | Restore styles first, then identify components |
| Native semantic HTML | Contains `form`, `table`, `button`, `input`, `section`, and similar tags | Convert directly to framework components |
| Pure div | Mostly `div` and `span` with many inline styles | Apply pure-div rules |
| Figma or absolute-positioned export | High `position:absolute` ratio, dense coordinates, generated-looking class names | Restore in phases before generating code |
| Local fragment | Shell incomplete or only a component fragment | Convert only the current region |

| High-fidelity supplement | Explanation |
|---|---|
| User explicitly says high fidelity | Treat as high fidelity even when the script classifies it as `html` |
| Coordinate, `clip-path`, `data-svg`, funnel, or pixel-assembly signals | Treat directly as high fidelity |
| Script artifacts are auxiliary | `.json` and `.md` must not override visual facts from original HTML |
| Low-confidence signals | When regions are too few, charts are too few, or text is abnormally merged, increase the weight of original HTML and restrict component replacement |

## 7. Detection signals

### 7.1 Icon signals

| Signal category | Concrete signals |
|---|---|
| SVG or vector | `svg`, `path`, `use`, `symbol` |
| Image icon | `img`, sprite sheet, or small icon in a background image |
| Class icon | `i` tag, `icon-*`, `iconfont`, `anticon`, `el-icon` |
| Interaction icon | Icon-only button, table action icon, input prefix/suffix icon, or status icon |
| Semantic icon | A PRD or label gives only an operation word without a concrete graphic |

| Icon handling rule | Explanation |
|---|---|
| Source order | Follow the icon-source order in `frontend-policy.md` |
| Stage 1 record | Record key icon mappings in the handoff for Stage 2 and final code generation |
| First choice | First find the closest real component icon in the project icon system or an installed icon library |
| Keeping original `svg` | Only a real SVG asset may be a fallback |
| Forbidden original `svg` | Placeholder geometry, decorative paths, and background fragments cannot be the final icon |
| Special judgment | `sparkline`, miniature trend lines, and miniature area charts are charts even when small |
| Delivery | Report the icon source level and key icon mappings |

### 7.2 Chart signals

| Signal category | Concrete signals |
|---|---|
| Direct chart | `canvas`, chart `svg`, axes, legends, tooltips, series, data labels, trend lines |
| Graphic structure | Bar, column, line, area, pie, donut, radar, funnel, scatter, or gauge |
| Page structure | Statistic cards plus trend area, time-dimension switcher, chart filter, or chart tab |
| Container name | `chart`, `graph`, `trend`, `analysis`, `echarts`, `g2`, `plot` |
| Semantic signal | A PRD or label gives analysis semantics without a concrete graphic |

| Chart handling rule | Explanation |
|---|---|
| Multiple signals in one region | Score chart signals first. Treat `linearGradient` only as supporting evidence |
| Multiple charts in a small region | Keep every chart's container, semantics, and relative position. Do not retain only one for simplicity |
| Line, area, bar, pie, and funnel | Treat as chart semantics. Do not downgrade early to decorative background or progress bar |
| Linear chart count | Implement line, area, sparkline, and miniature trend charts with the source's real trend-line or series count. Do not remove, merge, or replace multiple lines with a single decorative trend |
| Multi-trend comparison | Implement every trend and retain legends, colors, and comparison relationships. Do not replace it with one trend |
| Semantic-only chart | Record chart semantics and let the next stage implement it according to the chart-source order in `frontend-policy.md` |
| Delivery | Record matched signals and chart-type mappings in the handoff |

### 7.3 Page archetypes

| Archetype | Typical page | Required constraint |
|---|---|---|
| `funnel-metric-dashboard` | 使用情况 | Preserve the funnel area. Keep the KPI and sparkline relationship in the same card |
| `comparison-grid-with-inline-trends` | 价值情况 | Make the comparison matrix primary. Bind each metric to its inline trend. Do not aggregate into one large chart |
| `list-table-with-kpis` | 报错统计 | Keep the top KPI, filter, table, and pagination regions complete |
| `workflow-detail-with-compare-panels` | 任务详情 | Preserve shell, notice bar, left/right comparison, processing area, timeline, and upload area before replacing leaf controls |

When an archetype conflicts with component replacement, the archetype wins and component replacement is downgraded.

## 8. Componentization strategy

### 8.1 Choosing component sources

| Item | Rule |
|---|---|
| Overall order | Follow the component-source order in `frontend-policy.md`, including the same order for icons and charts |
| Replacement granularity | Replace one region at a time and evaluate each region |
| Documentation match | First understand purpose, props, and examples from project documentation, then confirm the import path in real source |
| Base-component layer | Enter the installed-library layer only when the project component system in the first three layers cannot cover the region |
| New dependency | Reuse an existing component or native implementation and record a non-blocking downgrade |
| Report | Record reuse or downgrade. New dependency must be `not applicable` |
| Charts | Follow the chart-source order in `frontend-policy.md` uniformly |

### 8.2 Low-risk standard componentization

| Item | Rule |
|---|---|
| General rule | For low-risk standard structures with a clear visual contract, do not stop at fidelity-only merely because project-private evidence is weak |
| Base-component condition | The first three project layers have no usable component evidence, but the project has `antd` or `antd-mobile` installed and used in real code and the region is standard |
| Default candidates | Button, input, textarea, dropdown, radio, checkbox, switch, search/filter form, table, pagination, tab strip, timeline, upload area, dialog, drawer |
| Fallback condition | Fall back to fidelity-only only when componentization would directly damage main layout, region boundaries, inline atomic content, key visual hierarchy, or obvious interaction |
| Complex-page exception | For high-fidelity pages with many charts, tables, timelines, uploads, pagination, or strong left/right comparison, first preserve layout, then componentize mature structures and leaf components rather than staying fidelity-only |

### 8.3 Stage 2 gates

| Gate | Rule |
|---|---|
| Component candidate | The candidate component must be explicit |
| Key attributes | Key `props`, `mode`, and `layout` must be inferable |
| Style patch | State which styles must be added to match the source |
| Detail finish | After a component takes over, complete visible details including padding, border, radius, shadow, text color, font size, weight, line height, spacing, alignment, state colors, and text content |
| Fallback | Provide a failure fallback when componentization is unsuitable |
| Evidence | By default, provide source evidence, key props, style patch, and fallback together |
| Low-risk relaxation | For low-risk standard structures, evidence may be satisfied by project components, similar pages, an installed and used `antd` or `antd-mobile`, or an HTML semantic and visual contract that maps stably to a base component |

### 8.4 Execution additions

| Structure | Default component tendency |
|---|---|
| Form controls | `Form`, `Form.Item`, `Input`, `Input.TextArea`, `Select`, `Radio.Group`, `Checkbox.Group`, `Switch` |
| Lists and tables | `Table` or project table wrapper plus `Pagination` |
| Ordinary action area | `Button`, `Space` |
| Switching structure | `Tabs` |
| Trail structure | `Timeline` |
| Upload structure | `Upload` |
| Overlay shell | `Modal`, `Drawer` |

| Execution rule | Explanation |
|---|---|
| Script slot decision | Treat low-risk standard slots as active component candidates only when `componentizationMode.mode != conservative` and `analysisConfidence.level = high` |
| Conservative slot meaning | When `componentizationMode.mode = conservative`, `table`, `chart`, `section`, `form`, `filter`, `tabs`, and `page-pattern` slots are reminders only until macro layout is stable. They must not drive large componentization |
| Conservative second look | Once macro layout, region boundaries, and block order are stable, revisit `Tabs`, `Timeline`, `Table`, `Pagination`, `Upload`, `Modal`, and `Drawer` and prefer real mature components |
| No arbitrary fallback | Do not fall back an entire block arbitrarily on ordinary pages. In conservative mode, it is acceptable to retain a fidelity block first and replace only leaf controls |
| Only condition for overturning | Overturn the script's active decision only when you can show that componentization would damage main layout, region boundaries, atomic content, or key visual hierarchy |

### 8.5 High-risk component error table

| Component or scenario | Allowed when | Forbidden |
|---|---|---|
| `Badge` / `Tag` | Use `Tag` only when the whole block is a backgrounded, bordered, rounded tag block | Do not map a colored dot plus status text directly to `Tag` |
| `Descriptions` | `layout`, `column`, `bordered`, colon, and spacing can match the source | Do not apply default `Descriptions` to a vertical unbordered detail block |
| `Progress` | Use `type="line"` for bar progress. Use `circle` or `dashboard` only for clear circular or gauge geometry | Do not make linear progress circular |
| Funnel chart | Preserve level order, width differences, label/value relationship, and layer spacing | Do not downgrade it to ordinary vertical cards |
| `Tabs` / `Timeline` / `Upload` | Once macro layout is stable, prefer real components when boundary, interaction role, orientation, and node structure match the source, then complete styles | Do not apply default appearance when it damages shell layout, node rhythm, border, background, or left/right relationship. Adjust props or styles |
| Table borders and widths | Preserve bordered versus borderless form. Do not average away width differences or hard-code every width. Follow source proportions and reading rhythm |
| Inline atomic content | Use `inline-flex`, `white-space: nowrap`, baseline alignment, and similar tools when needed | Do not split number plus unit, amount plus currency, or value plus `%` from one visual row into two |
| Large layout container | Prefer flex, grid, percentages, and `minmax` | Do not hard-code `width` or `height` through every page and module layer |
| Visible interaction | Add at least basic usable behavior even without a real API | Do not draw static appearance without state changes |
| `cursor:pointer` | Treat it as an interaction contract and implement a real operation, switch, expand/collapse, navigation, or placeholder handler | Keeping only the hand-cursor style is forbidden |

## 9. Stage 1 and Stage 2

| Stage | Goal | Main actions | Output |
|---|---|---|---|
| Stage 1 | Restore full-page visual structure first | Fix the shell, main columns, region order, and content completeness. Original HTML is the main source | Stable page skeleton |
| Stage 2 | Replace component slots proven safe | Componentize slot by slot, prefer mature `Tabs`, `Timeline`, `Table`, `Pagination`, and `Upload`, and finish props, styles, and details for high-risk slots. **Read and apply the assets mapping** | Final project code |

| Shared stage rule | Explanation |
|---|---|
| Stage 1 first | If Stage 1 still visibly differs in structure, do not continue to Stage 2 componentization |
| Multiple fragments | Unify the page shell, region boundaries, and shared data semantics before deciding which regions become local components |
| Main-path extraction | Extract local components, functions, constants, helpers, types, hooks, and chart configuration on the main path |
| Apply assets mapping | Before Stage 2, read `.frontend/html-analysis/<task-stem>-assets-mapping.json`, keep and connect real assets according to the current mapping, and require visual or component evidence for replacements |
| Stage 2 finish | Recheck padding, border, radius, shadow, text color, font size, text content, spacing, and alignment before Stage 2 ends |
| Final delivery | Write directly into the project target directory |
| `write_todos` throughout | Stage 1 lists a page-module checklist and a separate script checklist. Stage 2 completes each module from the checklist to prevent omissions |

### 9.1 Multiple HTML fragments on one page

| Step | Rule |
|---|---|
| 1 | Choose one unique main page entry file |
| 2 | Merge fragments into a page-level region sketch such as filter, statistics, chart, table, dialog, and detail regions |
| 3 | Write the visible `write_todos` list first, with a page-module checklist and script checklist that identify entry, regions, local components, reusable logic, and style files |
| 4 | Keep the page shell, route entry, state orchestration, data fetching, and region assembly in the main page |
| 5 | Split clear regions into local components in the same directory instead of multiple pseudo-page directories |
| 6 | Extract functions, constants, state mappings, column definitions, chart configuration, local helpers, and types reused on the page nearby |

### 9.1.1 Apply the assets mapping

Read the current mapping with `schemaVersion=2` and `assetsReady=true`. Connect real assets by `targetPath` and retain URL suffixes through `urlSuffix`. Follow project configuration for imports. Keep unknown resources. Treat replacement candidates as suggestions and prioritize visual evidence. Do not follow gray placeholders or horizontal-line replacements from an older mapping, and do not measure quality by asset retention rate. See `assets-processing-guide.md` for detail.

### 9.2 Low-confidence execution mode

| Trigger | Rule |
|---|---|
| `analysisConfidence.level != high` | Enter low-confidence mode |
| Too few regions | The source clearly has multiple large blocks but only a few regions were identified |
| Missing obvious block | An obvious chart, pagination, timeline, or upload region was not identified |
| Abnormal text | A text region contains a large abnormal merge |
| `componentizationMode.mode = conservative` | Use the complex-page conservative mode even when scripts are available |

| Low-confidence action | Rule |
|---|---|
| Primary source | Original HTML is primary. Manifest is an auxiliary lookup |
| Componentization scope | Forbid large-block componentization. Allow only leaf control or already-stable small-slot replacement |
| Mature-structure exception | When boundaries, orientation, nodes, and interaction roles for `Tabs`, `Timeline`, `Table`, `Pagination`, or `Upload` are stable, still prefer real components |
| Order | Complete page regions and macro layout first, then consider Stage 2 |
| Fallback | When safe component replacement cannot be proved, keep the fidelity structure |
| Tables/charts | Preserve block boundaries, header/column relationships, and chart/filter/legend/text positions. Do not let script slots decide the final component implementation |

## 10. Happy-path example

The compact example below aligns the process and does not replace the general rules.

### 10.1 Input

```html
<div class="w-[780px] h-[160px] p-4 bg-white rounded border border-gray-300 flex flex-col gap-4">
  <div class="text-base text-gray-800">活跃用户指标</div>
  <div class="w-[748px] h-[88px] flex gap-4">
    <div class="w-[228px] h-[88px] ...">
      <span>日均DAU</span>
      <span class="text-[28px] font-bold text-gray-800 opacity-80">2,256</span>
      <span>人</span>
      <span class="text-xs text-gray-400">较同期</span>
      <svg ...></svg>
      <span class="text-xs text-green-500">1.56%</span>
      <svg ...></svg>
    </div>
  </div>
</div>
```

### 10.2 Process example

| Stage | Example result |
|---|---|
| Stage 0 | HTML type: utility-class / Tailwind high fidelity. Visual contract fixed: 4px radius, 28px KPI size, and trend colors retained |
| Stage 1 | Panel, MetricCard, Tooltip, TrendDelta, and Sparkline slots identified |
| Stage 2 | `Card`, `Tooltip`, icons, and charts become real components without damaging the visual contract |
| Stage 3 | Run the general checks and report template in §11 |

## 11. Project notes, writing, validation, and reporting

### 11.1 Project-document priority

| Item | Rule |
|---|---|
| Priority | Follow project-document priority in `frontend-policy.md` |
| Default reads | Read application structure, API, stack, routes/menu/permissions, state management, and style system in project `architecture/` first |
| When absent | Fall back to source scanning |

### 11.2 Files to write

| Item | Rule |
|---|---|
| Location | Write project files directly by default |
| Naming and styles | Follow the project's actual naming and style conventions |

### 11.3 General validation checklist

| Check | Requirement |
|---|---|
| import | Path resolves |
| styles | Style class exists |
| template residue | No template content remains |
| JSX comments | No HTML comments remain in JSX |
| region count | Matches the source or is explained |
| fields/buttons | Required fields and button copy are not lost |
| icons | Icon imports and uses resolve. Icon-only buttons add `Tooltip` and `aria-label`. Handle icons through source and project evidence, with mappings used only for inventory |
| assets mapping | Mapping was read. Every mapped asset is handled correctly in code. Real assets are connected, replacements have evidence, and there are no unknown-resource placeholders |
| charts | Chart container, data structure, and type mapping are consistent. Do not fall back to fake charts. Sparklines are real charts. Linear chart trend-line and series counts match high fidelity |
| multiple-chart completeness | Every chart and composite chart in the same local region remains, including small, auxiliary, comparison charts, and every trend |
| high-risk components | No pattern misclassification such as dot status to `Tag`, line progress to circle, or plain vertical detail to default `Descriptions` |
| key components | `props`, `mode`, and `layout` match source visuals |
| componentization report | State which source region was replaced, why the component fits, and which props and styles were added |
| style details | Visible details such as padding, borders, radius, shadow, colors, font size, weight, line height, spacing, alignment, state colors, and text content are complete |
| mature componentization | `Tabs`, `Timeline`, `Table`, `Pagination`, `Upload`, `Modal`, and `Drawer` are real components where appropriate. If not, give a clear reason |
| table fidelity | Borders, column proportions, header rhythm, and content density match or are explained |
| interaction contract | `cursor:pointer`, expand/collapse, tab switching, pagination, upload entries, and action buttons are real triggerable behavior, not visual placeholders |
| atomic content | Number plus unit, amount plus currency, and value plus `%` are not accidentally split into two lines |
| large layout | No meaningless fixed width and height at every level. Parent/child sizing mainly uses inheritance, flex, grid, and percentages |
| component evidence | Reused components have real project evidence. Documentation components were also checked in source with their export form |
| multiple fragments | Multiple HTML fragments are unified into one page-level implementation and main-path extraction is complete |

### 11.4 Report format

```text
【HTML 转换结果】
HTML 类型：<type>
来源：<file/url>
页面名称：<page name>
页面位置：<main page file path>
写入文件：<paths>
组件来源：publicComponents / shared-components / local components / installed library / user fallback library / fidelity-only
图标来源：project icon rules / local icons / installed icon library / React + AntD fallback
图表来源：project chart rules / local charts / installed chart library / user-specified chart library / default ECharts solution
图表类型映射：<区域 / 语义 -> 最终图表类型>
是否触发 ECharts：是 / 否
新增依赖：不涉及（复用已有组件或原生实现）
统一前端回检输入：target=<生成/修改的源码文件或目录>; sourceHtml=<原始 HTML 路径>; analysis=<.frontend/html-analysis/*.json 或 none>; plan=<PLAN.md 或 none>; uiLibraryTarget=<project|antd|antd-mobile|native>; antdMode=<required|selected|notApplicable>; auditRequired=<true|false>
验证：通过 / 待修正
```

### 11.5 Required action after reporting

| Action | Rule |
|---|---|
| 1 | After outputting `【HTML 转换结果】`, return to the `/autodev-code` main flow for project validation and unified frontend review, then follow code-node closeout rules to `code_done` |
| 2 | Do not start an additional review choice or ask whether to enter an independent review flow |
| 3 | Do not reference removed internal review routes or their reference files |
