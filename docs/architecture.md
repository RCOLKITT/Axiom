# Axiom Architecture Overview

## Core Thesis

**Specifications are the source of truth. Code is a compiled artifact.**

Axiom inverts the traditional relationship between specs and code. Instead of writing code and having documentation drift, you write executable specifications and Axiom generates verified code from them.

## System Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                           User Interface                             │
├─────────────────────────────────────────────────────────────────────┤
│  CLI Commands                                                        │
│  ├── axiom init      → Scaffold new project                         │
│  ├── axiom build     → Parse spec → Generate code → Cache           │
│  ├── axiom verify    → Run every check against code, record result  │
│  ├── axiom mcp-server→ The model-free checks, for coding agents     │
│  ├── axiom hook      → Checks on spec-covered files an agent writes │
│  ├── axiom drift     → What changed since it was last verified      │
│  ├── axiom approve   → A person agrees to a version of a spec       │
│  └── axiom speckit   → Draft specs for a Spec Kit project's code    │
└─────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌─────────────────────────────────────────────────────────────────────┐
│                           Core Pipeline                              │
├─────────────────────────────────────────────────────────────────────┤
│                                                                      │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────┐          │
│  │  Spec Parser │───▶│Prompt Builder│───▶│  Generator   │          │
│  │              │    │              │    │              │          │
│  │ YAML → IR    │    │ IR → Prompt  │    │ LLM → Code   │          │
│  └──────────────┘    └──────────────┘    └──────────────┘          │
│         │                                        │                  │
│         │                                        ▼                  │
│         │                              ┌──────────────┐             │
│         │                              │Post-Processor│             │
│         │                              │              │             │
│         │                              │Format + Lint │             │
│         │                              └──────────────┘             │
│         │                                        │                  │
│         ▼                                        ▼                  │
│  ┌──────────────┐                      ┌──────────────┐             │
│  │ Verification │◀─────────────────────│    Cache     │             │
│  │   Harness    │                      │              │             │
│  │              │                      │Content-hash  │             │
│  │Examples+Props│                      │   Storage    │             │
│  └──────────────┘                      └──────────────┘             │
│                                                                      │
└─────────────────────────────────────────────────────────────────────┘
```

## Verification Layers

`axiom verify` runs these in order. Each produces findings; the quality gate decides.

```
Constitution (static, before any code runs)
   │  a banned call, import or pattern stops here: the code is not executed
   ▼
Examples → Invariants (Hypothesis)      worker process with a per-call deadline
Performance limit, HTTP endpoint examples      in-process, no deadline
   ▼
Adversarial review (optional, model proposes inputs; only a violated invariant counts)
   ▼
