# What a second model caught

Axiom verifies its own utility code against 51 specs in `specs/self/`. Every one of them
passed its examples and its property-based invariant tests. On 2026-12-25 we ran the two
model-backed checks over all 51 for the first time against a real model, from a different
vendor than the one that wrote the code.

14 of the 51 specs came back with a finding. This is what happened, including the parts
that are not flattering.

## The setup

- **Code under test:** `generated/*.py`, written earlier by an Anthropic model from the specs.
- **Reviewer:** an OpenAI model (`openai/gpt-5.5`), used for both checks.
- **Adversarial review:** the model reads the spec and the code and proposes inputs it
  expects to break the code. Axiom runs each input. Only an input whose output violates an
  invariant `check` in the spec counts.
- **Cross-vendor verification:** the model reads only the spec and writes test cases. Axiom
  runs each against the code.

In both checks the model's opinion decides nothing. It supplies candidates; execution decides.

Command, per spec:

```bash
axiom verify specs/self/<name>.axiom --adversarial --adversarial-model openai/gpt-5.5 \
  --cross-vendor --cross-vendor-model openai/gpt-5.5
```

## The numbers

| | |
|---|---|
| Specs | 51, all passing examples and invariants beforehand |
| Model calls | 100 |
| Wall time | 1,550 s (about 30 s per spec) |
| Tokens | 71,095 in, 118,873 out |
| Adversarial inputs proposed | 463, across 47 specs |
| ...that broke an invariant when run | 59, in 7 specs |
| ...that held | 361 |
| ...that raised an exception (reported, not judged) | 43 |
| Cross-vendor tests written | 493, across 50 specs |
| ...the code agreed with | 467 |
| ...the code disagreed with | 18, in 10 specs |
| ...that contradicted the spec's own invariants (thrown out) | 8, in 1 spec |
| Specs with at least one finding | 14 |

Adversarial review ran on 47 specs, not 51: two specs have no invariant with a `check`, so
there was nothing to judge an input against, and on two the model's reply was malformed
JSON. Cross-vendor verification missed one spec for the same reason. Axiom reported each of
these as "did not run" and failed the command; none was counted as a pass. After the fix
described below, the three malformed-reply specs were rerun and the checks ran.

Every run is in `.axiom/ledger.jsonl`, hash-chained. `axiom ledger verify` checks it.

## What it found

We reproduced these by hand after the run.

**Real bugs in the code**

- `compare_versions`: `1.0.0-alpha.2` sorts *after* `1.0.0-alpha.10`. Pre-release numbers
  are compared as text. The spec's own anti-symmetry invariant caught it once the model
  supplied the input. A version with build metadata (`1.0.0+build.1`) raises `ValueError`.
- `topological_sort`: a node that lists the same dependency twice
  (`{"a": [], "b": ["a", "a"]}`) is reported as a cycle.
- `parse_function_signature`: a default value containing a comma, such as
  `text: str = 'a:b,c'`, is split into two parameters.
- `extract_code`: a closing fence with no newline before it, or a language tag in capitals
  (` ```Python `), leaves the fence markers in the output.
- `lerp`: at the largest floats, `t=0` returns `nan` instead of `start`.

**The code breaks an invariant the spec states**

- `camel_to_snake`: "no consecutive underscores" fails when the input already has them
  (`foo__Bar` gives `foo__bar`).
- `normalize_path`: "no double slashes" fails for a leading `//`.
- `indent_text`: "same number of lines" fails when the prefix itself contains a newline.
- `sanitize_filename`: "not empty unless input empty" fails for `/` with an empty replacement.

For these four, either the code or the invariant is wrong. That is a decision about the
spec, and a person has to make it. The point is that the question had never been asked.

**The spec leaves the case open**

`format_type_annotation`, `normalize_type`, `format_example` and `snake_to_camel` each got
tests where a careful reader of the spec expected one answer and the code gave another
(`int|str` versus `int | str`, for one). Nothing in the spec settles it.

**One false positive**

`compute_spec_hash`: the model's test expected a SHA-256 value for a single space that is
simply wrong. The code's value is correct. A model cannot compute a hash in its head. We
accepted the finding with that reason (`axiom decisions accept`), which is recorded in
`.axiom/decisions.jsonl`, then revoked and re-accepted it to exercise both paths.

So: of 14 specs with findings, 13 point at something real in the code or the spec, and 1
was the model's mistake. In `compare_versions` the model also wrote 8 tests that
contradicted the spec's own invariants; Axiom discarded those instead of reporting them.

## Why the existing checks missed all of it

The examples covered the cases the author thought of. The property tests generate inputs
from the parameter types, and random strings almost never look like `1.0.0-alpha.10` or
contain `__` next to a capital letter. A model that reads the code looks for the input the
code mishandles. That is a different search, and here it found different things.

## What broke in Axiom itself

The first live call failed. So did the second.

1. `--adversarial-model` with another vendor's model did not work: the review always went
   through the Anthropic client and asked for an Anthropic key.
2. Current OpenAI models reject `temperature: 0.0`. Axiom now retries without it.
3. 3 of the first 100 replies were malformed JSON, and the check did not run. Axiom now asks
   once more before giving up.

All three had passed their unit tests, which mock the model. They are fixed, with tests.

## What this does not show

- One reviewer model, one run. Model output varies; a second run will propose different
  inputs and may find more or fewer.
- The 51 specs are small pure functions. This says nothing yet about larger code.
- The reviewer and the test writer were the same model. Using two would be more independent.
- We have not fixed the bugs listed above. Regenerating the code is the next step, and the
  findings stay failed in the ledger until then.
- We did not record cost in currency, only tokens.

## Reproduce it

```bash
export OPENAI_API_KEY=...
axiom verify specs/self/compare_versions.axiom \
  --adversarial --adversarial-model openai/<model> \
  --cross-vendor --cross-vendor-model openai/<model>
axiom ledger verify
axiom decisions pending
```
