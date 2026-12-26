# Axiom

[![CI](https://github.com/RCOLKITT/Axiom/actions/workflows/ci.yml/badge.svg)](https://github.com/RCOLKITT/Axiom/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/axiom-spec)](https://pypi.org/project/axiom-spec/)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**Verified AI-generated code.**

Axiom compiles `.axiom` specification files into verified Python code using LLMs. Write executable specs with examples and invariants. Axiom generates code, runs every check against it, and records what passed, what failed and what was never checked.

## The Problem

AI-generated code is fast to produce and hard to trust. Generating it is no longer the problem. Knowing whether it is correct is.

## The Solution

```
Traditional:  Prompt → AI Code → Hope it works → Debug forever
Axiom:        Spec (examples + invariants) → Verified Code → Confidence
```

Every spec includes:
- **Intent**: What the code should do (natural language)
- **Interface**: Typed parameters and return values
- **Examples**: Concrete input/output pairs that must pass
- **Invariants**: Properties verified with property-based testing

## Quick Start

```bash
# Install
pip install axiom-spec

# Set up API key
export ANTHROPIC_API_KEY=your-key-here

# Initialize project
axiom init

# Create and build your first spec
axiom new validate_email
axiom build specs/validate_email.axiom --verify
```

Some features need an optional extra:

```bash
pip install "axiom-spec[cross-vendor]"   # cross-vendor verification, or an adversarial reviewer from another vendor
pip install "axiom-spec[fastapi]"        # verifying python:fastapi specs
pip install "axiom-spec[lsp]"            # the language server
pip install "axiom-spec[all]"
```

> **Version note:** this documents 0.2.0. If `pip` installs 0.1.0, the release has not reached PyPI yet; install from GitHub instead:
>
> ```bash
> pip install git+https://github.com/RCOLKITT/Axiom
> ```

## Two Workflows

### 1. Spec-First (New Code)

Write the spec, generate verified code:

```bash
# Create a spec
axiom new calculate_discount

# Edit specs/calculate_discount.axiom with your examples and invariants

# Generate code that passes all assertions
axiom build specs/calculate_discount.axiom --verify

# Check spec quality
axiom score specs/calculate_discount.axiom
```

### 2. Verify Existing Code

Already have AI-generated code? Add a verification layer:

```bash
# Infer a spec from existing code
axiom infer src/utils/parse_config.py --function parse_config

# Review and edit the generated spec
# Add examples that capture expected behavior
# Add invariants for properties you care about

# Verify your existing code passes
axiom verify specs/parse_config.axiom --code src/utils/parse_config.py
```

If verification fails, you found a bug. If it passes, you now have a contract for future changes.

## Example Spec

```yaml
axiom: "0.1"

metadata:
  name: validate_email
  version: 1.0.0
  description: "Validates email addresses"
  target: "python:function"

intent: |
  Takes a string that should be an email address.
  Returns it lowercased if valid, raises ValueError if invalid.

interface:
  function_name: validate_email
  parameters:
    - name: email
      type: str
  returns:
    type: str

examples:
  - name: valid_email
    input: { email: "User@Example.com" }
    expected_output: "user@example.com"

  - name: invalid_email
    input: { email: "not-an-email" }
    expected_output:
      raises: ValueError

invariants:
  - description: "Output is always lowercase"
    check: "output == output.lower()"
```

## Core Commands

| Command | Description |
|---------|-------------|
| `axiom build <spec>` | Generate code from spec, verify it passes |
| `axiom verify <spec>` | Run examples + invariants against code |
| `axiom score <spec>` | Check spec completeness and quality |
| `axiom watch <spec>` | Auto-rebuild on spec changes |

### Build and Verify

```bash
# Generate code
axiom build specs/validate_email.axiom

# Verify separately
axiom verify specs/validate_email.axiom

# Or both at once
axiom build specs/validate_email.axiom --verify
```

### Score Spec Quality

```bash
axiom score specs/validate_email.axiom

# Output:
# validate_email: 85% complete
# ████████░░ Examples: 4/5 recommended
# ██████████ Invariants: 2 properties
# Missing: error case for empty string
```

## What "Verified" Means

A passing run is a claim, so Axiom says exactly what the claim covers.

| Layer | What it does | Command or file |
|-------|--------------|-----------------|
| **Examples and invariants** | Runs the spec's input/output examples and tests each invariant with generated inputs | `axiom verify` |
| **Adversarial review** | A model proposes inputs meant to break the code. Axiom runs them; only an input that actually violates an invariant counts | `axiom verify --adversarial` |
| **Cross-vendor verification** | A model from a different vendor writes tests from the spec alone, without seeing the code | `axiom verify --cross-vendor` |
| **Constitution** | Project-wide rules checked without a model: banned calls and imports, required type hints, minimum examples per spec | `.axiom/constitution.yaml` |
| **Quality gate** | Decides pass or fail from every finding, by severity, with dated exemptions | `gate:` in the constitution |
| **Coverage honesty** | Reports PASSED, FAILED or NOT VERIFIED, and lists everything that was asked for but never checked | every `axiom verify` |
| **False-positive memory** | A person accepts a model-raised finding once, with a reason, and it stops failing the spec | `axiom decisions` |
| **Spec approval** | A person approves a spec version. A changed spec is unapproved, and the checks it removed are named, so failing code cannot pass by deleting its check | `axiom approve` |
| **Spec Kit adapter** | Drafts specs for the code a GitHub Spec Kit feature wrote, lists what it could not convert, and reports which features are verified | `axiom speckit` |
| **Verification ledger** | Appends every result to a hash-chained log that shows if it was edited | `axiom ledger` |

```bash
axiom verify specs/validate_email.axiom --adversarial --cross-vendor
axiom ledger show
axiom ledger verify
```

Examples and property tests are evidence, not proof. For invariants that can be stated formally, `axiom prove` checks them with an SMT solver.

### Inside a Coding Agent

`axiom mcp-server` offers the checks that need no model to any agent that speaks the Model Context Protocol, so code is verified as it is written:

```bash
claude mcp add axiom -- axiom mcp-server
```

`axiom hook install` goes one step further for Claude Code: files a spec covers are checked on every Write and Edit, without the agent having to ask. A write that breaks a banned rule of the constitution is refused before it reaches the disk, and code that fails its spec is handed straight back with the counterexample. A spec covers its generated file; code elsewhere is covered once it is mapped to a spec in `axiom.toml`. Changes made by shell commands are not seen.

```bash
axiom hook install
```

## CI/CD Integration

Add verification to your pipeline:

```yaml
# .github/workflows/verify.yml
name: Verify Specs
on: [push, pull_request]

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - run: pip install git+https://github.com/RCOLKITT/Axiom
      - run: axiom verify specs/
```

If you commit `.axiom/ledger.jsonl`, `axiom drift` is a faster check for every push: it runs nothing and fails when a spec, its code or the constitution has changed since the last recorded pass.

This checks that:
- Every spec's examples and invariants still pass after a code change
- Regenerated code meets the same contract
- The run fails if a spec fails or could not be verified because of an error

A spec whose checks did not run is reported as NOT VERIFIED and does not fail the run on its own. To make missing checks fail, set `min_examples` or `require_invariants` in the constitution.

## All Commands

| Command | Description |
|---------|-------------|
| `axiom init` | Initialize a new project |
| `axiom new <name>` | Create a new spec from template |
| `axiom build <spec>` | Generate code from spec |
| `axiom verify <spec>` | Run verification suite |
| `axiom score <spec>` | Check spec completeness |
| `axiom watch <spec>` | Auto-rebuild on changes |
| `axiom infer <file.py>` | Generate spec from existing code |
| `axiom explain <spec>` | Show human-readable spec summary |
| `axiom lint <spec>` | Check spec for issues |
| `axiom stats` | Show project statistics |
| `axiom cache list/clear` | Manage generation cache |
| `axiom doctor` | Check system configuration |
| `axiom ledger show/verify` | Inspect the verification ledger |
| `axiom constitution init/check` | Manage project-wide rules |
| `axiom decisions pending/accept/revoke` | Accept findings that are false positives |
| `axiom prove <spec>` | Check invariants with an SMT solver |
| `axiom diff <spec>` | Detect hand-edited generated code |
| `axiom drift` | Show what changed since it was last verified |
| `axiom approve` | Approve a spec version; `--status` lists which specs are approved |
| `axiom speckit import` / `status` | Draft specs for a Spec Kit project's code; show which features are verified |
| `axiom mcp-server` | Offer verification to coding agents over MCP |
| `axiom hook install` | Check spec-covered files as a coding agent writes them (Claude Code) |

See [CLI Reference](docs/cli-reference.md) for all options.

## Features

- **Layered verification**: Adversarial review, cross-vendor tests, constitution rules and a quality gate on top of examples and invariants
- **Honest reporting**: NOT VERIFIED is a separate outcome, and every run lists what was not checked
- **Tamper-evident ledger**: Hash-chained record of every verification
- **Property-based testing: Invariants verified with [Hypothesis](https://hypothesis.readthedocs.io/)
- **Multi-target support**: Python functions, FastAPI endpoints, TypeScript
- **Deterministic caching**: Same spec = same code, instant rebuilds
- **Spec inference**: Generate specs from existing Python functions
- **IDE support**: VS Code extension with LSP
- **MCP server**: Coding agents verify code against specs as they write it (`claude mcp add axiom -- axiom mcp-server`)
- **Watch mode**: Auto-rebuild on spec changes
- **Self-hosting**: 51 functions in Axiom itself are spec-driven

## Configuration

Create `axiom.toml` in your project root:

```toml
[project]
name = "my-project"
spec_dir = "specs"
generated_dir = "generated"

[generation]
default_model = "claude-sonnet-4-20250514"
max_retries = 3

[verification]
run_examples = true
run_invariants = true
hypothesis_max_examples = 100
```

## Philosophy

Traditional development treats code as source of truth. Documentation drifts, tests become stale, intent is lost.

Axiom inverts this: **specifications are source of truth**. Code is a verified artifact that can be regenerated anytime. When you change a spec, you change the contract. When you regenerate, the new code has to pass the same checks before it is accepted.

This isn't "AI-assisted coding" — it's verified AI-generated code.

## Status

Axiom is in active development:

- ✅ Pure function generation (Python)
- ✅ FastAPI endpoint generation
- ✅ Property-based verification (Hypothesis)
- ✅ Spec inference from Python
- ✅ TypeScript support
- ✅ IDE integration (VS Code)
- ✅ Self-hosting (51 spec-driven functions)
- ✅ Verification ledger, adversarial review, cross-vendor verification
- ✅ Constitution, quality gate, coverage reporting, false-positive decisions
- ✅ MCP server (stdio)
- ✅ Hook that checks spec-covered files as a coding agent writes them (Claude Code)
- ✅ Drift detection against the ledger (`axiom drift`)
- ✅ Spec approval, so a weakened spec cannot count as verified (`axiom approve`)
- ✅ Spec Kit adapter: draft specs for a Spec Kit project's code, report verified features (`axiom speckit`)

The model-backed reviews are covered by tests with mocked models; treat them as early.

## Documentation

- [Getting Started](docs/getting-started.md) - Installation and first spec
- [Spec Format Reference](docs/spec-format.md) - Complete YAML syntax
- [CLI Reference](docs/cli-reference.md) - All commands and options
- [Architecture](docs/architecture.md) - How the pieces fit together
- [Current Phase](docs/PHASE.md) - What is built, with known limits

## Contributing

Contributions welcome. Open an issue or a pull request. Before submitting, run `uv run pytest`, `uv run mypy src/` and `uv run ruff check src/ tests/`.

## License

MIT License. See [LICENSE](LICENSE) for details.

---

Built by [Vaspera Capital](https://vaspera.com)
