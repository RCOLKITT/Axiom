# Current Phase: 10 — Governance

## Phase 10 Goal: Rules that are enforced, not advised

**Target:** A project states once what generated code may do and how well a spec must be written, and no build can get around it.

## Phase 10A Complete ✓ — Constitution

**Implemented:**
- Project constitution (`src/axiom/constitution.py`), read from `.axiom/constitution.yaml`
  - Code rules: `banned_calls`, `banned_imports`, `banned_patterns`, `require_type_hints`, `require_docstrings`, `max_function_length`
  - Spec rules: `min_examples`, `require_invariants`, `min_completeness_score`
  - Rules are checked by reading the code's syntax tree; no model is involved
  - Unknown keys, repeated keys and invalid values are an error, so a misspelt rule cannot silently do nothing
- Code that breaks a rule fails verification; code that breaks a banned-call, banned-import or banned-text rule is not run
- `axiom build`, `axiom build-all` and `axiom watch` refuse to write or cache code that breaks a rule, with or without `--no-verify`; a spec that breaks a spec rule is refused before any model is called
- The rules are added to the generation prompt; with verification on, violations feed the retry loop (with `--no-verify`, and in `build-all`, the build fails without retrying)
- `axiom verify --sandboxed` checks the rules before the sandbox runs anything
- The ledger records the hash of the constitution in force and how many rules were broken
- `axiom constitution init` writes a starter file; `axiom constitution check` checks specs and existing generated code without building or running anything

**Known limits:**
- A policy check, not a sandbox: code can reach a banned function in ways a syntax check does not see, such as `getattr(module, name)`
- For TypeScript targets only `banned_patterns` is checked; the other code rules are logged as not assessed
- Cached code that breaks a newly added rule is not reused; the code is generated again
- Import scopes are not tracked, so a name imported with two meanings in one file is checked against both
- `axiom quickstart` does not consult a constitution

## Phase 10B Complete ✓ — Severity-Weighted Quality Gate

**Implemented:**
- Quality gate (`src/axiom/gate.py`)
  - Every finding has a severity: critical (failed example, banned call, import or text), high (failed invariant, adversarial counterexample), medium (cross-vendor dispute, performance miss, missing type hint, unmet spec rule), low (missing docstring, function too long)
  - `gate:` in the constitution sets how many high, medium and low findings a spec may have and still pass; critical findings have no allowance
  - `exemptions:` lets one spec break one rule until a date; each needs a reason and an expiry, and an expired one stops applying and says so
  - With no `gate` section every allowance is 0, so behaviour is unchanged
- Verification success, build enforcement, cache reuse and `axiom constitution check` all go through the gate
- Findings from the adversarial review and cross-vendor verification are judged together with the rest
- Code that breaks only type-hint, docstring or length rules is now run, so the gate sees every check; code that breaks a banned-call, banned-import or banned-text rule is still not run unless the spec is exempt
- Reports list what was tolerated or exempted; the ledger records the counts, and whether the code was run

**Known limits:**
- An exemption covers every finding of that rule for the spec, not one particular finding
- Severities are fixed; only the allowances are configurable
- `axiom verify --sandboxed` applies the gate to constitution rules only; its example results are pass or fail
- An exemption that matches nothing is not reported

## Phase 10C Complete ✓ — Coverage Honesty

**Target:** A report never calls something passing that was not checked.

**Implemented:**
- Three outcomes for a spec: PASSED (it succeeded and at least one check ran), FAILED, and NOT VERIFIED (nothing failed, but no check ran)
- A "Not assessed" list on every report: what was asked for but never checked, and why (`src/axiom/verify/coverage.py`)
  - an invariant with no `check` expression
  - examples or invariants turned off in `axiom.toml`
  - a spec with no examples
  - invariants on an HTTP spec
  - constitution rules that cannot be checked for the spec's target
  - every example and invariant, when a constitution rule kept the code from running
  - skipped examples and performance checks
- `axiom verify <dir>` shows the outcome per spec and counts specs with no generated code as not verified, apart from passes
- A spec that cannot be verified at all (an error before any check) now fails a directory run. Before, it was printed and the run could still exit 0
- Sandboxed verification says that invariants were not assessed
- The ledger records `not_assessed` (how many) and `nothing_verified`; `axiom ledger show` marks such an entry ⊘. Entries without gaps hash as before
- `axiom watch` says when no check ran

**Known limits:**
- The exit code is unchanged when nothing is verified: NOT VERIFIED exits 0. `spec: min_examples` and `require_invariants` in the constitution fail a spec that defines no checks, but not one whose checks are defined and turned off
- The report's outcome counts examples, invariants and performance checks only. A run whose only executed checks came from an adversarial or cross-vendor review prints NOT VERIFIED above the review's results; the ledger does count those
- A skipped adversarial review or cross-vendor run is printed where it always was, not in the "Not assessed" list
- `axiom quickstart` output is unchanged

