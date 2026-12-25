# Artifact synchronization runtime notes

- This skill generates the API document from actual code. See [API document generation rules and template](feature-api-detail.md) for details.
- The upload target is `{PROJECT_CODE}/DEV/Features/{feature}/{employee_id}/`. Normal artifacts and `ARTIFACT_CATALOG.json` use the same target directory. The catalog contains only successful uploads for this Feature and does not mix records for another employee ID.
- `sync-status.json` stores publication records separately for each complete upload target. Events bind `employee_id` and `upload_base`. Reuse and retry events for the current target only. If an event ID from another target is explicitly supplied, report an error and do not rewrite it to the current target.
- Report upload results from the exit code and event state in `sync-status.json`. `uploaded` in a directory may be a historical success. A locally generated directory does not prove upload. Use script output for missing and size-limit reasons.
- Do not delete or hand-edit `sync-status.json` or `ARTIFACT_CATALOG.json`. Never hide a synchronization failure by fabricating hashes or changing a checkpoint.
