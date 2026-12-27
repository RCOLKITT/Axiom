"use client"

import { useState } from "react"
import { cn } from "@/lib/utils"

const specCode = `axiom: "0.1"

metadata:
  name: clamp
  version: "1.0.0"
  description: "Clamp a value within a range"
  target: "python:function"

intent: |
  Clamp a numeric value to be within a specified range.
  If value is below min, return min. If above max, return max.
  Otherwise return the value unchanged.

interface:
  function_name: clamp
  parameters:
    - { name: value,   type: float, description: "The value to clamp" }
    - { name: min_val, type: float, description: "Minimum allowed value" }
    - { name: max_val, type: float, description: "Maximum allowed value" }
  returns:
    type: float
    description: "Clamped value"

examples:
  - name: within_range
    input: { value: 5.0, min_val: 0.0, max_val: 10.0 }
    expected_output: 5.0
  - name: above_max
    input: { value: 15.0, min_val: 0.0, max_val: 10.0 }
    expected_output: 10.0
  # four more in the full spec

invariants:
  - description: "Output is within range (when min <= max)"
    check: "input['min_val'] > input['max_val'] or
            input['min_val'] <= output <= input['max_val']"`

const buggyCode = `# Written by an agent. Looks fine. One branch is missing.
def clamp(value: float, min_val: float, max_val: float) -> float:
    if value < min_val:
        return min_val
    return value`

const failedOutput = `$ axiom verify specs/clamp.axiom

✗ clamp — FAILED
  4/6 examples | 0/1 invariants
  Duration: 100ms

  Failures:
    [Example] above_max: Expected 10.0, got 15.0
    [Example] negative_range: Expected -5.0, got 0.0
    [Invariant] Output is within range (when min <= max)
                Counterexample: {'value': 1.0, 'min_val': 0.0, 'max_val': 0.0}
Error: Verification failed`

const passedOutput = `$ axiom verify specs/clamp.axiom

✓ clamp — PASSED
  6/6 examples | 1/1 invariants
  Duration: 512ms

$ axiom ledger verify
✓ Ledger intact: 2 entries`

type Tab = "spec" | "code" | "failed" | "passed"

const tabs: { id: Tab; label: string; badge?: string }[] = [
  { id: "spec", label: "clamp.axiom" },
  { id: "code", label: "clamp.py", badge: "agent-written" },
  { id: "failed", label: "verify", badge: "failed" },
  { id: "passed", label: "verify", badge: "after the fix" },
]

const content: Record<Tab, string> = {
  spec: specCode,
  code: buggyCode,
  failed: failedOutput,
  passed: passedOutput,
}

export function SpecPreview() {
  const [activeTab, setActiveTab] = useState<Tab>("spec")

  return (
    <section id="how-it-works" className="py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mx-auto max-w-5xl">
          <div className="mb-12 text-center">
            <h2 className="text-3xl font-bold md:text-4xl">See it in action</h2>
            <p className="mt-4 text-muted-foreground">
              A real spec, a plausible bug, and what Axiom prints for each.
            </p>
          </div>

          <div className="overflow-hidden rounded-lg border border-border bg-card shadow-2xl">
            <div
              role="group"
              aria-label="Example files"
              className="flex items-center gap-1 overflow-x-auto border-b border-border bg-secondary/50 px-4"
            >
              {tabs.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  aria-pressed={activeTab === tab.id}
                  onClick={() => setActiveTab(tab.id)}
                  className={cn(
                    "relative whitespace-nowrap px-4 py-3 text-sm font-medium transition-colors",
                    activeTab === tab.id
                      ? "text-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  )}
                >
                  {tab.label}
                  {tab.badge && (
                    <span className="ml-2 rounded bg-accent/20 px-1.5 py-0.5 text-xs text-accent">
                      {tab.badge}
                    </span>
                  )}
                  {activeTab === tab.id && (
                    <span className="absolute bottom-0 left-0 right-0 h-0.5 bg-accent" />
                  )}
                </button>
              ))}
            </div>

            <div className="overflow-auto" aria-live="polite">
              <pre className="p-6 text-sm leading-relaxed">
                <code className="font-mono text-muted-foreground">{content[activeTab]}</code>
              </pre>
            </div>
          </div>

          <div className="mt-8 flex flex-wrap items-center justify-center gap-4 text-sm text-muted-foreground">
            <span className="rounded-full border border-border bg-card px-4 py-2">
              A person approves the spec
            </span>
            <Arrow />
            <span className="rounded-full border border-border bg-card px-4 py-2">
              Anyone writes the code
            </span>
            <Arrow />
            <span className="rounded-full border border-border bg-card px-4 py-2">
              Axiom runs it and records the result
            </span>
          </div>
        </div>
      </div>
    </section>
  )
}

function Arrow() {
  return (
    <svg
      className="h-6 w-6 text-accent"
      fill="none"
      viewBox="0 0 24 24"
      stroke="currentColor"
      aria-hidden="true"
    >
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M14 5l7 7m0 0l-7 7m7-7H3" />
    </svg>
  )
}