## Phase 10D Complete ✓ — False-Positive Memory

**Target:** When a person judges a finding acceptable, it is remembered and does not fail the spec again.

**Implemented:**
- `src/axiom/decisions.py`: decisions are appended to `.axiom/decisions.jsonl`, beside the ledger and the constitution, so they can be committed and reviewed
- What can be accepted: an adversarial counterexample, and a cross-vendor test the code disagrees with. Both are written by a model and can be wrong
- A finding's identity is a hash of the spec's name, the kind of check, the input, and the invariant check (adversarial) or the expected result (cross-vendor). The code is not part of it, so a decision survives regeneration
- `axiom decisions pending | accept <id> --reason | list | revoke <id> --reason`
- A failing `axiom verify` or `axiom build` prints each acceptable finding with its id and the command to accept it
- The quality gate sets accepted findings aside before allowances and exemptions apply. Every report lists them with who accepted them, when and why
- The ledger records how many findings were accepted; entries without any hash as before
- An accepted finding is not fed back to the generator as a failure to fix
- The adversarial review records every invariant an input breaks, each as its own finding, so accepting one cannot hide another
- A build that runs out of retries still offers the findings from its last reviewed attempt; every new verification of a spec replaces what was offered for it

**Known limits:**
- The plan put the file in `.axiom-cache/`. That directory is gitignored and can be cleared, so decisions live in `.axiom/` instead; only the list of findings waiting for a decision is in the cache
- Examples, invariants found by Hypothesis, performance limits and constitution rules cannot be accepted this way. They are deterministic: fix the spec or the code, or use a constitution exemption
- An input the code never returns from cannot be accepted
- Decisions do not expire and the file is not hash-chained; its history is whatever git records
- `--by` defaults to the login name and is not verified
- The review's own summary still counts an accepted counterexample under "broke an invariant"; the "Quality gate" lines say it was accepted
- Changing an invariant's check text, even without changing its meaning, ends the decisions made against it

## Phase 10 Complete

---

# Current Phase: 11 — MCP Server and Distribution

## Phase 11A Complete ✓ — MCP Server

`axiom mcp-server` serves Axiom's deterministic checks to coding agents over the Model Context Protocol (stdio).

- `src/axiom/mcp/server.py` — JSON-RPC over stdio: initialize, ping, tools/list, tools/call. No new dependency
- `src/axiom/mcp/tools.py` — four tools:
  - `axiom_verify_function` — examples, invariants, constitution and quality gate; reports passed, failed or not verified, each failure, and what was not assessed
  - `axiom_check_invariant` — one invariant, from the spec or given as an expression, with a counterexample when one is found
  - `axiom_score_spec` — completeness score by area
  - `axiom_suggest_spec` — a draft spec from Python code, read statically
- Standard output carries only protocol messages; what checked code prints goes to standard error
- Paths must be inside the project directory

Known limits:
- stdio only; no HTTP transport
- No tool calls a model, so the adversarial review and cross-vendor verification are reported as not assessed when the project turns them on
- Nothing is written to the ledger; `axiom verify` is still the record
- Verification runs the code being checked on the machine the server runs on, with the same isolation as `axiom verify` (a worker process with a deadline, not a sandbox)
- HTTP endpoint specs are refused and performance limits are reported as not assessed, because both would run in the server's own process
- The agent decides when to call a tool; the hook below checks spec-covered files on each Write and Edit without being asked

## Phase 11B Complete ✓ — Agent Write Hook

`axiom hook` checks the files a spec covers each time a coding agent writes one, using Claude Code's PreToolUse and PostToolUse hooks for the Write, Edit and MultiEdit tools.

- `src/axiom/hook.py` — reads the hook event, finds the specs a file belongs to, decides
  - Before a write: refuses new text that breaks a banned call, import or pattern, and any write to the ledger or the decisions file
  - After a write: verifies code against every spec that covers it; parses a written spec, checks it against the constitution and verifies its code. A failure goes back to the agent (exit code 2); a run that verified nothing is reported as context
- `src/axiom/cli/hook_cmd.py` — `axiom hook run` (called by the agent host) and `axiom hook install` (adds the entries to `.claude/settings.json`, keeping everything else)
- `[hook.code]` in `axiom.toml` maps code outside `generated/` to its spec; `check_all_python` extends the banned-rule check to every Python file an agent writes
- The agent reads only the report: what checked code prints and routine log lines are kept out of it

