'use strict';
/* Vista de karaoke: la letra en grande sobre el visualizador. Se entera de lo
   que pasa por el evento "karaoke" (karaoke.js) y no toca el sonido. */

(() => {
  const view = document.createElement('div'); view.id = 'k-view'; view.hidden = true;
  view.innerHTML = '<div id="k-lines"></div><div id="k-card" hidden></div><button id="k-exit" title="Cerrar la vista (Esc)">✕</button>';
  $('#grid').after(view);
  const row = document.createElement('div'); row.className = 'row'; row.id = 'k-letra';
  row.innerHTML = `<span>Letra <output id="k-off"></output></span><button id="k-minus" title="La letra sale antes (,)">−</button>
    <button id="k-plus" title="La letra sale después (.)">+</button><button id="k-other" title="No es esta letra: elegir otra">Otra</button><button id="k-show" title="Ver u ocultar la letra (V)">Vista</button>`;
  $('#k-cache').before(row);
  const online = document.createElement('label'); online.className = 'row'; online.id = 'k-net';
  online.innerHTML = '<span>Buscar letras en LRCLIB</span><input type="checkbox">';
  $('#k-cache').before(online);
  const box = $('#k-lines', view), card = $('#k-card', view), net = $('input', online);

  let id = null, data = null, now = -2, open = true, before = null, saveT = 0, asked = 0;
  const secs = () => Math.round(player.normal.duration) || 0;
  const post = body => fetch('/karaoke/lyrics/' + id, { method: 'POST', body: JSON.stringify(body) }).then(r => r.json());

  // ---------------------------------------------------------------- vista
  // Detrás, solo el espectrograma a pantalla completa (lo mismo que hace un doble clic).
  function show(x) {
    x = x && id !== null;
    $('#k-show').classList.toggle('on', x);
    if (x === !view.hidden) return;
    const grid = $('#grid'), max = $('.panel.max', grid);
    if (x) {
      before = max; if (max) max.classList.remove('max');
      grid.classList.add('solo'); $('#p-sg').classList.add('max');
    } else {
      $('#p-sg').classList.remove('max');
      if (before && grid.classList.contains('solo')) before.classList.add('max'); else grid.classList.remove('solo');
    }
    view.hidden = !x; document.body.classList.toggle('letra', x);
    now = -2;
    if (x) requestAnimationFrame(tick);
  }
  function tick() {
    if (view.hidden) return;
    requestAnimationFrame(tick);
    if (!data || !data.synced) return;
    const t = karaoke.at() - data.offset, L = data.lines;
    let i = Math.max(now, -1);
    if (i >= L.length || (i >= 0 && L[i][0] > t)) i = -1;      // ha saltado hacia atrás
    while (i + 1 < L.length && L[i + 1][0] <= t) i++;
    if (i === now) return;
    const first = now === -2;
    now = i;
    for (const r of box.children) r.className = '';
    const r = box.children[Math.max(0, i)];
    if (i >= 0) r.className = 'now';
    for (let k = 0; k < i; k++) box.children[k].className = 'past';
    if (first) { box.style.transition = 'none'; requestAnimationFrame(() => { box.style.transition = ''; }); }
    box.style.transform = `translateY(${-(r.offsetTop + r.offsetHeight / 2)}px)`;
  }
  addEventListener('resize', () => { now = -2; });

  // ---------------------------------------------------------------- letra
  function render(d) {
    data = d; now = -2;
    net.checked = d.allowed === true;
    box.className = d.synced ? 'synced' : ''; box.style.transform = '';
    box.replaceChildren(...d.lines.map(([, text]) => {
      const r = document.createElement('p'); r.textContent = text || (d.synced ? '♪' : '\u00a0'); return r;
    }));
    offset();
    if (d.lines.length) {
      note(!d.synced ? 'Esta letra no está sincronizada: no puede seguir la canción'
        : d.warn || (d.options.length > 1 && d.fresh ? 'Hay varias letras para esta canción. ¿No es esta? Pulsa «Otra» en el panel' : ''));
    } else if (d.warn) note(d.warn);
    else ask(d.allowed === false ? 'No hay letra junto a la canción' : '');
  }
  function offset() {
    const o = data ? data.offset : 0;
    $('#k-off').textContent = data && data.synced ? (o > 0 ? '+' : '') + o.toFixed(1).replace('.', ',').replace('-', '−') + ' s' : '';
    for (const b of [$('#k-minus'), $('#k-plus')]) b.disabled = !data || !data.synced;
    $('#k-other').disabled = !data || data.source === 'archivo';       // el .lrc lo ha puesto el usuario
  }
  function move(d) {
    if (!data || !data.synced) return;
    data.offset = Math.round((data.offset + d) * 10) / 10; now = -2; offset();
    clearTimeout(saveT); const my = id, o = data.offset;
    saveT = setTimeout(() => { if (my === id) post({ offset: o }); }, 500);
  }
  function note(text) {
    card.hidden = !text; card.className = 'note'; card.textContent = text || '';
    clearTimeout(note.t); if (text && data.synced) note.t = setTimeout(() => { card.hidden = true; }, 7000);
  }

  // Las letras encontradas, con cómo empieza cada una, para elegir a ojo.
  function other() {
    if (!data || data.source === 'archivo') return;
    if (!view.hidden && !card.hidden && card.className === 'pick') { card.hidden = true; return; }
    open = true; show(true); clearTimeout(note.t);
    if (!data.options.length) { ask(); return; }
    card.hidden = false; card.className = 'pick';
    card.innerHTML = '<h3>¿Cuál es la letra?</h3><div class="opts"></div><div class="row"><button name="more">Buscar con otro nombre</button><button name="shut">Cerrar</button></div>';
    $('.opts', card).append(...data.options.map((o, i) => {
      const b = document.createElement('button'), t = document.createElement('b'), s = document.createElement('small');
      b.classList.toggle('on', i === data.choice);
      t.textContent = o.start.join(' / ') || 'Instrumental, sin letra';
      s.textContent = [o.found, o.album, o.synced ? '' : 'sin sincronizar'].filter(Boolean).join(' · ');
      b.append(t, s);
      b.addEventListener('click', async () => { const my = id, r = await post({ choose: i }); if (my === id) render(r); });
      return b;
    }));
    $('[name=more]', card).addEventListener('click', () => ask('Buscar otra letra'));
    $('[name=shut]', card).addEventListener('click', () => { card.hidden = true; });
  }

  // Pide permiso enseñando exactamente lo que saldría; los datos se pueden corregir.
  function ask(why) {
    const q = data.query, always = data.allowed === true;
    card.hidden = false; card.className = '';
    card.innerHTML = `<h3></h3><p>${always ? 'Prueba a corregir los datos:' : '¿La busco en LRCLIB (lrclib.net), una base de letras gratuita? Solo se envía esto:'}</p>
      <label>Artista <input name="artist" maxlength="200"></label><label>Título <input name="title" maxlength="200"></label><small></small>
      <div class="row">${always ? '<button name="once">Buscar</button>'
        : '<button name="always">Buscar siempre</button><button name="once">Solo esta vez</button><button name="no">No buscar</button>'}</div>`;
    $('h3', card).textContent = why || 'Esta canción no tiene un .lrc al lado';
    $('[name=artist]', card).value = q.artist; $('[name=title]', card).value = q.title;
    const rest = () => { const x = $('small', card); if (x) x.textContent = [q.album && 'Álbum: ' + q.album, `Duración: ${secs() ? secs() + ' s' : '…'}`].filter(Boolean).join(' · '); };
    rest(); if (!secs()) player.normal.addEventListener('loadedmetadata', rest, { once: true });
    const go = extra => search({ artist: $('[name=artist]', card).value, title: $('[name=title]', card).value, album: q.album, seconds: secs() }, extra);
    for (const b of card.querySelectorAll('button')) b.addEventListener('click', async () => {
      if (b.name === 'no') { await post({ allow: false }); data.allowed = false; net.checked = false; note('Sin letra. Puedes activar la búsqueda en el panel'); }
      else go(b.name === 'always' ? { allow: true } : { once: true });
    });
    for (const i of card.querySelectorAll('input')) i.addEventListener('keydown', e => {
      e.stopPropagation(); if (e.key === 'Enter') go(always ? {} : { once: true }); if (e.key === 'Escape') i.blur();
    });
  }
  async function search(q, extra = {}) {
    if (!q.title.trim()) return;
    const my = ++asked, song = id;
    if (extra.allow) { data.allowed = true; net.checked = true; }
    data.query = { ...data.query, artist: q.artist, title: q.title };
    note('Buscando la letra…');
    let r;
    try { r = await post({ ...extra, search: q }); } catch (e) { r = { error: 'no se ha podido buscar' }; }
    if (my !== asked || song !== id) return;
    r.error ? ask('No la he encontrado: ' + r.error) : render({ ...r, fresh: true });
  }
  async function load(song) {
    id = song; data = null; asked++; clearTimeout(saveT); box.replaceChildren(); card.hidden = true; offset();
    if (song === null) { show(false); return; }
    show(open);
    let d;
    try { d = await (await fetch('/karaoke/lyrics/' + song)).json(); } catch (e) { return; }
    if (song !== id) return;
    render(d);
    if (!d.lines.length && !d.warn && d.allowed === true) {
      for (let i = 0; i < 40 && !isFinite(player.normal.duration); i++) await new Promise(r => setTimeout(r, 50));
      if (song === id) search({ ...d.query, seconds: secs() });
    }
  }

  document.addEventListener('karaoke', e => { if (e.detail !== id) load(e.detail); });
  const toggle = () => { if (id !== null) { open = view.hidden; show(open); } };
  $('#k-show').addEventListener('click', toggle);
  $('#k-exit').addEventListener('click', toggle);
  $('#k-minus').addEventListener('click', () => move(-0.1));
  $('#k-plus').addEventListener('click', () => move(0.1));
  $('#k-other').addEventListener('click', other);
  net.addEventListener('change', async () => {
    if (!data) return;
    await post({ allow: net.checked }); data.allowed = net.checked;
    if (net.checked && !data.lines.length) search({ ...data.query, seconds: secs() });
  });
  addEventListener('keydown', e => {
    if (id === null || e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.key === 'v' || e.key === 'V') toggle();
    else if (e.key === 'Escape' && !view.hidden) toggle();
    else if (e.key === ',') move(-0.1);
    else if (e.key === '.') move(0.1);
  });
  for (const x of [...row.querySelectorAll('button'), $('#k-exit'), net]) { x.tabIndex = -1; x.addEventListener('pointerup', () => setTimeout(() => x.blur())); }
})();
