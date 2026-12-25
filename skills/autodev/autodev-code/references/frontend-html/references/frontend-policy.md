# Frontend implementation rules

A frontend TASK reads this once per execution context. Specs define behavior, readable original HTML/resources define visuals, project material and real source define engineering integration, and Runtime defines identity/write timing. Analysis summaries and asset candidates never override the original.

## Component-source priority

Read project `AGENTS.md` rules first, then `architecture/components`, local components, installed libraries with real usage, and similar pages. Do not force a component without export/use evidence. If default appearance differs from source, add props/styles. Restore the full page first and componentize safe local slots afterward. Apply mature `Table`, `Tabs`, `Pagination`, and `Modal` structures after layout stabilizes.

## Project-document priority

`AGENTS.md` → project documentation → real source → these references. Reuse the existing framework, styles, asset directories, aliases, and routes. Do not introduce React, Ant Design, or Tailwind merely because an example uses it. Inspect only evidence for this task.

## Stack fallback

Use the user-specified framework first. Otherwise confirm it from `package.json`, docs, and source. For a new page/project with no evidence, React is a candidate. Prefer installed desktop Ant Design or mobile Ant Design Mobile. If a dependency is unavailable, use native controls in the current framework or record a capability gap. Do not install a library automatically.

## Icons

Use project icon rules, local icon/SVG/iconfont, then an installed library with real use. Preserve real images, avatars, logos, and unknown SVGs by default. Replace only with visual-similarity evidence and an available dependency. Do not infer from filenames. Give icon-only buttons accessible names. A source vector that is placeholder geometry rather than a real asset should be inferred from nearby semantics, not copied as a placeholder.

## Charts

Use project rules/chart wrappers, local charts, then installed libraries with real use. Sparkline, trend, and funnel count as charts. Preserve series count, legend, colors, and relative position. Real data/interaction requirements cannot be faked with CSS, lines, static SVG, or statistic cards. Temporary source charts may remain during structural restoration, but final delivery must state the real chart status.

Do not install dependencies during implementation. Use existing capability, record a precise gap, and let the authorized dependency flow solve it. An incomplete chart integration is not a non-blocking completion.

## Visuals and layout

When HTML exists, preserve font, size, copy, spacing, color, border, radius, shadow, direction, and hierarchy. Tokens fill only states missing from the source. Keep number+unit, amount+currency, and value+`%` on one line. Let children stretch/inherit when a parent determines size and avoid repeated fixed dimensions. Stabilize the page before component replacement, then check visual details and key-section completeness.

Without readable high-fidelity HTML, implement from Specs, project components, and similar pages and record the input gap. Missing artwork does not block code writing and must not be reported as one-to-one restoration.

## Verification and speed

Write analysis JSON, asset mappings, original copies, temporary reports, and screenshots under the project's `.frontend/` or the plugin artifact directory, never scattered in source or the project root. `.frontend/` is runtime and is not sealed/synchronized as business change. Page source, used images, fonts, and configuration belong in formal project directories.

`frontend-route.md` selects `frontend_verification.py`. Reuse a report for identical source/input/checker and do not repeat analysis or default to full build/lint/test. Choose one configured typecheck/build as needed. Use platform `browser_*` tools for page checks. A text-only model may inspect DOM/text. When image input and a platform screenshot tool are actually available, use the current Batch screenshot and source evidence. Do not search for external Playwright, global browser caches, or install browser dependencies.

When multimodal, browser, or visual comparison capability is missing, retain a non-blocking visual-unverified advisory. Static/asset checks may continue to `finish-implementation`, and the final report shows the visual gap. Discovered visual defects still require repair, with at most two focused rounds in the same run. See `frontend-route.md` for commands/cache/recovery.
