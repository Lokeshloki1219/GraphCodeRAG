/* The map of the repository.
   Files are circles, grouped by folder. Opening a file shows the functions and classes inside it.
   After a question, the map shows which files were found by meaning and which through links. */

const KINDS = { CALLS: 'Calls', IMPORTS: 'Imports', INHERITS: 'Inherits', INSTANTIATES: 'Creates', DECORATES: 'Decorates', REFERENCES: 'Mentions', CONTAINS: 'Contains' };
const KIND_NOUNS = { CALLS: ['call', 'calls'], IMPORTS: ['import', 'imports'], INHERITS: ['subclass', 'subclasses'], INSTANTIATES: ['object made', 'objects made'], DECORATES: ['decorator', 'decorators'], REFERENCES: ['mention', 'mentions'], CONTAINS: ['member', 'members'] };

/** The last two folders are enough to know a place */
const shortFolder = (path) => path.split('/').slice(-2).join('/');

const Graph = {
  file: null,       // the file the map is inside of, or null for the whole repository
  nodes: [],
  links: [],
  _byId: new Map(),
  _route: null,     // sources of an answer that should be showing
  _steps: 0,        // changes when a running animation must stop

  init() {
    if (typeof d3 === 'undefined') {
      // The rest of the page works without the drawing library
      for (const name of ['find', 'point', 'route', 'searching', 'loading']) this[name] = () => {};
      this.find = (path) => CodeViewer.open({ file: path });
      return this._note('The map cannot be drawn', 'Its drawing library is loaded from the internet. Connect, then open this page again.');
    }
    const svg = this.svg = d3.select('#map-area').append('svg').attr('class', 'map')
      .attr('tabindex', 0).attr('role', 'application')
      .attr('aria-label', 'Map of the repository. Arrow keys move between files, Enter opens one, Escape goes back.');
    this.root = svg.append('g');
    for (const layer of ['districts', 'sweeps', 'edges', 'routes', 'circles']) this[layer] = this.root.append('g');

    this.zoom = d3.zoom().scaleExtent([0.15, 6]).on('zoom', (e) => {
      if (e.sourceEvent) this._moved = true;
      this.root.attr('transform', e.transform).style('--k', e.transform.k);
    }).on('end', () => this._labels());
    svg.call(this.zoom).on('dblclick.zoom', null).on('click', () => this.select(null));
    svg.on('keydown', (e) => this._key(e));

    $('g-zoom-in').addEventListener('click', () => { this._moved = true; svg.transition().duration(200).call(this.zoom.scaleBy, 1.4); });
    $('g-zoom-out').addEventListener('click', () => { this._moved = true; svg.transition().duration(200).call(this.zoom.scaleBy, 1 / 1.4); });
    $('g-reset').addEventListener('click', () => { this._moved = false; this.fit(); });

    $('kinds').addEventListener('click', (e) => { if (e.target.dataset.kind !== undefined) this._filter(e.target.dataset.kind); });
    $('stage-title').addEventListener('click', (e) => { if (e.target.closest('[data-up]')) this.showRepo(); });
    $('inspector').addEventListener('click', (e) => this._inspectorClick(e));
    $('inspector').addEventListener('pointerover', (e) => this._focus(this._byId.get(e.target.closest('li button')?.dataset.id) || this.selected));
    $('inspector').addEventListener('pointerleave', () => this._focus(this.selected));
    $('route-key').addEventListener('click', (e) => { if (e.target.closest('button')) this.clearRoute(); });
    $('map-note').addEventListener('click', (e) => {
      if (!e.target.closest('button')) return;
      const ws = AppState.workspaces.find(w => w.id === AppState.activeWorkspaceId);
      if (ws) Loader.load(ws.repo, ws.branch); else Loader.open();
    });

    // The map has no size while another view is open. It is fitted, and a waiting route shown, once it has one.
    new ResizeObserver(() => {
      if (!this._visible()) return;
      if (!this._moved) this.fit(this._focusOfRoute(), 0);
      if (this._pending) this.route(this._pending);
    }).observe($('map-area'));

    Events.on('map:loaded', () => this.showRepo(true));
  },

  _visible() { return $('map-area').clientWidth > 0; },

  loading() {
    this._steps++;
    this._route = this._pending = null;
    this.selected = null;
    this.searching(false);
    $('route-key').hidden = $('inspector').hidden = true;
    this._draw([], []);
    this._note();
    $('kinds').innerHTML = '';
    Stage.setTitle('map', '');
  },

  // ── What is shown ──

  /** The whole repository, file by file */
  showRepo(first) {
    const { nodes, links, total, graph } = AppState.map;
    this.file = null;
    this.selected = null;
    $('inspector').hidden = true;
    this._draw(nodes, links, first ? 'arrive' : 'step');
    Stage.setTitle('map', !nodes.length ? '' : nodes.length < total
      ? `The ${nodes.length} most linked of ${total.toLocaleString()} files` : `${total} files`);

    if (!AppState.activeWorkspaceId) this._note('No repository open', 'Load one to see its files and how they connect.', 'Load a repository');
    else if (!nodes.length) this._note('No files to show', 'Load this repository again to draw its map.', 'Load again');
    else if (!graph) this._note('The links are missing', 'This repository was loaded before links between files were saved. Load it again to see them.', 'Load again', true);
    else this._note();

    if (this._route && !first) this._markRoute(this._route, false);
  },

  /** The functions and classes inside one file */
  async showFile(path) {
    const step = ++this._steps;
    const data = await API.get(`/map?file=${encodeURIComponent(path)}`);
    if (!data || step !== this._steps) return;
    this.file = path;
    this.selected = null;
    $('inspector').hidden = $('route-key').hidden = true;
    this._draw(data.nodes, data.links, 'step');
    Stage.setTitle('map', `<button class="btn" data-up>All files</button><span class="path" title="${escapeHTML(path)}">${escapeHTML(path)}</span>${data.nodes.length < data.total ? `<span>${data.nodes.length} of ${data.total} shown</span>` : ''}`);
    Events.emit('file:current', path);
  },

  _note(title, text, button, corner) {
    const note = $('map-note');
    note.hidden = !title;
    note.classList.toggle('corner', !!corner);
    if (title) note.innerHTML = `<h3>${title}</h3><p>${text}</p>${button ? `<button class="btn btn-main">${button}</button>` : ''}`;
  },

  // ── Drawing ──

  /** Folder of each file, with small folders joined to the one above them. Inside a file: its classes. */
  _groups(nodes) {
    const parts = new Map(nodes.map(n => [n.id, this.file
      ? (n.type === 'class' ? [n.name] : n.type === 'file' ? [] : n.name.split('.').slice(0, -1).slice(0, 1))
      : n.id.split('/').slice(0, -1)]));
    for (let depth = d3.max([...parts.values()], p => p.length) || 0; depth > 0; depth--) {
      const size = d3.rollup([...parts.values()].filter(p => p.length === depth), v => v.length, p => p.join('/'));
      for (const p of parts.values()) if (p.length === depth && size.get(p.join('/')) < 3) p.pop();
    }
    return new Map([...parts].map(([id, p]) => [id, p.join('/')]));
  },

  _draw(rawNodes, rawLinks, entrance) {
    const old = this._byId;
    this._steps++;
    this._moved = false;
    this.sim?.stop();
    const groups = this._groups(rawNodes);
    this.nodes = rawNodes.map(n => ({
      ...n,
      label: n.type === 'file' ? fileLabel(n.id) : n.name === 'module_level' ? 'top of file' : n.name.split('.').pop(),
      group: groups.get(n.id),
      r: n.type === 'file' ? (this.file ? 8 : 5 + 2.2 * Math.sqrt(n.pieces)) : n.type === 'class' ? 12 : 8,
    }));
    this._byId = new Map(this.nodes.map(n => [n.id, n]));

    // One line per pair of files, whatever the number and kinds of links between them
    const pairs = new Map();
    for (const l of rawLinks) {
      const key = `${l.source}\n${l.target}`;
      if (!pairs.has(key)) pairs.set(key, { source: this._byId.get(l.source), target: this._byId.get(l.target), kinds: {}, n: 0 });
      const pair = pairs.get(key);
      pair.kinds[l.kind] = l.n;
      pair.n += l.n;
    }
    this.links = [...pairs.values()];
    this._layout();

    const spread = d3.max(this.nodes, n => Math.hypot(n.x, n.y)) || 1;
    const delay = (n) => entrance === 'arrive' ? 450 * Math.hypot(n.x, n.y) / spread : 0;
    this.circles.selectAll('*').remove();
    this.edges.selectAll('*').remove();
    this.routes.selectAll('*').remove();
    this.svg.classed('routed', false).classed('focused', false).classed('filtered', false);

    this._link = this.edges.selectAll('path').data(this.links).join('path').attr('class', 'link')
      .attr('stroke-width', l => Math.min(4, 0.8 + Math.log2(l.n) * 0.45));
    this._node = this.circles.selectAll('g').data(this.nodes, n => n.id).join('g')
      .attr('class', n => `node ${n.type} ${this.file && n.type === 'file' ? 'outside' : ''}`)
      .on('pointerenter', (e, n) => { if (!this._dragging) this._focus(n); })
      .on('pointerleave', () => { if (!this._dragging) this._focus(this.selected); })
      .on('click', (e, n) => { e.stopPropagation(); this.select(n); })
      .on('dblclick', (e, n) => { if (n.type === 'file') this.showFile(n.id); else this._openCode(n); })
      .call(this._drag());
    this._node.each(function (n) {
      const g = d3.select(this).append('g').attr('class', 'shape');
      const shape = (cls, r) => n.type === 'class'
        ? g.append('rect').attr('class', cls).attr('x', -r).attr('y', -r).attr('width', 2 * r).attr('height', 2 * r).attr('rx', 3)
        : g.append('circle').attr('class', cls).attr('r', r);
      shape('ring', n.r + 4);
      shape('body', n.r);
      d3.select(this).append('text').text(n.label);
    });
    this._hull = this.districts.selectAll('g').data([...d3.group(this.nodes, n => n.group)].filter(([name, g]) => name && g.length > 2), d => d[0])
      .join(enter => { const g = enter.append('g'); g.append('path').attr('class', 'district'); g.append('text').attr('class', 'district-name').text(d => shortFolder(d[0])); return g; });
    this._place();

    if (entrance && !calm()) {
      const timing = (n) => ({ duration: 520, delay: delay(n), easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' });
      this._node.select('.shape').each(function (n) { this.animate([{ transform: 'scale(0)' }, { transform: 'none' }], timing(n)); });
      this._link.each(function (l) { this.animate([{ opacity: 0 }, { opacity: 1 }], { ...timing(l.source), delay: delay(l.source) + 260, duration: 420 }); });
      this._hull.each(function () { this.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 400, easing: 'ease-out' }); });
    }
    this._kinds();
    this.fit(null, 0);
    if (old.size && !this.nodes.length) this._labels();
  },

  /** Folders side by side as packed circles, then the files of each settle inside its circle */
  _layout() {
    const groups = [...d3.group(this.nodes, n => n.group && this.nodes.filter(o => o.group === n.group).length > 2 ? n.group : `alone ${n.id}`).values()]
      .map(nodes => ({ nodes, r: Math.sqrt(d3.sum(nodes, n => (n.r + 11) ** 2) * 1.45) + (nodes.length > 1 ? 34 : 4) }))
      .sort((a, b) => b.r - a.r);
    d3.packSiblings(groups);
    for (const g of groups) {
      g.nodes.sort((a, b) => b.r - a.r).forEach((n, i) => {
        // Start on a spiral with the biggest in the middle, so the same repository always gives the same map
        n.home = g;
        n.x = g.x + 7 * Math.sqrt(i) * Math.cos(i * 2.4);
        n.y = g.y + 7 * Math.sqrt(i) * Math.sin(i * 2.4);
      });
    }
    this.sim = d3.forceSimulation(this.nodes)
      .force('home', d3.forceX(n => n.home.x).strength(0.09)).force('homeY', d3.forceY(n => n.home.y).strength(0.09))
      .force('apart', d3.forceCollide(n => n.r + 11).iterations(3))
      .force('push', d3.forceManyBody().strength(n => n.home.nodes.length > 1 ? -30 : 0).distanceMax(120))
      .on('tick', () => this._place())
      .stop();
    this.sim.tick(180);
  },

  _drag() {
    return d3.drag().clickDistance(4)
      .on('drag', (e, n) => {
        if (!this._dragging) { this._dragging = true; this._moved = true; this.sim.alphaTarget(0.15).restart(); }
        n.fx = e.x; n.fy = e.y;
      })
      .on('end', (e, n) => {
        if (!this._dragging) return;
        this._dragging = false;
        n.home = { ...n.home, x: n.x, y: n.y };  // it stays where it was put
        this.sim.force('home').initialize(this.nodes, () => 0);
        this.sim.force('homeY').initialize(this.nodes, () => 0);
        this.sim.alphaTarget(0);
        n.fx = n.fy = null;
        this._focus(this.selected);
        this._labels();
      });
  },

  /** Curve from the edge of one node to the edge of the other */
  _curve(a, b) {
    const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1, bend = Math.min(40, d * 0.14);
    const mx = (a.x + b.x) / 2 - dy / d * bend, my = (a.y + b.y) / 2 + dx / d * bend;
    const edge = (n, r) => { const ex = mx - n.x, ey = my - n.y, e = Math.hypot(ex, ey) || 1; return `${(n.x + ex / e * r).toFixed(1)},${(n.y + ey / e * r).toFixed(1)}`; };
    return `M${edge(a, a.r + 2)}Q${mx.toFixed(1)},${my.toFixed(1)} ${edge(b, b.r + 3)}`;
  },

  _place() {
    this._link.attr('d', l => this._curve(l.source, l.target));
    this._node.attr('transform', n => `translate(${n.x},${n.y})`);
    this._node.select('text').attr('y', n => n.r).attr('dy', '1.25em');
    this.routes.selectAll('.route').attr('d', s => this._curve(s[0], s[1]));
    this._hull.select('path').attr('d', ([, g]) => `M${d3.polygonHull(g.flatMap(n =>
      [[n.x - n.r, n.y], [n.x + n.r, n.y], [n.x, n.y - n.r], [n.x, n.y + n.r]])).join('L')}Z`);
    this._hull.select('text').attr('x', ([, g]) => (d3.min(g, n => n.x - n.r) + d3.max(g, n => n.x + n.r)) / 2)
      .attr('y', ([, g]) => d3.min(g, n => n.y - n.r) - 14);
  },

  /** Name as many nodes as fit without names covering each other, the biggest first */
  _labels() {
    const k = d3.zoomTransform(this.svg.node()).k, taken = [], folders = [];
    this._hull?.select('text').style('opacity', function ([name]) {
      const w = (shortFolder(name).length * 8 + 8) / k / 2, x = Number(this.getAttribute('x')), y = Number(this.getAttribute('y'));
      const box = [x - w, y - 14 / k, x + w, y + 4 / k];
      if (folders.some(b => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) return 0;
      folders.push(box);
      return 1;
    });
    const order = [...this.nodes].sort((a, b) => b.r - a.r);
    const named = new Set();
    for (const n of order) {
      const w = (n.label.length * 6.6 + 8) / k / 2, top = n.y + n.r, box = [n.x - w, top, n.x + w, top + 17 / k];
      const hits = (b) => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1];
      if (taken.some(hits) || this.nodes.some(o => o !== n && hits([o.x - o.r, o.y - o.r, o.x + o.r, o.y + o.r]))) continue;
      taken.push(box);
      named.add(n);
    }
    this._node?.classed('named', n => named.has(n));
  },

  /** Move the view so that these nodes fill it. Without any: the whole map. */
  fit(nodes, ms = 700) {
    nodes = nodes?.length ? nodes : this.nodes;
    if (!nodes.length || !this._visible()) return;
    const { clientWidth: w, clientHeight: h } = $('map-area');
    const pad = nodes === this.nodes ? 44 : 60;
    const x0 = d3.min(nodes, n => n.x - n.r) - pad, x1 = d3.max(nodes, n => n.x + n.r) + pad;
    const y0 = d3.min(nodes, n => n.y - n.r) - pad, y1 = d3.max(nodes, n => n.y + n.r) + pad;
    const k = Math.min(w / (x1 - x0), h / (y1 - y0), 1.8);
    const view = d3.zoomIdentity.translate(w / 2 - k * (x0 + x1) / 2, h / 2 - k * (y0 + y1) / 2).scale(k);
    (ms && !calm() ? this.svg.transition().duration(ms).ease(d3.easeCubicInOut) : this.svg.interrupt()).call(this.zoom.transform, view);
  },

  // ── Pointing and choosing ──

  _focus(n) {
    if (!this._node) return;
    const near = new Set(n ? [n] : []);
    this._link.classed('on', l => {
      const on = !!n && (l.source === n || l.target === n) && (!this._kind || l.kinds[this._kind]);
      if (on) near.add(l.source).add(l.target);
      return on;
    });
    this.svg.classed('focused', !!n);
    this._node.classed('near', o => near.has(o));
  },

  /** Point out a file from another panel, or nothing */
  point(path) {
    if (this.file) return;
    const n = this._byId.get(path);
    if (n !== this._pointed) { this._pointed = n; this._focus(n || this.selected); }
  },

  /** Choose a file from another panel */
  find(path) {
    if (this.file) this.showRepo();
    const n = this._byId.get(path);
    if (!n) return CodeViewer.open({ file: path });
    this.select(n);
    this._center(n, 0.9);
  },

  /** Bring a node to the middle of the part of the map that the cards leave free */
  _center(n, minScale = 0) {
    if (!this._visible()) return;
    this._moved = true;
    const k = Math.max(d3.zoomTransform(this.svg.node()).k, minScale);
    const { clientWidth: w, clientHeight: h } = $('map-area');
    const left = w > 640 ? 312 : 0, bottom = w > 640 ? 0 : $('inspector').offsetHeight;
    this.svg.transition().duration(calm() ? 0 : 600).ease(d3.easeCubicInOut)
      .call(this.zoom.transform, d3.zoomIdentity.translate((left + w) / 2 - n.x * k, (h - bottom) / 2 - n.y * k).scale(k));
  },

  select(n) {
    this.selected = n;
    this._node?.classed('selected', o => o === n);
    this._focus(n);
    if (n?.type === 'file') Events.emit('file:current', n.id);
    const card = $('inspector');
    card.hidden = !n;
    if (!n) return;

    const list = (title, end, other) => {
      const links = this.links.filter(l => l[end] === n && l[other] !== n).sort((a, b) => b.n - a.n);
      if (!links.length) return '';
      return `<h4>${title} ${links.length} ${this.file ? 'other' : 'file'}${links.length > 1 ? 's' : ''}</h4><ul>${links.slice(0, 4).map(l =>
        `<li><button data-id="${escapeHTML(l[other].id)}"><span>${escapeHTML(l[other].label)}</span>
         <small>${Object.entries(l.kinds).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([k, c]) => `${c} ${KIND_NOUNS[k][c > 1 ? 1 : 0]}`).join(', ')}</small></button></li>`).join('')}</ul>`;
    };
    const isFile = n.type === 'file';
    card.innerHTML = `
      <header><h3>${escapeHTML(isFile || n.name === 'module_level' ? n.label : n.name)}</h3>
        <button class="icon-btn" data-close aria-label="Close"><svg class="icon"><use href="#i-close"/></svg></button></header>
      <p class="path">${isFile ? escapeHTML(n.id) : `${{ class: 'Class', module: 'Code' }[n.type] || 'Function'}, lines ${n.start_line} to ${n.end_line}`}</p>
      ${list('Uses', 'source', 'target')}${list('Used by', 'target', 'source')}
      <div class="actions"><button class="btn btn-main" data-do="code">Open code</button>
        ${isFile && AppState.map.graph ? '<button class="btn" data-do="inside">Look inside</button>' : ''}</div>`;

    const dot = this._node.filter(o => o === n).select('.body').node().getBoundingClientRect(), box = card.getBoundingClientRect();
    if (box.width && dot.left < box.right + 8 && dot.bottom > box.top - 24) this._center(n);
  },

  _inspectorClick(e) {
    const button = e.target.closest('button');
    if (!button) return;
    if (button.dataset.id) this.select(this._byId.get(button.dataset.id));
    else if (button.dataset.do === 'code') this._openCode(this.selected);
    else if (button.dataset.do === 'inside') this.showFile(this.selected.id);
    else this.select(null);
  },

  _openCode(n) {
    const at = this._node.filter(o => o === n).node().getBoundingClientRect(), area = $('view-map').getBoundingClientRect();
    const from = { x: at.x + at.width / 2 - area.x, y: at.y + at.height / 2 - area.y };
    CodeViewer.open(n.type === 'file' ? { file: n.id } : { file: this.file, start: n.start_line, end: n.end_line, name: n.name }, from);
  },

  /** Arrow keys go to the nearest node in that direction */
  _key(e) {
    const dir = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }[e.key];
    if (e.key === 'Enter' && this.selected) return this._openCode(this.selected);
    if (e.key === 'Escape') return this.selected ? this.select(null) : this.file && this.showRepo();
    if (!dir || !this.nodes.length) return;
    e.preventDefault();
    const from = this.selected;
    if (!from) return this.select(d3.greatest(this.nodes, n => n.r));
    const cost = (n) => {
      const dx = n.x - from.x, dy = n.y - from.y, along = dx * dir[0] + dy * dir[1];
      return along <= 1 ? Infinity : along + 2 * Math.abs(dx * dir[1] + dy * dir[0]);
    };
    const next = d3.least(this.nodes, cost);
    if (cost(next) < Infinity) this.select(next);
  },

  _kinds() {
    this._kind = '';
    const present = Object.keys(KINDS).filter(k => this.links.some(l => l.kinds[k]));
    $('kinds').innerHTML = present.length < 2 ? '' : ['', ...present].map(k =>
      `<button data-kind="${k}" aria-pressed="${!k}">${k ? KINDS[k] : 'All links'}</button>`).join('');
  },

  _filter(kind) {
    this._kind = kind;
    document.querySelectorAll('#kinds button').forEach(b => b.setAttribute('aria-pressed', b.dataset.kind === kind));
    this.svg.classed('filtered', !!kind);
    this._link.classed('kind', l => kind && l.kinds[kind]);
    this._focus(this.selected);
  },

  // ── The route of an answer ──

  /** Rings run over the map while a question is being searched */
  searching(on) {
    this.sweeps.selectAll('*').remove();
    if (!on || this.file || !this.nodes.length || calm()) return;
    const r = d3.max(this.nodes, n => Math.hypot(n.x, n.y) + n.r);
    this.sweeps.selectAll('circle').data([0, 1]).join('circle').attr('class', 'sweep').attr('r', r);
  },

  /** Show where the sources of an answer are and how they were found */
  route(sources) {
    this._route = sources;
    if (!this._visible()) { this._pending = sources; return; }
    this._pending = null;
    if (this.file) this.showRepo();
    this.select(null);
    this._markRoute(sources, !calm());
  },

  clearRoute() {
    this._steps++;
    this._route = this._pending = null;
    this.routes.selectAll('*').remove();
    this.svg.classed('routed', false);
    this._node.classed('lit meaning links both', false);
    $('route-key').hidden = true;
    Events.emit('route:changed', new Map());
    this._moved = false;
    this.fit();
  },

  /** Path → meaning, links or both, in the order of the answer's sources */
  _how(sources) {
    const how = new Map();
    for (const s of sources) {
      const now = { vector: 'meaning', graph: 'links' }[s.source] || 'both', before = how.get(s.file);
      how.set(s.file, !before || before === now ? now : 'both');
    }
    return how;
  },

  _focusOfRoute() { return this._route && !this.file ? [...this._how(this._route).keys()].map(p => this._byId.get(p)).filter(Boolean) : null; },

  async _markRoute(sources, animate) {
    const step = ++this._steps, how = this._how(sources);
    const stop = () => step !== this._steps;
    const wait = (ms) => animate && new Promise(done => setTimeout(done, ms));
    this.routes.selectAll('*').remove();
    this._node.classed('lit meaning links both', false);
    this.svg.classed('routed', true);
    Events.emit('route:changed', how);

    const found = [...how].map(([path, h]) => [this._byId.get(path), h]).filter(([n]) => n);
    if (animate) { this._moved = false; this.fit(found.map(f => f[0])); await wait(450); if (stop()) return; }

    const lit = new Set();
    const light = (n, h) => {
      lit.add(n);
      this._node.filter(o => o === n).classed(`lit ${h}`, true);
      if (animate) this.routes.append('circle').attr('class', `ripple ${h}`).attr('cx', n.x).attr('cy', n.y).attr('r', n.r)
        .on('animationend', function () { this.remove(); });
    };
    for (const [n, h] of found.filter(f => f[1] !== 'links')) {
      light(n, h);
      await wait(150);
      if (stop()) return;
    }
    for (const [n, h] of found.filter(f => f[1] !== 'meaning')) {
      const path = this._path(lit, n);
      for (const pair of path) {
        this.routes.append('path').datum(pair).attr('class', 'route').attr('pathLength', 1).attr('d', this._curve(...pair)).classed('drawn', animate);
        await wait(260);
        if (stop()) return;
      }
      if (!lit.has(n)) light(n, h);
      await wait(100);
      if (stop()) return;
    }

    const count = (h) => found.filter(f => f[1] === h).length;
    const rows = [['', 'meaning', 'found by meaning'], ['links', 'links', 'found through links'], ['both', 'both', 'found both ways']]
      .filter(([, h]) => count(h)).map(([mark, h, text]) => `<p><i class="mark ${mark}"></i>${count(h)} file${count(h) > 1 ? 's' : ''} ${text}</p>`);
    $('route-key').innerHTML = `<h4>Where the ${sources.length} best matches are</h4>${rows.join('')}<footer><button class="link-btn">Clear</button></footer>`;
    $('route-key').hidden = false;
  },

  /** Shortest way along the map's links from any lit file to this one, as pairs of files. The server
      does not say which links it followed, so this shows how the files connect, not its exact steps. */
  _path(lit, goal) {
    const from = new Map([...lit].filter(n => n !== goal).map(n => [n, null]));
    let edge = [...from.keys()];
    for (let hop = 0; hop < 3 && edge.length; hop++) {
      const next = [];
      for (const n of edge) for (const l of this.links) {
        const other = l.source === n ? l.target : l.target === n ? l.source : null;
        if (!other || from.has(other)) continue;
        from.set(other, n);
        if (other === goal) {
          const path = [];
          for (let b = goal; from.get(b); b = from.get(b)) path.unshift([from.get(b), b]);
          return path;
        }
        next.push(other);
      }
      edge = next;
    }
    return [];
  },
};
