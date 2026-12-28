"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import { Loader2, Play, RotateCcw, Square, Wand2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

const SPEC = `axiom: "0.1"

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
  - name: below_min
    input: { value: -5.0, min_val: 0.0, max_val: 10.0 }
    expected_output: 0.0
  - name: above_max
    input: { value: 15.0, min_val: 0.0, max_val: 10.0 }
    expected_output: 10.0
  - name: negative_range
    input: { value: 0.0, min_val: -10.0, max_val: -5.0 }
    expected_output: -5.0

invariants:
  - description: "Output is within range (when min <= max)"
    check: "input['min_val'] > input['max_val'] or input['min_val'] <= output <= input['max_val']"
`

const BUGGY = `# Written by an agent. Looks fine. One branch is missing.
def clamp(value: float, min_val: float, max_val: float) -> float:
    if value < min_val:
        return min_val
    return value
`

const FIXED = `def clamp(value: float, min_val: float, max_val: float) -> float:
    if value < min_val:
        return min_val
    if value > max_val:
        return max_val
    return value
`

const DEADLINE_MS = 30_000
const LOAD_DEADLINE_MS = 120_000

type Failure = { name: string; message?: string | null; expected: string; actual: string }
type Invariant = { description: string; check?: string; counterexample?: unknown; message?: string }
type Report = {
  spec: string
  outcome: string
  examples: { passed: number; total: number }
  invariants: { passed: number; total: number }
  failed_examples: Failure[]
  failed_invariants: Invariant[]
  findings: { rule: string; severity: string; message: string }[]
  not_assessed: { what: string; reason: string }[]
  error?: string
}
type Draft = { specs: { name: string; content: string; warnings: string[] }[] }
type Engine = "idle" | "loading" | "ready" | "failed"
type Reply = { ok: boolean; result?: unknown; error?: string; ms: number }
type Ended = "stopped" | "slow-load" | "deadline" | "load-failed"