Known limits:
- Claude Code only. Other agents' hook formats are not handled
- Run in a live Claude Code session (2.1.357) for a failing Edit, a banned Write and a Write to the ledger. MultiEdit has not been exercised live
- Sees only the Write, Edit and MultiEdit tools; a file changed by a shell command is not checked
- No model calls and no ledger writes, as with the MCP server; HTTP endpoint specs are not run and performance limits are not timed
- A syntax error is caught after the write, not before, and only in a file a spec covers; `check_all_python` alone does not report one
- A file no spec covers is not checked unless `check_all_python` is on, and then only for banned calls, imports and patterns
- The hook answers within 100 seconds; verification still running then is stopped and reported as not verified, without partial results
- If the constitution cannot be read, a write it would apply to is refused until it is fixed. If `axiom.toml` cannot be read, the error is shown to the user and the agent is not blocked
- Per-target files under `generated/<language>/` are not covered
- The MultiEdit input shape is handled as `edits: [{old_string, new_string, replace_all}]`; Claude Code's hook reference does not document that tool

## Phase 11C Complete ✓ — Drift Detection

`axiom drift` says whether each spec and its code still match what was last verified. The design follows the four-status model used in VasperaPM, with one status added so that "never verified" is not mistaken for either a pass or drift.

- `src/axiom/drift.py` — compares every spec and code file with the verification ledger. Nothing is run and no model is called
  - verified: this exact spec and code passed their last verification, under the constitution now in force
  - drift: the spec, the code or the constitution changed since the last pass; the report says which
  - unverified: never verified, or the last verification of this spec and code did not pass or ran no check
  - unimplemented: a spec with no code
  - undocumented: a Python file in `generated/` with no spec
- `src/axiom/cli/drift_cmd.py` — `axiom drift [SPEC_DIR] [--json] [--strict]`. Exit 1 on drift, unverified or an unreadable spec; `--strict` adds unimplemented and undocumented; exit 2 if the ledger fails its integrity check
- Catches what the write hook cannot see, such as a file changed by a shell command
- Code mapped to a spec under `[hook.code]` is tracked alongside the generated file; a mapped file that is missing is reported as unimplemented

Known limits:
- Rests entirely on the ledger. A project with no `.axiom/ledger.jsonl` shows every spec and code pair as unverified
- Turning the ledger off (`enable_ledger = false`) stops new entries; it does not make drift ignore the entries already there. A pair that matches an old pass stays verified, and a pair that has changed stays drift until the ledger is on again and `axiom verify` records a new result
- A spec is compared by its parsed content, so comments and formatting do not count as a change; code is compared byte for byte, so a formatting-only change does
- Says what changed, not whether the code is now wrong. Run `axiom verify` to find out
- Python targets only; other targets are listed as not tracked
- Per-target files under `generated/<language>/` are not looked at
- The ledger does not record which file was verified, only its hash: two code files for one spec are each matched by content

## Phase 12A Complete ✓ — Spec Approval

**Goal:** "Verified" means the code passed against a version of the spec a person agreed to.

Verification proves code against a spec. Before this, code that failed could be made to pass by deleting the example or invariant it failed, and the ledger recorded a pass.

- `axiom approve SPEC --reason "..."` records that a person approves the spec as it is now, in `.axiom/approvals.jsonl` (commit it)
- Any later change to the spec's content leaves it unapproved. A comment or reformat does not
- Before recording, and wherever an unapproved spec is reported, the checks the change removed or altered are named: an example removed or given a different expected output, an invariant removed, its check changed or dropped. Adding checks, renaming an example and rewording a description are not listed
- Opt in with `[approval] required = true` in `axiom.toml`. Then:
  - `axiom verify` exits 1 when the checks pass against an unapproved spec, and says what was loosened
  - `axiom drift` reports the pair as `unapproved` and fails
  - Each ledger entry records `spec_approved`. Its `success` still says whether the checks passed, so approving a spec after its checks passed makes the pair verified without another run. `axiom ledger show` marks a pass against an unapproved spec as not a verified result
  - The MCP verify tool reports `spec_approved`
  - The write hook hands a spec edit that loosens checks back to the agent, and refuses writes to the approvals file
- `axiom approve` refuses to run from a coding agent's shell (`CLAUDECODE` or `AXIOM_AGENT` set)
- `axiom approve --status` lists every spec with its state

**Known limits:**
- Approval is a record, not a signature. Anyone who can write the file or unset the environment variable can add one. What protects it is review: `.axiom/approvals.jsonl` is one line per approval, so a new line shows in a pull request with who, why and what was loosened. Protect the file with CODEOWNERS
- Off by default, so existing projects are unchanged until they opt in
- Only the latest approval of a spec counts. Returning to an older approved version needs approving again
- Constitution changes are not covered by approval. `axiom drift` already reports a changed constitution as drift
- The hook reads `Write` and `Edit` events. A spec changed by a shell command is caught by `axiom verify` and `axiom drift`, not by the hook

## Phase 12B Complete ✓ — Spec Kit Adapter

**Goal:** A GitHub Spec Kit project can run Axiom's checks without rewriting anything.

