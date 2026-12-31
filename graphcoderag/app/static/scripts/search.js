/* Search by meaning. Arrow keys move through the results, Enter opens one. */

const Search = {
  _timer: null,
  _last: 0,
  _results: [],
  _at: 0,

  init() {
    const input = $('global-search-input'), list = $('search-results');
    $('btn-search').addEventListener('click', () => this.open());
    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); this.open(); }
    });
    if (/Mac/.test(navigator.platform)) document.querySelector('.search-btn kbd').textContent = '⌘ K';

    input.addEventListener('input', () => {
      clearTimeout(this._timer);
      this._timer = setTimeout(() => this.run(input.value.trim()), 250);
    });
    input.addEventListener('keydown', (e) => {
      const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
      if (step && this._results.length) {
        e.preventDefault();
        this._pick((this._at + step + this._results.length) % this._results.length);
      } else if (e.key === 'Enter' && !list.classList.contains('stale')) {
        this._open(this._at);
      }
    });
    list.addEventListener('click', (e) => {
      const row = e.target.closest('.result');
      if (row) this._open(Number(row.dataset.i));
    });
    list.addEventListener('pointermove', (e) => {
      const row = e.target.closest('.result');
      if (row && Number(row.dataset.i) !== this._at) this._pick(Number(row.dataset.i), false);
    });
    Events.on('workspace:changed', () => { input.value = ''; this._show([]); });
  },

  open() {
    if (document.querySelector('dialog[open]')) return;
    $('search-dialog').showModal();
    $('global-search-input').select();
  },

  async run(query) {
    const request = ++this._last;
    if (!query) return this._show([]);
    $('search-results').classList.add('stale');
    let problem = '';
    const data = await API.post('/search', { query, top_k: 15 }, m => { problem = m; });
    if (request !== this._last) return;  // a newer search is on its way
    this._show(data?.results || [], problem || 'Nothing found. Try to describe what the code does.');
  },

  _show(results, message) {
    this._results = results;
    const list = $('search-results');
    list.classList.remove('stale');
    list.innerHTML = results.map((r, i) => `
      <div class="result" role="option" id="result-${i}" data-i="${i}">
        <strong>${escapeHTML(r.name || fileLabel(r.file))}</strong><span class="score" title="How close the meaning is">${Math.round(r.similarity * 100)}%</span>
        <small>${escapeHTML(r.file)}, lines ${r.line_start} to ${r.line_end}</small>
        ${r.docstring ? `<p>${escapeHTML(r.docstring)}</p>` : ''}
      </div>`).join('') || (message ? `<p class="quiet">${escapeHTML(message)}</p>` : '');
    list.scrollTop = 0;
    this._pick(0);
  },

  _pick(i, scroll = true) {
    this._at = i;
    document.querySelectorAll('.result').forEach((el, n) => {
      el.setAttribute('aria-selected', n === i);
      if (n === i && scroll) el.scrollIntoView({ block: 'nearest' });
    });
    $('global-search-input').setAttribute('aria-activedescendant', this._results.length ? `result-${i}` : '');
  },

  _open(i) {
    const r = this._results[i];
    if (!r) return;
    $('search-dialog').close();
    CodeViewer.open({ file: r.file, start: r.line_start, end: r.line_end, name: r.name });
  },
};
