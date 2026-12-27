import { AxiomMark } from "./axiom-logo"
import { Github } from "lucide-react"

const REPO = "https://github.com/RCOLKITT/Axiom"

const footerLinks = {
  Product: [
    { label: "What it checks", href: "#checks" },
    { label: "Where it runs", href: "#where" },
    { label: "Changelog", href: `${REPO}/blob/main/CHANGELOG.md` },
    { label: "PyPI", href: "https://pypi.org/project/axiom-spec/" },
  ],
  Docs: [
    { label: "Getting started", href: `${REPO}/blob/main/docs/getting-started.md` },
    { label: "Spec format", href: `${REPO}/blob/main/docs/spec-format.md` },
    { label: "CLI reference", href: `${REPO}/blob/main/docs/cli-reference.md` },
    { label: "Architecture", href: `${REPO}/blob/main/docs/architecture.md` },
  ],
  Project: [
    { label: "Source", href: REPO },
    { label: "Issues", href: `${REPO}/issues` },
    { label: "What a second model caught", href: `${REPO}/blob/main/docs/blog/what-a-second-model-caught.md` },
    { label: "MIT License", href: `${REPO}/blob/main/LICENSE` },
  ],
}

export function SiteFooter() {
  return (
    <footer className="border-t border-border bg-card/50">
      <div className="container mx-auto px-4 py-12 md:px-6 md:py-16">
        <div className="grid gap-8 md:grid-cols-2 lg:grid-cols-5">
          <div className="lg:col-span-2">
            <div className="flex items-center gap-2">
              <AxiomMark className="h-8 w-8 text-foreground" />
              <span className="text-lg font-semibold">Axiom</span>
            </div>
            <p className="mt-4 max-w-xs text-sm text-muted-foreground">
              Checks AI-written code against executable specs, and keeps the record.
            </p>
            <div className="mt-6 flex items-center gap-4">
              <a
                href={REPO}
                target="_blank"
                rel="noopener noreferrer"
                aria-label="Axiom on GitHub"
                className="text-muted-foreground transition-colors hover:text-foreground"
              >
                <Github className="h-5 w-5" />
              </a>
            </div>
          </div>

          {Object.entries(footerLinks).map(([category, links]) => (
            <div key={category}>
              <h4 className="mb-4 text-sm font-semibold">{category}</h4>
              <ul className="space-y-3">
                {links.map((link) => (
                  <li key={link.label}>
                    <a
                      href={link.href}
                      className="text-sm text-muted-foreground transition-colors hover:text-foreground"
                    >
                      {link.label}
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>

        <div className="mt-12 flex flex-col items-center justify-between gap-4 border-t border-border pt-8 md:flex-row">
          <p className="text-sm text-muted-foreground">
            &copy; {new Date().getFullYear()} Axiom. MIT licensed.
          </p>
          <p className="text-sm text-muted-foreground">Built by Vaspera Capital</p>
        </div>
      </div>
    </footer>
  )
}
