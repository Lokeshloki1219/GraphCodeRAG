/* The file list and the counts above it */

const Files = {
  init() {
    $('fsearch').addEventListener('input', () => this._filter());
    const list = $('flist');
    list.addEventListener('click', (e) => {
      const row = e.target.closest('.file');
      if (!row) return;
      Stage.pane('stage');  // first, so that the map has its size
      // On the map a file is pointed out; anywhere else it is opened
      if (Stage.current === 'map' && AppState.map.nodes.length) Graph.find(row.dataset.path);
      else CodeViewer.open({ file: row.dataset.path });
    });
    list.addEventListener('pointerover', (e) => Graph.point(e.target.closest('.file')?.dataset.path));
    list.addEventListener('pointerleave', () => Graph.point(null));

    Events.on('map:loaded', () => this.render());
    Events.on('stats:loaded', (stats) => this.updateStats(stats));
    Events.on('file:current', (path) => this.setCurrent(path));
    Events.on('route:changed', (route) => this._marks(route));
  },

  render() {
    const { nodes, total } = AppState.map;
    const files = [...nodes].sort((a, b) => b.pieces - a.pieces || a.id.localeCompare(b.id));
    $('file-count').textContent = files.length < total ? `${files.length} of ${total.toLocaleString()}` : total || '';
    $('flist').innerHTML = files.map(f => {
      const folder = f.id.split('/').slice(0, -1).pop();
      return `
      <button class="file" data-path="${escapeHTML(f.id)}" title="${escapeHTML(f.id)}, ${f.pieces} functions, classes and other pieces">
        <i class="land" style="--land:${Graph.colour(f.id)}"></i>
        <span class="file-name">${escapeHTML(f.id.split('/').pop())}${folder ? ` <small>${escapeHTML(folder)}</small>` : ''}</span>
        <span class="file-pieces">${f.pieces}</span>
      </button>`;
    }).join('') || '<p class="quiet">No files yet</p>';
    this._filter();
  },

  /** Only the rows of the list: files on the map have the class `file` too */
  _rows() { return document.querySelectorAll('#flist .file'); },

  _filter() {
    const q = $('fsearch').value.trim().toLowerCase();
    this._rows().forEach(f => { f.hidden = !f.dataset.path.toLowerCase().includes(q); });
  },

  setCurrent(path) {
    this._rows().forEach(f => {
      const on = f.dataset.path === path;
      f.classList.toggle('active', on);
      if (on) f.scrollIntoView({ block: 'nearest' });
    });
  },

  /** Mark the files the last answer came from: `route` holds their paths */
  _marks(route) {
    this._rows().forEach(f => {
      f.querySelector('.mark')?.remove();
      if (route.has(f.dataset.path)) f.insertAdjacentHTML('afterbegin', '<i class="mark"></i>');
    });
  },

  updateStats(stats) {
    for (const [id, value] of [['funcs', stats.functions], ['classes', stats.classes], ['edges', stats.edges], ['chunks', stats.chunks]]) {
      this._count($(`stat-${id}`), value || 0);
    }
    $('past-note').hidden = !stats.past_note;
    $('past-note').querySelector('p').textContent = stats.past_note || '';
  },

  /** Roll a number from the one shown to the new one */
  _count(el, to) {
    const from = Number(el.dataset.value || 0), start = performance.now(), run = el.run = {};
    el.dataset.value = to;
    const step = (now) => {
      if (el.run !== run) return;
      const t = calm() ? 1 : Math.min(1, Math.max(0, now - start) / 600);
      el.textContent = Math.round(from + (to - from) * (1 - (1 - t) ** 3)).toLocaleString();
      if (t < 1) requestAnimationFrame(step);
    };
    step(start);
    setTimeout(() => { if (el.run === run) el.textContent = to.toLocaleString(); }, 700);  // hidden tabs draw no frames
  },
};