Spec Kit keeps each feature as Markdown in `specs/<feature>/`: user stories with Given/When/Then scenarios, `FR-` requirements, and a `tasks.md` checklist that names the files to write. That is prose. It names no function and no type, so it cannot become an Axiom spec without inventing an interface. The adapter does what can be done exactly, without a model:

- `axiom speckit import` reads every feature. For each Python file a task names, each public module-level function gets a draft spec at `specs/<feature>/axiom/<function>.axiom`, built from its signature, annotations and doctests
- Examples come from doctests only and invariants from annotations only. No placeholder is written
- Doctests are read as literal values and never executed, here and in `axiom infer`. A doctest that is not written as literals gives no example
- A task's `[US1]` marker ties its file to a user story. The draft is tagged `speckit:<feature>` and `speckit:US1`, and that story's scenarios are copied into the draft's intent as text
- Each code file is mapped to its specs under `[hook.code]` in `axiom.toml`, so `axiom drift` and the write hook cover it. A code file can now map to a list of specs, one per function
- Everything not converted is listed with the reason: scenarios, requirements and success criteria (prose), constitution principles (prose), classes, files that do not exist yet, features with no `tasks.md`
- Existing spec files are never overwritten, and a second import changes nothing
- `axiom speckit status` shows, per feature, its stories, scenarios, requirements and tasks, then each Axiom spec with its drift status and how many examples and invariants it checks. It exits 1 unless every feature has specs and all are verified

**Known limits:**
- A fresh draft checks little: often only the return type. Turning a feature's scenarios into examples is a person's job. `axiom speckit status` says "No example yet" for a spec that has none, and a draft with no check at all stays `unverified`
- The link from a spec to a user story is the tag, taken from the task marker. Nothing checks that the function really implements that story
- Only Python files named in `tasks.md` are found. Code the tasks do not name, and code in other languages, is not drafted
- Methods of classes are not converted
- The layout was read from Spec Kit's own templates at version 1.5.2.dev0 (December 2026). The test project is written to those templates; the adapter has not been run on a third party's project
- Nothing is installed into Spec Kit. A Spec Kit extension that runs these commands after its implement step is not built

## Phase 12C Complete ✓ — Live-Model Proof

**Done:**
- Adversarial review and cross-vendor verification run over all 51 specs in `specs/self/` against a model from another vendor; results in `.axiom/ledger.jsonl`
- 14 specs with findings: 5 with reproduced code bugs, 4 where the code breaks a stated invariant, 4 where the spec leaves a case open, 1 false positive
- Accept and revoke exercised on the false positive (`.axiom/decisions.jsonl`)
- Write-up: `docs/blog/what-a-second-model-caught.md`

**Fixed on the way:**
- `--adversarial-model` accepts a model from any vendor (it always used the Anthropic client)
- A model call is retried without `temperature` when the model refuses the value
- A malformed model reply is asked for once more before the check is reported as not run

**Known limits:**
- One reviewer model and one run; the reviewer and the test writer were the same model
- The Anthropic-hosted path of the adversarial review was not run live in this pass
- The bugs found in `generated/` are not fixed; those specs stay failed in the ledger until the code is regenerated or the spec is settled

## Release 0.2.0 Prepared ✓

**Done:**
- Version 0.2.0 in one place (`axiom.__version__`); the cache key and the language server read it
- `CHANGELOG.md`
- Optional extras: `cross-vendor` (litellm), `fastapi` (fastapi, httpx), `lsp` (pygls, lsprotocol), `all`. A feature whose extra is missing says which one to install
- `hypothesis` is a runtime dependency: invariant checks need it, and it was only in the dev extra
- Removed the unregistered `verify-all` command and `docs/axiom-northstar-prd.md`; fixed the formatting hook in `.claude/settings.json`

**Known limits:**
- `anthropic` stays a core dependency: generation is the main path
- The cache key includes the version, so code cached by 0.1.0 is generated again
- Publishing needs a `v0.2.0` tag, a PyPI trusted publisher for this repository and a `release` environment in GitHub

## Website (in progress)

**Done:**
- Axiom runs where the platform has no processes (Python compiled to WebAssembly). `IsolatedFunction` then loads and calls the code in the same process. Checked in a headless browser with Pyodide 0.28: the wheel installs, and `suggest_spec`, `score`, `verify_function` and `check_invariant` from `axiom.mcp.tools` run, including Hypothesis invariants

- In that mode each load and call gets its own import path and dependency modules, and the function gets a copy of its arguments, as with a worker process
- The landing page's content matches the released tool
- `axiom infer` no longer adds placeholder examples beside real ones, and its next steps say how to check the existing code

