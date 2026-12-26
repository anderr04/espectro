'use strict';
/* Reproductor de archivos. Suena por <audio>, así que el visualizador lo
   recibe igual que cualquier otra música del PC. Comparte $ y send con viz.js.
   Avisa de cada cambio de canción con el evento "track" (karaoke.js). */

const player = (() => {
  const normal = new Audio();                // directo a la salida, siempre
  let au = normal;                           // el que suena: karaoke.js pone el suyo mientras mezcla
  const el = $('#player'), list = $('#list'), seek = $('#seek'), vol = $('#vol');
  let items = [], cur = null, order = [], shuffle = false, fails = 0, dragging = false, meta = 0, level = 1;
  const fmt = s => isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '–:––';
  const active = () => cur !== null;
  const at = () => items.findIndex(i => i[0] === cur);
  const fill = r => r.style.setProperty('--p', 100 * (r.value - r.min) / (r.max - r.min || 1) + '%');

  function layout() { document.body.classList.toggle('playing', active()); }
  function reorder() {                       // aleatorio: baraja una vez, sin repetir
    order = items.map(i => i[0]);
    if (shuffle) {
      for (let i = order.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [order[i], order[j]] = [order[j], order[i]]; }
      if (cur) { order.splice(order.indexOf(cur), 1); order.unshift(cur); }
    }
  }
  const track = id => document.dispatchEvent(new CustomEvent('track', { detail: id }));
  async function load(id, play = true) {
    track(id);
    cur = id; layout();
    const name = (items.find(i => i[0] === id) || [0, ''])[1], my = ++meta;
    au.src = '/media/' + id; seek.value = 0; fill(seek);
    show({ title: name, artist: '', album: '', cover: false }, id);
    if (play) au.play().catch(() => {});
    mark();
    try {
      const t = await (await fetch('/tags/' + id)).json();
      if (my === meta) show(t, id);
    } catch (e) { /* sin etiquetas: se queda el nombre del archivo */ }
  }
  function show(t, id) {
    $('#p-title').textContent = t.title; $('#p-artist').textContent = [t.artist, t.album].filter(Boolean).join(' · ');
    const url = t.cover ? location.origin + '/cover/' + id : '';
    $('#p-cover').style.backgroundImage = url ? `url("${url}")` : '';
    send({ title: (t.artist ? t.artist + ' – ' : '') + t.title + ' · Espectro' });
    if (navigator.mediaSession) {
      navigator.mediaSession.metadata = new MediaMetadata({ title: t.title, artist: t.artist, album: t.album, artwork: url ? [{ src: url }] : [] });
    }
  }
  function go(d) {
    if (!active()) return;
    if (d < 0 && au.currentTime > 4) { au.currentTime = 0; return; }
    const i = order.indexOf(cur) + d;
    if (i >= 0 && i < order.length) load(order[i]);
    else if (d < 0) au.currentTime = 0;
    else if (!au.ended) load(order[0]);
  }
  function toggle() { au.paused ? au.play().catch(() => {}) : au.pause(); }
  function close() {
    track(null);
    au.pause(); au.removeAttribute('src'); au.load(); cur = null; meta++;
    list.hidden = true; layout(); send({ title: '' });
    if (navigator.mediaSession) { navigator.mediaSession.metadata = null; navigator.mediaSession.playbackState = 'none'; }
  }
  function mark() {
    for (const r of list.children) r.classList.toggle('on', r.dataset.id === cur);
    const r = list.querySelector('.on'); if (r && !list.hidden) r.scrollIntoView({ block: 'nearest' });
    $('#p-count').textContent = items.length > 1 ? `${at() + 1} / ${items.length}` : '';
  }
  function onPlaylist(m) {
    items = m.items;
    list.replaceChildren(...items.map(([id, name]) => {
      const r = document.createElement('div'); r.dataset.id = id; r.textContent = name; r.title = name; return r;
    }));
    if (m.play) { cur = null; fails = 0; load(items[m.index][0]); }
    else if (cur && at() < 0) cur = items[m.index][0];
    reorder(); mark();
  }
  function setVolume(v, save = true) {
    v = Math.max(0, Math.min(1, v)); vol.value = v; fill(vol);
    normal.volume = au.volume = level = v * v;   // más natural al oído
    if (save) send({ volume: v });
  }
  const skip = s => { if (active() && isFinite(au.duration)) au.currentTime = Math.max(0, Math.min(au.duration - 0.1, au.currentTime + s)); };

  function playState() {
    el.classList.toggle('on', !au.paused);
    if (navigator.mediaSession) navigator.mediaSession.playbackState = au.paused ? 'paused' : 'playing';
  }
  function watch(a) {                        // solo cuenta lo que diga el que suena
    const on = (ev, f) => a.addEventListener(ev, () => { if (a === au) f(); });
    on('ended', () => go(1));
    on('playing', () => { fails = 0; });
    for (const ev of ['play', 'pause']) on(ev, playState);
    on('timeupdate', () => {
      if (!dragging && au.duration) { seek.value = au.currentTime / au.duration * 1000; fill(seek); }
      $('#p-time').textContent = fmt(dragging ? seek.value / 1000 * au.duration : au.currentTime);
      $('#p-dur').textContent = fmt(au.duration);
    });
  }
  watch(normal);
  const use = a => { au = a || normal; playState(); };
  normal.addEventListener('error', () => {
    if (!active() || au !== normal || !au.getAttribute('src')) return;
    $('#p-artist').textContent = 'No se puede reproducir este archivo';
    el.classList.remove('on');
    const my = meta;                         // lo salta, pero sin dar vueltas sin fin
    if (++fails < Math.min(5, items.length)) setTimeout(() => { if (my === meta) go(1); }, 1500);
  });
  seek.addEventListener('input', () => { dragging = true; fill(seek); $('#p-time').textContent = fmt(seek.value / 1000 * au.duration); });
  seek.addEventListener('change', () => { if (au.duration) au.currentTime = seek.value / 1000 * au.duration; dragging = false; });
  vol.addEventListener('input', () => setVolume(+vol.value));
  list.addEventListener('click', e => { const r = e.target.closest('[data-id]'); if (r) load(r.dataset.id); });
  const pick = () => send({ pick: true });
  const setShuffle = () => { shuffle = !shuffle; $('#p-shuf').classList.toggle('on', shuffle); reorder(); };
  const toggleList = () => { list.hidden = !list.hidden; mark(); };
  for (const [id, f] of [['#p-play', toggle], ['#p-prev', () => go(-1)], ['#p-next', () => go(1)], ['#p-shuf', setShuffle],
    ['#p-list', toggleList], ['#p-info', toggleList], ['#p-close', close], ['#open', pick]]) {
    $(id).addEventListener('click', f);
  }
  // que la barra espaciadora no "pulse" el último botón o mueva un deslizador
  for (const x of document.querySelectorAll('#player button, #player input, #open')) { x.tabIndex = -1; x.addEventListener('pointerup', () => setTimeout(() => x.blur())); }

  if (navigator.mediaSession) {
    const ms = navigator.mediaSession;
    ms.setActionHandler('play', toggle); ms.setActionHandler('pause', toggle);
    ms.setActionHandler('previoustrack', () => go(-1)); ms.setActionHandler('nexttrack', () => go(1));
    ms.setActionHandler('seekto', d => { au.currentTime = d.seekTime; });
  }
  // arrastrar archivos: la ruta la recoge Python (app.py); aquí solo el aviso
  let over = 0;
  addEventListener('dragover', e => { e.preventDefault(); document.body.classList.add('drop'); clearTimeout(over); over = setTimeout(() => document.body.classList.remove('drop'), 200); });
  addEventListener('drop', e => { e.preventDefault(); document.body.classList.remove('drop'); });

  function key(e) {                          // true si la tecla era para el reproductor
    if (e.key === 'o' || e.key === 'O') { pick(); return true; }
    if (!active()) return false;
    const k = { ' ': toggle, ArrowRight: () => skip(5), ArrowLeft: () => skip(-5), ArrowUp: () => setVolume(+vol.value + 0.05),
      ArrowDown: () => setVolume(+vol.value - 0.05), n: () => go(1), p: () => go(-1), s: setShuffle, l: toggleList }[e.key.length === 1 ? e.key.toLowerCase() : e.key];
    if (k) { k(); return true; }
    return false;
  }
  // El audio llega ya con el volumen aplicado: el dibujo lo compensa para que
  // se vea igual de vivo con la música baja.
  const gain = () => active() && !au.paused && level > 0 ? Math.min(12, 1 / level) : 1;
  return { onPlaylist, key, gain, setVolume, normal, watch, use, current: () => cur, get au() { return au; },
    native: v => { $('#open').hidden = !v; } };
})();
