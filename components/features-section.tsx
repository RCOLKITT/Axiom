import { Bot, FileCheck, GitCompare, ScrollText, ShieldCheck, Swords } from "lucide-react"

const features = [
  {
    icon: FileCheck,
    title: "Examples and invariants",
    description:
      "Every example in the spec is run. For a function, each invariant that has a check is tested with generated inputs, and a failure comes back as a small input that breaks it. An invariant Axiom could not test, such as one without a check or one on an HTTP endpoint, is reported as not assessed.",
  },
  {
    icon: Swords,
    title: "A second model attacks",
    description:
      "Another model proposes inputs it expects to break the code, or writes tests from the spec alone. Axiom runs each one. Only an observed failure counts.",
  },
  {
    icon: ShieldCheck,
    title: "Rules checked without a model",
    description:
      "A constitution file bans calls, imports and patterns across the project. Code that breaks a safety rule is not run at all.",
  },
  {
    icon: GitCompare,
    title: "Approval and drift",
    description:
      "A pass can be tied to the spec version a person approved. Remove an invariant, or edit the code after it passed, and the status changes.",
  },
  {
    icon: ScrollText,
    title: "A record you can audit",
    description:
      "Each verification is appended to a hash-chained ledger in your repository. Editing or deleting an entry breaks the chain.",
  },
  {
    icon: Bot,
    title: "Honest results",
    description:
      "PASSED, FAILED or NOT VERIFIED, with a list of what was not assessed. A run where no check executed is never reported as a pass.",
  },
]

export function FeaturesSection() {
  return (
    <section id="checks" className="border-t border-border py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mb-16 text-center">
          <p className="mb-4 text-sm font-medium uppercase tracking-wider text-accent">
            What It Checks
          </p>
          <h2 className="text-3xl font-bold md:text-4xl">Verification in layers</h2>
          <p className="mx-auto mt-4 max-w-2xl text-muted-foreground">
            Everything except the second-model review runs on your machine with no model and no
            API key. The second-model review is optional.
          </p>
        </div>

        <div className="mx-auto grid max-w-5xl gap-8 md:grid-cols-2 lg:grid-cols-3">
          {features.map((feature) => (
            <div
              key={feature.title}
              className="group rounded-lg border border-border bg-card p-6 transition-colors hover:border-accent/50"
            >
              <div className="mb-4 inline-flex rounded-md border border-border bg-secondary p-2.5">
                <feature.icon className="h-5 w-5 text-accent" />
              </div>
              <h3 className="mb-2 font-semibold">{feature.title}</h3>
              <p className="text-sm leading-relaxed text-muted-foreground">{feature.description}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}
