# Task-boundary examples

A Task is a complete behavior delivery in one repository. Split only independent delivery results or cross-repository work. Shared pages, interfaces, or files are not merge reasons. Scenario or assertion count is not a split threshold.

| Requirement | Split |
|---|---|
| Submit an order with input validation, persistence, returned ID, and failure handling | One behavior Task |
| Query, edit, cancel, and export on one page | Independent delivery, separate Tasks |
| Export submission, background generation, download, and expiry management | Split by independent subflow and connect only real dependencies |
| Page submission in one Git repository and backend API in another | Separate Tasks, with dependency only when the other delivery is required |
| Add DTO, service, and persistence adapter for order submission | Keep inside the order-submission Task |

`D-NNN` belongs to the primary delivery Task that owns the behavior result. Shared functions follow actual responsibility. Collaboration Tasks cite API/Data/Scenario and do not own D twice. `refs.design` may add API/DATA context absent from `refs.api`/`refs.data`, but never put D there.

Later stages decide code organization, required files, and test framework. Existing public API paths and business fields can describe the contract. This release follows the included/deferred split in `IMPLEMENTATION_SCOPE`.
