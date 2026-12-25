/* The live voice: Supertonic 2 (a 66M-parameter text-to-speech model) on ONNX
   Runtime, on the device itself. Everything it loads sits next to this file, so
   there is no other site to reach and nothing for Safari's cross-origin rules
   to refuse — a voice library loaded from a CDN is blocked in a cross-origin
   isolated page there, which is why the old one never started on an iPhone.

   The weights are stored in 8 bits (68 MB instead of 262) and become ordinary
   floats when they load. One download, kept in its own cache.

   in   {cmd:"load"} · {cmd:"speak", id, text, voice:"F1", lang:"en"} · {cmd:"drop", below}
   out  {cmd:"progress", done, total} · {cmd:"ready", threads} · {cmd:"audio", id, wav}
        {cmd:"dropped", id} · {cmd:"error", id?, message}                        */
import * as ort from "./ort.wasm.min.mjs";

const CACHE = "library-voice-v1";
const PARTS = ["text_encoder", "latent_denoiser", "voice_decoder"];
const RATE = 44100, HOP = 3072, CHANNELS = 144, STYLE = 128;
// character n of this string is token n
const CHARS = " !\"$%&'()*+,-./0123456789:;<>?ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz~\u00a1\u00a3\u00ab\u00bb\u00bf\u0153\u0300\u0301\u0302\u0303\u0308\u0327\u1100\u1101\u1102\u1103\u1104\u1105\u1106\u1107\u1108\u1109\u110a\u110b\u110c\u110d\u110e\u110f\u1110\u1111\u1112\u1161\u1162\u1163\u1164\u1165\u1166\u1167\u1168\u1169\u116a\u116b\u116c\u116d\u116e\u116f\u1170\u1171\u1172\u1173\u1174\u1175\u11a8\u11a9\u11aa\u11ab\u11ac\u11ad\u11ae\u11af\u11b0\u11b1\u11b2\u11b4\u11b5\u11b6\u11b7\u11b8\u11b9\u11ba\u11bb\u11bc\u11bd\u11be\u11bf\u11c0\u11c1\u11c2\u20ac";
const TOKEN = new Map([...CHARS].map((c, i) => [c, i]));
const FULL_STEPS = 5, MIN_STEPS = 2;   // more steps: a little smoother, proportionally slower
let S = null, steps = FULL_STEPS, pace = 0;
const styles = new Map();

ort.env.wasm.wasmPaths = new URL("./", import.meta.url).href;
ort.env.wasm.numThreads = self.crossOriginIsolated ? Math.max(1, Math.min(4, (navigator.hardwareConcurrency || 4) - 2)) : 1;

/* a file of the voice, from its cache or the network; onBytes reports the download */
async function file(path, onBytes) {
  const url = new URL(path, import.meta.url).href;
  let cache = null;
  try { cache = await caches.open(CACHE); const hit = await cache.match(url); if (hit) return await hit.arrayBuffer(); } catch (e) { /* private mode: no cache, still works */ }
  const res = await fetch(url);
  if (!res.ok) throw new Error(path + ": " + res.status);
  const rd = res.body.getReader(), parts = [];
  let n = 0;
  for (;;) {
    const { done, value } = await rd.read();
    if (done) break;
    parts.push(value); n += value.length;
    if (onBytes) onBytes(value.length);
  }
  const all = new Uint8Array(n);
  let o = 0;
  for (const p of parts) { all.set(p, o); o += p.length; }
  // a connection that drops can end the stream early without an error
  const want = +res.headers.get("content-length");
  if (want && !res.headers.get("content-encoding") && n < want) throw new Error("the download was cut off");
  if (cache) await cache.put(url, new Response(all, { headers: { "Content-Type": "application/octet-stream", "Content-Length": String(n) } })).catch(() => {});
  return all.buffer;
}

async function load() {
  if (S) return;
  const total = 67.6e6;
  let done = 0, told = 0;
  const onBytes = n => { done += n; if (done - told > 5e5) { told = done; self.postMessage({ cmd: "progress", done, total: Math.max(total, done) }); } };
  const sessions = [];
  for (const p of PARTS) // one after the other: a phone never holds more than one raw file
    sessions.push(await ort.InferenceSession.create(await file(`model/${p}.onnx`, onBytes), { executionProviders: ["wasm"], graphOptimizationLevel: "all" }));
  S = sessions;
}

async function style(voice) {
  if (!styles.has(voice)) {
    const f = new Float32Array(await file(`voices/${voice}.bin`));
    styles.set(voice, new ort.Tensor("float32", f, [1, f.length / STYLE, STYLE]));
  }
  return styles.get(voice);
}

