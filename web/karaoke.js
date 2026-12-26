'use strict';
/* Karaoke, solo para archivos. La canción ya separada llega en un único audio
   de 4 canales (base y voz) y aquí se mezcla. El <audio> del reproductor no se
   toca: suena siempre directo a la salida, y con el karaoke apagado de aquí no
   queda nada funcionando. Usa player (player.js) y $ (viz.js). */

const KARAOKE_RATE = 44100, KARAOKE_MAX = 15 * 60;

// La canción entera en PCM: canal izquierdo y luego derecho, en float32. Se
// descodifica aquí porque la ventana abre todos los formatos que suenan.
async function karaokeDecode(id, signal) {
  const raw = await (await fetch('/media/' + id, { signal })).arrayBuffer();
  const buf = await new OfflineAudioContext(2, 1, KARAOKE_RATE).decodeAudioData(raw);
  if (buf.numberOfChannels > 2) throw new Error('solo canciones en mono o estéreo');
  if (buf.duration > KARAOKE_MAX) throw new Error('dura más de 15 minutos');
  return { frames: buf.length, body: new Blob([buf.getChannelData(0), buf.getChannelData(buf.numberOfChannels - 1)]) };
}

const karaoke = typeof player === 'undefined' ? null : (() => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const once = (el, ev) => new Promise((ok, no) => {
    el.addEventListener(ev, ok, { once: true }); el.addEventListener('error', () => no(new Error('no se puede leer')), { once: true });
  });
  const post = (path, body) => fetch('/karaoke/' + path, { method: 'POST', body });
  const json = async path => (await fetch('/karaoke/' + path)).json();
  const { normal } = player;

  let on = false, run = 0, abort = null, voice = 0;
  let mixer = null;                          // lo que suena por el karaoke, si suena

  // ---------------------------------------------------------------- panel
  const btn = document.createElement('button');
  btn.id = 'k-btn'; btn.title = 'Karaoke (K)';
  btn.innerHTML = '<svg viewBox="0 0 24 24"><path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.900V21h2v-3.100A7 7 0 0 0 19 11z"/></svg>';
  $('#p-shuf').before(btn);
  const box = document.createElement('div');
  box.id = 'karaoke'; box.hidden = true;
  box.innerHTML = `
    <div class="row"><span id="k-state"></span><button id="k-cancel">Cancelar</button></div>
    <div id="k-bar"></div><div id="k-warn"></div>
    <div><div class="row"><label for="k-voice">Voz</label><output id="k-pct"></output></div>
    <input id="k-voice" type="range" min="0" max="100" step="1" value="0"></div>
    <div class="row" id="k-cache"><span id="k-used"></span>
      <select id="k-limit" title="Límite de lo guardado en el disco">${[512, 1024, 2048, 5120, 10240, 20480]
        .map(m => `<option value="${m}">${m < 1024 ? m + ' MB' : m / 1024 + ' GB'}</option>`).join('')}</select>
      <button id="k-clear" title="Borra las canciones preparadas, menos la que suena">Borrar</button></div>`;
  $('#player').after(box);
  const slider = $('#k-voice');

  function show(text, { progress = null, warn = '' } = {}) {
    $('#k-state').textContent = text; $('#k-warn').textContent = warn; $('#k-warn').hidden = !warn;
    $('#k-bar').hidden = $('#k-cancel').hidden = progress === null;
    $('#k-bar').style.setProperty('--p', 100 * (progress || 0) + '%');
  }
  const ready = () => voice === 100 ? 'Lista: baja la voz para cantar tú' : 'Lista';
  async function showCache(path, body) {
    if (path) await post(path, body);
    const s = await json('settings'), sel = $('#k-limit');
    $('#k-used').textContent = `En disco ${s.used_mb} MB de`;
    if (![...sel.options].some(o => +o.value === s.limit_mb)) sel.add(new Option(s.limit_mb + ' MB', s.limit_mb));
    sel.value = s.limit_mb;
  }

  // ---------------------------------------------------------------- mezcla
  // Un MP3 u OGG, tras un salto, no suena exactamente en su currentTime (se han
  // medido hasta 93 ms). Aquí se averigua cuánto: dos <audio> mudos dan ese mismo
  // salto, uno con la canción y otro con la ya preparada, que es exacta, y se mira
  // en el mismo instante por dónde va cada uno. Devuelve segundos de más.
  async function drift(id, t) {
    const R = KARAOKE_RATE, N = 8192, S = 8000, ctx = new AudioContext({ sampleRate: R });
    try {
      const first = Math.max(0, Math.round(t * R) - S - N), last = first + 2 * S + 2 * N + R;
      const raw = await (await fetch('/karaoke/audio/' + id, { headers: { Range: `bytes=${44 + first * 8}-${43 + last * 8}` } })).arrayBuffer();
      const q = new Int16Array(raw, 0, (raw.byteLength >> 3) * 4), ref = new Float32Array(q.length / 4), x = new Float32Array(N);
      for (let i = 0; i < ref.length; i++) ref[i] = q[4 * i] + q[4 * i + 1] + q[4 * i + 2] + q[4 * i + 3];
      const probes = await Promise.all(['/karaoke/audio/', '/media/'].map(async path => {
        const a = new Audio(path + id), an = new AnalyserNode(ctx, { fftSize: N });
        ctx.createMediaElementSource(a).connect(an);
        await once(a, 'loadeddata');
        a.currentTime = t; await once(a, 'seeked');
        return { a, an };
      }));
      await Promise.all(probes.map(p => p.a.play()));
      const seen = [];
      for (let shot = 0; shot < 3; shot++) {
        await wait(shot ? 90 : 350);
        const lags = probes.map(p => { p.an.getFloatTimeDomainData(x); return [x.slice(), Math.round(p.a.currentTime * R) - N - first]; })
          .map(([y, at]) => {
            let best = 0.7, lag = null, es = 0;
            for (let i = 0; i < N; i += 8) es += y[i] * y[i];
            for (let k = Math.max(-S, -at); k <= S && at + k + N <= ref.length; k++) {
              let c = 0, e = 0;
              for (let i = 0, j = at + k; i < N; i += 8, j += 8) { c += y[i] * ref[j]; e += ref[j] * ref[j]; }
              const r = c / Math.sqrt(e * es + 1e-9);
              if (r > best) { best = r; lag = k; }
            }
            return lag;
          });
        if (lags[0] !== null && lags[1] !== null) seen.push((lags[1] - lags[0]) / R);
      }
      for (const p of probes) { p.a.pause(); p.a.removeAttribute('src'); p.a.load(); }
      return seen.length ? seen.sort((a, b) => a - b)[seen.length >> 1] : 0;      // en silencio no hay con qué comparar
    } finally { ctx.close(); }
  }
  let jumped = 0, skew = 0;                  // último salto del <audio> normal y cuánto se va (null: sin medir)
  normal.addEventListener('seeking', () => { if (normal.currentTime !== jumped) { jumped = normal.currentTime; skew = null; } });
  normal.addEventListener('emptied', () => { jumped = 0; skew = 0; });

  function build(id, meta) {
    const ctx = new AudioContext({ latencyHint: 'playback' }), el = new Audio('/karaoke/audio/' + id);
    el.volume = normal.volume;
    const node = (T, o) => new T(ctx, { channelInterpretation: 'discrete', ...o });
    const split = node(ChannelSplitterNode, { numberOfOutputs: 4 }), vox = node(GainNode, { gain: 1 }), out = node(GainNode, { gain: 0 });
    const base = node(ChannelMergerNode, { numberOfInputs: 2 }), v = node(ChannelMergerNode, { numberOfInputs: 2 });
    ctx.createMediaElementSource(el).connect(split);
    for (const c of [0, 1]) { split.connect(base, c, c); split.connect(v, c + 2, c); }
    v.connect(vox); base.connect(out); vox.connect(out); out.connect(ctx.destination);
    const glide = (p, x, s, late = 0) => { const t = ctx.currentTime + late; p.cancelScheduledValues(t); p.setValueAtTime(p.value, t); p.linearRampToValueAtTime(x, t + s); };
    const m = {
      el, id, level: 1, open: false,
      // Deshace la ganancia con que se guardó. Solo si aun así no cabe en la salida
      // baja lo justo: el pico de base + k·voz nunca pasa de esta interpolación.
      gain: () => Math.min(1, 1 / Math.max(1e-6, el.volume * ((1 - m.level) * meta.peak_base + m.level * meta.peak_mix))) / meta.gain,
      set(level, s = 0.03, late = 0) { m.level = level; glide(vox.gain, level, s, late); glide(out.gain, m.open ? m.gain() : 0, s, late); },
      late: 0,                               // cuánto va lo que se oye por detrás de currentTime
      async ready() {
        await Promise.all([once(el, 'canplay'), ctx.resume()]);
        for (const t0 = performance.now(); seen < 60 && performance.now() - t0 < 1500;) await wait(20);
      },
      drop() { if (ctx.state === 'closed') return; el.pause(); el.removeAttribute('src'); el.load(); ctx.close(); clearInterval(timer); },
    };
    // outputLatency viene redondeada a 8 ms. Esto no, pero avanza a bloques de unos
    // 20 ms: hay que promediar muchas lecturas.
    let seen = 0;
    const timer = setInterval(() => {
      const o = ctx.getOutputTimestamp(), v = ctx.currentTime - o.contextTime - (performance.now() - o.performanceTime) / 1000;
      if (o.contextTime > 0 && v > 0 && v < 1) m.late += (v - m.late) / Math.min(++seen, 300);
    }, 5);
    el.addEventListener('volumechange', () => { if (m.open) m.set(m.level, 0.01); });
    el.addEventListener('error', () => { if (mixer === m) { rescue(m); show('Se ha perdido la canción preparada'); } });
    player.watch(el);
    return m;
  }

  // Pasa el sonido de un <audio> a otro sin que se note, en los dos sentidos. El
  // que entra arranca en silencio, se ajusta con la velocidad hasta ir a la par y
  // se cruzan. Si mientras tanto se pausa o se salta, se empieza otra vez.
  async function handover(m, entering, alive) {
    const [from, to] = entering ? [normal, m.el] : [m.el, normal];
    const at = el => el.currentTime + (el === normal ? skew : el.paused ? 0 : -m.late);
    const place = async t => {               // deja `to` parado en t, sabiendo dónde ha caído de verdad
      if (!entering) {
        normal.src = '/media/' + m.id; await once(normal, 'loadeddata');
        if (!alive()) return;                // ya hay otra canción en este mismo <audio>: no tocarla
      }
      to.currentTime = t; await once(to, 'seeked');
      if (entering || !alive()) return;
      const s = await drift(m.id, t);
      if (alive()) skew = s;
    };
    if (!alive()) return false;
    to.muted = !entering;
    to.preservesPitch = false;
    try {
      while (alive()) {
        if (entering && skew === null) skew = await drift(m.id, jumped);
        const still = from.paused, now = from.ended ? 0 : at(from), t = now + (still ? 0 : entering ? 0.4 : 1.2);
        if (entering && !still && t > from.duration - 1) { await wait(200); continue; }     // se acaba: ya no merece la pena
        await place(Math.max(0, Math.min(t, from.duration - 0.05)));
        if (!alive() || from.seeking || from.paused !== still) continue;
        if (still) {
          if (Math.abs((from.ended ? 0 : at(from)) - now) > 0.01) continue;
          await cross(m, entering, 0, alive); return true;
        }
        await wait(Math.max(0, at(to) - at(from)) * 1000 - 40);
        await to.play();
        for (let i = 0; i < 8 && alive() && !from.paused && !from.seeking; i++) {
          await wait(i ? 100 : 200);
          let gap = 0, n = 0;
          for (const t0 = performance.now(); performance.now() - t0 < 320; n++) { gap += at(to) - at(from); await wait(7); }
          gap /= n;
          if (!alive()) return false;
          if (Math.abs(gap) < (i < 2 ? 0.003 : 0.006) || i === 7) { await cross(m, entering, 0.08, alive); return true; }
          if (Math.abs(gap) > 0.4) break;
          const s = Math.max(0.25, Math.abs(gap) * 5), t0 = performance.now();
          to.playbackRate = 1 - gap / s;
          while (performance.now() - t0 < s * 1000 - 2) await wait(1);
          to.playbackRate = 1;
        }
        if (alive()) to.pause();
      }
      return false;
    } finally { if (alive() || player.au !== to) { if (player.au !== to) to.pause(); reset(to); } }
  }
  const reset = el => { el.playbackRate = 1; el.preservesPitch = true; el.muted = false; };
  async function cross(m, entering, s, alive) {
    const v = player.au.volume, fade = s ? k => k : () => 1, gone = () => player.au !== (entering ? m.el : normal);
    if (entering) { mixer = m; if (m.el.volume !== v) m.el.volume = v; } else { normal.volume = 0; mixer = null; }
    reset(entering ? m.el : normal);
    player.use(entering ? m.el : null);
    m.open = entering; m.set(1, s, entering ? s / 2 : s / 4);   // el volumen de un <audio> tarda algo más en notarse que esto
    for (let t0 = performance.now(), k = 0; k < 1 && !gone();) {   // el normal no pasa por Web Audio: su volumen, a mano
      k = s ? Math.min(1, (performance.now() - t0) / 1000 / s) : 1;
      normal.volume = v * (entering ? 1 - fade(k) : fade(k));
      if (k < 1) await wait(4);
    }
    if (s) await wait(150);                  // que termine de sonar lo que ya va camino de la salida
    if (!entering) m.drop();
    else if (!gone()) normal.pause();
    if (!gone()) normal.volume = v;
  }

  async function enter(id, meta, warn, alive) {
    const m = build(id, meta);
    let ok = false;
    try {
      await m.ready();
      ok = await handover(m, true, alive);
    } finally { if (!ok && mixer !== m) m.drop(); }
    if (!ok || !alive()) return;
    show(ready(), { warn });
    m.set(voice / 100, 0.4);                 // entra con la voz entera, igual que sonaba, y luego la baja
  }
  function rescue(m) {                       // el archivo preparado ya no está: seguir con el normal donde iba
    const t = m.el.currentTime, playing = !m.el.paused;
    mixer = null; player.use(null); reset(normal); normal.currentTime = t;
    if (playing) normal.play().catch(() => {});
    m.drop();
  }
  async function leave(m) {
    m.set(1, 0.25);                          // primero vuelve la voz: a partir de ahí suenan igual
    await wait(m.el.paused ? 0 : 260);
    const my = run, alive = () => !on && my === run && mixer === m;
    try { await handover(m, false, alive); } catch (e) { if (alive()) rescue(m); }
  }

  // ---------------------------------------------------------------- trabajo
  async function prepare(id, delay) {
    const my = ++run, alive = () => on && my === run && player.current() === id;
    if (abort) abort.abort();
    abort = new AbortController();
    show('Preparando…', { progress: 0 });
    try {
      await post('cancel');                  // lo de la canción anterior ya no sirve
      let s = await json('state/' + id);
      if (s.state !== 'ready') {
        if (delay) await wait(delay);        // saltando de canción en canción no se prepara ninguna
        if (!alive()) return;
        if (normal.duration > KARAOKE_MAX && isFinite(normal.duration)) throw new Error('dura más de 15 minutos');
        show('Abriendo la canción…', { progress: 0 });
        const pcm = await karaokeDecode(id, abort.signal);
        if (!alive()) return;
        const r = await fetch(`/karaoke/start/${id}?frames=${pcm.frames}`, { method: 'POST', body: pcm.body, signal: abort.signal });
        if (!r.ok) throw new Error('no se ha podido pasar el audio');
        let t0 = 0;                          // desde que hay progreso, para calcular lo que queda
        while (alive() && (s = await json('state/' + id)).state !== 'ready') {
          if (s.state === 'error' || s.state === 'none') throw new Error(s.error || 'se ha interrumpido');
          if (s.state === 'separando' && !t0) t0 = performance.now();
          const left = s.progress > 0.05 ? (performance.now() - t0) / 1000 / s.progress * (1 - s.progress) : 0;
          show(s.state === 'separando' ? `Separando la voz… ${Math.round(s.progress * 100)} %`
            + (left > 90 ? ` · quedan ${Math.round(left / 60)} min` : left > 5 ? ` · quedan ${Math.ceil(left / 5) * 5} s` : '')
            : s.trying ? `Probando ${s.trying} (solo la primera vez)…` : 'Cargando la IA…',
            { progress: s.progress, warn: [s.warn, s.resting ? 'La IA en vivo descansa mientras tanto' : ''].filter(Boolean).join('. ') });
          await wait(400);
        }
      }
      if (!alive()) return;
      show('Entrando…', { warn: s.warn });
      showCache();
      await enter(id, s.meta, s.warn, alive);
    } catch (e) {
      if (alive()) show('Sin karaoke: ' + e.message);
    }
  }
  const tell = id => document.dispatchEvent(new CustomEvent('karaoke', { detail: id }));    // la vista (lyrics.js)
  function setOn(x) {
    if (x === on || (x && !player.current())) return;
    on = x; btn.classList.toggle('on', on); box.hidden = !on;
    tell(on ? player.current() : null);
    if (on) {
      showCache();
      run++;                                 // si aún se estaba apagando, que lo deje
      if (mixer) { json('state/' + mixer.id); mixer.set(voice / 100, 0.3); show(ready()); } else prepare(player.current(), 0);
      return;
    }
    run++; if (abort) abort.abort();
    post('cancel');
    if (mixer) leave(mixer);
  }

  document.addEventListener('track', e => {  // cambia la canción o se cierra el reproductor (null)
    run++;                                   // lo que estuviera a medias ya no vale
    if (mixer) { const m = mixer, v = m.el.volume; mixer = null; player.use(null); reset(normal); normal.volume = v; m.drop(); }
    if (!e.detail) setOn(false);
    else if (on) { tell(e.detail); prepare(e.detail, 2000); }
  });
  addEventListener('pagehide', () => { if (on) navigator.sendBeacon('/karaoke/cancel'); });
  addEventListener('keydown', e => {
    if (e.key.toLowerCase() === 'k' && !e.ctrlKey && !e.altKey && !e.metaKey && !e.repeat) setOn(!on);
  });
  function setVoice(v) {
    voice = v; slider.value = v; slider.style.setProperty('--p', v + '%'); $('#k-pct').textContent = v + ' %';
    if (mixer && on) { mixer.set(v / 100); $('#k-state').textContent = ready(); }
  }
  slider.addEventListener('input', () => setVoice(+slider.value));
  btn.addEventListener('click', () => setOn(!on));
  $('#k-cancel').addEventListener('click', () => setOn(false));
  $('#k-limit').addEventListener('change', e => showCache('settings', JSON.stringify({ limit_mb: +e.target.value })));
  $('#k-clear').addEventListener('click', () => showCache('clear'));
  // que las teclas del reproductor no muevan estos controles (igual que en player.js)
  for (const x of [btn, ...box.querySelectorAll('button, input, select')]) { x.tabIndex = -1; x.addEventListener('pointerup', () => { if (x.id !== 'k-limit') setTimeout(() => x.blur()); }); }
  $('#k-limit').addEventListener('change', e => e.target.blur());
  setVoice(0);
  // punto de la canción que se está oyendo ahora mismo
  const at = () => mixer ? mixer.el.currentTime - (mixer.el.paused ? 0 : mixer.late) : normal.currentTime + (skew || 0);
  return { setOn, setVoice, at, get mixer() { return mixer; }, get on() { return on; } };
})();
