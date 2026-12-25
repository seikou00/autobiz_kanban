# E2E quality-gate reference

## Mechanical severity

`blocker` includes a locator object's always-true truthy/defined/null assertion, a Playwright assertion/action without `await`, discarded `isVisible`/`isEnabled` state, assertions inside conditional branches, `test.only`/`it.only`/`describe.only`, an empty/immediate-return/empty-Promise `catch`, a test body with zero assertions, and `test.fail()`.

Record non-blocking problems as `major` or `minor`. Use only `blocker`, `major`, and `minor` severities.

## Adjudication

Mechanical hits start as `candidate`. Record each as:

- `confirmed`: real issue, then repair and rescan.
- `dismissed`: false positive, with reviewer and a non-empty rationale.

Any `candidate blocker`, `confirmed blocker`, or unresolved import blocks the verdict. Rescan after scan input changes. A changed file resets its historical decisions to `candidate`.

## Semantic review

Use refute-first order:

1. Test name matches assertion target.
2. A user action has an observable Then.
3. A protected route has programmatic auth setup or explicit `storageState`.
4. Optimistic UI writes have request-completion or persisted-result evidence.
5. Fixture data is not silently filtered by a render guard.
6. Every PRD external interface `SRC-NNN` appears in `source.external_sources` and its original source was opened.
7. Actual method/path, auth, request/response assertions, errors, and timeout handling match the original `SRC-NNN` contract.
8. Side effects target only test/sandbox environments. Production read-only verification has explicit authorization and no-side-effect evidence.
9. Every external-interface risk in the reviewer's External Interface Coverage / E2E Focus has a case or an explicit BLOCKED/missing conclusion.

Register new findings as `semantic:<name>` with `confirmed` and add the product source files actually read to the scan input.

## Repair boundary

- Mechanical fixes may change only current-Feature specs, fixtures, Page Objects, helpers, mocks, test-data helpers, or E2E configuration.
- Separate test-asset, production-source, and contract gaps before assigning the failure class.
- Do not hide flaky behavior with retries, larger timeouts, or fixed sleeps.
