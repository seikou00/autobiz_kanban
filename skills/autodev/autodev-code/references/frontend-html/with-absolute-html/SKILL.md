---
name: code-frontend-with-absolute-html
description: The internal high-fidelity absolute-positioned HTML route for /autodev-code. Defines when absolute-positioned, fragmented-div, or Figma-export HTML applies, the main write_todos flow, and failure fallback.
---

# High-fidelity absolute-positioned HTML route

This is the absolute-positioned, high-fidelity HTML route inside `/autodev-code`.

- Route entry point: `SKILL.md`
- Route references: `references/`
- Route scripts: `scripts/`

Read frontend-specific rules in `../references/frontend-policy.md` first. Task scheduling and write identity follow the code root skill. Command examples support two working directories:

- From the `autodev-code` skill root, use `references/frontend-html/with-absolute-html/scripts/...`.
- From `references/frontend-html/with-absolute-html/`, use `scripts/...`.

## 1. When to use this route

Use this route when any condition applies:

| Input | Handling |
|---|---|
| The uploaded HTML page body, key sections, or several visual blocks are mainly driven by absolute positioning or fragmented divs | Use this route |
| HTML pasted directly by the user clearly comes from a design export or coordinate layout | Use this route |
| The supplied design artifact can be exported or obtained as actual HTML and its structure clearly resembles an export | Use this route |

Absolute-positioning signals are mandatory. If any signal covers the page body, a key section, or multiple visual blocks, **do not** switch to the standard HTML route:

- The user explicitly says `高保真`, design export, Figma/MasterGo export, or absolute positioning.
- Many global or local `position:absolute` rules exist.
- Utility classes contain many `left-[...]`, `top-[...]`, `w-[...]`, or `h-[...]` rules.
- There are many `clip-path`, `data:image/svg+xml`, gradients, shadows, or pixel-level dimensions.
- The page body, key section, or multiple visual blocks are visual assembly containers rather than semantic forms, tables, or normal DOM flow.

Even if the analysis script labels the input ordinary `html`, do not use `../with-standard-html/SKILL.md`. Continue here and treat the analysis as low-confidence assistance.

When absolute positioning is local, sparse, and decorative, while the page body uses standard DOM/flex/grid, do not use this route. Use `../with-standard-html/SKILL.md`.

Do not use this route in these cases:

| Input | Handling |
|---|---|
| Only screenshots or images, with no HTML | Return to `/autodev-code`; if HTML restoration is required, stop and request HTML |
| Only a Figma or design link, with no actual HTML | Return to `/autodev-code`; if HTML restoration is required, stop and request HTML |
| An HTML URL whose actual content cannot be obtained | Stop and request the HTML file or content |

## 2. What this route owns

This file owns the general rules, the main `write_todos` flow, handoff boundaries, and failure fallback. Detailed implementation rules remain in `frontend-policy.md`; task scheduling remains in the code root skill; HTML parsing remains in `references/html-parser.md`.

Follow the execution order in section 3. Do not hand off to `references/html-parser.md` before section 3 is complete.

## 3. Route principles

### 3.1 HTML is the visual contract

When the user supplies high-fidelity absolute-positioned HTML:

- Use that visual restoration as the presentation source of truth.
- Do not require fonts, sizes, colors, backgrounds, borders, border colors, or `border-radius` to match tokens.
- Use the design system or tokens only for interaction states and default component details missing from the HTML.

### 3.2 Restore the whole page before componentizing

Use two stages:

| Stage | Goal |
|---|---|
| Stage 1 | Restore the complete page visual and structure first |
| Stage 2 | Replace only component slots proven safe |

### 3.3 Do not change high-fidelity visuals for engineering neatness

Do not change an explicit high-fidelity result merely to resemble a design system, default Ant Design styling, a tidier layout, or another existing page.

### 3.4 Unify multiple HTML fragments before splitting

