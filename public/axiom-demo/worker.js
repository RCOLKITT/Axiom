// Runs Axiom itself, under Pyodide, off the page's main thread.
// The page ends this worker if a call runs past its deadline.
const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.28.3/full/"

let bridge = null

async function start() {
  const say = (text) => self.postMessage({ type: "progress", text })
  say("Downloading the Python runtime")
  importScripts(PYODIDE + "pyodide.js")
  const pyodide = await self.loadPyodide({ indexURL: PYODIDE })
  say("Loading packages")
  await pyodide.loadPackage(["micropip", "pydantic", "pyyaml"])
  const base = new URL("pkg/", self.location.href)
  const names = await (await fetch(new URL("manifest.json", base))).json()
  const micropip = pyodide.pyimport("micropip")
  // deps false: everything the model-free checks import is in pkg/ or loaded above.
  await micropip.install.callKwargs(
    names.map((name) => new URL(name, base).href),
    { deps: false },
  )
  say("Starting Axiom")
  const source = await (await fetch(new URL("bridge.py", self.location.href))).text()
  pyodide.FS.writeFile("/home/pyodide/axiom_bridge.py", source)
  bridge = pyodide.pyimport("axiom_bridge")
  self.postMessage({ type: "ready", version: bridge.version() })
}

const started = start().catch((error) => {
  const text = String(error && error.message ? error.message : error).trim()
  self.postMessage({ type: "failed", error: text.split("\n").pop() })
})

self.onmessage = async (event) => {
  await started
  if (!bridge) return
  const { id, operation, payload } = event.data
  const began = performance.now()
  const reply = JSON.parse(bridge.run(operation, JSON.stringify(payload)))
  self.postMessage({ type: "result", id, ms: Math.round(performance.now() - began), ...reply })
}
