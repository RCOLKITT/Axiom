# CLI Reference

Complete reference for Axiom CLI commands.

## Global Options

```bash
axiom [OPTIONS] COMMAND [ARGS]
```

| Option | Description |
|--------|-------------|
| `-v, --verbose` | Enable verbose/debug output |
| `--version` | Show version and exit |
| `--help` | Show help message |

## Commands

### `axiom init`

Initialize a new Axiom project.

```bash
axiom init [OPTIONS]
```

Creates:
- `axiom.toml` - Project configuration
- `specs/` - Spec files directory
- `generated/` - Generated code directory
- `.gitignore` - Ignores generated/ and .axiom-cache/

| Option | Description |
|--------|-------------|
| `--name NAME` | Project name (default: directory name) |
| `--force` | Overwrite existing files |

### `axiom quickstart`

Fast-track first build experience. Initializes, creates a sample spec, and builds it.

```bash
axiom quickstart [OPTIONS]
```

| Option | Description |
|--------|-------------|
| `--name NAME` | Project name (default: directory name) |

**Example:**

```bash
# Quick setup with working example
axiom quickstart

# Creates project, builds sample spec, shows verification passing
```

### `axiom build`

Generate code from spec files.

```bash
axiom build [OPTIONS] SPEC_PATH
```

| Argument | Description |
|----------|-------------|
| `SPEC_PATH` | Path to .axiom file or directory |

| Option | Description |
|--------|-------------|
| `--verify` | Run verification after build |
| `--force` | Regenerate even if cached |
| `--model MODEL` | Override the LLM model |
| `--output DIR` | Override output directory |
| `--local-only` | Only use cached code, never call LLM |

**Examples:**

```bash
# Build a single spec
axiom build specs/validate_email.axiom

# Build and verify
axiom build specs/validate_email.axiom --verify

# Build all specs in directory
axiom build specs/

# Force regeneration
axiom build specs/validate_email.axiom --force
```

### `axiom verify`

Verify generated code against spec.

```bash
axiom verify [OPTIONS] SPEC_PATH
```

| Argument | Description |
|----------|-------------|
| `SPEC_PATH` | Path to .axiom file or directory |

| Option | Description |
|--------|-------------|
| `--examples/--no-examples` | Run example tests (default: yes) |
| `--invariants/--no-invariants` | Run invariant tests (default: yes) |
| `--hypothesis-max-examples N` | Max Hypothesis examples (default: 100) |
| `--include-escape-hatches` | Also verify hand-written dependencies |

**Examples:**

```bash
# Verify a spec
axiom verify specs/validate_email.axiom

# Verify only examples (skip property tests)
axiom verify specs/validate_email.axiom --no-invariants

# Verify all specs
axiom verify specs/
```

### `axiom watch`

Watch for spec changes and auto-rebuild.

```bash
axiom watch [OPTIONS] SPEC_PATH
```

| Argument | Description |
|----------|-------------|
| `SPEC_PATH` | Path to .axiom file or directory to watch |

| Option | Description |
|--------|-------------|
| `--verify/--no-verify` | Verify after build (default: yes) |
| `--clear/--no-clear` | Clear screen on rebuild (default: yes) |

**Examples:**

```bash
# Watch all specs
axiom watch specs/

# Watch single spec
axiom watch specs/validate_email.axiom

# Watch without verification (faster)
axiom watch specs/ --no-verify
```

### `axiom score`

Check spec completeness and quality.

```bash
axiom score [OPTIONS] SPEC_PATH
```

| Argument | Description |
|----------|-------------|
| `SPEC_PATH` | Path to .axiom file or directory |

| Option | Description |
|--------|-------------|
| `--detailed` | Show detailed breakdown |
| `--json` | Output as JSON |

**Examples:**

```bash
# Score a single spec
axiom score specs/validate_email.axiom

# Score all specs
axiom score specs/

# Get detailed breakdown
axiom score specs/validate_email.axiom --detailed
```

**Output:**

```
validate_email: 85% complete
████████░░ Examples: 4/5 recommended
██████████ Invariants: 2 properties
Missing: error case for empty string
```

### `axiom explain`

Show human-readable explanation of a spec.

```bash
axiom explain SPEC_PATH
```

Displays:
- Spec metadata and purpose
- Function signature
- Examples with expected outputs
- Invariants
- Dependencies