For multiple fragments of one page, first decide whether they are sections of the same business page. If so, create one page-level implementation plan, then split by visual section and reuse value. Keep the page shell and data orchestration in the main page by default. Split clear filter, statistics, chart, table, dialog, and similar sections into local components in the same directory.

### 3.5 Script task block and status

Script execution is an independent, default-required block in `write_todos`. Do not decide to skip it. The script consolidates content inventory, page-region and archetype detection, field/table/chart/icon/interaction detection, project-component scanning, UI-library detection, and replacement-slot candidates.

The script is required for a consistent entry point and cannot overrule the source HTML. The original HTML wins whenever the script conflicts with it. Downgrade the script to auxiliary information when it identifies very few regions, misses obvious charts/pagination/timelines/uploads/tabs, merges text abnormally, misnames regions, conflicts with direct HTML reading, or interrupts a stable direct interpretation. For tables, charts, strong left/right comparisons, timelines, uploads, pagination, or complex module boundaries, treat it as inventory only and do not let `replacementSlots` drive broad componentization.

## 4. Default reading order

Use this `write_todos` skeleton after entering the route. Do not read `references/html-parser.md` until the handoff step. Steps 1–2 are read-only preparation. Only after the current TASK starts successfully may you analyze, generate artifacts, copy assets, or write code. A script error is downgraded under section 7. A failed TASK start is not a script downgrade and returns to the main flow.

### Step 1: Read the HTML source

- [ ] Read the HTML source.

### Step 2: Read project documentation

- [ ] Write the page-module inventory with `write_todos`.
  - [ ] Read project `AGENTS.md`.
  - [ ] Read `architecture/`.
  - [ ] Read component documentation, preferring `architecture/components/`.
  - [ ] Read similar pages and modules.
  - [ ] Read real source evidence such as imports, actual usage, routes, menus, API helpers, and style files.
  - [ ] Cross-check that evidence against the original HTML and script output before implementation.
  - [ ] This fixed prerequisite is not skipped because the source is high-fidelity HTML. If the project truly has no corresponding material, mark the item `no usable evidence` and continue.
  - [ ] The page-module inventory only scopes implementation and does not replace the script inventory.

### Step 3: Start the current TASK

- [ ] After read-only preparation, follow the code root's single-task protocol and run `task_runner.py start` with the current TASK, Batch, and workspace bindings.
- [ ] Confirm success and save the real `runId`. Repair or resume must first create an active run through `start-task-repair` or `resume`; do not start again.
- [ ] Before `start`, confirm only script parameters and readable inputs. Do not run `prepare_html_analysis.py`, create `.frontend/html-analysis` or `.frontend/html-input`, or copy/overwrite project assets.
- [ ] If start fails, stop this route, preserve the original error, and return to the main flow. Do not run the script or write code through a script downgrade.

### Step 4: Run the script

- [ ] Write the script inventory with `write_todos`.
  - [ ] Keep it separate from the page-module inventory.
  - [ ] Confirm complete `--project-root`, `--task-stem`, and `--html-file` parameters.
  - [ ] Confirm the TASK started successfully and `--project-root` is the actual code workspace bound to that run.
  - [ ] Confirm the HTML source is readable and merge multiple fragments by page module.
  - [ ] Run `prepare_html_analysis.py`.
  - [ ] Cover at least parameter confirmation, script execution, artifact checks, and failure downgrade. A one-line `run script` item is insufficient.
  - [ ] Use one complete command template:
    - From `autodev-code`:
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
    - [ ] Choose `<task-stem>` in the caller, for example `task-1` or `task-<page-name>`. Use the same value everywhere. It names artifacts only.
    - [ ] Repeat `--html-file` or use comma-separated input for multiple fragments.
    - [ ] The script creates a merged analysis input for aggregation, but the original HTML remains the visual source of truth.
    - [ ] When the script conflicts with HTML, follow the original HTML.

