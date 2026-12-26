export function CoreInsight() {
  return (
    <section className="relative border-y border-border bg-card/50 py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mx-auto max-w-4xl text-center">
          <p className="mb-4 text-sm font-medium uppercase tracking-wider text-accent">
            The Core Insight
          </p>
          <blockquote className="text-2xl font-semibold leading-relaxed md:text-3xl lg:text-4xl">
            <span className="text-foreground">&ldquo;When a model writes the code,</span>
            <br />
            <span className="text-accent">the spec is what you review.&rdquo;</span>
          </blockquote>
          <p className="mx-auto mt-8 max-w-2xl text-muted-foreground">
            A spec states what the code must do: examples that must pass and properties that must
            always hold. Axiom runs them against the code, whoever wrote it. A model can propose
            an input or write a test, but only a failure Axiom observed by running the code counts.
          </p>
        </div>
      </div>
    </section>
  )
}