### `axiom stats`

Show project statistics and self-hosting metrics.

```bash
axiom stats [OPTIONS]
```

| Option | Description |
|--------|-------------|
| `--detailed` | Show detailed breakdown |

Displays:
- Total specs count
- Lines of spec vs generated code
- Self-hosting percentage
- Cache statistics

### `axiom lint`

Check spec for issues and best practices.

```bash
axiom lint [OPTIONS] SPEC_PATH
```

| Option | Description |
|--------|-------------|
| `--fix` | Auto-fix fixable issues |

**Examples:**

```bash
# Check for issues
axiom lint specs/validate_email.axiom

# Auto-fix issues
axiom lint specs/validate_email.axiom --fix

# Lint all specs
axiom lint specs/
```

### `axiom infer`

Generate spec from existing Python code.

```bash
axiom infer [OPTIONS] PYTHON_FILE
```

| Option | Description |
|--------|-------------|
| `--function NAME` | Specific function to infer (optional) |
| `--output DIR` | Output directory for specs |
| `--include-source` | Include source code in spec |

**Examples:**

```bash
# Infer specs for all functions in a file
axiom infer src/utils/helpers.py

# Infer spec for specific function
axiom infer src/utils/helpers.py --function validate_email
```

### `axiom new`

Create a new spec from template.

```bash
axiom new [OPTIONS] [TEMPLATE] NAME
```

| Argument | Description |
|----------|-------------|
| `TEMPLATE` | `function` (default), `fastapi`, `validator` or `transformer` |
| `NAME` | Name for the new spec |

| Option | Description |
|--------|-------------|
| `-d, --description TEXT` | Description for the spec |
| `-o, --output-dir DIR` | Output directory (default: `specs/`) |
| `-f, --force` | Overwrite an existing file |

**Examples:**

```bash
# Create new function spec
axiom new validate_password

# Create FastAPI endpoint spec
axiom new fastapi create_user
```

### `axiom infer-all`

Infer specs for every public function in a directory of Python files.

```bash
axiom infer-all <source_dir> [-o DIR] [--include-source] [--force] [--dry-run]
```

### `axiom create`

Generate a spec from a natural-language description. Calls a model.

```bash
axiom create "<description>" [-n NAME] [-o PATH] [--build] [--verify]
```

`--verify` implies `--build`. Review the generated spec: its examples come from a model, not from you.

### `axiom decompose`

Break a larger requirement into several specs with dependencies. Calls a model.

```bash
axiom decompose "<requirement>" [-o DIR] [--dry-run] [--build]
axiom decompose --file requirements/auth.md
```

### `axiom build-all`

Generate code for several targets from one spec.

```bash
axiom build-all <spec_path> [-t TARGET]... [-o DIR] [-f]
```

`-t` can be repeated, for example `-t python:function -t typescript:function`. The default is every supported target.

### `axiom diff`

Detect generated code that was edited by hand, by comparing it with the cache. Exits 1 if any file differs.

```bash
axiom diff <spec_path> [--show-diff] [-q]
```

### `axiom sync`

Suggest spec changes that match edits made to generated code.

```bash
axiom sync <spec_path> [--apply] [--show-code-diff]
```

Without `--apply`, nothing is written.

### `axiom cache`

Manage the generation cache.

```bash
axiom cache COMMAND
```

#### `axiom cache list`

List cached generations.

```bash
axiom cache list [OPTIONS]
```

| Option | Description |
|--------|-------------|
| `--spec NAME` | Filter by spec name |

#### `axiom cache clear`

Clear cached generations.

```bash
axiom cache clear [OPTIONS]
```

| Option | Description |
|--------|-------------|
| `--spec NAME` | Clear only for specific spec |
| `--yes` | Skip confirmation prompt |

#### `axiom cache stats`

Show cache statistics.

```bash
axiom cache stats
```

### `axiom provenance`

View generation provenance logs.

```bash
axiom provenance COMMAND
```

#### `axiom provenance show`

Show recent provenance entries.

```bash
axiom provenance show [OPTIONS] [SPEC_NAME]
```

| Option | Description |
|--------|-------------|
| `--since DATE` | Show entries since date |
| `--action ACTION` | Filter by action type |
| `-n, --limit N` | Max entries (default: 20) |

#### `axiom provenance history`

Show full history for a spec.

```bash
axiom provenance history SPEC_NAME
```