### Step 5: Read script artifacts

- [ ] Read the context.
  - [ ] Check `.frontend/html-analysis/<task-stem>.md`, `.json`, and `-checklist.md`.
  - [ ] Preserve the failure reason and switch to the fallback path when the script fails.
  - [ ] When artifacts are complete, read the checklist, then the full `<task-stem>.md` handoff, then return to the original HTML for the primary decision.
  - [ ] On fallback, use the original HTML as the primary source.
  - [ ] When `componentizationMode=conservative` or `analysisConfidence.level != high`, lock the HTML macro layout, module boundaries, and ownership of tables/charts/timelines/uploads first. Use script output only for gap checks and whole-section preservation. Do not let `replacementSlots` lead broad componentization.

### Step 6: Process assets

Run this after the current TASK starts successfully. Scanning may be preparation, but mapping and copying belong to the active TASK run.

When the high-fidelity HTML archive includes `assets/`, follow the complete process in `../references/assets-processing-guide.md`:

1. Check and scan the assets directory.
2. Apply the four-level priority decision to each asset referenced by HTML.
3. Create the asset-use mapping.
4. Copy required assets into the project.
5. Output the asset-processing summary.

Only process resources actually referenced by HTML.

### Step 7: Hand off to the parser

- [ ] Hand off to `references/html-parser.md`.
  - [ ] `hasManifest=true` means script artifacts are available but auxiliary.
  - [ ] `hasManifest=false` means the script failed and the original HTML is the sole primary source.

### Step 8: Generate code

- [ ] Complete mainline code generation, page splitting/extraction, and minimum checks.
- [ ] First output the delivery summary. On fallback, explicitly say `Stage 1 script skipped` and give the reason. Include the unified frontend review input: target source path, original HTML path, usable `.frontend/html-analysis/*.json` path or `none`, PLAN path, `uiLibraryTarget`, `antdMode`, and `auditRequired`.
- [ ] Return to `/autodev-code`, follow `frontend-route.md` for the controlled unified review, and let the code root skill close the stage. Do not start an independent review selection.

## 5. Handoff rules

After the section 4 `write_todos` and context checks, hand off directly to `references/html-parser.md` with `hasManifest=true` or `hasManifest=false`. The default entry is `§3 Classify HTML`. With `hasManifest=false`, the parser uses original HTML as its only visual source and does not request the script again.

## 6. Incremental changes

For an existing target page, read the current page, compare it with the high-fidelity HTML, change only the differences, and preserve unrelated logic, imports, and state management.

## 7. Failure fallback

A script error never blocks the main flow. If the URL cannot provide real HTML, stop and request HTML or return to `/autodev-code` to decide whether specs/design/PLAN can support direct implementation. Downgrade to the fallback path for a missing/disabled/incompatible Python runtime, failed dependency installation, script syntax/import/truncation errors, missing required arguments, incorrect or missing paths, I/O errors, child-process crash, timeout, incomplete artifact, or any other exception.

1. Do not retry the script or wait in place for the user.
2. After a successful TASK start, process missing artifacts at section 4 step 5, continue to section 7 with `hasManifest=false`, and hand off to the parser.
3. Let the parser restore and componentize the whole page from original HTML.
4. In the delivery summary, list `Stage 1 script skipped` and the real reason, such as a missing argparse argument, syntax error and line, or `FileNotFoundError`.

The only exception is an invented skip reason. The script must be attempted once and the real exception captured.

## 8. Boundaries with other files

| File | Responsibility |
|---|---|
| `../../../SKILL.md` | `/autodev-code` entry point, task identity, and execution checklist |
| `SKILL.md` | Absolute high-fidelity route entry, reading order, and handoff rules |
| `references/html-parser.md` | Classification, full-page restoration, component replacement, and code writing |
| `/autodev-code` main flow | Project verification, unified frontend review, and `code_done` after HTML context |
