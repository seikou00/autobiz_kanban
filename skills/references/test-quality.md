# Test quality reference

Use these standards, anti-patterns, and mock boundaries when writing or changing tests. All three sections apply before and during implementation, not only during final review.

## A good test verifies behavior at the seam

A **seam** is the public boundary that callers actually use. Observe behavior there instead of reaching into implementation details. Tests stay at the seam and do not test internal structure.

A good test:

- Uses only public APIs and verifies behavior that a caller or user cares about.
- Reads like a specification, such as `a user can check out with a valid cart`, making the capability clear.
- Survives refactoring. If implementation is replaced while behavior stays the same, the test should not need to change.
- Describes WHAT rather than HOW and makes one logical assertion per test.

Prefer interface-based verification and avoid side channels:

```js
// Bad: bypass the interface and inspect the database
createUser({ name: "Alice" })
row = db.query("SELECT * FROM users WHERE name = ?", ["Alice"])
assert row != null

// Good: retrieve through the interface
user = createUser({ name: "Alice" })
assert getUser(user.id).name == "Alice"
```

Persistence-layer tests are the exception:

- To verify reads, prepare data through an independent persistence channel, then read it through the interface under test.
- To verify writes, write through the interface under test, then check persistence through an independent channel.
- Assert reads through a path that bypasses session or client caches that could hide storage state.

## Three anti-patterns

**Implementation-coupled** means mocking internal collaborators without a contract requirement, testing private methods, or using a side channel for verification. A signal is that a refactor breaks the test even though behavior is unchanged. Assertions about calls such as `mock.process was called N times` are usually this problem unless the call itself is the contract.

**Tautological** means recomputing the expected value using the same algorithm as the implementation, so the assertion is guaranteed to pass and can never disagree with the code:

```js
// Bad: compute the expected value the same way as the implementation
items = [{price:10}, {price:5}]
expected = items.reduce((s, i) => s + i.price, 0)
assert calculateTotal(items) == expected

// Good: use an independently known constant
assert calculateTotal([{price:10}, {price:5}]) == 15
```

The expected value must come from an independent source of truth, such as an acceptance result in the spec, a known constant, or a hand-calculated example. This mistake is common when adding characterization tests after implementation already exists. Do not make the assertion an implementation mirror.

**Horizontal slicing** means writing all tests first and all implementation afterward. Batch-written tests verify imagined behavior, are insensitive to real changes, and lock in test structure before the implementation is understood. Use a **vertical slice** instead: one test, the smallest implementation, then the next test. Each test is a **tracer bullet** that responds to what the previous slice revealed.

## Mock boundaries

**Mock by default:** external APIs such as payments and email, databases when a test database is not practical, time and randomness, and sometimes the file system.

**Do not mock by default:** your own classes and modules, internal collaborators, or anything you control.

Framework slice tests may replace collaborators outside the slice boundary. If the slice cannot construct the subject under test, use a mock, fake, or explicit import to satisfy its dependency. Never replace the subject under test itself.

Testing only mock behavior is equivalent to testing nothing.

### Design boundaries for testability

**Dependency injection** passes external dependencies into a function instead of constructing them internally:

```js
// Easy to mock
processPayment(order, paymentClient) { return paymentClient.charge(order.total) }
// Hard to mock
processPayment(order) { client = new StripeClient(env.KEY); return client.charge(order.total) }
```

**SDK-style interfaces beat generic fetchers.** Give each external operation a specific function so mocks return a determined shape and tests do not need conditional logic:

```js
// Good: each operation can be mocked independently
api = { getUser: (id) => ..., getOrders: (uid) => ..., createOrder: (d) => ... }
// Bad: the mock needs endpoint branches
api = { fetch: (endpoint, opts) => ... }
```

The examples use JavaScript notation. The same principles apply to Java, Python, and Go. Verify at the seam, derive expected values independently, and mock only at boundaries.

## Scope and evidence

- Tie every test to a real REQ/SCN, TASK, acceptance criterion, or changed behavior. Do not claim coverage from a file name alone.
- Prefer a real assertion over a screenshot, log line, status-only response, or element-exists check. Assert observable text, fields, state, persistence, or a documented side effect.
- Keep environment, authentication, data, and command evidence with the test result. A missing prerequisite is `Not run` or `Undetermined` with a concrete reason, never a passing test.
- Use deterministic, isolated data. Do not use shared mutable rows without an explicit marker, ownership, and cleanup record.
- Reuse an existing fixture only when its values and behavior still prove the current requirement.

## API and database

- Validate complete responses against the applicable JSON Schema, including errors and required headers.
- For writes, query the database with the returned identifier and assert actual persistence. Do not use a read API as the sole persistence proof.
- Cover success, invalid input, authentication, authorization, boundary values, idempotency, and relevant failure paths.
- Raw SQL assertions must check the constraints and state transitions promised by the requirement, not an unrelated implementation detail.

## Browser

- Follow the user-visible path from entry through action to a real result. Use stable locators and wait for the relevant request or render completion.
- Assert changed behavior, not a generic shell or title. If a screenshot is evidence, it must show the changed point, a real data row where data is required, and the case's scenario.
- Do not hide failures with broad selectors, swallowed exceptions, fixed sleeps, retries, or enlarged timeouts.
- Keep each case's inputs and expected output distinct. A copied script or identical screenshot cannot prove different scenarios without a documented reason.

## Results

Use the contract states `Passed`, `Failed`, `Undetermined`, and `Not run`. `Passed` requires all linked evidence and prerequisites. `Failed` requires an observed failure. `Undetermined` means evidence cannot decide because of a real environment, permission, data, or unknown issue. `Not run` means the command or case did not run. Record a reason for the last two.

Do not turn an empty result into a pass. A `200` response with no business data is `empty-result` until the query condition is proven to match data. Keep token expiry, signature mismatch, and ordinary unauthorized responses separate.

## Closeout

Refresh stale evidence after code or shared configuration changes. Keep commands, exit codes, actual case counts, and artifact hashes. Run the finish gate before stopping services. A summary must state what was tested, results, what was not tested, environment and prerequisites, and the conclusion, with numbers matching the artifacts.
