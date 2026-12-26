const places = [
  {
    where: "Inside a coding agent",
    how: "The agent calls Axiom's checks as tools while it works, and a hook verifies spec-covered files as it writes them.",
    command: "axiom mcp-server  ·  axiom hook install",
  },
  {
    where: "In CI",
    how: "Fail the build when code no longer matches its spec, or when a spec changed without approval.",
    command: "axiom verify specs/  ·  axiom drift",
  },
  {
    where: "On code you already have",
    how: "Draft a spec from each function's signature, docstring and doctests. Nothing is executed and no model is called.",
    command: "axiom infer src/module.py  ·  axiom verify SPEC --code src/module.py",
  },
  {
    where: "In a Spec Kit project",
    how: "Draft Axiom specs for the functions a feature's tasks name, then see which features are verified.",
    command: "axiom speckit import  ·  axiom speckit status",
  },
  {
    where: "From a blank spec",
    how: "Write the spec, let a model generate the code, and keep regenerating until every check passes.",
    command: "axiom build spec.axiom --verify",
  },
]

const fits = [
  "Pure functions: parsing, validation, pricing, rules, calculations",
  "Code an agent writes, where nobody reads every line",
  "Logic you have to show someone was checked",
]

const limits = [
  "Python functions and FastAPI endpoints are the main targets. TypeScript is supported; drafting specs from existing code is Python only.",
  "A spec that states little proves little. Axiom scores a spec and reports what it could not assess.",
  "It does not judge UI, infrastructure or code with heavy side effects.",
]

export function ComparisonSection() {
  return (
    <section id="where" className="border-t border-border py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mb-16 text-center">
          <p className="mb-4 text-sm font-medium uppercase tracking-wider text-accent">
            Where It Runs
          </p>
          <h2 className="text-3xl font-bold md:text-4xl">
            One command line tool.
            <br />
            <span className="text-muted-foreground">Five places to put it.</span>
          </h2>
        </div>

        <div className="mx-auto max-w-4xl">
          <div className="overflow-hidden rounded-lg border border-border">
            {places.map((row) => (
              <div
                key={row.where}
                className="grid gap-2 border-b border-border bg-card p-5 last:border-b-0 md:grid-cols-[1fr_2fr] md:gap-6"
              >
                <div className="font-medium">{row.where}</div>
                <div>
                  <p className="text-sm text-muted-foreground">{row.how}</p>
                  <p className="mt-2 font-mono text-xs text-accent">{row.command}</p>
                </div>
              </div>
            ))}
          </div>

          <div className="mt-8 grid gap-6 md:grid-cols-2">
            <div className="rounded-lg border border-accent/30 bg-accent/5 p-6">
              <p className="font-medium">Where it adds the most</p>
              <ul className="mt-3 space-y-2 text-sm text-muted-foreground">
                {fits.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
            <div className="rounded-lg border border-border bg-card/50 p-6">
              <p className="font-medium">What it does not do</p>
              <ul className="mt-3 space-y-2 text-sm text-muted-foreground">
                {limits.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
