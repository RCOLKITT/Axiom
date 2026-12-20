# Axiom Competitive Battle Plan: Outperforming Tessl, Kiro, and Spec Kit

**Date:** December 2026
**Author:** Strategic analysis from codebase audit, market research, and Vaspera portfolio cross-pollination
**Status:** Actionable — prioritized build plan with competitive justification

---

## Part 1: Where the Market Is Now (December 2026)

### The Competitive Landscape Has Hardened

Since Axiom's North Star PRD was drafted, the spec-driven development category went from "unclaimed" to "contested":

| Player | Funding | Status (Dec 2026) | Key Strength |
|---|---|---|---|
| **Tessl** | $125M, $750M valuation | Framework + Registry. SDD tile v2.0.1. Quality scores (89%). DevCon conference. | Spec Registry ecosystem. Snyk founder's enterprise network. |
| **AWS Kiro** | AWS-funded | GA since May 2026. Killed Amazon Q Developer. v1.0.89+. | SMT solver requirements analysis. AWS distribution. Autonomous mode. MCP Powers marketplace. |
| **GitHub Spec Kit** | GitHub/Microsoft | v1.0.6. 96K+ stars. 200+ contributors. 30 integrations. 91 extensions. | Community size. Agent-agnostic. Microsoft enterprise backing. |
| **Qodo** | $120M total | Qodo 3.0 (Oct 2026). Multi-agent code review. Autonomous regression testing. | #1 on code review benchmarks. Nvidia, Walmart customers. |

**Gartner's position (2026):** "Software engineering leaders must make AI-augmented spec-driven development the operating model." Microsoft adopted SDD internally. DORA found 7.2% decrease in delivery stability post-AI adoption.

### What They DON'T Have (Axiom's Window)

| Capability | Tessl | Kiro | Spec Kit | Qodo | Axiom |
|---|---|---|---|---|---|
| Example-based verification (I/O) | Tests generated, not spec-bound | No | No | Post-hoc | **Built-in** |
| Property-based testing (Hypothesis) | No | Blog-only | No | No | **Built-in** |
| Formal verification (Z3/SMT) | No | Requirements-level only | No | No | **Code-level** |
| Completeness scoring | No | No | No | No | **Built-in** |
| Deterministic content-addressed cache | Unknown | No | No | No | **Built-in** |
| Self-hosting (dogfooding) | Unknown | Lean proofs of harness | N/A | N/A | **4.9%, tested** |
| Cross-vendor adversarial verification | No | No | No | No | **Not yet — build this** |
| Tamper-evident verification ledger | No | No | No | No | **Not yet — build this** |
| Constitution-governed generation | No | Steering files (advisory) | No | No | **Not yet — build this** |
| MCP-native verification server | No | MCP Powers (tools) | No | No | **Not yet — build this** |

**The critical distinction:** Kiro added SMT-based requirements analysis — but it checks whether *specs are consistent*, not whether *generated code satisfies specs*. Axiom checks the code. That's the gap nobody has closed.

---

## Part 2: The Vaspera Advantage — Patterns Nobody Else Has

Your portfolio contains battle-tested patterns from regulated industries (healthcare, fintech, lending) that solve the exact trust problem AI-generated code faces. These are not theoretical — they're running in production in your other products.

### Pattern 1: Independent Verification Module (from VasperaAssurance)

**The idea:** The model that generates code should NOT be the only model that verifies it. Same-vendor blind spots are real.

**How it works in VasperaAssurance:** A *different* LLM vendor authors executable test batteries from the spec, blind to the implementation. A reference-oracle guard proves each test correct before it can fail the code. The verdict is a deterministic process exit code, not a model opinion.

**For Axiom:** After Claude generates code from a spec, optionally send the same spec (not the code) to GPT-4 or Gemini and ask it to generate adversarial test cases and Hypothesis strategies. Run those against the generated code. If the cross-vendor tests find bugs the primary model's tests missed, that's the signal.

**Why this wins:** No competitor can do this. Tessl uses one model. Kiro uses Claude. Spec Kit delegates to whatever agent the user chose. Axiom would be the first tool where *the verifier is structurally independent from the generator*.

### Pattern 2: Antagonist Verifier (from Vaspera Certify / hardening-mcp)

**The idea:** Flip the verification bias. Instead of asking "does this code look correct?", ask "prove this code is WRONG."

**How it works in Certify:** The Antagonist Verifier assumes every finding is a false positive and keeps it only if a second model confirms a concrete vulnerability. Flipping this bias improved their precision from 43% to 86% (F1 from 58 to 81).

**For Axiom:** After generation, run a refutation pass: send the generated code + spec to a model with the prompt "Find an input that makes this function violate the spec. Be adversarial." If the adversary finds a valid counterexample, feed it back into the generation retry loop. If it can't find one, that's stronger evidence of correctness than positive verification alone.

