/* The stage: which of Map, Code and Evaluation is showing. The choice is kept in the address. */

const Stage = {
  views: ['map', 'code', 'evaluation'],
  current: 'map',

  init() {
    this.views.forEach(v => $(`tab-${v}`).addEventListener('click', () => this.show(v)));
    $('views').addEventListener('keydown', (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      const next = this.views[(this.views.indexOf(this.current) + step + 3) % 3];
      this.show(next);
      $(`tab-${next}`).focus();
    });
    window.addEventListener('hashchange', () => this._fromAddress());

    $('btn-files').addEventListener('click', () => this.toggleFiles());
    if (innerWidth <= 1180) this.toggleFiles(false);
    // On narrow screens the file list lies over the page: a click elsewhere closes it
    $('stage').addEventListener('click', (e) => {
      if (innerWidth <= 1180 && innerWidth > 820 && !e.target.closest('#btn-files')) this.toggleFiles(false);
    });

    $('files').addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && innerWidth <= 1180) { this.toggleFiles(false); $('btn-files').focus(); }
    });

    document.querySelectorAll('#panes button').forEach(b =>
      b.addEventListener('click', () => this.pane(b.dataset.pane)));
    this._fromAddress();
  },

  _fromAddress() {
    const view = location.hash.slice(1);
    if (this.views.includes(view) && view !== this.current) this.show(view);
  },

  /** `from` is a point on the map {x, y} for the view to grow out of */
  show(view, from) {
    this.pane('stage');
    if (view === this.current) return;
    this.current = view;
    for (const v of this.views) {
      const on = v === view;
      $(`tab-${v}`).setAttribute('aria-selected', on);
      $(`tab-${v}`).tabIndex = on ? 0 : -1;
      $(`view-${v}`).hidden = !on;
    }
    const el = $(`view-${view}`);
    el.classList.toggle('from-map', !!from);
    if (from) { el.style.setProperty('--x', `${from.x}px`); el.style.setProperty('--y', `${from.y}px`); }
    history.replaceState(null, '', `#${view}`);
    this.title();
    Events.emit('stage:shown', view);
  },

  /** Right side of the stage bar: what the current view is about */
  titles: {},
  setTitle(view, html) { this.titles[view] = html; this.title(); },
  title() { $('stage-title').innerHTML = this.titles[this.current] || ''; },

  toggleFiles(open = $('shell').classList.contains('no-files')) {
    $('shell').classList.toggle('no-files', !open);
    $('btn-files').setAttribute('aria-expanded', open);
  },

  /** Phones show one panel at a time */
  pane(name) {
    document.body.dataset.pane = name;
    document.querySelectorAll('#panes button').forEach(b => b.setAttribute('aria-pressed', b.dataset.pane === name));
  },
};