- Live demo on the landing page (`components/live-demo.tsx`): Axiom runs under Pyodide in a Web Worker (`public/axiom-demo/`), verifies the visitor's spec and code, and drafts a spec from code. The page ends a run after 30 seconds. Its packages are in `public/axiom-demo/pkg/`; rebuild them with `scripts/build-demo-packages.sh` after a change to `src/axiom/` the demo should pick up

**Known limits:**
- In that mode Axiom applies no deadline to a call. The host must: the site runs it in a Web Worker and terminates the worker
- `axiom.cli` does not import there (`anthropic` is not installed); the site calls `axiom.mcp.tools` directly
- A spec drafted from a function with no doctest carries one placeholder example (`TODO: Replace with expected output`) that fails until it is edited. A function with doctests gets none

---

# Previous Phase: 9 — Adversarial Verification

## Phase 9 Goal: Verification an outsider can check

**Target:** The thing that checks generated code is independent of the thing that wrote it, and every check leaves a record.

## Phase 9A Complete ✓ — Verification Ledger

**Implemented:**
- Hash-chained ledger (`src/axiom/verify/ledger.py`), stored at `.axiom/ledger.jsonl`
  - One entry per verification: spec hash, code hash, per-check counts, link to the previous entry
  - Passed, failed, errored and skipped checks are counted separately
- `axiom ledger show` and `axiom ledger verify` (`src/axiom/cli/ledger_cmd.py`)
- Recorded by `axiom verify` and by the final verification in `axiom build <spec>`
- `[verification] enable_ledger` setting (default on)

**Known limits:**
- Directory builds (`axiom build <dir>`) and sandboxed verification do not record entries yet
- The chain alone cannot detect a truncated tail or a full rewrite; pin the head hash elsewhere

## Phase 9B Complete ✓ — Adversarial Reviewer

**Implemented:**
- Adversarial review (`src/axiom/verify/adversarial.py`)
  - A model reads the spec and the code and proposes inputs it expects to break the code
  - Every proposed input is executed; only one whose output violates an invariant `check` counts
  - Inputs that raise are reported but not judged; inputs that do not fit the declared types, including container elements, are not run
  - The intent is left out of the prompt when `security.strip_intent` is set
- `axiom verify <spec> --adversarial` fails on a confirmed counterexample and records the review in the ledger
- `axiom build --adversarial` feeds confirmed counterexamples into the generation retry loop
- `[verification]` settings: `adversarial`, `adversarial_model`, `adversarial_candidates`

**Known limits:**
- Tested with a mocked model only; not yet run against a live model
- The reviewer defaults to the generation model, so author and reviewer share a vendor; use `--cross-vendor` for an independent check
- Python function specs with at least one invariant `check` only; other specs are skipped during builds
- Cannot be combined with `--sandboxed`, `--local-only` or `--no-verify`
- A single-spec `axiom build --adversarial` calls the reviewer twice: in the retry loop and on the final code

## Phase 9B.1 Complete ✓ — Shared Call Timeout

**Implemented:**
- Worker-process isolation (`src/axiom/verify/isolation.py`, `src/axiom/verify/_worker.py`)
  - Examples, property tests and adversarial inputs call generated code in a separate worker process
  - Each call has a deadline, `call_timeout_seconds` under `[verification]` (default 10)
  - A call that hangs or kills the worker is reported as an error; the worker is replaced and the remaining checks still run
  - Invariant checks are evaluated in the worker, next to the output
- An example or invariant that does not complete is an `ERROR` and fails verification
- An adversarial input that does not complete fails the review and is counted as `incomplete` in the ledger

**Known limits:**
- Arguments and return values must be picklable to cross the process boundary; a value that is not is reported as an error
- The deadline is per call, not per verification run
- The worker is not a security sandbox; use `--sandboxed` for untrusted code
- Performance and HTTP checks still call generated code in-process, without a deadline

## Phase 9C Complete ✓ — Cross-Vendor Verification

**Implemented:**
- Cross-vendor verification (`src/axiom/verify/cross_vendor.py`)
  - A model from a different vendor than the one that wrote the code reads only the spec and writes test cases
  - Each test is run against the code in the worker process; a test the code does not pass, or does not finish, fails verification
  - A model from the author's vendor is refused, including one hosted by another provider
  - A test is thrown out before it runs when its expected output breaks an invariant `check` or disagrees with one of the spec's examples
  - The independent model is called through LiteLLM, which reads that provider's API key from its usual environment variable
- `axiom verify <spec> --cross-vendor --cross-vendor-model <provider/model>` and `axiom build <spec> --cross-vendor`
- `[verification]` settings: `cross_vendor`, `cross_vendor_model`, `cross_vendor_tests`
- The ledger records the counts, the model and its provider, or why a requested run did not happen