**Why this wins:** Every existing tool does positive verification ("does the code pass the tests?"). Axiom would add negative verification ("can you break the code?"). The combination is fundamentally more trustworthy.

### Pattern 3: Constitution-Governed Generation (from Certify + VasperaMesh)

**The idea:** A machine-readable policy file that governs what generated code is *allowed* to do, enforced deterministically.

**How it works in Certify:** `.vaspera/constitution.yaml` defines risk tolerance levels, path restrictions, banned patterns. If the constitution blocks an operation, it doesn't proceed. Rules are enforced, not advisory.

**For Axiom:** An `.axiom/constitution.yaml` that defines:
```yaml
generation:
  banned_patterns:
    - "eval("
    - "exec("
    - "subprocess.run(shell=True)"
    - "__import__("
  require_type_hints: true
  max_function_length: 50
  require_docstring: false

verification:
  min_examples: 3
  require_invariants: true
  min_completeness_score: 0.7

safety:
  require_ruff_clean: true
  require_mypy_clean: true
  block_on_security_scan: true
```

Constitution violations are build-breaking errors. The spec defines *what* the code should do. The constitution defines *how* it's allowed to do it.

**Why this wins:** Kiro has "steering files" but they're advisory — the agent can ignore them. Tessl has no equivalent. A deterministic constitution that blocks non-conforming code is enterprise-grade governance that no competitor offers.

### Pattern 4: Hash-Chained Verification Ledger (from VasperaAssurance + VasperaMesh)

**The idea:** Every verification result is recorded in a tamper-evident, append-only log that can be audited offline.

**How it works:** Each entry includes `{spec_hash, model, generated_code_hash, verification_result, examples_passed, invariants_passed, prev_entry_hash, timestamp}`. The chain is verifiable without trusting the vendor — anyone can walk the hash links and confirm integrity.

**For Axiom:** After every `axiom build --verify`, append a ledger entry. The ledger proves: "This code was generated from this spec, verified with these results, at this time, by this model, and nobody has retroactively altered the record."

**Why this wins:** For regulated industries (fintech, healthcare, defense), provable verification history is a compliance requirement. No SDD tool offers this. It transforms Axiom from "a dev tool" into "auditable infrastructure for AI-generated code."

### Pattern 5: Drift Detection (from VasperaPM)

**The idea:** Continuously monitor whether generated code still conforms to its spec, surfacing gaps as they develop.

**How VasperaPM does it:** Four mutually exclusive statuses — Verified, Drift, Undocumented, Unimplemented — computed by cross-validating documentation against code.

**For Axiom:**
- **Verified:** Generated code passes all spec examples and invariants
- **Drift:** Spec changed since last build; generated code no longer passes
- **Undocumented:** Code in `generated/` has no matching `.axiom` spec
- **Unimplemented:** Spec exists but `generated/` has no output

An `axiom drift` command and CI step that monitors this continuously. Combined with the verification ledger, it creates a complete lifecycle: generate → verify → monitor → alert on drift → regenerate.

### Pattern 6: MCP-Native Verification Server (from Rebar-MCP)

**The idea:** Package Axiom's verification as an MCP server so it works inside any AI coding tool.

**How Rebar does it:** An MCP server with 23 tools that hooks into Claude Code, Cursor, Windsurf via PreToolCall events. Every code write is intercepted and checked in real-time.

**For Axiom:** An `axiom-mcp` server exposing:
- `axiom_verify_function` — verify a function against its spec in real-time
- `axiom_suggest_spec` — generate a spec from a function the user is writing
- `axiom_check_invariant` — test a specific invariant against code
- `axiom_score_spec` — get completeness score inline

Install with `claude mcp add axiom -- axiom mcp-server`. Now every Claude Code / Cursor / Windsurf user gets live spec verification at the moment of code generation.

**Why this wins:** Tessl, Kiro, and Spec Kit are all file-based workflows. An MCP server makes Axiom a *live layer* inside any editor. The verification doesn't happen after you write code — it happens *as* you write it.

---

## Part 3: The Build Plan (Prioritized)

### Phase 0: Fix What's Broken (Week 1)

| Task | Why | Effort |
|---|---|---|
| Fix 15 failing tests on main | CI is broken. Can't ship with red tests. Either wire the imports or make the tests skip gracefully with `@pytest.mark.xfail(reason="import wiring pending")` | 1 day |
| Ship to PyPI | `pip install axiom-spec` is the last Tier 1 blocker. Everything else depends on it. | 1 day |
| Publish VS Code extension | Add an icon, 3 screenshots, publish to Marketplace | 1 day |

### Phase 1: Adversarial Verification (Weeks 2-4) — THE MOAT

