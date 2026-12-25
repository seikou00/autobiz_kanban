---
name: code-frontend-with-standard-html
description: Internal /autodev-code route for standard DOM and semantically clear HTML. Applies to standard DOM, style tags, clear class names, and obvious form/button/label/flex structures, including HTML that keeps standard structure while requiring high-fidelity visuals.
---

# Standard HTML route

This is the standard HTML implementation route inside `/autodev-code`.

- Route entry point: `SKILL.md`
- Route references: `references/`
- Route scripts: `scripts/`

Read frontend-specific rules in `../references/frontend-policy.md` first. Task scheduling and write identity follow the code root skill.

## 1. When to use

Use this route when the input has an obvious standard DOM, a `<style>` or clear class rules, visible `form` / `input` / `button` / `label` / `textarea` / `select` / `flex` structure, no fragmented absolute-positioned assembly, and a target React or Vue implementation that can reuse real project components while preserving required visual fidelity.

If the HTML is mainly driven by coordinates, absolute positioning, fragmented div containers, or Figma/MasterGo export structure, return to `../with-absolute-html/SKILL.md`.

Hard gate: if any absolute-position/export signal below appears, do not use this route even when the DOM looks orderly:

- The user labels it `绝对定位 HTML`, a Figma/MasterGo export-div draft, or a pure coordinate restoration.
- Global absolute rules exist, such as `body { * { position: absolute; } }`.
- Utility classes contain many `left-[...]`, `top-[...]`, `clip-path`, or data SVG rules.
- One page contains multiple trapezoids, mini trend charts, pixel-level card matrices, or complex shell layouts.

Return to `../with-absolute-html/SKILL.md` for any such signal.

High fidelity alone is not an exclusion. This route still applies when high-fidelity HTML uses standard DOM, forms, tables, or normal flex/grid. The split is driven by whether the main structure is fragmented and absolute-positioned.

## 2. Default reading order and main `write_todos` flow

Treat this checklist as the route skeleton and do not hand off to `references/standard-html-parser.md` until it is complete. The checklist is a visible route requirement, not a business API or a new script requirement.

This route adds no standard-HTML analysis script, does not reuse the absolute analysis script, and does not require `.frontend/html-analysis` artifacts. Original HTML remains the visual, content, and semantic source of truth.

- [ ] Write the route-classification checklist with `write_todos`.
  - [ ] Read the original HTML source.
  - [ ] Confirm evidence for standard DOM, semantic structure, forms/tables/flex/grid, and class rules.
  - [ ] Check the absolute-position/Figma/MasterGo/export signals defined by `../with-absolute-html/SKILL.md`.
  - [ ] On a strong signal, stop and return to that route.
  - [ ] Without a strong signal, record `routeType=standard-html` and `absoluteSignalsCleared=true`.
- [ ] Write the page-module checklist.
  - [ ] From the HTML source and target project directories, search upward and read `AGENT.md` / `AGENTS.md`, with the nearest rule taking precedence.
  - [ ] Read `architecture/`, component and API documentation, and similar pages.
  - [ ] Scan source evidence such as imports, exports, real usage, routes, menus, API helpers, style files, package manager, and installed dependencies.
  - [ ] List entry points, regions, local components, reusable logic, style files, and assets by page module.
  - [ ] For an existing target, read the target files first and bound the edit to the difference from original HTML. For a new page, record the complete module inventory.
  - [ ] Cross-check all evidence against original HTML and record `moduleTodosReady=true`.