**Known limits:**
- Tested with a mocked model only; not yet run against a live model from any vendor
- A disagreement is not proof the code is wrong: the independent model may have misread the spec, or the spec may leave the case open. It fails so a person looks; adding the case to the spec's examples settles it
- There is no default independent model; `cross_vendor_model` must be set
- The author is assumed to be an Anthropic model, because generation only goes through the Anthropic SDK
- `axiom build --cross-vendor` tests the final code only; disagreements are not fed into the generation retry loop
- Python function specs only, one spec at a time; cannot be combined with `--sandboxed`, `--local-only` or `--no-verify`
- Expected values are JSON, so outputs that JSON cannot express cannot be tested this way

---

# Previous Phase: 8 — Self-Hosting Milestone

## Phase 8 Goal: 50%+ Self-Hosting

**Target:** At least 50% of Axiom's utility code is spec-driven (generated from dogfood specs in `specs/self/`).

---

## Phase 8A Complete ✓ — Developer Visibility Commands

**Implemented:**
- `axiom stats` command (`src/axiom/cli/stats_cmd.py`)
  - Shows spec counts (total, dogfood, examples, by target)
  - Shows generated code statistics (files, lines)
  - Self-hosting progress bar with percentage
  - Cache statistics (entries, unique specs, size)
  - Provenance statistics (events by action/result)
  - JSON output mode for CI/automation
- `axiom explain` command (`src/axiom/cli/explain_cmd.py`)
  - Human-readable spec summaries
  - Shows metadata, intent, interface, examples, invariants
  - `--full` flag for complete details
  - Supports both function and FastAPI interfaces

---

## Phase 8B In Progress — Dogfood Specs

**Created Dogfood Specs (specs/self/):**
1. `extract_code.axiom` — Extract code blocks from LLM responses
2. `compute_spec_hash.axiom` — SHA-256 hashing for cache keys
3. `format_duration.axiom` — Human-readable duration formatting
4. `format_value.axiom` — Format values for verification output
5. `is_close_value.axiom` — Detect approximately equal values
6. `generate_default_value.axiom` — Generate type-appropriate placeholders
7. `type_to_isinstance.axiom` — Convert type strings to isinstance checks
8. `generate_error_value.axiom` — Generate error-inducing test values

**Total Dogfood Specs:** 8

**Next Steps:**
- Build and verify all dogfood specs
- Integrate generated code into Axiom source
- Measure self-hosting percentage
- Add more specs to reach 50% target

---

# Previous Phase: 7 — Developer Productivity & Spec Inference

## Phase 7A Complete ✓ — Watch Mode

**Implemented:**
- `axiom watch` command (`src/axiom/cli/watch_cmd.py`)
  - Real-time file watching with watchdog
  - Automatic rebuild on .axiom file changes
  - Optional verification with `--verify` flag
  - Debouncing to prevent rapid rebuilds
  - Clear console output with timestamps

---

## Phase 7B Complete ✓ — Interactive Verification Failures

**Implemented:**
- Interactive failure analysis (`src/axiom/verify/interactive.py`)
  - `InteractiveFailure` with rich context (expected/actual, diff, input values)
  - `FailureSuggestion` with prioritized actionable hints
  - Type mismatch detection ("Expected str, got int")
  - Close value detection (off-by-one, precision issues)
  - Diff generation for strings and dicts
- `axiom verify --interactive` (default: enabled)
  - Shows formatted failures with suggestions
  - Displays top recommended action
  - Verbose mode with full details

**Tests Added:** 28 tests for interactive failure handling

---

## Phase 7C Complete ✓ — Auto-Fix Specs

**Implemented:**
- Spec auto-fixer (`src/axiom/lint/fixer.py`)
  - `fix_spec_file()` with dry-run support
  - Adds missing examples (minimum 3)
  - Adds error case examples based on parameter types
  - Adds missing invariants (type checks, non-None)
  - Generates type-appropriate default values
  - `FixResult` with change tracking
- `axiom lint --fix` flag
  - Preview changes with `--dry-run`
  - Shows diff of proposed changes
  - Tracks files fixed vs skipped

**Tests Added:** 21 tests for auto-fix functionality

---

## Spec Inference Complete ✓ — Category-Defining Feature

**Implemented:**
- Python code analyzer (`src/axiom/infer/analyzer.py`)
  - AST-based function extraction
  - Type hint parsing (parameters, returns)
  - Docstring parsing (description, raises, examples)
  - Default value extraction
  - Async function detection
  - Example extraction from doctests
- Spec generator (`src/axiom/infer/generator.py`)
  - `generate_spec_from_function()` creates complete specs
  - Confidence scoring based on available metadata
  - Warnings for missing docstrings, type hints
  - Placeholder example generation
  - Error case generation for exception-raising functions
  - Invariant inference from return types
- CLI commands (`src/axiom/cli/infer_cmd.py`)
  - `axiom infer <file.py>` — infer from single file
  - `axiom infer-all <dir>` — infer from directory
  - `--function` — target specific function
  - `--include-source` — embed reference implementation
  - `--dry-run` — preview without writing
  - `--force` — overwrite existing specs

