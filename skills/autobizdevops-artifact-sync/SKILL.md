---
name: autobizdevops-artifact-sync
description: Generate or update FEATURE_API_DETAIL.md from actual code, then synchronize artifacts, upload changes, and retry failed uploads.
---

# /autobizdevops-artifact-sync - Artifact synchronization

## Establish the synchronization context

For every use of this skill, read the current user's employee ID from the system prompt. Treat the ID as a string and preserve leading zeroes. Never infer it from the local username or assume that `${employeeId}` has already been supplied. If the ID is missing or not unique, stop and report why.

After obtaining the ID, use the [shared question protocol](../references/ask-user-question.md) to call `request_user_input` once. Show the employee ID, Feature, and complete target directory `{PROJECT_CODE}/DEV/Features/{feature}/{employee_id}/` in one question, with `确认并继续` and `取消同步` options. Do not inspect, generate, update, synchronize, prepare a manifest, or retry until the user explicitly confirms. If the user corrects the employee ID and asks to continue, use the corrected value and state the updated directory. If the reply is still ambiguous, clarify only the unresolved information. Stop on cancellation or lack of confirmation. If the tool is unavailable, explain that the required confirmation cannot be obtained and stop. Never bypass this step.

In the commands below `${employee_id}` is the value confirmed by the user and filled in by the model. It is not an existing host environment variable. `--employee-id` is required.

```bash
python -X utf8 "${pluginPath}/skills/autobizdevops-artifact-sync/scripts/sync_artifacts.py" \
  --feature "${feature}" --employee-id "${employee_id}" --check
```

After confirmation, run the read-only check and use its Feature, checkpoint, and artifact directory. Verify that its `employee_id` and `upload_base` match the user's confirmation. Stop and report on a failed check or mismatch. Do not generate the API document or advance the synchronization stage.

Upload all artifacts and `ARTIFACT_CATALOG.json` below `{PROJECT_CODE}/DEV/Features/{feature}/{employee_id}/`, preserving each artifact's relative path. Do not append the employee ID to the Feature name or local artifact directory.

Admission checkpoints, nodes, artifact paths, and summaries are maintained in [synchronization configuration](config/artifact-sync.json). Edit that configuration when the synchronization scope must change.

## Generate the API delivery document

Once admission passes, a normal synchronization first checks and generates or updates `FEATURE_API_DETAIL.md` in the `feature_dir` returned by `--check`, then uploads it. A check-only run, a prepared manifest, or a retry of a failed event reuses the existing document.

Read the [API document generation rules and template](references/feature-api-detail.md). Keep the filename `FEATURE_API_DETAIL.md`.

- Use `plan.json` `codeWorkspaces`, the Feature's implementation evidence, the Batch manifest, and Git changes (the commit containing the `cmbdevcalw提交` marker) to determine repositories and implementation scope. Base the document on code actually delivered by this Feature. Do not include APIs from the whole repository or another Feature.
- Read API entry points, request/response types, response wrappers, Service, Mapper/Repository, error codes, and enums. For multi-repository code, record both `workspaceRef` and the repository-relative path. Record identifiable commits or change ranges so stale documentation can be detected.
- Use requirements and design only to locate scope. Do not invent fields or implementation logic from them. Expand complex fields from the template and include real SQL/query-construction fragments and call order.
- Mark unconfirmed information as `代码中未确认` and content not found after searching as `代码中未发现`. If no API changed, state that and list the inspection scope.
- If source is unavailable, keep the existing document and report why it was not updated. Do not claim it reflects current code. A missing document does not block synchronization of other existing artifacts.

## Synchronize artifacts

Use the same entry point for the first and every incremental synchronization:

```bash
python -X utf8 "${pluginPath}/skills/autobizdevops-artifact-sync/scripts/sync_artifacts.py" \
  --feature "${feature}" --employee-id "${employee_id}" --sync
```

Follow [synchronization runtime notes](references/sync-runtime.md) while executing and reporting.

Add `--prepare-only` when checking or preparing a synchronization manifest:

```bash
python -X utf8 "${pluginPath}/skills/autobizdevops-artifact-sync/scripts/sync_artifacts.py" \
  --feature "${feature}" --employee-id "${employee_id}" --sync --prepare-only
```

This prepares local pending events and a directory based on successful records already at the upload target. It does not upload. Read the `artifacts` field in the event to see pending files.

## Failure recovery and results

At the user's request or after an error is fixed, retry pending or failed events:

```bash
python -X utf8 "${pluginPath}/skills/autobizdevops-artifact-sync/scripts/sync_artifacts.py" \
  --feature "${feature}" --employee-id "${employee_id}" --retry-failed
```

When network, credentials, or service errors remain unresolved, retain the failed record and report it. Do not retry in a loop.

Confirm results from the exit code and event status in `sync-status.json`. A locally generated directory listing does not prove upload success. Report the confirmed employee ID, upload directory, whether the API document changed, synchronization results that succeeded, failed, or were unchanged, and files that were missing or skipped because they exceeded 5 MiB. A failed synchronization must not change business code or test conclusions.
