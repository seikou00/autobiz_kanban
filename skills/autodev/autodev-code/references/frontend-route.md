# Current frontend TASK Route and unified review

Run this only when `taskContract.uiRequired=true`. Specs define behavior and readable HTML defines visuals. With no high-fidelity source, a partial source, or an unreadable source, use `spec-driven-ui`, record the gap, continue writing, and do not claim source comparison.

1. Run `resolve_frontend_html_route.py --workspace <artifact> --feature <feature> --task-id <TASK> --start-route-run --json`. Read `frontendPolicyPath` first. Read the selected Route SKILL to EOF, register `route-skill-read-complete`, create the Route checklist with `write_todos`, register it with `--mark route-todos-created --json`, then read source HTML and required project material. `spec-driven-ui` does not read an HTML parser. `route=none` forbids frontend writes.
2. After read-only preparation, run TASK `start` or `start-task-repair`, confirm success, and save the actual TASK run ID. The checklist and parser read are not startup prerequisites.
3. Only after start succeeds may you run `prepare_html_analysis.py`, write `.frontend/html-analysis`/`.frontend/html-input`, copy/overwrite assets, or modify source. Read the selected parser only at the handoff and register `parser-read`. Preserve a start failure and never write through fallback.
4. Register `route-todos-completed` for an HTML route and run unified review. `frontend_verification.py` records the review state. Continue `finish-implementation` on `passed` or `has-suggestions`, retaining Runtime's `FRONTEND_ROUTE.json`. A repair rechecks current source and reuses a report only when bound source/input are unchanged.

All `--mark` calls use the same `--workspace`, `--feature`, and `--task-id`. Each TASK owns its Route record.

## Unified review

```bash
python -X utf8 <pluginPath>/hooks/frontend_verification.py --workspace <artifact> --feature <feature> --task-id <TASK> --run-id <real TASK runId> --code-workspace <business workspace> --workspace-ref <real ref> --target <current page/source relative directory>
```

Repeat `target` as needed and include the page plus related components. Paths are relative to the workspace. The tool binds source/input/checker and reuses unchanged static review and screenshots. Read `html-post-review.md` for professional review when needed. Do not treat a static script as final visual judgment.

Without `target`, inspect frontend files changed by the TASK. For standard HTML with missing resource mappings, record unverified. Check registered resources against mapping and content.

Use one review per TASK/run. At first `finish-implementation`, verify current source and register Evidence. Later finish calls reuse the registered result.

- `failed`: read targeted `static.reports` must-fix findings, repair, and rerun at most twice. Report execution failure honestly.
- `passed` / `has-suggestions`: finish is allowed and suggestions remain visible. Without image, browser, or visual comparison capability, continue with `fidelityStatus=unverified` and advisories.

Optionally pass one configured `--check-script typecheck` or `build/check:types` when necessary. Do not default to build+lint+test.

Use platform `browser_*` tools such as `browser_navigate`, `browser_snapshot`, and `browser_evaluate` on the current business page. Use a supported local file or preview address for the source. Without an accessible page service, record the gap and continue. Browser availability does not prove the business page is running.

Only when image input and a usable screenshot tool exist may you capture current and source pages. Register real PNG paths with `--actual-screenshot <png> --reference-screenshot <png>`. After inspecting, write a temporary visual report `{"bindingDigest":"<report binding digest>","decision":"passed|failed","findings":[]}` and rerun with `--visual-report <json>`. Any must-fix finding fails. Do not replace visual judgment with file existence. If screenshots are unavailable, keep the visual-unverified advisory.

Pages with no high-fidelity source use `fidelityStatus=not-applicable`. Pages with a readable source and image-capable model/browser use current/source screenshots. A screenshot startup failure keeps its concrete reason. Visual, static, and asset defects remain blockers.

If related source changes during implementation or production repair, complete review for the current version before finish.
