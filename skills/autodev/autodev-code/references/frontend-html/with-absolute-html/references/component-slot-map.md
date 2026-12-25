# Component slot mapping

Every `SKILL.md` mentioned here refers to the code root skill at `../../../../SKILL.md`.

Read this reference when high-fidelity HTML must become project code and common UI components are available.

Replacement order follows the component-source priority in `frontend-policy.md` under **Component sources**. Additional constraint: when the project already has a component library, do not introduce another UI library.

## Three gates

Every component slot must satisfy all of these before replacement:

| Gate | Passing condition |
|---|---|
| Content | Source text, values, states, placeholders, disabled states, counts, and pagination remain present |
| Layout | The slot remains inside the original section or bbox. Main layout, left/right relationship, and rail/timeline position do not change |
| Props | Key `props`, `mode`, and `layout` can be inferred. Do not rely on component defaults by luck |
| Evidence | There is project component, import, similar-page evidence, or unambiguous component semantics |

If any gate fails, split the slot into smaller slots or keep the original structure.

Low-risk relaxation:

- For standard mature structures such as buttons, inputs, selectors, radios, checkboxes, switches, tables, pagination, Tabs, Timeline, Upload, Modal, and Drawer, if the current project has `antd` or `antd-mobile` installed and uses it in real code, and the content and layout gates pass, the evidence gate does not require a project-private component match.
- These regions may first use standard base components, then use props and style patches to match the source.

## Fidelity first

- If component replacement causes button text to wrap, label-value rhythm to change, borders or backgrounds to change, or the overall appearance to diverge, continue correcting styles.
- During implementation, recheck background color, borders, radius, shadow, font size, weight, line height, spacing, alignment, and state colors after component replacement.
- If number plus unit, amount plus currency, value plus `%`, or a primary value plus a short suffix are on one source line, keep them on one line after componentization.
- If correction cost is high and the result still cannot approach the source, revert to the high-fidelity structure instead of forcing componentization.
- For low-risk standard structures, do not abandon componentization only because the component is not project-private. If it maps reliably to an Ant Design or Element base component, componentize first and then patch styles.
- For `Tabs`, `Timeline`, `Table`, `Pagination`, `Upload`, `Modal`, and `Drawer`, once macro layout is stable, prefer real components instead of retaining hand-written `div` simulations.
- Card-like, bordered-card, or segmented-pill tab combinations should still be recognized as `Tabs` when their essence is switching content panels. Do not misclassify them as ordinary card lists or independent tag blocks.
- A page may be an entry form overall, but a local area that resembles `Descriptions` or a label-plus-content block should not become an input control only because of the page-wide context.
- If the component library cannot be used safely but repeated content or layout exists, first extract a local function, local renderer, or loop-generated structure.
- After componentization, tables, lists, and detail blocks must retain every field, column, action, and state expressed by the source. If coverage is incomplete, componentization is not complete.
- After componentizing a table, recheck borders, clearly unequal column-width proportions, and density differences between headers and values. Match them to the source as closely as possible.
- If a small region contains multiple charts or a composite chart, do not keep only one main chart. Preserve every chart and every trend line.
- If the source contains `cursor:pointer` or an equivalent click affordance, do not keep only visual styling. Implement real interaction or an explicit placeholder handler.
- If component defaults change direction, border, state shape, information position, or geometry, configure props and additional styles explicitly.
- For large pages and modules, prefer flex, grid, percentages, and stretch layouts. Do not hard-code width and height on every child node.

## Common slots

| Source signal | Semantics | React / antd | Vue / element |
|---|---|---|---|
| Ordinary button | Button | Button | ElButton |
| Icon button | IconButton | Button + icon | ElButton + icon |
| Input | Input | Input | ElInput |
| Long text | TextArea | Input.TextArea | ElInput textarea |
| Dropdown selection | Select | Select | ElSelect |
| Cascading selection | Cascader | Cascader | ElCascader |
| Date / time | Date / Time | DatePicker / TimePicker / RangePicker | ElDatePicker / ElTimePicker |
| Radio | Radio | Radio.Group | ElRadioGroup |
| Checkbox | Checkbox | Checkbox.Group | ElCheckboxGroup |
| Switch | Switch | Switch | ElSwitch |
| Upload | Upload | Upload | ElUpload |
| Search / filter area | Form | Form / Space | ElForm |
| Table | Table | Table / ProTable | ElTable |
| Pagination | Pagination | Pagination | ElPagination |
| Tab strip | Tabs | Tabs | ElTabs |
| Tag / status | Tag / Badge | Tag / Badge | ElTag / ElBadge |
| Alert | Alert | Alert | ElAlert |
| Timeline | Timeline | Timeline | ElTimeline |
| Drawer | Drawer | Drawer | ElDrawer |
| Dialog | Modal | Modal | ElDialog |

## High-risk replacements

- `Descriptions` is suitable only for description-table semantics.
- `Card` is suitable only when there is a real card boundary.
- `Table` is suitable only for stable headers and repeated rows.
- `Tabs` is suitable only for switching content panels.
- `Timeline` is suitable only for a clear vertical node flow, time axis, or processing trail.
- `Upload` is suitable only for an explicit upload entry, file list, or attachment-status region.
- `Input` and `Form` are suitable only when there is clear control evidence. Do not use them to cover explanatory field displays.
- A custom table component may replace the original table only when fields, columns, actions, and pagination are all retained.

Additional error checks:

- A colored dot plus status text without a complete pill background and border should not be replaced directly with `Tag`.
- For an unbordered explanatory block with vertical layout, do not force `Descriptions` when its `layout`, `column`, or `bordered` props cannot match the source.
- Do not replace a bar-shaped percentage progress indicator with `Progress` in circle or dashboard mode.
- For number plus unit, amount plus currency, or value plus `%` in one visual row, do not split the content into two lines because of block nodes or default layout.
- When the parent already supplies width and height, do not repeat the same fixed dimensions on the child. Prefer inherited dimensions or `flex: 1`, `width: 100%`, and `height: 100%`.

## Raw layer

After a component takes ownership of a slot, hide only raw nodes in that same region. Do not delete other sections as a side effect.
