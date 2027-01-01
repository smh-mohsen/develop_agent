/* TinyASR recognition worker (single-thread WebAssembly).
 *
 * Adapted from the upstream demo worker (dkaraush/tinyasr web/index.html
 * at commit ded454fb, Apache-2.0 — see LICENSE-tinyasr.txt next to this
 * file; the bundled tinyasr.wasm / tinyasr-relaxed.wasm builds are from
 * the same project under the same license), reduced to the single-thread
 * build: the multithreaded variants need COOP/COEP headers, which this
 * local UI deliberately does not send. All session logic (streaming
 * pass, full-context second pass, Silero VAD, end of turn) lives in the
 * library; this only moves bytes and JSON. Audio never leaves the
 * device: samples arrive from the page and only transcript events go
 * back.
 *
 * Protocol (main -> worker):
 *   {type:'init', wasm, vad}        -> {type:'ready'}
 *   {type:'model', buf}             -> {type:'loaded'}
 *   {type:'start', session}         begin a session (lang 'fa')
 *   {type:'audio', x, session}      16 kHz mono samples
 *   {type:'stop', session}          -> final events, then {type:'stopped'}
 * Events echo their session so the page can drop a discarded one.
 * Events: {type:'events', ev:[{type:'commit'|'replace', words:[{text,join}]},
 *                            {type:'partial', open:[...], tail:[...]}]}
 * Errors: {type:'error', text}
 */
let x = null
let MEM = null
let vad = null
let model = 0
let S = 0
let SSession = 0
const BEAM = 1 // greedy full-context pass; beam 4 is ~20% slower in wasm (upstream)

const mem = () => new Uint8Array(MEM.buffer)
function str(p) {
  if (!p) return null
  const m = mem()
  let e = p
  while (m[e]) e++
  return new TextDecoder().decode(m.slice(p, e))
}
function put(b) {
  const p = x.tinyasr_alloc(b.length)
  mem().set(b, p)
  return [p, b.length]
}
function free([p, n]) { x.tinyasr_dealloc(p, n) }
function withPcm(a, f) {
  const p = x.tinyasr_alloc(a.length * 4)
  new Float32Array(MEM.buffer, p, a.length).set(a)
  try { return f(p) } finally { x.tinyasr_dealloc(p, a.length * 4) }
}

function loadModel(buf) {
  if (model) return
  const a = put(new Uint8Array(buf))
  const v = put(vad)
  const err = x.tinyasr_alloc(256)
  const m = x.tinyasr_load(a[0], a[1], v[0], v[1], err, 256)
  free(a); free(v)
  const e = str(err)
  x.tinyasr_dealloc(err, 256)
  if (!m) throw new Error(e || 'could not load speech model')
  model = m
}

function stop() {
  if (!S) return
  postMessage({ type: 'events', session: SSession, ev: JSON.parse(str(x.tinyasr_session_finish(S))) })
  x.tinyasr_session_free(S)
  S = 0
  SSession = 0
}

onmessage = async (ev) => {
  const m = ev.data
  try {
    if (m.type === 'init') {
      vad = new Uint8Array(m.vad)
      const now = () => performance.now() / 1000
      x = new WebAssembly.Instance(new WebAssembly.Module(m.wasm), { env: { now } }).exports
      MEM = x.memory
      postMessage({ type: 'ready' })
    } else if (m.type === 'model') {
      loadModel(m.buf)
      postMessage({ type: 'loaded' })
    } else if (m.type === 'start') {
      stop()
      SSession = m.session || 0
      const lang = put(new TextEncoder().encode('fa\0'))
      const err = x.tinyasr_alloc(512)
      mem()[err] = 0
      S = x.tinyasr_session_new(model, lang[0], x.tinyasr_clock(), BEAM, 0, err, 512)
      const e = str(err)
      free(lang)
      x.tinyasr_dealloc(err, 512)
      if (!S) throw new Error(e || 'could not start recognition')
    } else if (m.type === 'audio') {
      if (S) {
        postMessage({
          type: 'events', session: SSession,
          ev: JSON.parse(str(withPcm(m.x, (p) => x.tinyasr_session_push(S, p, m.x.length)))),
        })
      }
    } else if (m.type === 'stop') {
      /* A stop for an already-replaced session must not finish the
         new one; its 'stopped' is still echoed for that session. */
      if (!S || m.session === SSession) stop()
      postMessage({ type: 'stopped', session: m.session })
    }
  } catch (err) {
    postMessage({ type: 'error', session: m.session, text: String((err && err.stack) || err) })
  }
}
