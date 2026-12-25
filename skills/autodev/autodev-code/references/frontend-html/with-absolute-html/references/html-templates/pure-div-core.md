# Pure-div core rules

Every `SKILL.md` mentioned here refers to the code root skill at `../../../../../SKILL.md`.

Use this as the default small-model reference when handling pure-div or absolutely positioned HTML.

Continue to the heavier `pure-div-converter.md` only when this core file does not cover the current failure mode.

## Core goal

Convert pure-div or Figma-style HTML into framework code that matches the project stack, preserves layout, and avoids free-form invention.

## Default workflow

1. Complete read-only preparation for the HTML, project materials, and source. Follow the code root task protocol to confirm that the current TASK successfully ran `task_runner.py start` and save the real `runId`. Reuse the correct active run for repair or resume. Do not generate analysis artifacts or copy project assets before `start` succeeds.
2. After `start` succeeds, run `prepare_html_analysis.py` with required `--project-root`, `--task-stem`, and `--html-file` arguments. Use the full command in `../../SKILL.md` §4. If upstream already generated the artifacts, read them instead of running the script again:
   - From the `autodev-code` skill root:
     ```
     python -X utf8 references/frontend-html/with-absolute-html/scripts/prepare_html_analysis.py \
       --project-root <CODE_WORKSPACE> \
       --task-stem <task-stem> \
       --html-file <HTML_PATH>
     ```
   - From `references/frontend-html/with-absolute-html/`:
     ```
     python -X utf8 scripts/prepare_html_analysis.py \
       --project-root <CODE_WORKSPACE> \
       --task-stem <task-stem> \
       --html-file <HTML_PATH>
     ```
   Write the script phase as a separate `write_todos` item. Do not merge it into the page-module checklist.
3. Read `.frontend/html-analysis/<task-stem>-checklist.md` first, then read `.frontend/html-analysis/<task-stem>.md` only as needed.
4. Treat the original HTML plus the compact handoff as the visual contract.
5. Produce a component-slot plan containing:
   - User components
   - Project components
   - Similar-page patterns
   - UI-library primitives
   - Fidelity-only regions
6. Convert one region at a time.
7. Prefer framework code as the output.

Generate debug or reference HTML only in these cases:

- The user explicitly requests a standalone visual replay HTML.
- Local visual debugging genuinely needs it.

## Non-negotiable rules

- When a manifest exists, do not pass the entire original HTML to a weak model.
- Do not invent sections, fields, buttons, or helper blocks.
- Do not change field names beyond what the HTML or PRD explicitly gives.
- Do not rebuild the entire page as Card, Grid, or Tabs unless the user explicitly requests component-first refactoring.
- Do not treat default Ant Design or Element props as visual facts.
- Do not accidentally split number, unit, percent sign, currency, or short suffix that appears on one source line into two lines.
- Do not turn `cursor:pointer` into only a hand cursor style without adding real interaction.
- Do not omit multiple charts or trend lines in the same small region.
- Do not hard-code `width` and `height` at every level of a large page or module.
- When the parent is already flex and its children are clearly equal, do not keep hard-coded widths on every child.
- For clearly vertical regions, do not write the default horizontal flex direction. When flex is needed, set `flex-direction: column` explicitly.
- Preserve visual fidelity for non-component regions.
- For a region owned by a component, suppress its raw layer content.

## Component priority

Follow the source order in `frontend-policy.md` under **Component sources**. Additional constraint: enter level 4, installed UI libraries, only when component type, key props, `mode`, `layout`, and supplemental styles can all be inferred from the HTML.

Layout constraints, also in the code root skill under high-fidelity HTML global constraints:

- When the parent defines dimensions, children should inherit, stretch, or use proportional layout instead of repeating a complete fixed width and height set.
- Prefer flex, grid, percentages, and `minmax` for large containers. Keep fixed dimensions for stable local visual boxes.
- Preserve `display`, `flex-direction`, `justify-content`, `align-items`, `gap`, and `overflow` already present in source HTML.
- Abstract equal layouts into `flex: 1` or equal grid tracks instead of preserving repeated fixed widths.
- Preserve block flow or `flex-direction: column` for clearly stacked structures.

## Standard control mapping

- Label plus bordered box plus placeholder → `Input` or `TextArea`
- Option text or dropdown arrow → `Select`
- Radio or checkbox marker → `Radio.Group` or `Checkbox.Group`
- Repeated chip or tab row → `Tabs` or local tabs
- Repeated rule or table row → structured list or `Table`
- Dialog-like overlay → `Modal` or `Drawer`
- Action box → `Button`

## Region strategy

- Separate shell, tabs/chips, form, rule list, and footer into independent regions.
- For each region, pass only the relevant manifest rows and the smallest source fragment.
- If a region is owned by a component, suppress its raw text and fake controls.

## Upgrade to the full reference only when needed

Read `pure-div-converter.md` in these cases:

- Coordinate mapping checkpoints are required.
- More detailed tab-boundary rules are required.
- Required-marker conversion boundaries need handling.
- Background ownership boundaries need handling.
- Strict failure cases need handling.

## Mixed-fidelity exception handling

Use this section only when converting a large absolutely positioned HTML page and there is overlap, text overflow, duplicate source text, or conflict between components and the raw layer.

Core rules:

1. When a region is owned by a component, suppress its raw layer, including text nodes, placeholders, fake controls, and count boxes.
2. Keep decorative background blocks and large panels only when the component genuinely needs them behind it.
3. For partial replacement, suppress only the owned slots and keep surrounding visual boxes.
4. If raw-layer text overflows the target boundary after component replacement, treat it as an error and suppress or remap it.

Common regions:

- Chip or tab row: a horizontal repeated label row with one active item. Use `Tabs` or the project's local tab component, then suppress the raw chip text and its small boxes.
- Card-style, segmented, or bordered-card tab rows should also use `Tabs` when their essence is switching content panels.
- Summary or information cards: repeated panels containing a title plus content or a title plus input pair. Use a small card or list structure, then suppress the original paragraphs and placeholders after rendering.
- Rule list or scoring panel: index plus title plus score plus body plus an “add rule” action. Treat it as a structured list component and suppress the original rule text and small score boxes.

For weak models, use this sequence: decide region ownership, fidelity-only or component-owned, convert only that region, suppress the raw layer for that region, and verify that no raw text remains outside its boundary.
