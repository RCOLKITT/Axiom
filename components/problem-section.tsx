const problems = [
  {
    stat: "Self-graded",
    label: "The agent wrote the code and the tests",
    description: "Both pass, and both can be wrong in the same way",
  },
  {
    stat: "Loosened",
    label: "A check was removed to get a pass",
    description: "Nobody saw the invariant disappear",
  },
  {
    stat: "Drifted",
    label: "The code changed after it was verified",
    description: "The last pass no longer describes this file",
  },
  {
    stat: "No record",
    label: "Verified is a claim, not evidence",
    description: "What ran, against which version, with what result?",
  },
]

const run = [
  { value: "51", label: "specs, all passing their examples and invariants" },
  { value: "463", label: "attack inputs proposed by the second model" },
  { value: "59", label: "broke a stated invariant when run" },
  { value: "14", label: "specs ended with a finding" },
]

export function ProblemSection() {
  return (
    <section id="why" className="border-t border-border py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mb-16 text-center">
          <p className="mb-4 text-sm font-medium uppercase tracking-wider text-accent">
            The Problem
          </p>
          <h2 className="text-3xl font-bold md:text-4xl">
            AI writes the code.
            <br />
            <span className="text-muted-foreground">Who checks it, and against what?</span>
          </h2>
        </div>

        <div className="mx-auto grid max-w-4xl gap-px overflow-hidden rounded-lg border border-border bg-border md:grid-cols-2 lg:grid-cols-4">
          {problems.map((problem) => (
            <div key={problem.label} className="flex flex-col bg-card p-6">
              <span className="text-2xl font-bold text-foreground">{problem.stat}</span>
              <span className="mt-2 text-sm font-medium text-foreground">{problem.label}</span>
              <span className="mt-1 text-sm text-muted-foreground">{problem.description}</span>
            </div>
          ))}
        </div>

        <div className="mx-auto mt-12 max-w-4xl">
          <div className="rounded-lg border border-border bg-card/50 p-6 md:p-8">
            <p className="text-center text-sm font-medium text-foreground">
              We ran Axiom on its own code, with a model from another vendor as the reviewer.
            </p>
            <div className="mt-6 grid gap-6 text-center sm:grid-cols-2 lg:grid-cols-4">
              {run.map((item) => (
                <div key={item.label}>
                  <div className="text-3xl font-bold text-accent">{item.value}</div>
                  <div className="mt-1 text-sm text-muted-foreground">{item.label}</div>
                </div>
              ))}
            </div>
            <p className="mt-6 text-center text-sm text-muted-foreground">
              One finding was a false positive: the reviewing model got a hash wrong. One model, one run.{" "}
              <a
                href="https://github.com/RCOLKITT/Axiom/blob/main/docs/blog/what-a-second-model-caught.md"
                target="_blank"
                rel="noopener noreferrer"
                className="text-accent underline-offset-4 hover:underline"
              >
                Read the write-up, with its limits
              </a>
              .
            </p>
          </div>
        </div>
      </div>
    </section>
  )
}
