# HTML asset processing

Original assets are visual evidence. Preserve unknown SVGs, images, avatars, and logos by default. There is no asset-retention cap. A filename is only a clue and never decides replacement. Follow `frontend-policy.md` for icon and chart choices.

Read-only inventory may run before TASK start. Write mappings and copy assets only after the current TASK starts successfully, with `project-root` bound to the business workspace.

The absolute route's `prepare_html_analysis.py` runs `process_assets.py` automatically. The standard route runs the same script once when needed. No local assets means no extra run:

```bash
python -X utf8 <frontend-html>/with-absolute-html/scripts/process_assets.py --project-root <CODE_WORKSPACE> --task-stem <task> --html-file <HTML> --output-dir <CODE_WORKSPACE>/.frontend/html-analysis
```

Repeat `--html-file` for fragments. `prepare_html_analysis.py` accepts `--public-root` and passes it to asset processing. Reuse the same `publicRoot` for managed reference screenshots. The script understands HTML/srcset, CSS `url`/`import`, and SVG `href`. Resolve each reference at its source-document location and use a digest in the copy target to avoid collisions. Root-relative URLs such as `/assets/...` require a real `--public-root`; never guess the operating-system root. Preserve URL fragments and queries in `urlSuffix`.

Read `<task>-assets-mapping.json`:

- `schemaVersion=2` and `assetsReady=true` mean copying is complete.
- `copyToProject` uses the validated `targetPath`; generate references through the project's real alias/import/public rules.
- Keep unchanged remote/data URLs. Explain inaccessible remote assets and never replace them without evidence.
- Keep unrecognized resources unchanged. `candidateReplacement` is only a suggestion. A replacement requires a real project component and visual-similarity evidence with a reason.
- Fix real path/copy errors for `copyStatus=failed`; do not hide them with placeholders. A failed analysis may return to the original HTML but cannot bypass known asset loss.
- Copying CSS/scripts does not prove engineering integration. Check their internal URLs/dependencies and import them through project conventions. Do not execute an original script directly as business code.

Reuse the mapping for the current input and do not rerun analysis. Rebuild when mapping is older than input or is v1. Change only the current task page and avoid rewriting existing resources in bulk.
