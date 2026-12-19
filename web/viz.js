'use strict';
/* Espectro — render. Paneles con scroll (espectrograma, onda, stems) en
   WebGL2 con anillo de texturas y un reloj de audio interpolado, para que el
   desplazamiento sea subpíxel y continuo. Espectro y estéreo en Canvas 2D. */

const $ = (s, el = document) => el.querySelector(s);

// ------------------------------------------------------------------ config
const COLS = 4096;            // columnas del anillo (≈20 s a 200 col/s)
const ROWS = 1024;            // resolución en frecuencia del espectrograma
const FFT_N = 8192;
const COLS_PER_SEC = 200;
const FMIN = 20;
const JITTER = 0.04;          // s de colchón contra jitter de red
const SG_FLOOR = -100, SG_TOP = -24;   // dB (con pendiente) → colormap
const SP_FLOOR = -96, SP_TOP = -22;    // dB → eje X del espectro
const TILT = 4.5;             // dB/octava respecto a 1 kHz

const STEMS = [
  { name: 'Voz',     color: [255, 70, 200] },
  { name: 'Batería', color: [255, 214, 140] },
  { name: 'Bajo',    color: [255, 110, 40] },
  { name: 'Otros',   color: [125, 105, 255] },
];

// ------------------------------------------------------------------ estado
let rate = 48000, HOP = 240, fmax = 20000;
const RING = 1 << 18, MASK = RING - 1;
const ringL = new Float32Array(RING), ringR = new Float32Array(RING);
let W = 0, synced = false;
let lastArrival = 0, lastArrivalW = 0;
let clock = 0;
let paused = false, seconds = 8, glowOn = true;
let errS = 0;                       // error del reloj, suavizado
let stemDelay = 60, stemDelayTo = 60; // frontera fija de la IA (columnas)
let stemSeen = 0, stemWorst = 0, stemMiss = 0;
let specNext = 0, dspPos = 0;
let stemHead = -1, stemInfo = null, stemLastMsg = 0;

// ------------------------------------------------------------------ util
function hexMix(stops, t) {
  for (let i = 1; i < stops.length; i++) {
    if (t <= stops[i][0]) {
      const a = stops[i - 1], b = stops[i], u = (t - a[0]) / (b[0] - a[0]);
      return [0, 1, 2].map(k => a[k + 1] + (b[k + 1] - a[k + 1]) * u);
    }
  }
  return stops[stops.length - 1].slice(1);
}
const CMAP = [
  [0.00, 10, 7, 40], [0.12, 24, 12, 92], [0.26, 44, 16, 140], [0.40, 88, 22, 186],
  [0.54, 148, 26, 212], [0.66, 214, 40, 206], [0.77, 255, 72, 150],
  [0.87, 255, 140, 70], [0.95, 255, 206, 112], [1.00, 255, 246, 214],
];
const noteNames = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
function noteOf(f) {
  const m = Math.round(69 + 12 * Math.log2(f / 440));
  return noteNames[(m % 12 + 12) % 12] + (Math.floor(m / 12) - 1);
}
function fmtHz(f) { return f >= 1000 ? (f / 1000).toFixed(f >= 10000 ? 1 : 2) + ' kHz' : Math.round(f) + ' Hz'; }
const freqAt = t => FMIN * Math.pow(fmax / FMIN, t); // t: 0 abajo … 1 arriba
const tOfFreq = f => Math.log(f / FMIN) / Math.log(fmax / FMIN);
// Resolución interna: baja sola si el equipo no llega a 60 fps y vuelve a subir
// cuando va sobrado (ver tune()). Nunca por debajo de un píxel por punto CSS: en
// un monitor normal no baja nada, y en uno denso se queda como en el normal.
const QUALITY = [1, 0.8, 0.65, 0.5];
let quality = 0;
const maxDpr = () => Math.min(2, window.devicePixelRatio || 1);
const scaleAt = q => Math.max(QUALITY[q], Math.min(1, 1 / maxDpr()));
const dpr = () => maxDpr() * scaleAt(quality);

// ------------------------------------------------------------------ FFT
// Señal real de N muestras = FFT compleja de N/2 (pares en re, impares en im)
// más una pasada para separarlas. Es lo que más pesa del dibujo en un portátil.
const fft = (() => {
  const n = FFT_N, h = n / 2, bits = Math.log2(h);
  const rev = new Uint32Array(h);
  for (let i = 0; i < h; i++) { let r = 0; for (let b = 0; b < bits; b++) r |= ((i >> b) & 1) << (bits - 1 - b); rev[i] = r; }
  const cos = new Float32Array(h), sin = new Float32Array(h);       // e^(-2πik/n)
  for (let i = 0; i < h; i++) { cos[i] = Math.cos(2 * Math.PI * i / n); sin[i] = Math.sin(2 * Math.PI * i / n); }
  // giros de cada etapa seguidos en memoria: el índice base es el propio medio tamaño
  const tc = new Float32Array(h), ts = new Float32Array(h);
  for (let half = 1; half < h; half <<= 1)
    for (let k = 0; k < half; k++) { tc[half + k] = Math.cos(Math.PI * k / half); ts[half + k] = Math.sin(Math.PI * k / half); }
  const win = new Float32Array(n);
  for (let i = 0; i < n; i++) win[i] = (0.5 - 0.5 * Math.cos(2 * Math.PI * i / (n - 1))) * 0.5;
  const re = new Float32Array(h), im = new Float32Array(h);
  const db = new Float32Array(h), tilt = new Float32Array(h);
  const DB = 10 / Math.LN10, norm2 = (4 / n) ** 2;
  function setRate() { for (let k = 0; k < h; k++) tilt[k] = TILT * Math.log2(Math.max(k, 0.5) * rate / n / 1000); }
  function run(end) {
    const at = end - n;
    for (let i = 0; i < h; i++) {
      const a = (at + 2 * i) & MASK, b = (at + 2 * i + 1) & MASK, r = rev[i];
      re[r] = (ringL[a] + ringR[a]) * win[2 * i]; im[r] = (ringL[b] + ringR[b]) * win[2 * i + 1];
    }
    for (let i = 0; i < h; i += 2) {                                // primera etapa, sin giros
      const ar = re[i], ai = im[i], br = re[i + 1], bi = im[i + 1];
      re[i] = ar + br; im[i] = ai + bi; re[i + 1] = ar - br; im[i + 1] = ai - bi;
    }
    for (let half = 2; half < h; half <<= 1) {
      for (let i = 0; i < h; i += 2 * half) {
        for (let j = i, e = i + half, w = half; j < e; j++, w++) {
          const l = j + half, c = tc[w], s = ts[w], x = re[l], y = im[l], u = re[j], v = im[j];
          const tr = x * c + y * s, ti = y * c - x * s;
          re[l] = u - tr; im[l] = v - ti; re[j] = u + tr; im[j] = v + ti;
        }
      }
    }
    for (let k = 0; k < h; k++) {
      const m = (h - k) & (h - 1), a = re[k], b = im[k], c = re[m], d = im[m];
      const er = (a + c) * 0.5, ei = (b - d) * 0.5, or = (b + d) * 0.5, oi = (c - a) * 0.5;
      const x = er + or * cos[k] + oi * sin[k], y = ei + oi * cos[k] - or * sin[k];
      db[k] = DB * Math.log((x * x + y * y) * norm2 + 1e-18) + tilt[k];
    }
    return db;
  }
  return { run, db, setRate };
})();