#### `axiom provenance stats`

Show provenance statistics.

```bash
axiom provenance stats
```

#### `axiom provenance clear`

Clear provenance log.

```bash
axiom provenance clear [OPTIONS]
```

| Option | Description |
|--------|-------------|
| `--yes` | Skip confirmation |

### Adversarial review

`axiom verify <spec> --adversarial` adds a second pass after the spec's own checks. A model reads the spec and the code and proposes inputs it expects to break the code. Axiom runs every proposed input and counts only those whose output violates an invariant `check`. The model's opinion is never the verdict.

```bash
axiom verify specs/clamp.axiom --adversarial
axiom verify specs/clamp.axiom --adversarial --adversarial-model <model>
axiom build specs/clamp.axiom --adversarial   # retry generation on any confirmed counterexample
```

- A confirmed counterexample fails verification.
- An input on which the code raises is listed but not judged, since the spec may intend the exception.
- An input that does not match the parameter names and declared types is not run.
- The spec needs at least one invariant with a `check`, and must be a Python function spec.
- `axiom build --adversarial` also reviews code reused from the cache, and records the review in the ledger.
- It cannot be combined with `--sandboxed`, `--local-only` or `--no-verify`.
- With `--model`, the reviewer uses the same model unless `adversarial_model` is set.
- An input that does not finish within `call_timeout_seconds`, or that kills the worker process, fails the review.

Settings under `[verification]` in `axiom.toml`: `adversarial` (default `false`), `adversarial_model` (defaults to the generation model) and `adversarial_candidates` (default `10`).

### Cross-vendor verification

```bash
axiom verify specs/my_spec.axiom --cross-vendor --cross-vendor-model <provider/model-name>
axiom build specs/my_spec.axiom --cross-vendor
```

A model from a different vendor than the one that wrote the code reads the spec, and only the spec, and writes test cases: an input and the output it expects. Each test is run against the code.

- A test the code does not pass, or does not finish within `call_timeout_seconds`, fails verification.
- A disagreement means the code is wrong, the independent model misread the spec, or the spec leaves the case open. Add the case to the spec's examples to settle it.
- A test whose expected output breaks an invariant `check`, or disagrees with one of the spec's examples, is thrown out and not run.
- The model must come from another vendor. An Anthropic model is refused, including one hosted by another provider.
- Write the model as LiteLLM takes it, `provider/model-name`, and set that provider's API key in its usual environment variable.
- `axiom build --cross-vendor` tests the final code, including code reused from the cache. Disagreements are not fed back into generation.
- Python function specs only, one spec at a time. It cannot be combined with `--sandboxed`, `--local-only` or `--no-verify`.
- It can run together with `--adversarial`; both results go into one ledger entry.

Settings under `[verification]` in `axiom.toml`: `cross_vendor` (default `false`), `cross_vendor_model` (no default) and `cross_vendor_tests` (default `10`).

---

### `axiom constitution`

The constitution, `.axiom/constitution.yaml`, holds rules every build must obey. A spec says what code should do; the constitution says how the code is allowed to do it, and how well a spec must be written before it is built.

```bash
axiom constitution init            # Write a starter file
axiom constitution check           # Check all specs and their generated code
axiom constitution check specs/my_spec.axiom
```

```yaml
generation:
  banned_calls: [eval, exec, os.system]   # "os.system" matches however it was imported
  banned_imports: [subprocess, pickle]     # also covers submodules
  banned_patterns: []                      # text that may not appear in the code
  require_type_hints: true
  require_docstrings: false
  max_function_length: 60

spec:
  min_examples: 2
  require_invariants: false                # at least one invariant with a 'check'
  min_completeness_score: 0.6              # see 'axiom score'
```

