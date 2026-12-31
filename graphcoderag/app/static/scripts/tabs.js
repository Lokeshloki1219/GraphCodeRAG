/* The stage: whether Map, Code or Results is showing, and which panels are open.
   The view is kept in the address. */

const Stage = {
  views: ['map', 'code', 'results'],
  current: 'map',

  init() {
    this.views.forEach(v => $(`tab-${v}`).addEventListener('click', () => this.show(v)));
    $('views').addEventListener('keydown', (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      const views = this.views.filter(v => $(`tab-${v}`).offsetParent);
      const next = views[(views.indexOf(this.current) + step + views.length) % views.length];
      this.show(next);
      $(`tab-${next}`).focus();
    });
    window.addEventListener('hashchange', () => this._fromAddress());

    $('btn-files').addEventListener('click', () => this.toggleFiles());
    $('files').addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !compact()) { this.toggleFiles(false); $('btn-files').focus(); }
    });
    $('btn-tall').addEventListener('click', () => {
      const tall = $('ask').classList.toggle('tall');
      $('btn-tall').setAttribute('aria-expanded', tall);
      Events.emit('layout:changed');
    });

    $('panes').addEventListener('click', (e) => {
      const { pane, view } = e.target.closest('button')?.dataset || {};
      if (view) this.show(view); else if (pane) this.pane(pane);
    });
    this._fromAddress();
    this._bar();
  },

  _fromAddress() {
    const view = location.hash.slice(1);
    if (this.views.includes(view) && view !== this.current) this.show(view);
  },

  /** `from` is a point on the screen {x, y} for the view to grow out of */
  show(view, from) {
    this.pane('stage');
    if (view === this.current) return;
    this.current = document.body.dataset.view = view;
    for (const v of this.views) {
      const on = v === view;
      $(`tab-${v}`).setAttribute('aria-selected', on);
      $(`tab-${v}`).tabIndex = on ? 0 : -1;
      if (v !== 'map') $(`view-${v}`).hidden = !on;  // the map stays behind the others
    }
    const el = $(`view-${view}`);
    el.classList.toggle('from-map', !!from);
    if (from) {
      const box = el.getBoundingClientRect();
      el.style.setProperty('--x', `${from.x - box.x}px`);
      el.style.setProperty('--y', `${from.y - box.y}px`);
    }
    // The map cannot keep the focus while it is covered
    if (view !== 'map' && $('view-map').contains(document.activeElement)) el.querySelector('[tabindex]')?.focus({ preventScroll: true });
    $('view-map').inert = view !== 'map';
    history.replaceState(null, '', `#${view}`);
    this._bar();
    Events.emit('stage:shown', view);
  },

  /** Room for the list of files or the card of a file, not for both */
  narrow() { return innerWidth < 1440 && !compact(); },

  toggleFiles(open = $('shell').classList.contains('no-files')) {
    if (open === !$('shell').classList.contains('no-files')) return;
    if (open && this.narrow()) Graph.select(null);
    $('shell').classList.toggle('no-files', !open);
    $('btn-files').setAttribute('aria-expanded', open);
    Events.emit('layout:changed');
  },

  /** Small screens show one panel at a time: ask, files, or the stage alone */
  pane(name) {
    if (document.body.dataset.pane === name) return;
    document.body.dataset.pane = name;
    this._bar();
    Events.emit('layout:changed');
  },

  _bar() {
    const { pane, view } = document.body.dataset;
    document.querySelectorAll('#panes button').forEach(b =>
      b.setAttribute('aria-pressed', b.dataset.pane ? b.dataset.pane === pane : pane === 'stage' && b.dataset.view === view));
  },
};