This is the single highest-impact feature. It's what makes Axiom categorically different.

| Task | What | Effort |
|---|---|---|
| **Adversarial Reviewer** | After generation, send code + spec to a second model with refutation-biased prompt. Feed counterexamples back into retry loop. `axiom build --adversarial` | 1 week |
| **Cross-Vendor Verification** | Send spec (not code) to a different LLM provider, have it generate independent test cases, run them against the generated code. `axiom build --cross-verify` | 1 week |
| **Verification Ledger** | Append-only hash-chained JSONL recording every build+verify result. `axiom ledger show`, `axiom ledger verify` | 3 days |
| **Blog: "How Adversarial Verification Caught What Tests Missed"** | Run the adversarial pipeline against your own dogfood specs. Document every real bug it finds. This is the launch content piece. | 2 days |

**Competitive impact:** After this phase, Axiom is the only tool where the verifier is structurally independent from the generator, verification results are tamper-evident, and the system actively tries to break its own output. Nobody else can claim this.

### Phase 2: Constitution + Quality Gates (Weeks 5-7)

| Task | What | Effort |
|---|---|---|
| **Constitution file** | `.axiom/constitution.yaml` with banned patterns, type requirements, length limits. Deterministic enforcement in post-processor. | 3 days |
| **Severity-weighted quality gate** | Critical (example failure) > High (invariant failure) > Medium (type error) > Low (lint). Configurable thresholds. Exemptions with expiry. | 3 days |
| **Coverage honesty** | Distinguish "verified passing" / "verified failing" / "not assessed" in reports. Never report as passing what wasn't actually checked. | 2 days |
| **False-positive memory** | When a human marks a verification failure as acceptable, remember it. Don't re-fail on the same known issue. `.axiom-cache/decisions.jsonl` | 3 days |

### Phase 3: MCP Server + Distribution (Weeks 8-10)

| Task | What | Effort |
|---|---|---|
| **Axiom MCP Server** | Expose verify, score, suggest-spec, check-invariant as MCP tools. stdio + HTTP transports. | 1 week |
| **PreToolCall hook** | Auto-verify when files in `generated/` are modified. Real-time spec conformance in the editor. | 3 days |
| **Spec Kit integration** | Adapter that reads Spec Kit workflow files and routes them through Axiom's verification pipeline. | 3 days |
| **Drift detection** | `axiom drift` command. Four-status model. CI-ready JSON output. | 3 days |

**Competitive impact:** After this phase, Axiom works inside every AI coding tool (Claude Code, Cursor, Windsurf) as a live verification layer, integrates with Spec Kit's 96K-star ecosystem, and monitors spec-code drift continuously.

### Phase 4: Enterprise + Go-to-Market (Weeks 11-16)

| Task | What | Effort |
|---|---|---|
| **Markdown spec format** | Dual-format support (YAML + `.spec.md`). Renders in GitHub PRs. | 1 week |
| **Spec diffing for PRs** | When a spec changes in a PR, show behavioral contract diff. | 1 week |
| **Hosted verification service** | `axiom verify --cloud`. No local API key needed. Shared cache. Team dashboard. | 2 weeks |
| **Confidence calibration** | Per-spec confidence score based on generation history, retry count, Hypothesis results, model agreement. | 3 days |
| **Multi-model consensus** | Generate with 2-3 models, compare results, use agreement as confidence signal. `axiom build --consensus` | 1 week |
| **Self-certification CI gate** | On every Axiom commit, `axiom build + verify` runs against self-specs. Badge in README: "Axiom compiles itself." | 2 days |

---

## Part 4: Positioning and Messaging

### The One-Line Positioning

**Before (current README):** "Verified AI-generated code."

**After:** "The verification layer for AI-generated code — adversarial testing, formal proof, tamper-evident provenance."

### The Category to Own

Don't compete for "Spec-Driven Development" — Tessl, Kiro, and Spec Kit are fighting over that term.

Own: **Verified Specification Development (VSD)**

The distinction:
- **SDD** = specs guide code generation (Tessl, Kiro, Spec Kit)
- **VSD** = specs + examples + invariants + adversarial testing + formal proof + verification ledger PROVE the generated code is correct (Axiom only)

SDD is about workflow. VSD is about guarantees. SDD trusts the AI. VSD verifies the AI.

### Messaging by Audience

| Audience | Message |
|---|---|
| **Individual developers** | "Your AI writes code. Axiom proves it works. Examples, property tests, formal verification — not hope." |
| **Engineering managers** | "Spec completeness scoring tells you which AI-generated functions are well-specified and which are time bombs." |
| **Enterprise/regulated** | "Tamper-evident verification ledger. Constitution-governed generation. Cross-vendor adversarial testing. Auditor-ready." |
| **Tessl/Kiro/Spec Kit users** | "Keep your spec workflow. Add Axiom as the verification layer. `axiom verify` works on any generated code." |