- With no file there are no rules. Every rule is off unless set.
- Code that breaks a rule fails `axiom verify`. Code that breaks `banned_calls`, `banned_imports` or `banned_patterns` is also not run; code that breaks only the other rules is run, so the report covers every check.
- `axiom build`, `axiom build-all` and `axiom watch` will not write or cache code that breaks a rule, including with `--no-verify`. Cached code that breaks a rule is not reused; the code is generated again.
- `axiom verify --sandboxed` checks the rules before the sandbox runs anything.
- A spec that breaks a spec rule is refused before any model is called.
- The rules are given to the model that writes the code. When verification is on, a violation is fed back into the retry loop; with `--no-verify`, and in `build-all`, there is no retry and the build fails.
- A misspelt, repeated or invalid rule is an error; it is never ignored.
- The ledger records the hash of the constitution that was in force.
- `axiom constitution check` reads code and does not run it. It covers `generated/<name>.py` and the per-target files `build-all` writes under `generated/<language>/`.
- The rules are checked on the Python syntax tree. For other targets only `banned_patterns` is checked.
- Import scopes are not tracked: if a name is imported with two meanings in one file, a call through it is checked against both.
- This is a policy check and not a sandbox: code can reach a banned function indirectly, for example through `getattr`.

#### Quality gate and exemptions

Every problem verification can report has a severity. The same file says how many of each a spec may have and still pass, and which specs may break a rule for a limited time.

| Severity | Findings |
|----------|----------|
| critical | An example fails or does not run, verification cannot complete, the code is not valid, or `banned_calls`, `banned_imports` or `banned_patterns` is broken |
| high | An invariant fails, or the adversarial review breaks one |
| medium | A cross-vendor test disagrees, a performance limit is missed, `require_type_hints` is broken, or a rule under `spec` is not met |
| low | `require_docstrings` or `max_function_length` is broken |

```yaml
gate:
  max_high: 0      # findings of each severity a spec may have and still pass
  max_medium: 0
  max_low: 0

exemptions:
  - spec: parse_config             # the spec's name
    rule: max_function_length      # a rule above, or: examples, invariants,
                                   # adversarial, cross_vendor, performance
    reason: One long match statement; splitting it is planned
    expires: 2027-03-31            # the last day it applies
```

- With no `gate` section every allowance is 0, so any finding fails the spec, as before.
- Critical findings have no allowance. They can only be exempted.
- An allowance covers a severity as a whole: with `max_low: 2`, three low findings fail the spec and all three are reported.
- An exemption needs a reason and an expiry date. After that date the finding counts again and its message says the exemption expired.
- An exemption for `banned_calls`, `banned_imports` or `banned_patterns` lets that spec's code run.
- Exempted findings do not use up an allowance.
- Allowances and exemptions apply everywhere the rules do: `axiom verify`, the build commands with or without `--no-verify`, and `axiom constitution check`.
- A pass with tolerated or exempted findings always lists them under "Quality gate", and the ledger records how many there were.

#### Passed, failed, not verified

Every verification report gives one of three outcomes:

| Outcome | Meaning |
|---------|---------|
| `✓ PASSED` | Nothing blocked the spec and at least one check ran |
| `✗ FAILED` | A finding blocked the spec |
| `⊘ NOT VERIFIED` | Nothing failed, but no check ran, so nothing is known about the code |

Below the results, "Not assessed" lists what was asked for but never checked, with the reason: an invariant with no `check` expression, checks turned off in `axiom.toml`, a spec with no examples, constitution rules that do not apply to the target, or checks skipped because a constitution rule kept the code from running.

```
✓ clamp_percent — PASSED
  2/2 examples | 1/2 invariants (1 skipped)
  Not assessed (1):
    - invariant 'Never surprises the caller': it has no 'check' expression, so nothing can test it
```

- NOT VERIFIED exits 0. `min_examples` and `require_invariants` under `spec:` in the constitution fail a spec that does not define checks. They do not fail a spec whose checks are defined but turned off.
- `axiom verify <dir>` counts specs with no generated code separately as not verified, and fails if any spec could not be verified because of an error.
- The ledger records how many items were not assessed, and marks an entry where no check ran with ⊘.

### `axiom mcp-server`

Start a Model Context Protocol server on stdio, so a coding agent can check code against specs while it works.

```bash
axiom mcp-server [--root DIR]

# Claude Code
claude mcp add axiom -- axiom mcp-server
```

| Tool | What it does |
|------|--------------|
| `axiom_verify_function` | Runs a spec's examples and invariants, the constitution and the quality gate against code. Reports passed, failed or not verified, each failure, and what was not assessed |
| `axiom_check_invariant` | Tests one invariant, from the spec or given as an expression, and returns a counterexample if it finds one |
| `axiom_score_spec` | Scores how completely a spec pins down behaviour |
| `axiom_suggest_spec` | Drafts a spec from Python code. Writes nothing |

