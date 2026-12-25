# Ant Design conversion reference

`standard-html-parser.md` reads this reference when deciding whether to generate Ant Design code. Only Ant Design v4 and v5 are supported. Judge by semantic intent, not tag names. Preserve source behavior first, then choose the smallest Ant Design component that expresses that behavior.

## Contents

- Version gate
- Ant Design mapping matrix
- Data model
- General rules
- Common component mappings
- Coverage audit
- Provider
- Verification checklist

## 1. Version gate

- Detect the Ant Design major version from `package.json`, lockfiles, imports, and existing source.
- In v4 projects, preserve v4 conventions such as `antd/dist/antd.css`, Less-variable themes, `visible` overlay props, static feedback APIs, and other local patterns.
- In v5 projects, preserve v5 conventions such as `antd/dist/reset.css`, `ConfigProvider` theme tokens, CSS-in-JS, the `App` provider, `open` overlay props, and the `items` data-driven API.
- Do not generate APIs from versions other than v4 or v5.
- If the project has an Ant Design wrapper, use the wrapper instead of importing bare components.
- Match the `@ant-design/icons` version and usage to the project's existing conventions.

## 2. Ant Design mapping matrix

When Ant Design is applicable or might be applicable, build a mapping matrix before coding. It may be short for a small page, but a complex back-office or product UI must cover every candidate control and data surface.

| Source HTML | Intent | Ant Design component | Convert? | Reason |
|---|---|---|---|---|
| `<button class="primary">` | Primary action | `Button type="primary"` | yes | Behavioral control |
| `<table>` | Record table | `Table` | yes | Structured rows and columns |
| `<select>` | Single selection | `Select` | yes | Product form control |
| Brand visual container | Custom visual layout | Native React / CSS | no | Fidelity first |

Use the matrix as the coding checklist. Every product UI control, data surface, navigation pattern, feedback element, overlay, form-control candidate, and data surface must enter the matrix with a convert or keep decision.

## 3. Data model

Extract structured data before writing JSX:

- `options` for `Select`, `Radio.Group`, `Checkbox.Group`, `Segmented`, `AutoComplete`, `Cascader`, and similar simple choices.
- `items` for `Menu`, `Tabs`, `Breadcrumb`, `Steps`, `Dropdown`, and similar collections.
- `columns` for `Table`.
- `dataSource` for `Table`, lists, and dashboard data.
- `treeData` for `Tree`, `TreeSelect`, hierarchical menus, and nested selectors.
- `initialValues` for default `Form` values.

Stable keys should come from source `id`, `name`, `value`, `href`, `data-*`, business row ID, or tag slug. Use array index only as the final fallback.

## 4. General rules

- Follow existing imports, file locations, styles, wrappers, and version API first.
- Keep articles, decoration, marketing visuals, illustrations, and highly customized layouts as native or custom React markup.
- Use Ant Design for product UI such as forms, tables, filters, CRUD actions, navigation, dashboards, dialogs, feedback, uploads, selections, and record views.
- Preserve source IDs, labels, selected and disabled states, loading, validation hints, empty and error states, keyboard semantics, and ARIA intent.
- In TypeScript, do not use `any` when data types are apparent.
- Do not wrap every region in `Card`, and do not use `Space` or `Layout` as a universal layout solution.

## 5. Common component mappings

### Button / Icon

- Convert action buttons and action links to `Button`.
- Preserve `htmlType`, `danger`, `disabled`, `loading`, `href`, and `target`.
- Use `type="primary"` only for local primary actions.
- Replace an icon only when the project icon system or Ant Design icons can match it. Keep brand or special SVGs as original assets.

### Layout / Grid / Space / Divider

- Convert to `Layout.Header`, `Layout.Sider`, or `Layout.Content` only for a real app shell.
- Use `Row` and `Col` for form or dashboard grids. Prefer CSS grid or flex for custom responsive combinations.
- `Flex` is a v5 component. In v4, use CSS flex or the project helper.
- Use `Space` only for small button groups, toolbar clusters, or inline actions.
- Use `Divider` for content-group separation, not for a purely decorative line.

### Typography

- When the project uses Ant Design Typography for product text, convert to `Typography.Title`, `Text`, `Paragraph`, or `Link`.
- Preserve semantic tags and custom styles for editorial, marketing, and strong brand typography.

### Menu

- Convert sidebars, top navigation, and command navigation to `Menu`.
- Prefer `items` in v5 and newer v4 projects. Older v4 projects or local conventions may use the children API.
- Derive keys from route paths, hrefs, IDs, or stable source values.
- Preserve `selectedKeys`, `openKeys`, and `mode`.
- Do not convert route navigation to `Tabs`.

### Tabs

- Convert tab lists, tab panels, and same-page switching panels to `Tabs`.
- Derive keys from panel IDs, `href="#panel-id"`, `data-*`, or active values.
- Use `defaultActiveKey` for a static initial state and controlled `activeKey` only for dynamic state.
- Do not convert breadcrumbs, top-level routes, side menus, or external links to `Tabs`.

### Form / Input / Select / Upload