function tokens(text, lang) {
  text = text.normalize("NFKD").replace(/[‑–—]/g, "-").replace(/[“”]/g, '"').replace(/[`´‘’]/g, "'").replace(/…/g, "...")
    .replace(/[[\]|#→←]/g, " ").replace(/@/g, " at ").replace(/ ([,.!?;:'])/g, "$1").replace(/\s+/g, " ").trim();
  const ids = [];
  for (const c of `<${lang}>${text}</${lang}>`) if (TOKEN.has(c)) ids.push(BigInt(TOKEN.get(c)));
  return ids;
}

const ones = n => new ort.Tensor("int64", new BigInt64Array(n).fill(1n), [1, n]);
const one = x => new ort.Tensor("float32", new Float32Array([x]), [1]);

async function speak(text, voice, lang) {
  const ids = tokens(text, lang), t0 = performance.now();
  if (ids.length <= 9) return new Float32Array(RATE / 5);       // nothing sayable: a short silence
  const st = await style(voice), mask = ones(ids.length);
  const enc = await S[0].run({ input_ids: new ort.Tensor("int64", BigInt64Array.from(ids), [1, ids.length]), attention_mask: mask, style: st });
  const n = Math.max(1, Math.ceil(enc.durations.data[0] * RATE / HOP));
  const noise = new Float32Array(CHANNELS * n);
  for (let i = 0; i < noise.length; i += 2) {
    const r = Math.sqrt(-2 * Math.log(1 - Math.random())), a = 2 * Math.PI * Math.random();
    noise[i] = r * Math.cos(a); if (i + 1 < noise.length) noise[i + 1] = r * Math.sin(a);
  }
  let x = new ort.Tensor("float32", noise, [1, CHANNELS, n]);
  const lm = ones(n), of = one(steps), k = steps;
  for (let i = 0; i < k; i++)
    x = (await S[1].run({ noisy_latents: x, latent_mask: lm, style: st, encoder_outputs: enc.last_hidden_state, attention_mask: mask, timestep: one(i), num_inference_steps: of })).denoised_latents;
  const wave = (await S[2].run({ latents: x })).waveform.data.subarray(0, n * HOP);
  // a phone that can't keep up takes fewer steps; one with time to spare takes them back
  const r = (performance.now() - t0) / 1000 / (wave.length / RATE);
  pace = pace ? pace * .6 + r * .4 : r;
  if (pace > .8 && steps > MIN_STEPS) { steps--; pace = 0; } else if (pace && pace < .3 && steps < FULL_STEPS) { steps++; pace = 0; }
  return trim(wave);
}
/* cut the silence the model leaves at both ends; the player adds its own pauses */
function trim(a) {
  const keep = RATE * .05, loud = .006;
  let s = 0, e = a.length;
  while (s < e && Math.abs(a[s]) < loud) s++;
  while (e > s && Math.abs(a[e - 1]) < loud) e--;
  return a.slice(Math.max(0, s - keep), Math.min(a.length, e + keep * 3));
}

function wav(f) {
  const n = f.length, buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + n * 2, true); w(8, "WAVE"); w(12, "fmt "); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, n * 2, true);
  const out = new Int16Array(buf, 44);
  for (let i = 0; i < n; i++) { const x = Math.max(-1, Math.min(1, f[i])); out[i] = x < 0 ? x * 0x8000 : x * 0x7fff; }
  return buf;
}

/* one job at a time; yield before each so a "drop" sent meanwhile is seen first */
let jobs = [], busy = false;
async function pump() {
  if (busy) return;
  busy = true;
  while (jobs.length) {
    await new Promise(r => setTimeout(r, 0));
    const j = jobs.shift();
    if (j) await j.run();
  }
  busy = false;
}
self.onmessage = ({ data: m }) => {
  if (m.cmd === "drop") {
    jobs = jobs.filter(j => { if (!(j.id < m.below)) return true; self.postMessage({ cmd: "dropped", id: j.id }); return false; });
    return;
  }
  const fail = e => self.postMessage({ cmd: "error", id: m.id, message: String(e && e.message || e) });
  if (m.cmd === "load") jobs.push({ run: () => load().then(() => self.postMessage({ cmd: "ready", threads: ort.env.wasm.numThreads })).catch(fail) });
  else if (m.cmd === "speak") jobs.push({ id: m.id, run: () => speak(m.text, m.voice || "F1", m.lang || "en").then(a => { const b = wav(a); self.postMessage({ cmd: "audio", id: m.id, wav: b, steps }, [b]); }).catch(fail) });
  pump();
};