- Code can be passed as text or as a path. The two verification tools check the spec's generated file when neither is given; `axiom_suggest_spec` needs one of them. Every file read must be inside `--root` (default: the current directory).
- The two verification tools run the code being checked in a worker process with a deadline. Code that breaks a banned-call, banned-import or banned-text rule of the constitution is not run.
- HTTP endpoint specs are refused and a performance limit is reported as not assessed, because both would run in the server's own process. Use `axiom verify` for them.
- A check through the server leaves the findings `axiom verify` offered for a decision as they are.
- No tool calls a model. If the project turns on the adversarial review or cross-vendor verification, the result lists them as not assessed.
- Nothing is written to the ledger. Run `axiom verify` to record a result.

### `axiom hook`

Check the files a spec covers each time a coding agent writes one, without the agent having to ask. Works with Claude Code's hooks.

Installing the hook does not by itself check every file. A spec covers `generated/<name>.py`; code elsewhere is checked only once it is mapped to a spec (below). A file no spec covers gets no check at all unless `check_all_python` is on, and then only the banned-rule check.

```bash
axiom hook install [--root DIR] [--command "uv run axiom hook run"]
axiom hook run [--root DIR]      # called by Claude Code, with the event on stdin
```

`axiom hook install` adds two entries to `.claude/settings.json`, for the Write, Edit and MultiEdit tools. It keeps the file's other settings and hooks, and running it again replaces its own entries.

**Before a write**, the call is refused, with the reason given to the agent, when:

- the new text of a file a spec covers breaks a `banned_calls`, `banned_imports` or `banned_patterns` rule of the constitution. Exemptions and the gate's allowances apply as they do in `axiom verify`;
- the file is the verification ledger or the decisions file. The ledger is written by `axiom verify` and `axiom build`; a false positive is accepted by a person with `axiom decisions accept`.

**After a write**, the hook verifies and hands any failure back to the agent:

- a code file is verified against every spec that covers it: examples, invariants, constitution and quality gate;
- a spec file is parsed, checked against the constitution's spec rules, and its code is verified against it. If they now disagree, the agent is told to rebuild or correct the spec;
- a run that verified nothing is reported to the agent as NOT VERIFIED, with what was not assessed, and does not stop it. So is a spec with no code yet, and a pass that left a check out, such as a performance limit;
- the hook answers within 100 seconds. If verification has not finished by then, it is stopped and the write is reported as NOT VERIFIED.

A spec covers `generated/<name>.py`. To cover code that lives elsewhere, map it in `axiom.toml`:

```toml
[hook]
check_all_python = false   # true: refuse banned calls, imports and text in any Python file an agent writes

[hook.code]
"src/utils/parse_config.py" = "specs/parse_config.axiom"
"src/pricing/summary.py" = ["specs/saving.axiom", "specs/saving_line.axiom"]   # several functions, one file
```

- No model is called and nothing is written to the ledger. Run `axiom verify` to record a result.
- Verification runs the written code in a worker process with a deadline, as `axiom verify` does. HTTP endpoint specs are not run and a performance limit is not timed; both are reported as not assessed.
- A syntax error is not refused before the write, since a series of edits may pass through one. In a file a spec covers it fails the check after the write. In a file checked only through `check_all_python` it is not reported at all.
- If the constitution cannot be read, a write it would apply to is refused until it is fixed, and the check after a write shows the error to the user. If `axiom.toml` cannot be read, the hook shows the error to the user and does not block the agent.
- The hook sees only the Write, Edit and MultiEdit tools. A file changed by a shell command is not checked. In CI, `axiom verify specs/` and `axiom diff specs/` cover generated files; for mapped code, run `axiom verify specs/parse_config.axiom --code src/utils/parse_config.py` for each mapping.
- Per-target files that `build-all` writes under `generated/<language>/` are not covered.

### `axiom drift`

Show which specs and code no longer match what was last verified. Reads the ledger; runs nothing and calls no model.

```bash
axiom drift [SPEC_DIR] [--json] [--strict]
```

| Status | Meaning |
|--------|---------|
| verified | This exact spec and code passed their last verification, under the constitution now in force |
| drift | The spec, the code or the constitution changed since the last pass. The report says which |
| unverified | Never verified, or the last verification of this spec and code failed or ran no check |
| unimplemented | A spec with no code, or a file mapped under `[hook.code]` that does not exist |
| undocumented | A Python file in `generated/` with no spec |