- Convert a real form to `Form` and `Form.Item`.
- Convert HTML validation attributes to `rules`, including `required`, `minLength`, `maxLength`, `pattern`, email, URL, and numeric range.
- Put defaults in `initialValues`. Do not also give Form child controls duplicate `defaultValue` props.
- Use `valuePropName="checked"` for `Checkbox` and `Switch`.
- Convert text, password, search, and textarea to the `Input` family.
- Convert numeric input to `InputNumber` and preserve min, max, step, and precision.
- Convert simple dropdowns to `Select options` and preserve disabled, multiple, `allowClear`, `showSearch`, and default values.
- Convert file inputs and dropzones to `Upload` and preserve `multiple`, `accept`, and preview/list semantics. For local-only selection, use `beforeUpload={() => false}` or the project convention.

### Date / Time / Slider / Rate

- Convert date and time inputs to `DatePicker`, `TimePicker`, or `RangePicker`.
- v4 normally uses Moment and v5 normally uses Dayjs unless the project has another convention.
- Convert range input to `Slider`.
- Convert rating to `Rate`.
- `ColorPicker` is a v5 component. In v4, keep the native or custom implementation.

### Table / List / Card / Descriptions / Statistic

- Convert record-oriented tables to `Table` and extract row type, `columns`, `dataSource`, and a stable `rowKey`.
- Simple content or comparison tables may remain semantic HTML.
- Convert action cells to `Button`, `Dropdown`, `Popconfirm`, or a link.
- For mobile-risk columns, set `scroll={{ x: ... }}` or add responsive handling.
- Use `List` for repeated simple records. Prefer `Table` for columnar data.
- Convert detail key-value pairs to `Descriptions`.
- Convert key metrics to `Statistic`.
- Use `Card` only for blocks with an independent title, actions, cover, extra, or repeated content units. Avoid nested cards.

### Tag / Badge / Avatar / Image / Empty

- Convert status, category, and label chips to `Tag`.
- Convert counts, online dots, and status dots to `Badge`.
- Convert user or entity images and initials to `Avatar`.
- Convert preview galleries to `Image.PreviewGroup`. Keep decorative images as `img`.
- Convert a clearly empty state to `Empty`.

### Collapse / Timeline / Tree / Calendar

- Convert an accordion to `Collapse`.
- Convert a list of time events to `Timeline`.
- Convert expandable hierarchy to `Tree`.
- Convert a month/date grid or schedule view to `Calendar`.

### Overlay / Feedback

- Convert a blocking dialog to `Modal`.
- Convert a side edit or detail panel to `Drawer`.
- Convert dangerous or uncertain inline actions to `Popconfirm`.
- Use `open` in v5 and the project's `visible` convention in v4.
- Use `Alert` for persistent prompts.
- Use `message` or `notification` for transient feedback. In v5, account for `App.useApp()` or provider context.
- Convert loading to `Spin`, skeletons to `Skeleton`, and progress to `Progress`.
- Convert a full-page success, error, or empty result to `Result`.

## 6. Coverage audit

When Ant Design is requested, selected, or strongly implied by a back-office or product UI, audit JSX or TSX source after implementation. Do not audit runtime DOM because Ant Design components themselves render native `button`, `input`, and `table` nodes.

Run from the `autodev-code` skill root:

```bash
python -X utf8 references/frontend-html/with-standard-html/scripts/audit_antd_coverage.py <target-react-project-or-src> --format markdown
```

Exit code `0` means no candidates were found. Exit code `1` means possible conversion candidates were found. Treat the output as a work list, not as a script failure.

Check source for remaining native product UI candidates such as `button`, `input`, `textarea`, `select`, `option`, `form`, `table`, `thead`, `tbody`, `tr`, `td`, `dialog`, `details`, `summary`, `progress`, `meter`, `tablist`, `modal`, `alert`, `pagination`, `upload`, `menu`, `filter`, and validation hints.

Every remaining candidate must be converted to an appropriate project or Ant Design component, or have a documented reason for retaining native/custom markup. When retaining a native implementation, add an `antd-audit-ignore` comment nearby with the reason.

## 7. Provider

- Add `ConfigProvider` only when theme, locale, component configuration, prefix, direction, or an existing project root configuration requires it.
- In v5, add the Ant Design `App` provider when using contextual feedback APIs.
- Put providers at the project root or existing wrapper. Do not wrap leaf components repeatedly.

## 8. Verification checklist

- Build passes with no unresolved Ant Design imports.
- Styles load correctly for the installed version.
- There are no obvious warnings about deprecated props, missing keys, Form child values, overlay-prop mismatches, or feedback context.
- Form defaults, validation, submission, disabled/read-only behavior, upload lists, and checked values work.
- Radio, Checkbox, Select, Segmented, Switch, DatePicker, and Tabs states are correct.
- Tables have a stable `rowKey`, readable columns, and reasonable pagination or horizontal scrolling.
- Menu, Tabs, and Breadcrumb express the correct navigation type.
- Modal, Drawer, Dropdown, and Popconfirm open and close correctly.
- Loading, empty, error, and success states are explicit.
- The Ant Design coverage audit is complete. No native product controls, forms, tables, dialogs, feedback, pagination, uploads, navigation, or data surfaces remain without an audit or explanation.