Cross-vendor verification (optional, another vendor's model writes tests from the spec)
   ▼
Quality gate: accepted false positives set aside → exemptions → severity allowances
   ▼
Outcome: PASSED | FAILED | NOT VERIFIED, plus what was not assessed
   ▼
Ledger: one hash-chained entry per verification (.axiom/ledger.jsonl)
```

## Module Responsibilities

### `src/axiom/spec/` — Spec Parsing

| Module | Responsibility |
|--------|----------------|
| `models.py` | Pydantic models for spec IR (intermediate representation) |
| `parser.py` | YAML parsing → Pydantic models, strict validation |
| `resolver.py` | Dependency resolution between specs |
| `composition.py` | Spec inheritance (`extends`) |

### `src/axiom/codegen/` — Code Generation

| Module | Responsibility |
|--------|----------------|
| `prompt_builder.py` | Construct LLM prompts from spec IR |
| `generator.py` | Call LLM, extract code, handle retries |
| `post_processor.py` | Format code, add imports, lint |

### `src/axiom/verify/` — Verification

| Module | Responsibility |
|--------|----------------|
| `harness.py` | Orchestrate all verification layers |
| `example_runner.py` | Execute I/O examples against generated code |
| `property_runner.py` | Run Hypothesis property-based tests |
| `strategies.py` | Map spec types to Hypothesis strategies |
| `isolation.py`, `_worker.py` | Run generated code in a worker process with a per-call deadline |
| `adversarial.py` | Model proposes breaking inputs; Axiom runs them and keeps only real violations |
| `cross_vendor.py` | A model from another vendor writes tests from the spec alone |
| `coverage.py` | Decide PASSED / FAILED / NOT VERIFIED and list what was not assessed |
| `ledger.py` | Append-only, hash-chained record of every verification |
| `formal.py` | Check invariants with an SMT solver (`axiom prove`) |
| `reporter.py` | Format and display verification results |

### Top-level modules — Policy

| Module | Responsibility |
|--------|----------------|
| `constitution.py` | Project-wide rules in `.axiom/constitution.yaml`, checked without a model |
| `gate.py` | Severity of each finding, allowances, exemptions; the pass/fail decision |
| `decisions.py` | Findings a person accepted as false positives (`.axiom/decisions.jsonl`) |
| `approval.py` | Which spec version a person approved, and what a change loosened (`.axiom/approvals.jsonl`) |
| `hook.py` | Answers a coding agent's write events: refuse a banned write, verify after a write |
| `drift.py` | Compares specs and code with the ledger: verified, drift, unverified, unimplemented, undocumented |

### `src/axiom/speckit/` — Spec Kit Adapter

| Module | Responsibility |
|--------|----------------|
| `reader.py` | Read a Spec Kit project: stories, scenarios, requirements, tasks, constitution principles |
| `importer.py` | Draft a spec per function in the files a feature's tasks name; map code to specs. No model call |
| `status.py` | Per feature, the drift status of its Axiom specs |

### `src/axiom/mcp/` — MCP Server

| Module | Responsibility |
|--------|----------------|
| `server.py` | JSON-RPC over stdio: initialize, tools/list, tools/call |
| `tools.py` | Verify, check one invariant, score a spec, draft a spec. No model calls, no ledger writes |

### `src/axiom/cache/` — Caching

| Module | Responsibility |
|--------|----------------|
| `store.py` | Read/write cached generated code |
| `keys.py` | Compute cache keys from spec + config |

### `src/axiom/cli/` — Command Line Interface

| Module | Responsibility |
|--------|----------------|
| `main.py` | Click app root, command registration |
| `init_cmd.py` | `axiom init` — scaffold new project |
| `build_cmd.py` | `axiom build` — generate code from spec |
| `verify_cmd.py` | `axiom verify` — run verification suite |
| `ledger_cmd.py`, `constitution_cmd.py`, `decisions_cmd.py`, `approve_cmd.py`, `speckit_cmd.py`, `mcp_cmd.py`, `hook_cmd.py`, `drift_cmd.py` | The commands for the modules above |

Other packages: `security/` (secret scan, provenance), `sandbox/` (Docker or subprocess execution), `scoring/`, `infer/`, `lint/`, `evolution/`, `escape/`, `targets/` (Python, TypeScript), `lsp/`.

## Data Flow: `axiom build`

1. **Parse**: Load `.axiom` file → YAML → Pydantic `SpecModel`
2. **Cache Check**: Compute cache key, check for hit
3. **Prompt Build**: Convert `SpecModel` → structured LLM prompt
4. **Generate**: Call LLM API, extract code from response
5. **Post-Process**: Format with ruff, add imports
6. **Verify** (if `--verify`): Constitution, examples, invariants, optional model reviews, quality gate. A failure feeds the next generation attempt
7. **Cache Store**: Save to `.axiom-cache/` with content-hash key
8. **Write Output**: Save to `generated/`

## Data Flow: `axiom verify`

1. **Parse**: Load `.axiom` file → `SpecModel`
2. **Load Code**: Read the generated file from `generated/`
3. **Constitution**: Check the spec and code against project rules. Code that breaks a safety rule is not run
4. **Run Examples**: For each example, call the function in a worker process, compare output
5. **Run Invariants**: For each invariant with `check`, run Hypothesis
6. **Model Reviews** (if asked): Adversarial review, cross-vendor verification
7. **Gate**: Set aside accepted false positives, apply exemptions and allowances, decide
8. **Report**: PASSED, FAILED or NOT VERIFIED, with everything that was not assessed
9. **Record**: Append the result to the ledger

## Key Design Decisions

### Why Pydantic for Spec IR?
- Strict validation with clear error messages
- Automatic serialization (spec → JSON for cache keys)
- Type hints propagate through the codebase
- Easy to extend as spec format evolves

### Why Separate Build and Verify?
- Verification works on any code in `generated/`, not just freshly built
- Allows manual testing of hand-edited code before committing to spec changes
- Enables `axiom verify --watch` for development workflows

### Why Content-Hash Caching?
- Cache key = `hash(spec + target + model + axiom_version)`
- Any change to inputs invalidates cache automatically
- No manual cache management needed
- Portable across machines (deterministic)

### Why Hypothesis for Invariants?
- Property-based testing catches edge cases examples miss
- Automatic shrinking finds minimal failing inputs
- Well-maintained, widely used in Python ecosystem
- Integrates cleanly with pytest

### Why Does the Model Never Decide?
- A model proposing an input, or writing a test, is a source of candidates
- Axiom runs each one; only an executed, observed failure is a finding
- A person can accept a finding as a false positive, with a reason that is kept

### Why NOT VERIFIED?
- A run where no check executed is not a pass
- Reporting it separately, with the list of what was not assessed, keeps "verified" meaningful

### Why Approve Specs?
- Verification proves code against a spec, so whoever can edit the spec can turn a failure into a pass
- With approval required, a pass counts only against the version a person approved
- A change is reported with the checks it removed or altered, which is what a reviewer needs to see

### Why a Hash-Chained Ledger?
- Each entry includes the hash of the one before, so an edit or deletion is detectable
- It can be committed, giving a reviewable history of what was verified and how

## Error Handling Strategy

All errors inherit from `AxiomError` base class:

```python
class AxiomError(Exception):
    """Base class for all Axiom errors."""
    pass

class SpecParseError(AxiomError):
    """Raised when a spec file cannot be parsed."""
    def __init__(self, message: str, file_path: str, line: int | None = None):
        self.file_path = file_path
        self.line = line
        super().__init__(f"{file_path}:{line}: {message}" if line else f"{file_path}: {message}")

class GenerationError(AxiomError):
    """Raised when code generation fails."""
    pass

class VerificationError(AxiomError):
    """Raised when verification fails."""
    pass
```

Every error message tells the user:
1. What went wrong
2. Where it happened (file, line if applicable)
3. What to do about it

## Configuration Hierarchy

1. **Defaults**: Built into Axiom
2. **`axiom.toml`**: Project-level config
3. **Spec metadata**: Per-spec overrides
4. **CLI flags**: Runtime overrides

Example precedence for model selection:
```
CLI --model flag > spec metadata.model > axiom.toml default_model > built-in default
```
