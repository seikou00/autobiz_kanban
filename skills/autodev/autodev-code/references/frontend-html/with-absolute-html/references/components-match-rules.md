# Component matching rules

Every `SKILL.md` mentioned here refers to the code root skill at `../../../../SKILL.md`.

This document only governs which component to consider first for a given region. It targets the project's own component system, not a skill-internal component index.

## Prerequisite assumption

The caller, `html-parser` or the code root skill, has already identified the page-region semantics matched by the HTML and flow contract. Use this document afterward for component matching.

## General rules

Component-source order and shared constraints follow `frontend-policy.md` under **Component sources**. This document focuses on detailed region-to-component matching instead of repeating that hierarchy.

Additional constraints:

- When a documentation layer such as `publicComponents` or `shared-components` matches, confirm the final import form, props, and usage by scanning real project source and actual usage examples.
- If the project has no component source, export path, or actual usage example, do not force a component merely because a rule matched.
- For low-risk standard structures, if the first three project layers have no explicit component evidence but the current project has `antd` or `antd-mobile` installed and used in real code, move directly to the base-component layer instead of stopping at fidelity-only.

## Default rules

### 1. Table regions

- When a region contains stable headers, repeated rows, column values, an action column, pagination, or list structure, first consider a project public table component or local table component.
- Use it only when real project source, export path, or usage examples identify the corresponding table component.
- If the first three project layers have no usable table evidence but the current project has `antd` or `antd-mobile` installed and used in real code, default to considering `Table` plus `Pagination`, then match the source with column renderers and style patches.
- If a table component is used, also check:
  - Header columns are not reduced.
  - Cell values are not reduced.
  - Action columns are not reduced.
  - Pagination and filtering capabilities are not reduced.
  - Composite cells, such as avatar plus blue name, `+N`, tags, and inline actions, remain in the table column renderer and are not moved outside the table.
  - When the source has borders, do not render a borderless table. When it has no borders, do not add them.
  - Column-width proportions should follow the source as closely as possible. Do not average away obvious wide and narrow differences.

### 2. Complete filter areas above tables

- When a region is an entire filter area above a table rather than one input control, first consider the project's complete filter-area component.
- Such a component owns the entire filter area, not an individual `Input` or `Select`.
- Use it only when real project source, export paths, or usage examples identify the component.
- If the project has no evidence for a complete filter-area component but the structure is clearly a standard filter form, use `Form` plus `Input`, `Select`, `Button`, or the base components already used by the project.

### 3. Avatar regions

- When a region represents a company, customer, or user avatar, or an avatar placeholder, first consider a project avatar component.
- Do not classify an avatar component as `Tag` or `Badge`.
- When an avatar belongs to a table cell, implement it as part of the table column renderer instead of as a separate block.

### 4. Icons and icon-button regions

- When a region represents search, reset, add, edit, delete, import, export, upload, download, preview, close, more, settings, filtering, sorting, or another operation, treat the icon as part of the region semantics.
- When a region or node contains `cursor:pointer`, a hand cursor, or another obvious click affordance, treat it as a real interaction signal rather than decorative styling. The final implementation must include a real operation, switch, expand/collapse, navigation, or placeholder handler.
- When a small HTML `svg` clearly represents a hint icon, trend arrow, status icon, prefix/suffix icon, or another small icon, first match it in the project icon system or an installed icon library whose appearance is close enough.
- When a small `svg` actually represents a sparkline, miniature trend chart, miniature area chart, or other chart semantics, do not treat it as an icon. Apply the chart rules.
- If the project has a unified icon button, toolbar button, action-column button, or icon wrapper, reuse it first.
- For an icon-only button, check whether real source provides `Tooltip`, a hover prompt, `aria-label`, or equivalent accessibility treatment.
- If no explicit icon implementation evidence exists in the project, fall back to an installed icon library that is used in real code. If no sufficiently close real icon exists, keep the original `svg` as a fallback. Only when the whole skill uses a React plus Ant Design fallback and the graphic semantics are clear may it be generated as a React plus Ant Design icon.