// The bridge sends a number JavaScript cannot hold exactly as {"$number": text}.
// Show that text bare; a real string keeps its quotes.
function show(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(show).join(", ")}]`
  if (value && typeof value === "object") {
    const entries = Object.entries(value)
    if (entries.length === 1 && entries[0][0] === "$number") return String(entries[0][1])
    const fields = entries.map(([key, item]) => `${JSON.stringify(key)}: ${show(item)}`)
    return `{${fields.join(", ")}}`
  }
  return JSON.stringify(value) ?? "undefined"
}

export function LiveDemo() {
  const [spec, setSpec] = useState(SPEC)
  const [code, setCode] = useState(BUGGY)
  const [engine, setEngine] = useState<Engine>("idle")
  const [status, setStatus] = useState("")
  const [version, setVersion] = useState("")
  const [busy, setBusy] = useState(false)
  const [report, setReport] = useState<Report | null>(null)
  const [took, setTook] = useState(0)
  const [problem, setProblem] = useState("")
  const [note, setNote] = useState("")

  const worker = useRef<Worker | null>(null)
  const ready = useRef<Promise<void> | null>(null)
  const waiting = useRef(new Map<number, (reply: Reply) => void>())
  const nextId = useRef(1)
  // Counts changes to the spec or the code. A reply is shown only if it has not moved.
  const revision = useRef(0)
  const abort = useRef<(() => void) | null>(null)
  const abandonLoad = useRef<(() => void) | null>(null)

  const stop = useCallback(() => {
    worker.current?.terminate()
    worker.current = null
    ready.current = null
    // Settle a load that was still waiting, so nothing is left pending.
    abandonLoad.current?.()
    abandonLoad.current = null
    waiting.current.clear()
  }, [])

  useEffect(() => stop, [stop])

  const load = useCallback((): Promise<void> => {
    if (ready.current) return ready.current
    setEngine("loading")
    setStatus("Starting")
    const created = new Worker("/axiom-demo/worker.js")
    worker.current = created
    ready.current = new Promise<void>((resolve, reject) => {
      abandonLoad.current = () => reject(new Error("stopped"))
      created.onmessage = (event: MessageEvent) => {
        const message = event.data
        if (message.type === "progress") setStatus(message.text)
        if (message.type === "ready") {
          abandonLoad.current = null
          setVersion(message.version)
          setEngine("ready")
          resolve()
        }
        if (message.type === "failed") {
          setEngine("failed")
          setProblem(`Axiom could not be loaded in this browser: ${message.error}`)
          stop()
          reject(new Error(message.error))
        }
        if (message.type === "result") {
          waiting.current.get(message.id)?.(message)
          waiting.current.delete(message.id)
        }
      }
      created.onerror = (event) => {
        setEngine("failed")
        setProblem(`Axiom could not be loaded in this browser: ${event.message}`)
        stop()
        reject(new Error(event.message))
      }
    })
    return ready.current
  }, [stop])

  const call = useCallback(
    async (operation: string, payload: Record<string, string>): Promise<Reply | null> => {
      const asked = revision.current
      setBusy(true)
      setProblem("")
      const timers: ReturnType<typeof setTimeout>[] = []
      const outcome = await new Promise<Reply | Ended>((resolve) => {
        abort.current = () => resolve("stopped")
        const loading = setTimeout(() => resolve("slow-load"), LOAD_DEADLINE_MS)
        timers.push(loading)
        let loaded: Promise<void>
        try {
          loaded = load()
        } catch (error) {
          // The browser refused to start a worker at all.
          stop()
          setEngine("failed")
          setProblem(
            `Axiom could not be loaded in this browser: ${error instanceof Error ? error.message : String(error)}`,
          )
          resolve("load-failed")
          return
        }
        loaded.then(
          () => {
            // Loading is done: only the call's own deadline applies from here.
            clearTimeout(loading)
            const id = nextId.current++
            timers.push(setTimeout(() => resolve("deadline"), DEADLINE_MS))
            waiting.current.set(id, resolve)
            worker.current?.postMessage({ id, operation, payload })
          },
          () => resolve("load-failed"),
        )
      })
      timers.forEach(clearTimeout)
      abort.current = null
      setBusy(false)
      if (typeof outcome === "string") {
        if (outcome === "load-failed") return null
        stop()
        setEngine("idle")
        if (outcome === "deadline") {
          setProblem(
            `Stopped after ${DEADLINE_MS / 1000} seconds. The code may loop without ending. Axiom was shut down and will reload on the next run.`,
          )
        }
        if (outcome === "slow-load") {
          setProblem(
            `Axiom did not finish loading in ${LOAD_DEADLINE_MS / 1000} seconds. Check the connection and try again.`,
          )
        }
        return null
      }
      // The spec or the code changed while this ran: the answer is for other text.
      if (revision.current !== asked) return null
      if (!outcome.ok) setProblem(outcome.error ?? "The call failed.")
      return outcome
    },
    [load, stop],
  )

  const changed = () => {
    revision.current += 1
    setReport(null)
    setProblem("")
    setNote("")
  }

  const verify = async () => {
    setReport(null)
    const reply = await call("verify", { spec_text: spec, code })
    if (reply?.ok) {
      setReport(reply.result as Report)
      setTook(reply.ms)
    }
  }

  const draft = async () => {
    setReport(null)
    const reply = await call("draft", { code })
    if (reply?.ok) {
      const first = (reply.result as Draft).specs[0]
      revision.current += 1
      setSpec(first.content)
      setNote(`Drafted a spec for ${first.name}. Review it, then verify.`)
    }
  }

  const preset = (next: string) => {
    changed()
    setSpec(SPEC)
    setCode(next)
  }

  const passed = report?.outcome === "passed"
  // Failed examples and invariants are listed on their own; show only the other findings.
  const otherFindings = (report?.findings ?? []).filter(
    (finding) => !/^(example|invariant) '/.test(finding.message),
  )
  const editor =
    "h-80 w-full resize-y bg-transparent p-4 font-mono text-xs leading-relaxed text-foreground outline-none focus-visible:ring-1 focus-visible:ring-accent"

  return (
    <section id="try-it" className="border-t border-border py-20 md:py-28">
      <div className="container mx-auto px-4 md:px-6">
        <div className="mx-auto max-w-5xl">
          <div className="mb-10 text-center">
            <span className="mb-4 block text-sm font-medium uppercase tracking-wider text-accent">
              Try It
            </span>
            <h2 className="text-3xl font-bold md:text-4xl">Run Axiom here, in your browser</h2>
            <p className="mx-auto mt-4 max-w-2xl text-muted-foreground">
              This is Axiom's own verifier, not a mock-up. It runs on your device: the spec and
              the code you type are not sent anywhere. Edit either one and verify.
            </p>
          </div>

          <div className="mb-4 flex flex-wrap items-center gap-2">
            <span className="mr-1 text-sm text-muted-foreground">Start from:</span>
            <Button variant="outline" size="sm" onClick={() => preset(BUGGY)}>
              Code with a bug
            </Button>
            <Button variant="outline" size="sm" onClick={() => preset(FIXED)}>
              Fixed code
            </Button>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="overflow-hidden rounded-lg border border-border bg-card">
              <label
                htmlFor="demo-spec"
                className="block border-b border-border bg-secondary/50 px-4 py-2 text-sm font-medium"
              >
                Spec
              </label>
              <textarea
                id="demo-spec"
                value={spec}
                onChange={(event) => {
                  changed()
                  setSpec(event.target.value)
                }}
                spellCheck={false}
                autoCapitalize="off"
                autoCorrect="off"
                className={editor}
              />
            </div>
            <div className="overflow-hidden rounded-lg border border-border bg-card">
              <label
                htmlFor="demo-code"
                className="block border-b border-border bg-secondary/50 px-4 py-2 text-sm font-medium"
              >
                Code (Python)
              </label>
              <textarea
                id="demo-code"
                value={code}
                onChange={(event) => {
                  changed()
                  setCode(event.target.value)
                }}
                spellCheck={false}
                autoCapitalize="off"
                autoCorrect="off"
                className={editor}
              />
            </div>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-3">
            <Button onClick={verify} disabled={busy} className="gap-2">
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
              Verify
            </Button>
            <Button variant="outline" onClick={draft} disabled={busy} className="gap-2">
              <Wand2 className="h-4 w-4" />
              Draft a spec from this code
            </Button>
            {busy ? (
              <Button variant="ghost" onClick={() => abort.current?.()} className="gap-2">
                <Square className="h-4 w-4" />
                Stop
              </Button>
            ) : (
              <Button variant="ghost" onClick={() => preset(BUGGY)} className="gap-2">
                <RotateCcw className="h-4 w-4" />
                Reset
              </Button>
            )}
            <span className="text-sm text-muted-foreground" role="status" aria-live="polite">
              {engine === "idle" && "The first run downloads Python and Axiom, about 15 MB."}
              {engine === "loading" && `${status}…`}
              {engine === "ready" && (busy ? "Running…" : note || `Axiom ${version} is loaded.`)}
            </span>
          </div>

          <div aria-live="polite">
            {problem && (
              <p className="mt-6 whitespace-pre-wrap rounded-lg border border-destructive/50 bg-destructive/10 p-4 font-mono text-sm">
                {problem}
              </p>
            )}

            {report && (
              <div
                className={cn(
                  "mt-6 rounded-lg border p-6",
                  passed ? "border-accent/50 bg-accent/5" : "border-destructive/50 bg-destructive/5",
                )}
              >
                <p className="font-mono text-lg font-semibold">
                  {passed ? "✓" : "✗"} {report.spec}: {report.outcome.replace("_", " ").toUpperCase()}
                </p>
                <p className="mt-1 font-mono text-sm text-muted-foreground">
                  {report.examples.passed}/{report.examples.total} examples ·{" "}
                  {report.invariants.passed}/{report.invariants.total} invariants · {took} ms
                </p>

                {report.error && <p className="mt-4 font-mono text-sm">{report.error}</p>}

                {report.failed_examples.length > 0 && (
                  <ul className="mt-4 space-y-1 font-mono text-sm">
                    {report.failed_examples.map((failure) => (
                      <li key={failure.name}>
                        <span className="text-muted-foreground">[Example]</span> {failure.name}:{" "}
                        {failure.message ?? `expected ${failure.expected}, got ${failure.actual}`}
                      </li>
                    ))}
                  </ul>
                )}

                {report.failed_invariants.map((invariant) => (
                  <div key={invariant.description} className="mt-4 font-mono text-sm">
                    <p>
                      <span className="text-muted-foreground">[Invariant]</span>{" "}
                      {invariant.description}
                    </p>
                    {invariant.counterexample !== undefined && (
                      <p className="mt-1 break-words text-muted-foreground">
                        Input that breaks it: {show(invariant.counterexample)}
                      </p>
                    )}
                    {invariant.counterexample === undefined && invariant.message && (
                      <p className="mt-1 break-words text-muted-foreground">{invariant.message}</p>
                    )}
                  </div>
                ))}

                {otherFindings.map((finding) => (
                  <p key={finding.rule + finding.message} className="mt-4 font-mono text-sm">
                    <span className="text-muted-foreground">[{finding.severity}]</span>{" "}
                    {finding.message}
                  </p>
                ))}

                {report.not_assessed.length > 0 && (
                  <div className="mt-5 border-t border-border pt-4 text-sm text-muted-foreground">
                    <p className="font-medium text-foreground">Not assessed in this run</p>
                    <ul className="mt-2 space-y-1">
                      {report.not_assessed.map((item) => (
                        <li key={item.what}>
                          {item.what}: {item.reason}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>

          <p className="mt-6 text-sm text-muted-foreground">
            What this page does not do: it calls no model, so the second-model review is not run,
            and it keeps no record. A run is stopped after {DEADLINE_MS / 1000} seconds. For the
            ledger, approval and drift, install Axiom.
          </p>
        </div>
      </div>
    </section>
  )
}