**Tests Added:** 22 tests for inference functionality

---

## Phase 6 Complete ✓ — Full Developer Experience

### Phase 6A Complete ✓ — IDE Integration

**Implemented:**
- LSP server (`src/axiom/lsp/`)
  - Real-time diagnostics (YAML + spec validation + security scanning)
  - Hover info (field descriptions, type docs)
  - Go-to-definition (spec dependencies → source files)
  - Code completion (context-aware field suggestions)
  - `axiom lsp --stdio` command
- VSCode extension (`vscode-axiom/`)
  - Syntax highlighting for .axiom files (TextMate grammar)
  - Build/verify commands in command palette
  - Language configuration (brackets, folding, indentation)
  - LSP client integration

**Tests Added:** 17 tests for LSP diagnostics, completion, hover

---

## Phase 6B Complete ✓ — Multi-Language Targets

**Implemented:**
- Target registry (`src/axiom/targets/`)
  - `TargetRegistry` with register/get/list functionality
  - `Target` base class with prompt building, post-processing, extraction
  - `TargetCapabilities` for describing target features
- Python targets (refactored from existing code)
  - `python:function` — pure Python functions
  - `python:fastapi` — FastAPI endpoints
- TypeScript target
  - `typescript:function` — TypeScript functions
  - Python-to-TypeScript type conversion
  - Export statement handling
  - Code extraction from markdown fences

**Tests Added:** 17 tests for target registry and implementations

---

## Phase 6C Complete ✓ — Spec Evolution

**Implemented:**
- Version tracking (`src/axiom/evolution/tracker.py`)
  - `SpecTracker` for recording/retrieving spec versions
  - `SpecVersion` model with content hashing
  - History stored in `.axiom-cache/history/`
- Breaking change detection (`src/axiom/evolution/detector.py`)
  - `BreakingChangeDetector` with comprehensive checks
  - Detects: parameter changes, type changes, example behavior changes
  - Distinguishes breaking vs non-breaking changes
- Migration management (`src/axiom/evolution/migration.py`)
  - `MigrationManager` for creating/applying migrations
  - `Migration` model with status tracking
  - Pending/applied migration queries

**Tests Added:** 25 tests for evolution tracking and detection

---

## Phase 6D Complete ✓ — Sandboxed Execution

**Implemented:**
- Execution sandbox (`src/axiom/sandbox/`)
  - `SandboxConfig` with memory/CPU limits, timeout, network control
  - `SandboxExecutor` base class with verification support
  - `DockerSandbox` for full container isolation
  - `SubprocessSandbox` fallback with resource.setrlimit
  - Automatic sandbox selection (Docker if available)
- `axiom verify --sandboxed` flag
  - Runs verification in isolated environment
  - Supports single specs and directories
  - Docker containers with read-only root, no network
  - Subprocess fallback with memory/time limits

**Tests Added:** 21 tests for sandbox configuration, execution, and verification

---

## Phase 5 Complete ✓

Escape Hatch Architecture and Security Foundation implemented.

**Capabilities Added:**

### Security Foundation
- Secret scanning (`src/axiom/security/scanner.py`)
  - 20+ regex patterns for AWS, GitHub, OpenAI, Anthropic, Stripe, Slack, etc.
  - Automatic scanning before build (blocks builds with detected secrets)
  - `SecurityError` exception for security violations
- Provenance logging (`src/axiom/security/provenance.py`)
  - Append-only JSON Lines format in `.axiom-cache/provenance.jsonl`
  - Tracks generate, cache_hit, cache_miss, cache_stale, verify actions
  - `axiom provenance show/history/stats/clear` CLI commands
- Security settings in `axiom.toml`
  - `enable_secret_scan` (default: true)
  - `local_only` — never send data to LLM APIs
  - `enable_provenance` (default: true)
  - Configurable license headers (MIT, Apache-2.0, GPL-3.0, BSD-3-Clause, custom)

### Escape Hatch Architecture
- Protected code blocks (`src/axiom/escape/protected_blocks.py`)
  - `# AXIOM:PROTECTED:BEGIN[:name]` / `# AXIOM:PROTECTED:END[:name]` markers
  - Blocks survive regeneration (extracted before, injected after)
  - Function context detection and indentation preservation
- Hand-written module verification (`src/axiom/escape/verifier.py`)
  - `HandWrittenInterface` model for declaring module contracts
  - Verifies function existence, async/sync match, parameter counts
  - `--include-escape-hatches` flag on `axiom verify`
- Interface models (`FunctionSignature`, `HandWrittenInterface`)
  - Structured interface declaration in spec dependencies
  - Type-safe verification of hand-written code

