import { Button } from "@/components/ui/button"
import { ArrowRight, Github } from "lucide-react"

const REPO = "https://github.com/RCOLKITT/Axiom"

const steps = `pip install axiom-spec

axiom init

# draft a spec for each function in a file you already have
axiom infer src/pricing.py

# check that file against one of the drafted specs, and record the result
axiom verify specs/apply_discount.axiom --code src/pricing.py`

export function CTASection() {
  return (
    <section id="install" className="border-t border-border py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mx-auto max-w-2xl text-center">
          <h2 className="text-3xl font-bold md:text-4xl">Try it on one function</h2>
          <p className="mt-4 text-muted-foreground">
            Python 3.12 or newer. Verifying needs no API key. Generating code from a spec needs
            an Anthropic key.
          </p>

          <div className="mt-8 overflow-hidden rounded-lg border border-border bg-card text-left">
            <pre className="overflow-x-auto p-6 text-sm leading-relaxed">
              <code className="font-mono text-muted-foreground">{steps}</code>
            </pre>
          </div>

          <div className="mt-8 flex flex-col items-center justify-center gap-4 sm:flex-row">
            <Button size="lg" className="h-12 px-8" asChild>
              <a
                href={`${REPO}/blob/main/docs/getting-started.md`}
                target="_blank"
                rel="noopener noreferrer"
              >
                Getting started guide
                <ArrowRight className="ml-2 h-4 w-4" />
              </a>
            </Button>
            <Button variant="outline" size="lg" className="h-12 px-8" asChild>
              <a href={REPO} target="_blank" rel="noopener noreferrer">
                <Github className="mr-2 h-4 w-4" />
                Source on GitHub
              </a>
            </Button>
          </div>

          <p className="mt-6 text-xs text-muted-foreground">MIT licensed. No account, no telemetry.</p>
        </div>
      </div>
    </section>
  )
}