### 4.1 Status dot and status text regions

- When a region is a colored dot with adjacent status text, first classify it as a status indicator rather than `Tag`.
- Use `Tag` only when the entire region is a pill-shaped tag block with background, border, radius, and padding.
- For a dot plus text, prefer a project status component, `Badge`, or a custom dot-plus-text combination.

### 5. Charts and analytics regions

- When a region presents trend analysis, proportion distribution, ranking comparison, statistic cards, time-dimension dashboards, gauges, or data-analysis modules, treat charts as part of the region semantics.
- Source selection, questions, fallbacks, anti-degradation rules, and delivery status all follow the chart-source order in `frontend-policy.md`.
- If a small region contains multiple charts, miniature trends, or a composite chart, preserve every chart's count, relative position, and semantic relationship.
- For a comparison chart with multiple trends, preserve each trend's series, color, and legend. Do not replace it with a single-trend chart.

### 6. Detail and progress regions

- When a region has labels above values and no description-table border, do not default to `Descriptions`.
- Use `Descriptions` only when its `layout`, `column`, `bordered`, and spacing can match the source. Otherwise prefer a custom label-value structure.
- For a horizontal bar-shaped percentage indicator, prefer linear progress. Use circle or dashboard mode only when the source clearly has circular or gauge geometry.

### 7. Standard control regions

- When a region clearly represents a standard input, selector, radio, checkbox, switch, button, pagination, Tabs, Timeline, Upload, Modal, or Drawer structure, use base components more actively.
- If componentization does not damage main layout, region boundaries, or atomic content, do not fall back to a whole-region fidelity-only implementation merely because project-private component evidence is missing.
- For mature structures such as `Tabs`, `Timeline`, `Table`, `Pagination`, and `Upload`, prefer componentization once macro layout is stable. Retaining a hand-written structure requires a clear reason.
- Card-like, segmented, or bordered-card tab combinations should be recognized as `Tabs` whenever their essence is switching content panels. Do not misclassify them as static card grids.

### 8. Inline value and unit regions

- When a region presents number plus unit, amount plus currency, value plus `%`, or a primary value plus a short suffix, treat them as one inline semantic unit.
- If the source keeps them on one visual line, prefer `inline-flex`, `nowrap`, `baseline`, or an existing project value-display component.
- Split into two lines only when the source bbox clearly has two rows.

### 9. Large layout containers

- When a region is the page's main content, a left/right split, a primary/secondary vertical block, or a large panel wrapper, prefer flex, grid, percentages, and inherited dimensions.
- If the parent already supplies dimensions, prefer `flex: 1`, `width: 100%`, `height: 100%`, `min/max-width`, or `min/max-height` on children.
- If the parent is already flex and children are clearly equal, let children inherit the track or use `flex: 1` instead of retaining fixed widths for each child.
- If content clearly stacks top to bottom, preserve vertical structure. When using flex, confirm that `flex-direction` matches the source.
- Use fixed width and height only when a local visual box truly needs a locked size.

## Required confirmations when scanning real project source

- The component name in public or shared component documentation really exists.
- The real import path.
- Whether the component is a default or named export.
- The most common props form.
- Whether the component wraps `antd`, `element`, or another third-party library and which capabilities are built in.
- Which region usually contains the component in real pages, rather than relying on the component name alone.
- Whether icons come from a project wrapper, local SVG or icon font, or a third-party library.
- Whether charts come from a project wrapper, statistics component, or third-party chart library.
- Whether high-risk component props, `mode`, and `layout` have a corresponding real usage.
- Whether inline atomic content needs `nowrap`, `inline-flex`, baseline alignment, or a particular font-size combination.
- Whether large layout containers should use flex, grid, or percentages instead of layers of fixed dimensions.

## Prohibited actions

- Do not use a component merely because a rule matched.
- Do not split an entire filter area into independent field controls by mistake.
- Do not move composite content from the first table column into a list outside the table.
- Without real project evidence, do not use skill-internal assumptions to override the current project implementation.
