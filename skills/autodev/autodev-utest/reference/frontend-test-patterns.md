# Frontend test patterns

Source attribution: Vue patterns are adapted from the vuejs-ai skills repository (https://github.com/vuejs-ai/skills) and the Vue official testing guide (https://vuejs.org/guide/scaling-up/testing.html). User-facing query patterns are adapted from Testing Library documentation (https://testing-library.com/).

Editor note: select the renderer by framework/domain. Do not copy this document into an agent prompt.

<!-- section: shared-boundary | framework: * | domain: * -->
## Shared boundary

- Reuse the repository's installed Jest or Vitest runner and naming/setup conventions.
- Assert observable behavior through exported functions, rendered UI, public store actions, or router/API adapter boundaries.
- Keep network, time, storage, and router dependencies deterministic. Restore mocks and global state after each test.
- A real browser, multiple pages, or a real network chain is an E2E handoff.

<!-- section: shared-fundamentals | framework: * | domain: fundamentals -->
## Fundamentals

- Cover one behavior per test: representative success, important boundary, and contract-defined failure.
- Use table cases only when setup and assertion shape remain identical.
- Use fake timers only for timer behavior and flush pending work before restoring real timers.
- A passing characterization test for existing implementation is not a fabricated red phase.

<!-- section: vue-component | framework: vue | domain: component -->
## Vue component

- Mount with Vue Test Utils through public props, emitted events, slots, and visible DOM.
- Use `find`/`get` by accessible role or stable user-facing text where installed helpers support it.
- Await `trigger`, `setValue`, `nextTick`, and promise flushing before observing async UI.
- Stub only child boundaries unrelated to the behavior under test.

<!-- section: vue-logic | framework: vue | domain: logic -->
## Vue composable and hook logic

- Exercise composables through returned refs/functions. Mount a minimal host only when lifecycle/injection is part of the contract.
- Provide injection, router, and time dependencies at the nearest public boundary. Do not inspect Vue internals.
- Assert cleanup by unmounting the host and observing the external effect.

<!-- section: vue-state | framework: vue | domain: state -->
## Vue state

- Create a fresh Pinia/store instance per test and invoke public actions.
- Assert exposed state/getters and external effects. Reset plugins/subscriptions between tests.
- Mock API adapters at the store boundary, including rejected and stale responses required by the contract.

<!-- section: vue-integration | framework: vue | domain: integration -->
## Vue integration

- Use an in-memory router and await `router.isReady()` before assertions.
- Exercise page/router/API adapters with mocked transport, parameter serialization, guards, and error rendering.
- Hand off browser-origin redirects, multiple pages, and real services to E2E.

<!-- section: react-component | framework: react | domain: component -->
## React component

- Render with the installed React Testing Library stack and query by accessible role, label, or visible name.
- Drive behavior with the installed user-event helper and await async interactions and `findBy`/`waitFor` results.
- Assert DOM and callback contracts, not component state or implementation methods.
- Replace only external boundaries or unrelated heavy children.

<!-- section: react-logic | framework: react | domain: logic -->
## React hook logic

- Use the installed hook renderer or minimal host under required providers.
- Wrap externally triggered state transitions with supported `act` behavior.
- Rerender through public inputs and unmount to verify cleanup. Do not call hook internals.

<!-- section: react-state | framework: react | domain: state -->
## React state

- Create a fresh store/provider per test and invoke exported actions or public events.
- Observe selector output and consumer-visible behavior. Reset singleton stores/subscriptions after each test.
- Mock API adapters at the state boundary and cover contract-required loading, success, failure, and stale-response rules.

<!-- section: react-integration | framework: react | domain: integration -->
## React integration

- Use a memory router with explicit initial entries and exercise route/page/API behavior through rendered UI.
- Mock transport while preserving request method, path, parameters, and response/error contracts.
- Hand off browser history, multi-page navigation, and real-network behavior to E2E.
