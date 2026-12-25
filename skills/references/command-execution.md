# Command writing and flow-record reading (Test-stage hard rules)

Read this before writing or executing commands or reading flow records. Three rules come from real failures: run one command at a time, use literal paths, and read flow records with the script.

## One command per action

The host validates command shape before execution. Compound forms containing `cd ... &&`, pipes, `2>&1`, redirection, or substitution are rejected with:

```text
Command forbidden: unsupported or dynamic shell syntax — cannot verify Git operations safely; use explicit commands
```

This concerns command shape, not a broken script or path. Do not retry the rejected form. Split it into explicit commands and run them separately.

| Rejected | Use instead |
|---|---|
| `cd "<plugin dir>" && python hooks/prepare_test.py ... 2>&1 \| tail -80` | `python "<plugin absolute path>/hooks/prepare_test.py" ...` |
| `python hooks/prepare_test.py ... \| tail -80` | Run the command directly and read its JSON or Markdown artifact if output is long |
| `python a.py && python b.py` | Run `a.py`, then run `b.py` as a separate command |

## Literal paths, no environment expansion

The host rejects environment expansion. The following forms are known failures:

```text
python "$<plugin root>/hooks/prepare_test.py" --feature "$FEATURE_ID"
python "%PLUGIN_ROOT%/hooks/prepare_test.py" --feature "%FEATURE_ID%"
python 'C:\Users\...\hooks\prepare_test.py' --feature FeatureName
```

For Test scripts, replace placeholders with literal values:

- `<plugin root>` is the plugin's actual absolute path with forward slashes. The plugin root is two levels above this file (`skills/references/` → `skills/` → the plugin root).
- `<feature>` is the current Feature directory name.
- Script paths are always absolute. Do not `cd`; use the execution tool's `cwd` parameter when a different directory is needed.
- The plugin script writes long results to JSON or Markdown under the Feature directory. Read those files instead of using pipes or redirection.
- Run repeated invocations as separate commands. Do not build a `for` loop or join commands with `&&`.
- Pass backend and frontend repository paths and the Feature directory as absolute arguments instead of constructing them inside a command string.

Commands printed by plugin errors already contain calculated absolute paths. Those commands come from `board_core/review/cmdline.py` and can be copied directly.

## Commands longer than 60 seconds

The host foreground `execute` tool has a 60-second timeout:

```text
execute tool killed the running process and terminated command after exceeding timeout 60.0s
[Command failed with exit code 124]
```

`prepare_test.py --stage scope` commonly takes 90–100 seconds because it scans backend and frontend repositories, discovers tests, and writes six artifacts. Use background execution and wait for the terminal state. The same applies to `prepare_test.py`, `preflight_check.py`, `evidence_check.py`, `mvn test`, and other long-running commands.

`hooks/impact_analysis.py` is also in this group. It scans Java call chains, page locations, authentication, and proxy clues, and can exceed 60 seconds. The preparation stage already includes impact analysis, so normally do not run it separately. If a separate run is needed because only frontend code changed or the analysis must be refreshed, run it in the background. Preparation and impact analysis share a cache keyed by both repository Git fingerprints and the scope/target content. Results are reused until code or scope changes invalidate the key.

## Credentials: use a file when the environment is stale

The host process environment does not refresh after `setx`, so the current process can still report that a variable is unset. Declare one of these in `review/test-targets.json`:

1. Environment variable: `backend.auth.headersFromEnv`, for example `{"authorization": "TEST_AUTH_TOKEN"}`.
2. Credential file: `backend.auth.headersFromFile`, for example `{"authorization": "C:/Users/x/.autobiz-cases/token.txt"}`. Read the value from the file without placing it in artifacts or command lines.

Request headers accept both `${VAR}` and `${FILE:/absolute/path}`. For dynamic signatures whose request body differs by case, write each signature to a file and put only the file path in the manifest. One `ab-cases.json` can then serve both probe and regression cases without manual rewrites between phases.

> **Exception:** frontend Code compilation follows `skills/autodev/autodev-code/references/task-execution.md`, whose protocol explicitly permits `2>&1 | tee` to capture complete logs and exit codes. This section governs Test-stage script commands.

## Flow records: use scripts, not `python -c`

`flow.json` is in the Feature artifact directory and has this shape:

```json
{
  "sections": [
    {"key": "dev.test", "label": "Test verification", "headline": "…",
     "markdown": "…", "storedAt": "2026-12-17T10:00:00", "gitHead": "abc1234"}
  ],
  "context": {},
  "requiredSections": ["dev.test"],
  "requiredSectionLabels": {"dev.test": "Test verification"}
}
```

`sections` is an array with one object per section, not a map from section name to object. Iterating it with `.items()` raises `AttributeError: 'list' object has no attribute 'items'`, which means the structure was used incorrectly rather than that the data is corrupt.

To see which sections are present and which are missing, run:

```bash
python -X utf8 "<plugin root>/hooks/flow_sections.py" --feature "<feature>"
```

The script returns each section's key, label, storage time, Git head, and headline summary, along with `requiredSections` and `missingSections`. Exit code 0 means flow data was read. Exit code 1 means the Feature directory or `flow.json` was not found.

Use the generic query script for another JSON field, still as one command:

```bash
python -X utf8 "<plugin root>/hooks/query_json_fields.py" --file "<absolute path>" --field "sections.*.key"
```

## Node and checkpoint state: use the board adapter

Do not read `flow.json` to determine the current node or completion state. It is a summary record, not node state. Use the board adapter:

```bash
python -X utf8 "<plugin root>/inspect_state.py" --workspace "<project collection workspace>" --mode run --project "<project name>" --feature "<feature>"
```

`run.currentNodeId` is the current node, and every entry in `run.nodes[]` has its own state.
