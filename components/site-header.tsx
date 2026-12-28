"use client"

import { Button } from "@/components/ui/button"
import { AxiomLogo } from "./axiom-logo"
import { Github, Menu, X } from "lucide-react"
import { useState } from "react"
import { cn } from "@/lib/utils"

const REPO = "https://github.com/RCOLKITT/Axiom"

const navLinks = [
  { label: "How It Works", href: "#how-it-works" },
  { label: "Try It", href: "#try-it" },
  { label: "What It Checks", href: "#checks" },
  { label: "Where It Runs", href: "#where" },
  { label: "Docs", href: `${REPO}/blob/main/docs/getting-started.md` },
]

export function SiteHeader() {
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)

  return (
    <header className="sticky top-0 z-50 border-b border-border bg-background/80 backdrop-blur-md">
      <div className="container mx-auto flex h-16 items-center justify-between px-4 md:px-6">
        {/* Logo */}
        <a href="/" className="flex items-center">
          <AxiomLogo className="h-7 w-auto text-foreground" />
        </a>

        {/* Desktop nav */}
        <nav className="hidden items-center gap-8 md:flex">
          {navLinks.map((link) => (
            <a
              key={link.label}
              href={link.href}
              className="text-sm text-muted-foreground transition-colors hover:text-foreground"
            >
              {link.label}
            </a>
          ))}
        </nav>

        {/* Desktop CTA */}
        <div className="hidden items-center gap-4 md:flex">
          <a
            href={REPO}
            aria-label="Axiom on GitHub"
            target="_blank"
            rel="noopener noreferrer"
            className="text-muted-foreground transition-colors hover:text-foreground"
          >
            <Github className="h-5 w-5" />
          </a>
          <Button size="sm" asChild>
            <a href="#install">Get started</a>
          </Button>
        </div>

        {/* Mobile menu button */}
        <button
          className="md:hidden"
          aria-label={mobileMenuOpen ? "Close menu" : "Open menu"}
          aria-expanded={mobileMenuOpen}
          onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
        >
          {mobileMenuOpen ? (
            <X className="h-6 w-6" />
          ) : (
            <Menu className="h-6 w-6" />
          )}
        </button>
      </div>

      {/* Mobile menu */}
      <div
        className={cn(
          "border-b border-border bg-background md:hidden",
          mobileMenuOpen ? "block" : "hidden"
        )}
      >
        <nav className="container mx-auto flex flex-col gap-4 px-4 py-4">
          {navLinks.map((link) => (
            <a
              key={link.label}
              href={link.href}
              className="text-sm text-muted-foreground transition-colors hover:text-foreground"
              onClick={() => setMobileMenuOpen(false)}
            >
              {link.label}
            </a>
          ))}
          <div className="flex items-center gap-4 pt-4">
            <a
              href={REPO}
            aria-label="Axiom on GitHub"
              target="_blank"
              rel="noopener noreferrer"
              className="text-muted-foreground transition-colors hover:text-foreground"
            >
              <Github className="h-5 w-5" />
            </a>
            <Button size="sm" className="flex-1" asChild>
              <a href="#install" onClick={() => setMobileMenuOpen(false)}>
                Get started
              </a>
            </Button>
          </div>
        </nav>
      </div>
    </header>
  )
}