// mapa filas → bins (log), con interpolación en graves y máximo en agudos
function rowMap(H) {
  const lo = new Float32Array(H), hi = new Float32Array(H);
  const binHz = rate / FFT_N;
  for (let r = 0; r < H; r++) {
    lo[r] = freqAt(r / H) / binHz; hi[r] = freqAt((r + 1) / H) / binHz;
  }
  return { lo, hi, H };
}
function mapRows(db, map, out) {
  const { lo, hi, H } = map, last = db.length - 2;
  for (let r = 0; r < H; r++) {
    const a = lo[r], b = hi[r];
    if (b - a < 1) {
      const c = Math.min(last, (a + b) * 0.5), i = Math.floor(c), t = c - i;
      out[r] = db[i] * (1 - t) + db[i + 1] * t;
    } else {
      let m = -300; const i1 = Math.min(last, Math.round(b));
      for (let i = Math.round(a); i <= i1; i++) if (db[i] > m) m = db[i];
      out[r] = m;
    }
  }
  return out;
}

// ------------------------------------------------------------------ filtros
function biquad(type, f0, Q) {
  const w = 2 * Math.PI * f0 / rate, cw = Math.cos(w), al = Math.sin(w) / (2 * Q);
  let b0, b1, b2; const a0 = 1 + al, a1 = -2 * cw, a2 = 1 - al;
  if (type === 'lp') { b0 = (1 - cw) / 2; b1 = 1 - cw; b2 = b0; }
  else { b0 = (1 + cw) / 2; b1 = -(1 + cw); b2 = b0; }
  return coef(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0);
}
function coef(b0, b1, b2, a1, a2) { return { b0, b1, b2, a1, a2, z1: 0, z2: 0 }; }
function step(f, x) { const y = f.b0 * x + f.z1; f.z1 = f.b1 * x - f.a1 * y + f.z2; f.z2 = f.b2 * x - f.a2 * y; return y; }
function kWeight() { // ITU-R BS.1770, válido para cualquier fs
  let f0 = 1681.974450955533, G = 3.999843853973347, Q = 0.7071752369554196;
  let K = Math.tan(Math.PI * f0 / rate), Vh = Math.pow(10, G / 20), Vb = Math.pow(Vh, 0.4996667741545416);
  let a0 = 1 + K / Q + K * K;
  const s1 = coef((Vh + Vb * K / Q + K * K) / a0, 2 * (K * K - Vh) / a0, (Vh - Vb * K / Q + K * K) / a0, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0);
  f0 = 38.13547087602444; Q = 0.5003270373238773; K = Math.tan(Math.PI * f0 / rate);
  a0 = 1 + K / Q + K * K;
  const s2 = coef(1, -2, 1, 2 * (K * K - 1) / a0, (1 - K / Q + K * K) / a0);
  return [s1, s2];
}

let F = null;
function initDSP() {
  HOP = Math.round(rate / COLS_PER_SEC);
  fmax = Math.min(20000, rate * 0.49);
  fft.setRate();
  F = {
    lp: biquad('lp', 220, 0.707), hp: biquad('hp', 2800, 0.707),
    kl: kWeight(), kr: kWeight(),
    col: { pk: 0, s: 0, l: 0, m: 0, h: 0, n: 0 },
    blk: 0, blkN: 0, blocks: new Float32Array(30), bi: 0, bc: 0,
    pkL: 0, pkR: 0,
  };
  sgMapTex = rowMap(ROWS);
  for (const p of panels) p.resize && p.resize(true);
}

// ------------------------------------------------------------------ WebGL
const VS = `#version 300 es
const vec2 P[3] = vec2[3](vec2(-1,-1), vec2(3,-1), vec2(-1,3));
out vec2 uv;
void main(){ vec2 p = P[gl_VertexID]; uv = p*0.5+0.5; gl_Position = vec4(p,0,1); }`;