### CLI Enhancements
- `--local-only` flag on `axiom build` — only use cache, no API calls
- `axiom provenance` command group for audit trail
- License headers automatically added to generated code
- Escape hatch verification integrated into verify command

### Dogfood Specs
- `specs/self/extract_code.axiom` — code extraction from LLM responses
- `specs/self/compute_spec_hash.axiom` — SHA-256 hashing for cache keys
- `specs/self/format_duration.axiom` — human-readable duration formatting

**Tests Added:**
- 21 tests for security scanner
- 19 tests for provenance logging
- 16 tests for protected blocks
- 11 tests for escape hatch verifier
- Total: 107 tests passing

---

## Phase 4 Complete ✓

Deterministic cache and regeneration stability working end-to-end.

**Capabilities Added:**
- Content-addressed cache store (`src/axiom/cache/store.py`)
  - Cache key: `hash(spec + target + model + axiom_version)`
  - JSON-based file storage in `.axiom-cache/`
  - CacheEntry with metadata (model, target, created_at, axiom_version)
  - CacheStatus (hit/miss/stale) with reason tracking
- Cache CLI commands (`axiom cache`)
  - `axiom cache list` — list all cached entries
  - `axiom cache inspect <spec>` — show details of a cached spec
  - `axiom cache clear` — clear all cached entries
  - `axiom cache stats` — show cache statistics
- Build command integration
  - Cache HIT: Skips generation, writes cached code
  - Cache MISS: Generates new code, stores in cache
  - Cache STALE: Re-verifies cached code when axiom version changes
- Build flags
  - `--force` — ignore cache, always regenerate
  - `--dry-run` — show what would be regenerated without doing it
- Behavioral verification for stale cache
  - When axiom version changes, re-verifies cached code
  - If passes: updates cache with new version, keeps code
  - If fails: regenerates code from scratch

**Tests Added:**
- 14 unit tests for cache module (keys, store, entry serialization)
- Total: 40 tests passing

---

## Phase 3 Complete ✓

Multi-spec composition and dependencies working end-to-end.

**Example Specs (specs/user_crud/):**
- validate_email: 7/7 examples (validates email format)
- hash_password: 3/3 examples (SHA256 password hashing)
- get_user_by_id: 4/4 examples (retrieve user from dict)
- create_user: 4/4 examples (depends on validate_email + hash_password)

**Capabilities Added:**
- Dependency model in spec format (`dependencies` section with type: spec/hand-written/external-package)
- Dependency resolver with topological sorting (Kahn's algorithm)
- Cycle detection with clear error messages (`Dependency cycle detected: spec_a -> spec_b -> spec_a`)
- `axiom build <directory>` — builds all specs in dependency order
- `axiom verify <directory>` — verifies all specs in dependency order
- Import generation for dependent specs (automatic `from X import X` statements)
- Dependency info in LLM prompts (`_build_dependencies_section`)
- Partial dict matching in example runner (expected keys must match, extra keys allowed)
- Generated directory added to Python path for dependency imports during verification

---

## Phase 2 Complete ✓

FastAPI endpoint generation working end-to-end with HTTP verification and performance testing.

**Example Specs:**
- create_user: 6/6 examples, 1/1 performance (POST /api/users)
- get_user: 5/5 examples, 1/1 performance (GET /api/users/{user_id})
- webhook_handler: 7/7 examples, 1/1 performance (POST /api/webhooks)

**Capabilities Added:**
- FastAPI interface models (method, path, request_body, response, errors)
- Performance constraints (max_response_time_ms)
- HTTP example runner with TestClient
- Performance runner with timing analysis
- FastAPI-specific prompt builder
- Router validation in post-processor

---

## Phase 1 Complete ✓

Pure function generation working end-to-end with examples and invariants.

- validate_email: 15/15 examples, 4/4 invariants
- slugify: 15/15 examples, 6/6 invariants
- parse_csv_row: 16/16 examples, 2/3 invariants

---

## Phase 6 Summary

| Sub-Phase | Status | Tests |
|-----------|--------|-------|
| 6A: IDE Integration | ✓ Complete | 17 |
| 6B: Multi-Language Targets | ✓ Complete | 17 |
| 6C: Spec Evolution | ✓ Complete | 25 |
| 6D: Sandboxed Execution | ✓ Complete | 21 |

**Phase 6 Tests:** 80

---

## Phase 7 Summary

| Sub-Phase | Status | Tests |
|-----------|--------|-------|
| 7A: Watch Mode | ✓ Complete | - |
| 7B: Interactive Failures | ✓ Complete | 28 |
| 7C: Auto-Fix Specs | ✓ Complete | 21 |
| Spec Inference | ✓ Complete | 22 |

**Phase 7 Tests:** 71

**Total Tests:** 258 passing

**Phase 7 Complete!** Developer productivity features with interactive failure guidance, auto-fix for specs, and spec inference from existing Python code for brownfield adoption.