### The Launch Content (in order)

1. **"How Adversarial Verification Caught What Tests Missed"** — the hero blog post. Run cross-vendor verification on your own dogfood specs, document every real bug found. This is the Hacker News piece.

2. **90-second demo video** — edit spec → save → code regenerates → adversarial pass runs → verification ledger entry appears → green checkmarks. Put in README and VS Code Marketplace.

3. **"The Verification Gap in Spec-Driven Development"** — position piece. Show the market landscape table (Tessl/Kiro/Spec Kit/Qodo vs. Axiom on verification depth). Submit as a talk to Tessl's DevCon.

4. **"Axiom Compiles Itself"** — the self-hosting story with real numbers. What specs were written, what the LLM generated, what invariants caught, what the developer experience felt like. 4.9% and growing.

---

## Part 5: Pricing (Updated)

| Tier | Price | What You Get |
|---|---|---|
| **Open Source** | Free forever | CLI, local verification, BYOK for generation, all core features |
| **Pro** | $19/seat/mo | Cross-vendor adversarial verification, MCP server, priority model access |
| **Team** | $49/seat/mo | Hosted verification, shared cache, team dashboard, verification ledger export, Slack notifications |
| **Enterprise** | Custom | SSO/SAML, constitution governance, compliance exports (OSCAL, in-toto), dedicated models, SLA |

**Why $19 not $29 for Pro:** The adversarial verification feature (cross-vendor) requires calling a second LLM provider. The Pro tier covers that compute cost and positions Axiom as accessible while Tessl targets enterprise-only pricing.

---

## Part 6: Risk Matrix

| Risk | Probability | Impact | Mitigation |
|---|---|---|---|
| Tessl ships adversarial verification | Medium | High | Ship first. 4-week head start if you start now. Patent the cross-vendor verification protocol. |
| Kiro extends SMT from requirements to code | High | High | Kiro checks spec consistency; Axiom checks code correctness. Different value. Market them differently. |
| YAML format blocks adoption | High | Medium | Phase 4 adds markdown support. For now, the quickstart mitigates first-impression friction. |
| Multi-model consensus is too slow/expensive | Medium | Low | Make it opt-in (`--consensus`). Default single-model is fast. Consensus is the premium feature. |
| Enterprise sales cycle too long | High | Medium | Open-source first. Pro tier at $19 captures individuals. Enterprise follows usage, not sales calls. |
| Nobody uses MCP server | Medium | Low | The MCP server also works standalone. It's distribution optionality, not a dependency. |

---

## Part 7: 90-Day Milestones

| Week | Milestone | Success Metric |
|---|---|---|
| 1 | Fix tests, ship PyPI, publish VS Code extension | `pip install axiom-spec && axiom quickstart` works. Extension live on Marketplace. |
| 4 | Adversarial verification + verification ledger shipped | `axiom build --adversarial --cross-verify` finds at least 1 real bug in dogfood specs. Ledger verifiable. |
| 7 | Constitution + quality gates + false-positive memory | `.axiom/constitution.yaml` blocks banned patterns. Quality gate configurable. |
| 10 | MCP server + Spec Kit integration + drift detection | `claude mcp add axiom` works. `axiom drift` runs in CI. |
| 13 | Markdown spec format + spec diffing + first hosted service | `.spec.md` files render in GitHub PRs. Hosted verification alpha. |
| 16 | 100 external users. First enterprise design partner. Self-hosting at 10%+. | Measurable adoption. Revenue-ready. |

---

## The Bottom Line

Axiom's codebase is solid (22K lines, 300+ tests, 4.9% self-hosted). The core verification pipeline (examples + Hypothesis + Z3 + completeness scoring) is genuinely unique. What's missing isn't technical quality — it's the features that make verification *trustworthy* and the distribution that gets it in front of developers.

The Vaspera portfolio gives you a 6-12 month head start on features that Tessl, Kiro, and Spec Kit would have to build from scratch:
- **Adversarial cross-vendor verification** (from VasperaAssurance's IVM)
- **Antagonist refutation pass** (from Certify's verifier)
- **Constitution-governed generation** (from Certify + VasperaMesh)
- **Tamper-evident verification ledger** (from VasperaAssurance + VasperaMesh)
- **Drift detection** (from VasperaPM)
- **MCP-native distribution** (from Rebar-MCP)

These patterns are not theoretical — they're battle-tested in regulated industries across your other products. Porting them to Axiom is architecture work, not research.

**The race is:** ship adversarial verification before Tessl adds it. Ship the MCP server before Kiro's Powers ecosystem gets too far ahead. Ship markdown format before YAML becomes the reason developers choose Spec Kit.

The product is ready. The patterns exist. Ship.