function glSetup(canvas, fs) {
  const gl = canvas.getContext('webgl2', { antialias: false, alpha: false, powerPreference: 'high-performance' });
  if (!gl) throw new Error('WebGL2 no disponible');
  const sh = (t, s) => { const o = gl.createShader(t); gl.shaderSource(o, s); gl.compileShader(o); if (!gl.getShaderParameter(o, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(o)); return o; };
  const pr = gl.createProgram();
  gl.attachShader(pr, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(pr, sh(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(pr); if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(pr));
  gl.useProgram(pr);
  gl.bindVertexArray(gl.createVertexArray());
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  const loc = {}; // las localizaciones se piden una sola vez
  const U = new Proxy({}, { get: (_, k) => (k in loc ? loc[k] : (loc[k] = gl.getUniformLocation(pr, k))) });
  return { gl, U };
}
function glTex(gl, unit, w, h, fmt, data, wrapS) {
  const t = gl.createTexture();
  gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, t);
  const [ifmt, f] = fmt === 'r' ? [gl.R8, gl.RED] : [gl.RGBA8, gl.RGBA];
  gl.texImage2D(gl.TEXTURE_2D, 0, ifmt, w, h, 0, f, gl.UNSIGNED_BYTE, data);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrapS || gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  return { t, unit, ifmt, f };
}
function texColumn(gl, tex, x, h, data) {
  gl.activeTexture(gl.TEXTURE0 + tex.unit); gl.bindTexture(gl.TEXTURE_2D, tex.t);
  gl.texSubImage2D(gl.TEXTURE_2D, 0, x, 0, 1, h, tex.f, gl.UNSIGNED_BYTE, data);
}

// ------------------------------------------------------------------ paneles
const panels = [];
function makePanel(id, kind) {
  const el = document.getElementById(id);
  const main = document.createElement('canvas');
  const glow = document.createElement('canvas'); glow.className = 'glow';
  const over = document.createElement('canvas'); over.className = 'over';
  el.prepend(over); if (kind === '2d') el.prepend(glow); el.prepend(main);
  const p = { el, main, glow, over, gctx: glow.getContext('2d'), octx: over.getContext('2d'), w: 1, h: 1 };
  if (kind === '2d') p.ctx = main.getContext('2d');
  p.fit = () => {
    const r = dpr(), w = Math.max(2, Math.round(el.clientWidth * r)), h = Math.max(2, Math.round(el.clientHeight * r));
    const changed = w !== p.w || h !== p.h;
    p.w = w; p.h = h;
    if (changed) {
      main.width = w; main.height = h;
      // rótulos y rejilla casi nunca se repintan: siempre a resolución completa
      const k = 1 / scaleAt(quality);
      over.width = Math.round(w * k); over.height = Math.round(h * k); p.octx.setTransform(k, 0, 0, k, 0, 0);
      glow.width = Math.max(2, w >> 2); glow.height = Math.max(2, h >> 2);
    }
    return changed;
  };
  p.bloom = () => { if (kind === '2d' && glowOn) p.gctx.drawImage(main, 0, 0, p.glow.width, p.glow.height); };
  panels.push(p);
  new ResizeObserver(() => { if (p.fit() && p.resize) p.resize(); }).observe(el);
  return p;
}
const font = (px, w = 400) => `${w} ${Math.round(px * dpr())}px "Segoe UI", system-ui, sans-serif`;

function common(p, head) {
  const { gl, U } = p;
  gl.uniform1f(U.head, head); gl.uniform1f(U.vis, seconds * rate / HOP);
  gl.uniform1f(U.glow, glowOn ? 1 : 0); gl.uniform2f(U.res, p.w, p.h);
}
// ---------- espectrograma
let sgMapTex = null;
const sg = makePanel('p-sg', 'gl');
{
  const { gl, U } = glSetup(sg.main, `#version 300 es
  precision highp float;
  in vec2 uv; out vec4 o;
  uniform sampler2D tex, lut; uniform float head, vis, glow; uniform vec2 res;
  float at(float col, float y){ return texture(tex, vec2((col+0.5)/${COLS}.0, y)).r; }
  vec3 cmap(float v){ return texture(lut, vec2(v*0.996+0.002, 0.5)).rgb; }
  void main(){
    float col = head - (1.0-uv.x)*vis;
    float fp = max(1.0, vis/res.x*1.25);       // columnas que cubre el pixel
    int n = int(clamp(ceil(fp*2.0), 3.0, 12.0));
    float acc = 0.0;
    for (int i=0; i<n; i++) acc += at(col + ((float(i)+0.5)/float(n)-0.5)*fp, uv.y);
    vec3 c = cmap(acc/float(n));
    if (glow > 0.5) {
      float px = vis/res.x, py = 1.0/res.y; vec3 b = vec3(0.0);
      for (int i=0; i<8; i++) {
        float a = float(i)*0.7854, r = (i%2==0) ? 5.0 : 10.0;
        b += cmap(at(col + min(0.0, cos(a))*r*px, uv.y + sin(a)*r*py));
      }
      c = 1.0 - (1.0-c)*(1.0-b/8.0*0.32);
    }
    o = vec4(c*(0.55+0.45*smoothstep(0.0, 0.025, uv.x)), 1.0);
  }`);
  sg.gl = gl; sg.U = U;
  sg.tex = glTex(gl, 0, COLS, ROWS, 'r', new Uint8Array(COLS * ROWS), gl.REPEAT);
  const lut = new Uint8Array(256 * 4);
  for (let i = 0; i < 256; i++) { const c = hexMix(CMAP, i / 255); lut.set([c[0], c[1], c[2], 255], i * 4); }
  sg.lut = glTex(gl, 1, 256, 1, 'rgba', lut);
  gl.uniform1i(U.tex, 0); gl.uniform1i(U.lut, 1);
  sg.col = new Uint8Array(ROWS); sg.rows = new Float32Array(ROWS);
  sg.resize = () => {
    sg.fit(); gl.viewport(0, 0, sg.w, sg.h);
    const o = sg.octx, H = sg.h; o.clearRect(0, 0, sg.w, H);
    o.font = font(10); o.textBaseline = 'middle';
    for (const f of [30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000]) {
      if (f > fmax) continue;
      const y = H * (1 - tOfFreq(f));
      o.fillStyle = 'rgba(160,170,255,0.07)'; o.fillRect(0, Math.round(y), sg.w, 1);
      o.fillStyle = 'rgba(190,195,255,0.55)';
      o.fillText(f >= 1000 ? f / 1000 + 'k' : String(f), 6 * dpr(), y);
    }
  };
  sg.draw = (head) => {
    common(sg, head);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
}

// ---------- forma de onda multibanda
const wf = makePanel('p-wf', 'gl');
{
  const { gl, U } = glSetup(wf.main, `#version 300 es
  precision highp float;
  in vec2 uv; out vec4 o;
  uniform sampler2D tex; uniform float head, vis, glow; uniform vec2 res;
  const vec3 LOW = vec3(1.0, 0.33, 0.10), MID = vec3(1.0, 0.62, 0.22), HIGH = vec3(1.0, 0.78, 0.95);
  vec3 shade(float col, float d, float aa){
    vec4 s = texture(tex, vec2((col+0.5)/${COLS}.0, 0.5));
    float pk = s.r*0.94, rm = s.g*0.94;
    float outer = 1.0 - smoothstep(pk-aa, pk+aa, d);
    float inner = 1.0 - smoothstep(rm-aa, rm+aa, d);
    vec3 base = mix(mix(MID, LOW, s.b), HIGH, s.a);
    float core = clamp(1.0 - d/max(pk, 1e-3), 0.0, 1.0);
    return base*outer*(0.22 + 0.45*core)
         + mix(base, vec3(1.0, 0.95, 0.92), 0.25 + 0.55*s.a*core)*inner*(0.45 + 0.55*core)
         + glow*base*pk*0.30*exp(-max(d-pk, 0.0)*14.0);
  }
  void main(){
    float col = head - (1.0-uv.x)*vis, d = abs(uv.y*2.0-1.0), aa = 3.0/res.y;
    float fp = max(1.0, vis/res.x*1.25);
    int n = int(clamp(ceil(fp*2.0), 3.0, 12.0));
    vec3 c = vec3(0.0);
    for (int i=0; i<n; i++) c += shade(col + ((float(i)+0.5)/float(n)-0.5)*fp, d, aa);
    c /= float(n);
    vec3 bg = vec3(0.022, 0.02, 0.06) + vec3(0.04,0.03,0.09)*(1.0-smoothstep(0.0,0.004,d));
    o = vec4(bg + c*(0.5+0.5*smoothstep(0.0, 0.025, uv.x)), 1.0);
  }`);
  wf.gl = gl; wf.U = U;
  wf.tex = glTex(gl, 0, COLS, 1, 'rgba', new Uint8Array(COLS * 4), gl.REPEAT);
  gl.uniform1i(U.tex, 0);
  wf.px = new Uint8Array(4);
  wf.resize = () => { wf.fit(); gl.viewport(0, 0, wf.w, wf.h); };
  wf.draw = (head) => {
    common(wf, head);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
}

// ---------- stems (IA)
const stm = makePanel('p-stm', 'gl');
{
  const C = STEMS.map(s => s.color.map(v => (v / 255).toFixed(3)).join(','));
  const { gl, U } = glSetup(stm.main, `#version 300 es
  precision highp float;
  in vec2 uv; out vec4 o;
  // delay: frontera FIJA. ahead: columnas sin datos todavía (si la IA se atrasa).
  uniform sampler2D tex, mixTex; uniform float head, vis, delay, ahead, ready, glow; uniform vec2 res;
  const vec3 C0 = vec3(${C[0]}), C1 = vec3(${C[1]}), C2 = vec3(${C[2]}), C3 = vec3(${C[3]});
  vec3 shade(float back, float lane, float d, vec3 c, float aa){
    vec2 t = vec2((head - back + 0.5)/${COLS}.0, 0.5);
    vec4 s = texture(tex, t);
    float a = 0.9*(lane < 0.5 ? s.r : lane < 1.5 ? s.g : lane < 2.5 ? s.b : s.a);
    float core = clamp(1.0 - d/max(a, 1e-3), 0.0, 1.0);
    float body = 1.0 - smoothstep(a-aa, a+aa, d);
    vec3 real = c*body*(0.25 + 0.75*core) + vec3(1.0)*body*pow(core, 4.0)*0.45*a
              + glow*c*a*0.28*exp(-max(d-a, 0.0)*9.0);
    // esqueleto: silueta de la mezcla, que sí es instantánea
    float m = texture(mixTex, t).r*0.55;
    float mb = 1.0 - smoothstep(m-aa, m+aa, d);
    float rim = mb*smoothstep(m-4.0*aa, m, d);
    vec3 skel = mix(vec3(0.5, 0.52, 0.68), c, 0.25)*(mb*0.13 + rim*0.22);
    float edge = ready > 0.5 ? max(delay, ahead) : 1e9;
    return mix(skel, real, step(edge, back));
  }
  void main(){
    float yy = (1.0-uv.y)*4.0, lane = min(floor(yy), 3.0), ly = yy - lane;
    vec3 c = lane < 0.5 ? C0 : lane < 1.5 ? C1 : lane < 2.5 ? C2 : C3;
    float d = abs(ly*2.0-1.0), aa = 12.0/res.y, back = (1.0-uv.x)*vis;
    float ppx = vis/res.x, fp = max(1.0, ppx*1.25);
    int n = int(clamp(ceil(fp*2.0), 3.0, 12.0));
    vec3 acc = vec3(0.0);
    for (int i=0; i<n; i++) acc += shade(back + ((float(i)+0.5)/float(n)-0.5)*fp, lane, d, c, aa);
    acc /= float(n);
    if (ready > 0.5) acc += c*0.30*(1.0 - smoothstep(0.5, 1.5, abs(back-delay)/ppx));
    float sep = 1.0 - smoothstep(0.0, 0.03, min(ly, 1.0-ly));
    vec3 bg = vec3(0.022, 0.02, 0.06) + c*0.018 + vec3(0.05,0.05,0.12)*sep*0.35;
    o = vec4(bg + acc*(0.5+0.5*smoothstep(0.0, 0.025, uv.x)), 1.0);
  }`);
  stm.gl = gl; stm.U = U;
  stm.tex = glTex(gl, 0, COLS, 1, 'rgba', new Uint8Array(COLS * 4), gl.REPEAT);
  gl.uniform1i(U.tex, 0);
  stm.px = new Uint8Array(4);
  stm.resize = () => { stm.fit(); gl.viewport(0, 0, stm.w, stm.h); };
  stm.mix = glTex(gl, 1, COLS, 1, 'r', new Uint8Array(COLS), gl.REPEAT);
  gl.uniform1i(U.mixTex, 1); stm.mpx = new Uint8Array(1);
  stm.draw = (head) => {
    common(stm, head);
    gl.uniform1f(U.delay, stemDelay); gl.uniform1f(U.ahead, stemLagCols);
    gl.uniform1f(U.ready, stemHead >= 0 ? 1 : 0);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  // etiquetas de carril
  const lab = document.createElement('div'); lab.className = 'lanes';
  lab.innerHTML = STEMS.map((s, i) => `<div style="top:${i * 25}%;--c:rgb(${s.color})"><span><i></i>${s.name}<b></b></span></div>`).join('');
  stm.el.appendChild(lab);
  stm.meters = [...lab.querySelectorAll('b')];
}
let stemLagCols = 0;

// ---------- espectro (2D)
const sp = makePanel('p-sp', '2d');
{
  sp.N = 14; sp.hist = []; sp.k = 0;
  sp.resize = () => {
    sp.fit();
    sp.map = rowMap(sp.h);
    sp.rows = new Float32Array(sp.h); sp.cur = new Float32Array(sp.h).fill(SP_FLOOR);
    sp.slow = new Float32Array(sp.h).fill(SP_FLOOR); sp.peak = new Float32Array(sp.h).fill(SP_FLOOR);
    sp.hist = [];
    const o = sp.octx, H = sp.h, Wd = sp.w; o.clearRect(0, 0, Wd, H);
    o.font = font(10); o.textBaseline = 'bottom';
    for (let db = -90; db <= -20; db += 10) {
      const x = Wd * (db - SP_FLOOR) / (SP_TOP - SP_FLOOR);
      o.fillStyle = 'rgba(160,170,255,0.06)'; o.fillRect(Math.round(x), 0, 1, H);
      o.fillStyle = 'rgba(190,195,255,0.45)'; o.fillText(String(db), x + 3 * dpr(), H - 3 * dpr());
    }
    for (const f of [50, 100, 200, 500, 1000, 2000, 5000, 10000]) {
      const y = Math.round(H * (1 - tOfFreq(f)));
      o.fillStyle = 'rgba(160,170,255,0.07)'; o.fillRect(0, y, Wd, 1);
    }
  };
  sp.draw = (dt) => {
    const f = dt * 60, kUp = 1 - Math.pow(0.35, f), kDn = 1 - Math.pow(0.8, f), kSl = 1 - Math.pow(0.95, f);
    const ctx = sp.ctx, H = sp.h, Wd = sp.w;
    mapRows(fft.db, sp.map, sp.rows);
    const cur = sp.cur, slow = sp.slow, peak = sp.peak, rows = sp.rows;
    for (let y = 0; y < H; y++) {
      // suavizado espacial ligero
      const v = (rows[Math.max(0, y - 1)] + 2 * rows[y] + rows[Math.min(H - 1, y + 1)]) * 0.25;
      cur[y] += (v - cur[y]) * (v > cur[y] ? kUp : kDn);
      slow[y] += (v - slow[y]) * kSl;
      peak[y] = Math.max(peak[y] - 0.35 * f, cur[y]);
    }
    sp.k += dt;
    if (sp.k >= 1 / 31) {
      sp.k = Math.min(sp.k - 1 / 31, 1 / 31);
      const a = sp.hist.length >= sp.N ? sp.hist.shift() : new Float32Array(H);
      a.set(cur); sp.hist.push(a);
    }
    const X = v => Math.max(0, Math.min(1, (v - SP_FLOOR) / (SP_TOP - SP_FLOOR))) * Wd;
    ctx.globalCompositeOperation = 'source-over';
    ctx.fillStyle = '#08081a'; ctx.fillRect(0, 0, Wd, H);

    // área rellena
    const g = ctx.createLinearGradient(0, 0, Wd, 0);
    g.addColorStop(0, 'rgba(40,14,120,0.55)'); g.addColorStop(0.45, 'rgba(130,24,200,0.55)');
    g.addColorStop(0.75, 'rgba(255,60,190,0.8)'); g.addColorStop(1, 'rgba(255,170,120,1)');
    ctx.beginPath(); ctx.moveTo(0, 0);
    for (let y = 0; y < H; y += 1) ctx.lineTo(X(cur[H - 1 - y]), y);
    ctx.lineTo(0, H); ctx.closePath(); ctx.fillStyle = g; ctx.fill();

    // estela de líneas
    ctx.globalCompositeOperation = 'lighter';
    ctx.lineJoin = 'round';
    const n = sp.hist.length;
    for (let i = 0; i < n; i++) {
      const h = sp.hist[i], t = (i + 1) / n;
      ctx.strokeStyle = `rgba(${Math.round(110 + 110 * t)},${Math.round(150 + 90 * t)},255,${0.08 + 0.3 * t * t})`;
      ctx.lineWidth = dpr() * (0.8 + 0.6 * t);
      ctx.beginPath();
      for (let y = 0; y < H; y += 2) { const x = X(h[H - 1 - y]); y ? ctx.lineTo(x, y) : ctx.moveTo(x, y); }
      ctx.stroke();
    }
    // media lenta
    ctx.strokeStyle = 'rgba(110,200,255,0.55)'; ctx.lineWidth = 1.2 * dpr();
    ctx.beginPath(); for (let y = 0; y < H; y += 2) { const x = X(slow[H - 1 - y]); y ? ctx.lineTo(x, y) : ctx.moveTo(x, y); } ctx.stroke();
    // actual
    ctx.strokeStyle = 'rgba(240,245,255,0.9)'; ctx.lineWidth = 1.4 * dpr();
    ctx.beginPath(); for (let y = 0; y < H; y += 1) { const x = X(cur[H - 1 - y]); y ? ctx.lineTo(x, y) : ctx.moveTo(x, y); } ctx.stroke();
    // pico
    ctx.globalCompositeOperation = 'source-over';
    ctx.fillStyle = 'rgba(255,120,220,0.6)';
    for (let y = 0; y < H; y += 3) ctx.fillRect(X(peak[H - 1 - y]), y, 1.5 * dpr(), 1.5 * dpr());
  };
}

// ---------- estéreo + medidores (2D)
const st = makePanel('p-st', '2d');
{
  st.trail = document.createElement('canvas'); st.tctx = st.trail.getContext('2d');
  st.mL = -90; st.mR = -90; st.hL = -90; st.hR = -90; st.hT = 0; st.corr = 1;
  st.resize = () => {
    st.fit(); st.trail.width = st.w; st.trail.height = st.h;
    st.meterW = Math.round(62 * dpr());
    const o = st.octx, Wd = st.w - st.meterW, H = st.h; o.clearRect(0, 0, st.w, H);
    const cx = Wd / 2, by = H - 18 * dpr(), R = Math.min(Wd * 0.46, by - 22 * dpr());
    st.geo = { cx, by, R, Wd };
    o.strokeStyle = 'rgba(160,170,255,0.12)'; o.lineWidth = 1;
    for (const k of [0.5, 1]) { o.beginPath(); o.arc(cx, by, R * k, Math.PI, 2 * Math.PI); o.stroke(); }
    for (const a of [-90, -45, 0, 45, 90]) {
      const r = a * Math.PI / 180; o.beginPath(); o.moveTo(cx, by); o.lineTo(cx + Math.sin(r) * R, by - Math.cos(r) * R); o.stroke();
    }
    o.font = font(10, 600); o.fillStyle = 'rgba(190,195,255,0.5)'; o.textAlign = 'center';
    o.fillText('L', cx - R * 0.72, by - R * 0.72 - 4 * dpr()); o.fillText('R', cx + R * 0.72, by - R * 0.72 - 4 * dpr());
    o.fillText('M', cx, by - R - 6 * dpr());
    // escala medidor
    const mx = st.w - st.meterW;
    o.textAlign = 'right'; o.font = font(9);
    for (const db of [0, -6, -12, -18, -24, -36, -48]) {
      const y = st.mY(db); o.fillStyle = 'rgba(190,195,255,0.4)'; o.fillText(String(db), st.w - 4 * dpr(), y + 3 * dpr());
      o.fillStyle = 'rgba(160,170,255,0.08)'; o.fillRect(mx + 6 * dpr(), Math.round(y), st.meterW - 30 * dpr(), 1);
    }
  };
  st.mY = db => {
    const top = 30 * dpr(), bot = st.h - 18 * dpr();
    return top + (bot - top) * Math.min(1, Math.max(0, -db / 60));
  };
  st.draw = (now, dt) => {
    const ctx = st.ctx, t = st.tctx, { cx, by, R, Wd } = st.geo;
    // persistencia de puntos
    // a pasos de 1/60 s: con alfas más pequeños quedarían restos por redondeo
    st.fade = (st.fade || 0) + dt;
    if (st.fade > 1 / 65) {
      t.globalCompositeOperation = 'destination-out';
      t.fillStyle = `rgba(0,0,0,${Math.min(1, st.fade * 9)})`; t.fillRect(0, 0, st.w, st.h);
      st.fade = 0;
    }
    t.globalCompositeOperation = 'lighter';
    const n = Math.min(2048, Math.max(256, Math.round(rate * dt * 1.2)));
    const end = Math.floor(clock), stride = Math.max(1, Math.round(n / 1400));
    const s = 1.6 * dpr();
    let sLR = 0, sLL = 0, sRR = 0;
    t.fillStyle = 'rgba(150,225,255,0.55)';
    for (let i = 0; i < n; i += stride) {
      const j = (end - n + i) & MASK, l = ringL[j], r = ringR[j];
      sLR += l * r; sLL += l * l; sRR += r * r;
      const m = (l + r) * 0.5, sd = (r - l) * 0.5;
      const amp = Math.hypot(l, r) * 0.7071;
      if (amp < 1e-4) continue;
      const th = Math.atan2(sd, Math.abs(m));
      const rr = Math.max(0, Math.min(1, (20 * Math.log10(amp) + 48) / 48));
      t.fillRect(cx + Math.sin(th) * rr * R, by - Math.cos(th) * rr * R, s, s);
    }
    const c = sLL * sRR > 1e-12 ? sLR / Math.sqrt(sLL * sRR) : st.corr;
    st.corr += (c - st.corr) * (1 - Math.pow(0.9, dt * 60));

    ctx.fillStyle = '#08081a'; ctx.fillRect(0, 0, st.w, st.h);
    ctx.drawImage(st.trail, 0, 0);

    // correlación
    const cy = st.h - 8 * dpr(), cw = Wd * 0.6, cx0 = cx - cw / 2;
    ctx.fillStyle = 'rgba(160,170,255,0.12)'; ctx.fillRect(cx0, cy - 1, cw, 2);
    const cxp = cx + st.corr * cw / 2;
    ctx.fillStyle = st.corr < 0 ? '#ff5a7a' : '#7fe6ff'; ctx.fillRect(cxp - 2 * dpr(), cy - 4 * dpr(), 4 * dpr(), 8 * dpr());

    // medidores L/R
    const pL = 20 * Math.log10(F.pkL + 1e-9), pR = 20 * Math.log10(F.pkR + 1e-9);
    F.pkL = 0; F.pkR = 0;
    const fall = 24 * dt;
    st.mL = Math.max(pL, st.mL - fall); st.mR = Math.max(pR, st.mR - fall);
    if (st.mL > st.hL || st.mR > st.hR || now - st.hT > 1500) { st.hL = Math.max(st.mL, st.hL); st.hR = Math.max(st.mR, st.hR); if (now - st.hT > 1500) { st.hL = st.mL; st.hR = st.mR; } st.hT = now; }
    const mx = st.w - st.meterW + 6 * dpr(), bw = 10 * dpr(), y0 = st.mY(-60);
    const grad = ctx.createLinearGradient(0, y0, 0, st.mY(0));
    grad.addColorStop(0, '#1fd17a'); grad.addColorStop(0.7, '#3cff9a'); grad.addColorStop(0.86, '#ffd84a'); grad.addColorStop(1, '#ff3d5a');
    [[st.mL, st.hL], [st.mR, st.hR]].forEach(([v, h], i) => {
      const x = mx + i * (bw + 3 * dpr());
      ctx.fillStyle = 'rgba(255,255,255,0.04)'; ctx.fillRect(x, st.mY(0), bw, y0 - st.mY(0));
      const y = st.mY(v); ctx.fillStyle = grad; ctx.fillRect(x, y, bw, y0 - y);
      ctx.fillStyle = h > -0.5 ? '#ff3d5a' : '#e8ecff'; ctx.fillRect(x, st.mY(h) - 1, bw, 2 * dpr());
    });
    $('#corr').textContent = (st.corr >= 0 ? '+' : '') + st.corr.toFixed(2);
  };
}

// ------------------------------------------------------------------ DSP
const stemLevel = a => Math.max(0, Math.min(1, (20 * Math.log10(a + 1e-9) + 44) / 38)) ** 1.1;
function emitWaveCol(c, col) {
  const n = Math.max(1, col.n);
  const rms = Math.sqrt(col.s / n);
  const wl = col.l, wm = col.m * 1.6, wh = col.h * 5;
  const sum = wl + wm + wh + 1e-12;
  const px = wf.px;
  const dbv = (a, range) => Math.max(0, Math.min(1, (20 * Math.log10(a + 1e-9) + range) / range));
  px[0] = Math.pow(dbv(col.pk, 36), 1.15) * 255;
  px[1] = Math.pow(dbv(rms * 1.4, 36), 1.25) * 255;
  px[2] = (wl / sum) * 255; px[3] = (wh / sum) * 255;
  const x = ((c % COLS) + COLS) % COLS;
  texColumn(wf.gl, wf.tex, x, 1, px);
  stm.mpx[0] = stemLevel(rms) * 255; texColumn(stm.gl, stm.mix, x, 1, stm.mpx);
}

function fillTex(p, tex, h, ch) {
  const gl = p.gl; gl.activeTexture(gl.TEXTURE0 + tex.unit); gl.bindTexture(gl.TEXTURE_2D, tex.t);
  gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, COLS, h, tex.f, gl.UNSIGNED_BYTE, new Uint8Array(COLS * h * ch));
}
function processDSP() {
  if (W - dspPos > rate * 4) {
    dspPos = W - Math.round(rate * 0.1);
    fillTex(wf, wf.tex, 1, 4); fillTex(stm, stm.mix, 1, 1); fillTex(stm, stm.tex, 1, 4);
  }
  const col = F.col, blkLen = Math.round(rate / 10);
  const [kl1, kl2] = F.kl, [kr1, kr2] = F.kr;
  for (; dspPos < W; dspPos++) {
    const j = dspPos & MASK, l = ringL[j], r = ringR[j], m = (l + r) * 0.5;
    const lo = step(F.lp, m), hi = step(F.hp, m), mid = m - lo - hi;
    col.l += lo * lo; col.m += mid * mid; col.h += hi * hi; col.s += m * m;
    const al = Math.abs(l), ar = Math.abs(r);
    const a = al > ar ? al : ar; if (a > col.pk) col.pk = a; col.n++;
    if (al > F.pkL) F.pkL = al; if (ar > F.pkR) F.pkR = ar;
    if ((dspPos + 1) % HOP === 0) {
      emitWaveCol(Math.floor(dspPos / HOP), col);
      col.pk = col.s = col.l = col.m = col.h = 0; col.n = 0;
    }
    const xl = step(kl2, step(kl1, l)), xr = step(kr2, step(kr1, r));
    F.blk += xl * xl + xr * xr;
    if (++F.blkN >= blkLen) {
      F.blocks[F.bi] = F.blk / F.blkN; F.bi = (F.bi + 1) % 30; F.bc = Math.min(30, F.bc + 1);
      F.blk = 0; F.blkN = 0;
    }
  }
}

function processSpectrogram() {
  let c = specNext;
  if ((W - (c + 1) * HOP) > rate * 4) { c = Math.floor(W / HOP) - Math.round(COLS_PER_SEC * 0.1); fillTex(sg, sg.tex, ROWS, 1); }
  const lut = sg.col;
  for (; (c + 1) * HOP <= W; c++) {
    const db = fft.run((c + 1) * HOP);
    mapRows(db, sgMapTex, sg.rows);
    for (let r = 0; r < ROWS; r++) {
      const v = (sg.rows[r] - SG_FLOOR) / (SG_TOP - SG_FLOOR);
      lut[r] = v <= 0 ? 0 : v >= 1 ? 255 : v * 255;
    }
    texColumn(sg.gl, sg.tex, ((c % COLS) + COLS) % COLS, ROWS, lut);
  }
  specNext = c;
}

function loudness() {
  const avg = (k) => {
    if (F.bc < k) k = F.bc; if (!k) return -Infinity;
    let s = 0; for (let i = 1; i <= k; i++) s += F.blocks[(F.bi - i + 30) % 30];
    return -0.691 + 10 * Math.log10(s / k + 1e-12);
  };
  return [avg(4), avg(30)];
}

// ------------------------------------------------------------------ stems
// Peor retraso real = antigüedad del último dato justo antes de llegar el
// siguiente. Se mide ~3 s y la frontera queda fija; solo crece si la IA
// incumple de forma repetida.
function calibrateDelay() {
  if (stemHead < 0 || paused || performance.now() - lastNow > 100) return;
  const worst = clock / HOP - 1 - stemHead + (performance.now() - lastNow) * rate / HOP / 1000;
  stemSeen++;
  if (stemSeen <= 10) return;
  if (stemSeen <= 40) {
    stemWorst = Math.max(stemWorst, worst);
    if (stemSeen === 40) stemDelayTo = Math.ceil(stemWorst + 5);
  } else if (worst > stemDelayTo) {
    if (++stemMiss >= 4) { stemDelayTo = Math.ceil(worst + 5); stemMiss = 0; }
  } else stemMiss = Math.max(0, stemMiss - 0.02);
}
function onStems(msg) {
  const { k0 } = msg, g = player.gain(), v = msg.v.map(x => x * g), n = v.length / 4, px = stm.px;
  if (!stemInfo || stemInfo.state !== 'ready') return;   // restos del motor anterior
  if (stemHead >= 0 && k0 > stemHead + 1) {              // hueco (IA en pausa): vaciarlo
    px.fill(0);
    for (let c = Math.max(stemHead + 1, k0 - COLS); c < k0; c++) texColumn(stm.gl, stm.tex, ((c % COLS) + COLS) % COLS, 1, px);
  } else calibrateDelay();
  for (let i = 0; i < n; i++) {
    for (let s = 0; s < 4; s++) {
      px[s] = stemLevel(v[i * 4 + s]) * 255;
    }
    texColumn(stm.gl, stm.tex, (((k0 + i) % COLS) + COLS) % COLS, 1, px);
  }
  stemHead = Math.max(stemHead, k0 + n - 1);
  stemLastMsg = performance.now();
  // niveles actuales para las etiquetas
  stm.last = v.slice(-4 * 10);
}

// ------------------------------------------------------------------ red
let ws = null;
const send = o => { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); };
document.addEventListener('visibilitychange', () => send({ hidden: document.hidden }));
function connect() {
  ws = new WebSocket(`ws://127.0.0.1:${new URLSearchParams(location.search).get('ws')}`);
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => { $('#dot').classList.add('on'); send({ hidden: document.hidden }); };
  ws.onclose = () => { $('#dot').classList.remove('on'); $('#wait').classList.remove('hide'); synced = false; setTimeout(connect, 800); };
  ws.onmessage = (e) => {
    if (typeof e.data === 'string') {
      const m = JSON.parse(e.data);
      if (m.type === 'info') {
        $('#device').textContent = m.device;
        if (m.volume !== undefined) { player.setVolume(m.volume, false); player.native(m.native); }
        if (m.rate) $('#rate').textContent = (m.rate / 1000).toFixed(1) + ' kHz';
        if (m.pos !== undefined && (!synced || m.rate !== rate)) {
          rate = m.rate; initDSP();
          W = m.pos; dspPos = W; specNext = Math.floor(W / HOP);
          clock = W - JITTER * rate; lastArrival = performance.now(); lastArrivalW = W;
          stemHead = -1; synced = true; errS = 0;
          stemSeen = stemWorst = stemMiss = 0;
          $('#wait').classList.add('hide');
        }
        if (m.stems !== undefined) {
          const same = stemInfo && stemInfo.state === 'ready' && m.stems.state === 'ready'
            && m.stems.engine === stemInfo.engine && m.stems.infer === stemInfo.infer;
          stemInfo = m.stems;
          if (!same) { stemHead = -1; stemSeen = stemWorst = stemMiss = 0; stm.last = null; }
          if (stemInfo.expected && stemSeen < 40) stemDelay = stemDelayTo = stemInfo.expected * rate / HOP;
        }
        updateStemStatus();
      } else if (m.type === 'stems') onStems(m);
      else if (m.type === 'playlist') player.onPlaylist(m);
      return;
    }
    if (!synced) return;
    const f = new Float32Array(e.data), g = player.gain();
    for (let i = 0; i < f.length; i += 2) { const k = W & MASK; ringL[k] = f[i] * g; ringR[k] = f[i + 1] * g; W++; }
    lastArrival = performance.now(); lastArrivalW = W;
  };
}
function updateStemStatus() {
  const el = $('#stm-status');
  if (!stemInfo) { el.textContent = 'IA: sin conexión'; return; }
  el.title = stemInfo.error || 'Clic o tecla I: automática → procesador → apagada';
  el.textContent = stemInfo.state === 'ready'
    ? `IA en ${stemInfo.device} · calibrando…`
    : `IA: ${stemInfo.state}`;
}
function cycleAI() {
  const modes = ['auto', 'cpu', 'off'], i = modes.indexOf((stemInfo && stemInfo.mode) || 'auto');
  send({ mode: modes[(i + 1) % 3] });
}
$('#stm-status').addEventListener('click', cycleAI);

// ------------------------------------------------------------------ calidad
// Cada 2 s mira si se llega a 60 fps (o a lo que dé la pantalla). Si no, baja
// la resolución interna; si la IA va en la gráfica integrada, se lo dice al
// motor para que pase al procesador; y en pantallas de 90/120 Hz que no
// sostiene, pinta uno de cada dos cuadros: 60 estables antes que 85 a tirones.
// La bajada no es para siempre: tras un rato fluido prueba a subir un escalón, y
// si al subir vuelven los tirones, baja enseguida y espera el doble.
const WAIT = 8, WAIT_MAX = 120;                   // en tandas de 2 s
let best = 0, good = 0, wait = WAIT, probing = 0;
let gaps = [], calm = 0, everyOther = false, tick = 0, toldSlow = false;
function tune(gap, now) {
  if (document.hidden || gap > 500 || now < 4000) { gaps = []; return; }
  gaps.push(gap);
  if (gaps.length < 30 || gaps.reduce((a, b) => a + b, 0) < 2000) return;
  const s = gaps.slice().sort((a, b) => a - b), refresh = s[Math.floor(s.length * 0.1)];
  const mean = gaps.reduce((a, b) => a + b, 0) / gaps.length;
  const late = gaps.filter(g => g > refresh * 1.5).length / gaps.length;
  gaps = [];
  const fast = refresh < 13;                      // pantalla de más de 75 Hz
  const bad = mean > 18.5 || (late > 0.06 && mean > refresh * 1.06);
  if (!bad) {
    calm = 0; good++;
    if (probing) probing--;
    if (quality === best && good >= 60) wait = WAIT;  // dos minutos a tope: borrón y cuenta nueva
    if (quality > best && good >= wait) { good = 0; probing = 5; setQuality(quality - 1); }
    return;
  }
  good = 0;
  if (probing) {
    probing = calm = 0; wait = Math.min(WAIT_MAX, wait * 2); setQuality(quality + 1);
    return;
  }
  if (--calm > -2) return;                        // dos veces seguidas, no un tirón suelto
  calm = 0;
  if (fast && !everyOther) everyOther = true;
  else if (stemInfo && stemInfo.integrated && !toldSlow) { toldSlow = true; send({ slow: true }); }
  else if (quality < QUALITY.length - 1 && scaleAt(quality + 1) < scaleAt(quality)) setQuality(quality + 1);
}
function setQuality(q) {
  quality = q;
  $('#fps').title = `Resolución interna: ${Math.round(scaleAt(q) * 100)} %`;
  for (const p of panels) { p.fit(); p.resize && p.resize(); }
}
function firstQuality() {
  const gl = sg.gl, x = gl.getExtension('WEBGL_debug_renderer_info');
  const name = String(gl.getParameter(x ? x.UNMASKED_RENDERER_WEBGL : gl.RENDERER));
  const px = innerWidth * innerHeight * dpr() ** 2;
  if (/intel|radeon\(tm\) graphics|swiftshader|basic render/i.test(name) && px > 2.6e6) quality = best = 1;
}

// ------------------------------------------------------------------ bucle
let lastNow = performance.now(), lastRaf = 0, loudT = 0, fpsN = 0, fpsT = 0;
function frame(now) {
  requestAnimationFrame(frame);
  tune(now - lastRaf, now); lastRaf = now;
  if (everyOther && (tick ^= 1)) return;
  const dt = Math.max(0, Math.min(0.1, (now - lastNow) / 1000)); lastNow = now;
  fpsN++; if (now - fpsT > 1000) { $('#fps').textContent = Math.round(fpsN * 1000 / (now - fpsT)) + ' fps'; fpsT = now; fpsN = 0; }
  if (synced && F) {
    if (!paused) {
      const target = lastArrivalW + (now - lastArrival) * rate / 1000 - JITTER * rate;
      const err = target - clock - dt * rate;
      if (Math.abs(err) > rate * 0.3) { clock = target; errS = 0; }
      else { // velocidad casi constante: como mucho un 3 % de corrección
        errS += (err - errS) * Math.min(1, dt * 3);
        clock += dt * rate * (1 + Math.max(-0.03, Math.min(0.03, errS / rate * 0.8)));
      }
      clock = Math.min(clock, W - HOP);
    }
    processDSP();        // también en pausa: al volver no faltan datos
    processSpectrogram();
    const headAbs = clock / HOP - 1;
    const head = ((headAbs % COLS) + COLS) % COLS;
    stemLagCols = stemHead >= 0 ? Math.max(0, headAbs - stemHead) : 0;
    stemDelay += (stemDelayTo - stemDelay) * Math.min(1, dt * 4);
    if (!paused) {
      sg.draw(head); wf.draw(head); stm.draw(head); sp.draw(dt); st.draw(now, dt);
      for (const p of panels) p.bloom();
    }

    if (now - loudT > 120) {
      loudT = now;
      const [M, S] = loudness();
      $('#lm').textContent = isFinite(M) && M > -70 ? M.toFixed(1) : '−∞';
      $('#ls').textContent = isFinite(S) && S > -70 ? S.toFixed(1) : '−∞';
      // niveles por stem en las etiquetas
      if (stm.last && now - stemLastMsg < 3000) {
        const L = stm.last, n = L.length / 4;
        for (let s = 0; s < 4; s++) {
          let a = 0; for (let i = 0; i < n; i++) a = Math.max(a, L[i * 4 + s]);
          const db = 20 * Math.log10(a + 1e-9);
          stm.meters[s].style.setProperty('--w', Math.max(0, Math.min(1, (db + 50) / 46)) * 100 + '%');
        }
      }
      if (stemInfo && stemInfo.state === 'ready') {
        $('#stm-status').textContent = `IA en ${stemInfo.device} · retraso fijo ${(stemDelayTo * HOP / rate).toFixed(2)} s`;
      }
    }
  }
}

// ------------------------------------------------------------------ UI
function hover(p, getText) {
  const ro = $('.readout', p.el);
  p.el.addEventListener('mousemove', (e) => {
    const r = p.el.getBoundingClientRect();
    ro.textContent = getText((e.clientX - r.left) / r.width, 1 - (e.clientY - r.top) / r.height);
  });
  p.el.addEventListener('mouseleave', () => { ro.textContent = ''; });
}
const freqText = (_, ty) => { const f = freqAt(ty); return `${fmtHz(f)} · ${noteOf(f)}`; };
hover(sg, freqText); hover(sp, freqText);

document.querySelectorAll('.panel').forEach(el => el.addEventListener('dblclick', () => {
  const g = $('#grid'), on = !el.classList.contains('max');
  document.querySelectorAll('.panel').forEach(x => x.classList.remove('max'));
  g.classList.toggle('solo', on); if (on) el.classList.add('max');
}));
addEventListener('keydown', (e) => {
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  if (player.key(e)) { e.preventDefault(); return; }
  if (e.key === 'f' || e.key === 'F') {
    document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
  } else if (e.key === ' ') {
    paused = !paused; document.body.classList.toggle('paused', paused); e.preventDefault();
  } else if (e.key === 'b' || e.key === 'B') {
    glowOn = !glowOn; document.body.classList.toggle('noglow', !glowOn);
  } else if (e.key === '+' || e.key === '=') {
    seconds = Math.max(2, seconds - 1); $('#secs').textContent = seconds;
  } else if (e.key === '-' || e.key === '_') {
    seconds = Math.min(18, seconds + 1); $('#secs').textContent = seconds;
  } else if (e.key === 'i' || e.key === 'I') {
    cycleAI();
  } else if (e.key === 'Escape') {
    document.querySelectorAll('.panel').forEach(x => x.classList.remove('max')); $('#grid').classList.remove('solo');
  }
});
document.addEventListener('fullscreenchange', () => document.body.classList.toggle('fs', !!document.fullscreenElement));
let idleT = 0;
addEventListener('mousemove', () => { document.body.classList.remove('idle'); clearTimeout(idleT); idleT = setTimeout(() => document.body.classList.add('idle'), 2500); });

function start() {       // cuando ya está cargado también player.js
  firstQuality();
  initDSP();
  for (const p of panels) { p.fit(); p.resize && p.resize(); }
  connect();
  requestAnimationFrame(frame);
}