- Exits 1 if anything has drifted, is unverified, or is a spec that cannot be read. `--strict` also fails on unimplemented and undocumented. Exits 2 if the ledger fails its integrity check, since every status rests on it.
- `--json` prints the same report for CI, with what changed and when the deciding verification was recorded.
- It differs from `axiom diff`, which compares generated code with the build cache. `axiom drift` compares with the last verification, so it also notices a changed spec or constitution, and it works for code mapped under `[hook.code]`.
- It needs the ledger. Commit `.axiom/ledger.jsonl`; without it every spec and code pair is unverified.
- With `enable_ledger = false`, `axiom verify` records nothing new, but drift still reads the entries already in the ledger. A pair that matches an old pass stays verified. A pair that has changed stays drift until the ledger is on again and a new result is recorded.
- A spec is compared by its parsed content, so comments and formatting do not count. Code is compared byte for byte.
- Drift means "changed since verified", not "wrong". Run `axiom verify` to find out and to record the new result.
- Python targets only. Files under `generated/<language>/` are not looked at.

### `axiom approve`

Approve a spec as it is now, so that code verified against it counts.

```bash
axiom approve SPEC_FILE --reason "Why this version is right" [--by NAME] [--yes]
axiom approve --status [SPEC_FILE]
```

| Option | Description |
|--------|-------------|
| `--reason` | Why this version of the spec is right. Required to approve |
| `--by` | Who is approving. Defaults to your login |
| `--yes` | Do not ask for confirmation |
| `--status` | List each spec and whether its current version is approved |

Before recording, the command lists every check this version removed or altered since the last approved one, then asks for confirmation.

Approval is enforced only when `axiom.toml` has:

```toml
[approval]
required = true
```

With that set:

- `axiom verify` exits 1 when the checks pass against a spec that is not approved.
- `axiom drift` reports the spec and its code as `unapproved` and exits 1.
- Each ledger entry records whether the spec was approved.

Notes:

- A change to a spec's content withdraws its approval. A comment or reformat does not.
- Listed as loosened: an example removed or given a different input or expected output, an invariant removed, an invariant's check changed or dropped. Adding checks is not listed.
- Approvals are stored in `.axiom/approvals.jsonl`. Commit it, and require review of changes to it (for example with CODEOWNERS). It is a record, not a signature: review is what protects it.
- The command refuses to run from a coding agent's shell (when `CLAUDECODE` or `AXIOM_AGENT` is set).

### `axiom speckit`

