# Code review navigation

The standard Code and compact Lite Code flows share this guide. Reuse the platform-injected workspace and Feature. Review content belongs only in the current Feature's `review-guide/`. Set `AUTOBIZ_REVIEW_GUIDE=0` to skip. If generation fails, report the reason and continue the original flow. Review does not change delivery, compilation, verification, or human approval.

## One concise submission of key changes

- Standard Code refreshes facts automatically after TASK registration. For files that will continue changing in one Batch, combine the explanation after the final change stabilizes. It may be submitted with the Batch's existing Review. Do not defer across conversations or Batches. Long work may provide a draft at the first readable branch.
- Lite refreshes a readable draft before the first verification. Combine one operation across components and show verification-only components from their records. `verify` and `summarize` refresh automatically. Do not refresh again. Update a delivered-feature repair only after formal publication.
- Reuse evidence already read by implementation and Review. For no-net-change, copy-only prose, repeated SQL dialect adaptation, simple enum, or formatting changes, use the automatic checklist and skip per-file explanation. Describe destructive migrations, persisted values, permissions, or API-contract changes separately. Do not invoke another model, scan the whole repository, or run tests merely to write the review page.

When an explanation is needed, obtain the current revision and location once. Known targets may repeat `--target R01:src/Visit.java` or `--target relative/path`. Without a target, the command returns compact locations for all files.

```bash
python -X utf8 "${pluginPath}/hooks/review_guide.py" refresh --compact
```

Add `--anchors` when candidate scope is needed. Compact output keeps the existing location fields.

Use only files owned by the current conversation. Legacy `side` and `line` remain valid. Scope descriptions may add `behaviorType`, `context`, `anchor`, and `relatedAnchors`. `anchor` uses `side`, `startLine`, and `endLine` and may add `symbol`, `role`, and `match`. The primary range must include a changed line and `match` must be inside it. Choose one primary range that proves the behavior, exception, or side effect. Use a method signature only when the issue is about entry or signature. Submit one complete explanation for the listed files as UTF-8 JSON through standard input.

```bash
python -X utf8 "${pluginPath}/hooks/review_guide.py" refresh --notes --compact
```

Replace every revision, path, line, and business fact in this example with real data.

```json
{"revision":"<revision>","notes":[{"repo":"R01","path":"src/OrderService.java","version":"<version>","behaviorType":"added","context":"The original interface had no idempotency handling","after":"Reuse the existing order by request ID","question":"Can concurrent requests bypass deduplication?","side":"new","line":42,"anchor":{"side":"new","startLine":42,"endLine":51,"symbol":"findOrCreate","role":"branch","match":"requestId"}}]}
```

## Decisions and evidence

- `level=0` is a decision needing priority confirmation, such as release conditions, loss risk, or compatibility trade-offs. Most Features have 0–3 independent decisions. Preserve real high risk.
- `behaviorType=added` writes only `after`. `before` in a new file is background. `changed` writes both. `removed` writes only `before`. Without a type, new files are added, deleted files are removed, and modifications or renames are changed.
- `level=1` is key implementation, such as entry, error response, and state change. Use it by default. `level=2` is necessary supporting detail. Add optional `trigger`, `impact`, and `relation` only for new information. Fill `ref` only for verified acceptance text, task title, or citation. Omit it when unverified.
- Name `scene` after the user action and reuse returned scenes. Reuse identical node names across components and TASKs. For branches, use the same `from` with separate `branch` and `to`. Record only supported edges. For unknown relationships, omit `from` and `to` and use `flow` and `order` to express reading order.
- Use `flow` for branches, `sequence` for interactions, `state` for transitions, and `class` only for real type names. Do not use action labels such as “validation information” or “accept submission” as class names. For ER, verify entities and cardinality. Allowed cardinalities include `||--||`, `||--o{`, `||--|{`, `||--o|`, and `}o--o{`.
- After submission, trust only the success receipt. Local scripts handle disconnected diagrams, excessive priorities, and duplicate explanations. Do not loop for style, diagram, or priority diagnostics. Do not reuse stale locations after a revision expires. Do not treat a rule hit as a defect, a static clue as a runtime trace, or a planned test or compile success as business acceptance.

When first readable, delivered, or repaired, tell the user to open `Code implementation` for the full flow or `Multi-repository implementation and self-verification` for the compact flow in the Feature board, then click `Code review report` in the `Artifacts` list. Give at most three highlights and keep local `review-guide/index.html` and `review-guide/INDEX.md` as fallbacks. `review_guide.py rebuild --compact` can restore the page with optional `--workspace` and `--feature`. Do not edit the index directly. Reports may contain source code and must follow source permissions. Never upload them to an external service.
