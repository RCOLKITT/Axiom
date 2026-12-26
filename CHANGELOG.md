# Changelog

All notable changes to Axiom are listed here. Versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Axiom runs where the platform has no processes, such as Python compiled to WebAssembly in a browser. Generated code is then loaded and called in the same process. No deadline applies in that mode; the host has to supply one.

### Fixed

- `axiom infer` added placeholder examples beside the ones it read from doctests, so a correct function failed its first verification. A placeholder is now added only when the code gave no example.
- `axiom infer` now says how to verify the existing code against a drafted spec.

## 0.2.0 — 2026-12-26

0.1.0 generated code from a spec and checked it against examples and invariants. 0.2.0 is about whether that check can be trusted, and about using Axiom on code an agent or a person already wrote.

### Added

- **Verification ledger.** `axiom verify` and `axiom build --verify` append a hash-chained entry to `.axiom/ledger.jsonl` for each spec. `axiom ledger show`, `axiom ledger verify`. Not recorded: `--sandboxed` runs, `axiom watch`, `axiom quickstart`, and any run with `enable_ledger = false`.
- **Adversarial review** (`axiom verify --adversarial`). A model proposes inputs it expects to break the code. Each is run; only one that violates an invariant counts.
- **Cross-vendor verification** (`axiom verify --cross-vendor`). A model from another vendor writes tests from the spec alone. Each is run against the code.
- **Constitution** (`.axiom/constitution.yaml`, `axiom constitution`). Project-wide rules checked without a model. Code that breaks a safety rule is not run.
- **Quality gate.** Each finding has a severity; allowances and exemptions decide pass or fail.
- **Coverage honesty.** Results are PASSED, FAILED or NOT VERIFIED, with a list of what was not assessed. A run where no check executed is not a pass.
- **False-positive decisions** (`axiom decisions`). Accept a model-written finding with a reason; revoke it later. Kept in `.axiom/decisions.jsonl`.
- **Spec approval** (`axiom approve`). With `required = true` under `[approval]` in `axiom.toml`, a pass counts only against the spec version a person approved. A change is shown with the checks it removed or loosened. It is off by default.
- **Drift detection** (`axiom drift`). Compares specs and code with the ledger: verified, drift, unverified, unimplemented, undocumented, unapproved.
- **MCP server** (`axiom mcp-server`). The model-free checks as tools for coding agents.
- **Agent write hook** (`axiom hook`). Refuses a banned write and verifies spec-covered files after an agent writes them.
- **Spec Kit adapter** (`axiom speckit import`, `axiom speckit status`). Drafts a spec per function in the files a Spec Kit feature's tasks name, and reports which features are verified.
- Worker process with a per-call deadline for running generated code.
- `[hook.code]` in `axiom.toml` maps a code file to one spec or a list of specs.

### Changed

- `--adversarial-model` accepts a model from any vendor, written as `provider/model-name`.
- Doctests are read as literal values and never executed (`axiom infer`, the MCP draft tool, `axiom speckit import`). A doctest that is not written as literals gives no example.
- A model call is retried without `temperature` when the model refuses the value, and asked once more when its reply is malformed.
- `hypothesis` is a runtime dependency. Invariant checks need it; it was only in the `dev` extra.
- `litellm`, `fastapi`, `httpx`, `pygls` and `lsprotocol` moved to optional extras: `cross-vendor`, `fastapi`, `lsp`, or `all`. A feature whose extra is missing names the extra to install.
- The cache key includes the Axiom version, so code cached by 0.1.0 is generated again.

### Fixed

- `axiom new NAME` works as documented and uses the `function` template. It used to require the template first.
- The `fastapi` template of `axiom new` produces a valid spec. It was missing `function_name`.

### Removed

- The `verify-all` command, which was never registered. `axiom verify <directory>` does the same job.

### Security

- The doctest reader used `eval`, so drafting a spec from a file could run code written in a docstring. Fixed as described above.
- `axiom speckit import` refuses to write a draft whose destination leaves the project through a symbolic link.

### Known issues

- A live run of the model-backed checks over Axiom's own 51 specs found problems in 13 of them (see `docs/blog/what-a-second-model-caught.md`). The generated code for those specs has not been regenerated.

## 0.1.0

- First release: `.axiom` spec format, `axiom build`, `axiom verify` with examples and Hypothesis invariants, content-hash cache, Python and TypeScript targets, `axiom infer`, language server.