Bring a [GitHub Spec Kit](https://github.com/github/spec-kit) project under Axiom's checks. No model is called.

```bash
axiom speckit import [DIRECTORY] [--feature NAME] [--dry-run] [--json]
axiom speckit status [DIRECTORY] [--json]
```

`import` reads `specs/<feature>/spec.md` and `tasks.md`. For every Python file a task names, each public module-level function gets a draft spec in `specs/<feature>/axiom/`, and the file is mapped to its specs under `[hook.code]` in `axiom.toml`.

| Option | Description |
|--------|-------------|
| `--feature` | Import one feature, by its directory name under `specs/` |
| `--dry-run` | Show what would be written, write nothing |
| `--json` | Print the plan as JSON |

What a draft holds:

- The interface, from the function's signature and annotations.
- Examples from its doctests. None are invented.
- A return-type invariant where the annotation gives one.
- Tags `speckit`, `speckit:<feature>` and `speckit:US<n>` for each user story whose task names the file.
- That story's acceptance scenarios, copied into the intent as text. They are not checked.

What is listed as not converted, with the reason: acceptance scenarios, requirements and success criteria (prose), constitution principles (prose), classes, files named in `tasks.md` that do not exist, features without `tasks.md`.

After importing, write the scenarios into the drafts as examples, then verify each one against its code:

```bash
axiom verify specs/001-discount-codes/axiom/apply_discount.axiom --code src/pricing/discount.py
```

`status` judges each feature's specs against the ledger, as `axiom drift` does, and runs nothing:

```text
✗ 001-discount-codes — Discount Codes
    2 user stories, 3 scenarios, 3 requirements (1 need clarification), 5/6 tasks done
    ✓ verified      specs/001-discount-codes/axiom/apply_discount.axiom (src/pricing/discount.py) [US1]: matches its last verification, which passed
        checks 1 example(s), 2 invariant(s).
    ? unverified    specs/001-discount-codes/axiom/saving.axiom (src/pricing/summary.py) [US2]: never verified
        checks 0 example(s), 2 invariant(s). No example yet, so no scenario is checked.
```

Exit codes for `status`: 0 when every feature has specs and all are verified, 1 otherwise, 2 if the ledger fails its integrity check.

Notes:

- Existing spec files are not overwritten. Importing again drafts only what is new.
- If a code file is already listed under `[hook.code]`, the import does not edit that line; it tells you which spec to add to it.
- A user story is linked to a spec by its tag only. Nothing checks that the function implements the story.

### `axiom decisions`

Accept findings that are false positives. The adversarial review and the cross-vendor tests are written by a model, so a finding can be wrong: an input outside the intended domain, or an expectation the spec never stated. Accept it once, with a reason, and it stops failing the spec.

```bash
axiom decisions pending                       # findings from the latest runs that can be accepted
axiom decisions accept <id> --reason "..."    # accept one; --by sets the name recorded
axiom decisions list                          # what is accepted now
axiom decisions revoke <id> --reason "..."    # undo; the finding fails again
```

A failing run prints the id beside each finding that can be accepted:

```
If a finding below is a false positive, accept it so it stops failing the spec:
  3fa1c2d4e5b6  Invariant 'Result is within 0..100' (check: 0 <= output <= 100) failed for input {'value': -5}: the code returned -5
  axiom decisions accept <id> --reason "why it is acceptable"
```

- Decisions are appended to `.axiom/decisions.jsonl`. Commit it, and review changes to it like code.
- A decision is tied to the finding, not the code: the spec, the check, the input, and the invariant check or expected result. Regenerated code that trips the same finding stays accepted. A different input, or a changed invariant, is a new finding.
- Accepted findings are listed under "Quality gate" on every run, with who accepted them, when and why. They do not use up a gate allowance.
- Only adversarial counterexamples and disputed cross-vendor tests can be accepted. For a failing example, invariant, performance limit or constitution rule, fix the spec or the code, or add a constitution exemption.
- An input the code never returns from cannot be accepted.
- The first characters of an id are enough (at least 6).

### `axiom ledger`

Inspect the verification ledger. `axiom verify` and `axiom build <spec>` append one entry per verification to `.axiom/ledger.jsonl`. Each entry holds the spec hash, the code hash, the per-check counts and the hash of the previous entry.

```bash
axiom ledger COMMAND
```

#### `axiom ledger show`

Show recorded verifications, most recent first.

```bash
axiom ledger show
axiom ledger show --spec validate_email -n 5
```

#### `axiom ledger verify`

Check that no entry was edited, removed or reordered. Exits non-zero if the chain is broken, and prints the head hash when it is intact.

```bash
axiom ledger verify
```

The chain cannot detect a truncated tail or a full rewrite on its own. Commit the ledger, or record the head hash somewhere else, to cover that.

Set `enable_ledger = false` under `[verification]` in `axiom.toml` to turn recording off.

---

### `axiom doctor`

Check system configuration and dependencies.

```bash
axiom doctor
```

Checks:
- Python version
- Required packages
- API key configuration
- Project structure

### `axiom lsp`

Start the Language Server Protocol server for IDE integration.

```bash
axiom lsp
```

Used by the VS Code extension for:
- Syntax highlighting
- Auto-completion
- Diagnostics
- Hover information

## Configuration

Settings in `axiom.toml`:

```toml
[project]
name = "my-project"
spec_dir = "specs"
generated_dir = "generated"

[generation]
default_model = "claude-sonnet-4-20250514"
temperature = 0.0
max_retries = 3

[verification]
run_examples = true
run_invariants = true
hypothesis_max_examples = 100
call_timeout_seconds = 10.0  # deadline for each call into generated code
enable_ledger = true          # record every verification in .axiom/ledger.jsonl
adversarial = false           # run the adversarial review on every verify
cross_vendor = false          # run cross-vendor verification on every verify

[security]
enable_secret_scan = true
local_only = false
```

## Environment Variables

| Variable | Description |
|----------|-------------|
| `ANTHROPIC_API_KEY` | Anthropic API key (required) |
| `AXIOM_MODEL` | Override default model |
| `AXIOM_CACHE_DIR` | Override cache directory |