- [ ] Write the conversion checklist.
  - [ ] Confirm React or Vue from module dependencies, configuration, and neighboring pages. For each region, define the mapping to project components, the existing component library, or native framework templates/styles.
  - [ ] Cover forms, tables, filters, navigation, feedback, dialogs, upload, pagination, charts, icons, defaults, disabled/selected/empty/error/loading states, hover/focus, responsive behavior, and identifiable interactions.
  - [ ] Set `uiLibraryTarget=project|antd|antd-mobile|native`: project component systems use `project`, desktop Ant Design uses `antd`, mobile Ant Design uses `antd-mobile`, and branded/editorial/marketing/irregular custom layouts use `native`.
  - [ ] Prefer project components for admin and mobile. In React, evaluate Ant Design or Ant Design Mobile from evidence. In Vue, use the existing Vue library as `project`; native Vue templates use `native` with `antdMode=notApplicable` and `auditRequired=false`.
  - [ ] Follow “semantic first, component replacement with evidence”. Do not force a project component without source, export, or real-use evidence.
  - [ ] Set `antdMode=required|candidate|selected|notApplicable`: explicit desktop Ant Design is `required`; possible but undecided is `candidate`; actual use after the mapping decision is `selected`; no desktop Ant Design is `notApplicable`.
  - [ ] When `antdMode=required` or `candidate`, read `references/ant-design-conversion.md` and build the mapping matrix. `candidate` requires evaluation and does not mean final use.
  - [ ] Record `conversionTodosReady=true`.
- [ ] Write the Ant Design audit checklist.
  - [ ] Enable desktop Ant Design audit only when `uiLibraryTarget=antd` and `antdMode=required|selected`, and record `auditRequired=true`.
  - [ ] When `antdMode=candidate` is not selected, update it to `notApplicable` and record `auditRequired=false`.
  - [ ] Do not apply the desktop matrix or `audit_antd_coverage.py` to `antd-mobile`. Define separate mobile rules if needed.
  - [ ] When `uiLibraryTarget=project` wraps Ant Design internally, prefer project components and do not use raw desktop Ant Design. Audit only direct desktop Ant Design selection in final source.
  - [ ] When `uiLibraryTarget=antd` and `antdMode=required|candidate`, build the matrix before coding for all product controls, data surfaces, navigation modes, feedback elements, overlays, and form-control candidates.
  - [ ] When `auditRequired=true`, run `scripts/audit_antd_coverage.py` after implementation.
  - [ ] The audit scans JSX/TSX heuristically rather than performing a complete AST audit. Exit code `1` means candidates need handling, not script failure.
  - [ ] Convert every audit candidate or keep the native implementation with an `antd-audit-ignore` comment explaining why.
- [ ] Hand off to `references/standard-html-parser.md`.
  - [ ] Include `routeType=standard-html`, `absoluteSignalsCleared=true`, `moduleTodosReady=true`, `conversionTodosReady=true`, `uiLibraryTarget=<project|antd|antd-mobile|native>`, `antdMode=<required|candidate|selected|notApplicable>`, and `auditRequired=<true|false>`.
  - [ ] Generate project code with `standard-html-parser` using the confirmed framework.
- [ ] Return to `/autodev-code` after the mainline completes.
  - [ ] First output a delivery summary containing target source, original HTML, analysis JSON or `none`, PLAN, `uiLibraryTarget`, `antdMode`, and `auditRequired`.
  - [ ] Return control to `/autodev-code` for project verification, unified frontend review, and `code_done`.
  - [ ] Do not start an independent review selection or refer to a removed internal review route.

## 3. Handoff state

After the section 2 checklist, hand off directly to `references/standard-html-parser.md` with:

```text
routeType=standard-html
absoluteSignalsCleared=true
moduleTodosReady=true
conversionTodosReady=true
uiLibraryTarget=<project|antd|antd-mobile|native>
antdMode=<required|candidate|selected|notApplicable>
auditRequired=<true|false>
```

If any ready state is false, complete its checklist first. Stop this route and return to `../with-absolute-html/SKILL.md` only when a strong absolute-position or design-export signal is present.

## 4. Boundaries

- This route handles standard DOM and semantically clear HTML only.
- It does not alter the absolute-positioned route and returns there on a strong signal.
- It does not depend on the absolute analysis script or add a standard HTML analysis script.
- It does not require `.frontend/html-analysis/*.json` artifacts.
- `scripts/audit_antd_coverage.py` audits source coverage after desktop Ant Design conversion. It is not an HTML-parser prerequisite and does not apply to Ant Design Mobile.
