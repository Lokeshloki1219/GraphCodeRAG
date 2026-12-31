/* The map of the repository.
   Folders are lands and files are towns on them. Opening a file shows the functions and classes inside it.
   After a question, the map shows the files that the answer is based on. */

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
  _reach: [],       // files that a change to the selected one can reach, once asked for
  _colours: new Map(),  // file → colour of its folder

  /** The colour of the folder a file lies in, or of plain paper when it has none on the map */
  colour(path) { return this._colours.get(path) || 'var(--paper)'; },

  init() {
    if (typeof d3 === 'undefined') {
      // The rest of the page works without the drawing library
      for (const name of ['find', 'point', 'route', 'searching', 'loading', 'example']) this[name] = () => {};
      this.find = (path) => CodeViewer.open({ file: path });
      return this._note('The map cannot be drawn', 'Its drawing library is loaded from the internet. Connect, then open this page again.');
    }
    const svg = this.svg = d3.select('#map-area').append('svg').attr('class', 'map')
      .attr('tabindex', 0).attr('role', 'application')
      .attr('aria-label', 'Map of the repository. Arrow keys move between files, Enter opens one, Escape goes back.');
    this.root = svg.append('g');
    for (const layer of ['waves', 'lands', 'sweeps', 'edges', 'routes', 'circles', 'names']) this[layer] = this.root.append('g').attr('class', layer);

    this.zoom = d3.zoom().scaleExtent([0.15, 6]).on('zoom', (e) => {
      if (e.sourceEvent) this._moved = true;
      this.root.attr('transform', e.transform).style('--k', e.transform.k);
    }).on('end', () => this._labels());
    svg.call(this.zoom).on('dblclick.zoom', null).on('click', () => this.select(null));
    svg.on('keydown', (e) => this._key(e));

    $('g-zoom-in').addEventListener('click', () => { this._moved = true; svg.transition().duration(200).call(this.zoom.scaleBy, 1.4); });
    $('g-zoom-out').addEventListener('click', () => { this._moved = true; svg.transition().duration(200).call(this.zoom.scaleBy, 1 / 1.4); });
    $('g-reset').addEventListener('click', () => { this._moved = false; this.fit(); });

    $('kinds').addEventListener('change', (e) => this._filter(e.target.value));
    $('map-title').addEventListener('click', (e) => { if (e.target.closest('[data-up]')) this.showRepo(); });
    $('inspector').addEventListener('click', (e) => this._inspectorClick(e));
    addEventListener('pointerdown', (e) => { this._down = e; }, true);
    $('inspector').addEventListener('pointermove', (e) => {
      // A card that opens under a still mouse is not somebody pointing at one of its rows
      if (e.clientX === this._down?.clientX && e.clientY === this._down.clientY) return;
      const n = this._byId.get(e.target.closest('li button')?.dataset.id) || this.selected;
      if (n !== this._pointed) { this._pointed = n; this._focus(n); }
    });
    $('inspector').addEventListener('pointerleave', () => { this._pointed = null; this._focus(this.selected); });
    $('route-key').addEventListener('click', (e) => { if (e.target.closest('button')) this.clearRoute(); });
    $('map-note').addEventListener('click', (e) => { if (e.target.closest('button')) Loader.again(); });

    // The map has no size while another view is open. It is fitted, and a waiting route shown, once it has one.
    new ResizeObserver(() => {
      if (!this._visible()) return;
      if (!this._moved) this.fit(this._focusOfRoute(), 0);
      if (this._pending) this.route(this._pending);
    }).observe($('map-area'));

    Events.on('map:loaded', () => this.showRepo(true));
    // A panel opened or closed: use the part of the map that is free now
    Events.on('layout:changed', () => {
      if (this.selected) this._center(this.selected);
      else if (!this._moved) this.fit(this._focusOfRoute(), 420);
    });
  },

  _visible() { return $('map-area').clientWidth > 0; },

  /** The part of the map that no panel covers */
  _free() {
    const shown = (id) => $(id).getClientRects().length > 0, small = compact();
    const free = { left: 0, top: 60, right: $('map-area').clientWidth, bottom: $('map-area').clientHeight };
    if (small && shown('g-reset')) free.top = 112;
    if ($('map-title').textContent || $('status').textContent) free.top += 46;
    if (small && shown('panes')) free.bottom = $('panes').offsetTop;
    if (shown('ask')) { if (small) free.bottom = $('ask').offsetTop; else free.right = $('ask').offsetLeft; }
    if (!small && shown('files') && !$('shell').classList.contains('no-files')) free.left = $('files').offsetLeft + $('files').offsetWidth;
    if (shown('hello')) { if (small) free.bottom = $('hello').offsetTop; else { free.left = $('hello').offsetLeft + $('hello').offsetWidth; free.bottom -= 44; } }
    return { x: free.left, y: free.top, w: Math.max(80, free.right - free.left), h: Math.max(80, free.bottom - free.top) };
  },

  loading() {
    this._steps++;
    this._route = this._pending = null;
    this.selected = null;
    this.searching(false);
    $('route-key').hidden = $('inspector').hidden = true;
    this._draw([], []);
    this._note('Drawing the map', '');
    $('map-note').classList.add('waiting-note');
    $('kinds').hidden = true;
    $('map-title').innerHTML = '';
  },

  // ── What is shown ──

  /** The whole repository, file by file */
  showRepo(first) {
    const { nodes, links, total, graph } = AppState.map;
    if (!AppState.activeWorkspaceId) return this.example();
    this.svg.classed('example', false).attr('aria-hidden', null).attr('tabindex', 0);
    this.file = null;
    this.selected = null;
    $('inspector').hidden = true;
    this._draw(nodes, links, first ? 'arrive' : 'step');
    this._colours = new Map(this.nodes.map(n => [n.id, n.home.colour]));
    $('map-title').textContent = nodes.length < total ? `The ${nodes.length} most linked of ${total.toLocaleString()} files` : '';

    if (!nodes.length) this._note('No files to show', 'Load this repository again to draw its map.', 'Load again');
    else if (!graph) this._note('The links are missing', 'This repository was loaded before links between files were saved. Load it again to see them.', 'Load again', true);
    else this._note();

    if (this._route && !first) this._markRoute(this._route, false);
  },

  /** Behind the first screen: Click's map, saved as an example, with every way to its most used file */
  async example() {
    this.file = this.selected = this._route = null;
    this._note();
    $('map-title').textContent = '';
    this.svg.classed('example', true).attr('aria-hidden', true).attr('tabindex', null);
    this._draw([], []);
    this._example ??= await fetch('/static/example-map.json').then(r => r.json()).catch(() => null);
    const step = this._steps;
    $('hello-tag').hidden = !this._example;
    if (AppState.activeWorkspaceId || !this._example) return;
    this._draw(this._example.nodes, this._example.links, 'arrive');
    const goal = this._byId.get('src/click/core.py');
    if (!calm()) await new Promise(done => setTimeout(done, 700));
    if (step + 1 !== this._steps) return;  // drawing the example was the last thing that happened
    this._node.classed('goal', n => n === goal);
    this._link.classed('on into', l => l.target === goal);
    this._node.classed('near', n => n === goal);
    this._drawWays();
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
    $('map-title').innerHTML = `<button class="btn" data-up>All files</button><span class="path">${escapeHTML(path)}</span>${data.nodes.length < data.total ? `<span>${data.nodes.length} of ${data.total} shown</span>` : ''}`;
    Events.emit('file:current', path);
  },

  _note(title, text, button, corner) {
    const note = $('map-note');
    note.hidden = !title;
    note.classList.toggle('corner', !!corner);
    note.classList.remove('waiting-note');
    if (title) note.innerHTML = `<h3>${title}</h3>${text && `<p>${text}</p>`}${button ? `<button class="btn btn-main">${button}</button>` : ''}`;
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
    this._steps++;
    this._moved = false;
    this.sim?.stop();
    const groups = this._groups(rawNodes);
    this.nodes = rawNodes.map(n => ({
      ...n,
      label: n.type === 'file' ? fileLabel(n.id) : n.name === 'module_level' ? 'top of file' : n.name.split('.').pop(),
      group: groups.get(n.id),
      r: n.type === 'file' ? (this.file ? 8 : 5 + 1.8 * Math.sqrt(n.pieces)) : n.type === 'class' ? 12 : 8,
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
    this.svg.classed('routed focused filtered drawing', false);

    this._link = this.edges.selectAll('path').data(this.links).join('path').attr('class', 'link')
      .attr('pathLength', 1).style('--w', l => Math.min(3, 0.9 + Math.log2(l.n) * 0.35).toFixed(2));
    this._node = this.circles.selectAll('g').data(this.nodes, n => n.id).join('g')
      .attr('class', n => `node ${n.type} ${this.file && n.type === 'file' ? 'outside' : ''}`)
      .on('pointerenter', (e, n) => { if (!this._dragging) this._focus(n); })
      .on('pointerleave', () => { if (!this._dragging) this._focus(this.selected); })
      .on('click', (e, n) => { e.stopPropagation(); if (compact()) Stage.pane('stage'); this.select(n); })
      .on('dblclick', (e, n) => { if (n.type === 'file') this.showFile(n.id); else this._openCode(n); })
      .call(this._drag());
    this._node.each(function (n) {
      const g = d3.select(this).append('g').attr('class', 'shape');
      const shape = (cls, r) => n.type === 'class'
        ? g.append('rect').attr('class', cls).attr('x', -r).attr('y', -r).attr('width', 2 * r).attr('height', 2 * r).attr('rx', 3)
        : g.append('circle').attr('class', cls).attr('r', r);
      shape('ring', n.r + 4);
      shape('body', n.r);
      if (n.capital) g.append('circle').attr('class', 'capital').attr('r', n.r * 0.45);
      d3.select(this).append('text').text(n.label);
      if (n.home.colour) this.style.setProperty('--land', n.home.colour);
    });
    // Water first, then every shore and its ground, so that lands close together share their waves
    this._folders = [...new Set(this.nodes.map(n => n.home))].filter(h => h.colour);
    this.waves.selectAll('g').data([79, 77.5, 64, 62.5, 52, 50.5]).join('g').attr('class', (_, i) => `c${i}`)
      .selectAll('path').data(this._folders).join('path');
    this.lands.selectAll('g').data([42, 40.5]).join('g').attr('class', (_, i) => ['shore', 'ground'][i])
      .selectAll('path').data(this._folders).join('path').style('--land', h => h.colour);
    this.names.selectAll('text').data(this._folders).join('text').attr('class', 'land-name').text(h => shortFolder(h.name));
    this._place();

    if (entrance && !calm()) {
      const timing = (n) => ({ duration: 520, delay: delay(n), easing: 'cubic-bezier(.22,1,.36,1)', fill: 'backwards' });
      this._node.select('.shape').each(function (n) { this.animate([{ transform: 'scale(0)' }, { transform: 'none' }], timing(n)); });
      this._link.each(function (l) { this.animate([{ opacity: 0 }, { opacity: 1 }], { ...timing(l.source), delay: delay(l.source) + 260, duration: 420 }); });
      this.names.selectAll('text').each(function () { this.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 500, delay: 200, easing: 'ease-out', fill: 'backwards' }); });
      for (const layer of [this.waves, this.lands]) layer.node().animate([{ opacity: 0 }, { opacity: 1 }], { duration: 420, easing: 'ease-out' });
    }
    this._kinds();
    this.fit(null, 0);
  },

  /** Folders side by side as packed circles, then the files of each settle inside its circle */
  _layout() {
    const count = d3.rollup(this.nodes, v => v.length, n => n.group);
    const groups = [...d3.group(this.nodes, n => n.group && count.get(n.group) > 2 ? n.group : `alone ${n.id}`)]
      .map(([name, nodes]) => ({ name, nodes, r: nodes.length > 1 ? Math.sqrt(d3.sum(nodes, n => (n.r + 15) ** 2) * 1.5) + 58 : nodes[0].r + 30 }))
      .sort((a, b) => b.r - a.r);
    d3.packSiblings(groups);
    let land = 0;
    for (const g of groups) {
      if (g.nodes.length > 1) g.colour = `var(--land-${land++ % 7})`;
      g.nodes.sort((a, b) => b.r - a.r).forEach((n, i) => {
        // Start on a spiral with the biggest in the middle, so the same repository always gives the same map
        n.home = g;
        n.capital = i === 0 && !!g.colour && n.type === 'file';
        n.x = g.x + 9 * Math.sqrt(i) * Math.cos(i * 2.4);
        n.y = g.y + 9 * Math.sqrt(i) * Math.sin(i * 2.4);
      });
    }
    this.sim = d3.forceSimulation(this.nodes)
      .force('home', d3.forceX(n => n.home.x).strength(0.08)).force('homeY', d3.forceY(n => n.home.y).strength(0.08))
      .force('apart', d3.forceCollide(n => n.r + 16).iterations(3))
      .force('push', d3.forceManyBody().strength(n => n.home.nodes.length > 1 ? -46 : 0).distanceMax(150))
      .on('tick', () => this._place())
      .stop();
    this.sim.tick(240);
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
    this.routes.selectAll('.route').attr('d', s => this._curve(s[0], s[1]));
    for (const h of this._folders) {
      h.core = d3.polygonHull(h.nodes.flatMap(n =>
        [[n.x - n.r, n.y], [n.x + n.r, n.y], [n.x, n.y - n.r], [n.x, n.y + n.r + 8]]));
      h.nameX = (d3.min(h.nodes, n => n.x - n.r) + d3.max(h.nodes, n => n.x + n.r)) / 2;
      h.nameY = d3.min(h.nodes, n => n.y - n.r) - 50;
    }
    // A round border at some distance from the files. (One very wide stroke would do, but browsers draw it with faults.)
    const border = (h, far) => `M${d3.polygonHull(h.core.flatMap(([x, y]) => d3.range(60).map(i =>
      [x + far * Math.cos(i * Math.PI / 30), y + far * Math.sin(i * Math.PI / 30)]))).map(p => p.map(v => v.toFixed(1))).join('L')}Z`;
    for (const layer of [this.waves, this.lands]) layer.selectAll('g').each(function (far) {
      d3.select(this).selectAll('path').attr('d', h => border(h, far));
    });
    this.names.selectAll('text').attr('x', h => h.nameX).attr('y', h => h.nameY);
  },

  /** Name as many nodes as fit without names covering each other, the biggest first.
      A name goes below its node, or where there is room: above, or beside it, first towards the middle of its land. */
  _labels() {
    if (!this._node) return;
    const k = d3.zoomTransform(this.svg.node()).k, taken = [];
    const free = (box) => !taken.some(b => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1]);
    this.names.selectAll('text').style('opacity', (h) => {
      const w = (shortFolder(h.name).length * 9.4 + 12) / k / 2, box = [h.nameX - w, h.nameY - 17 / k, h.nameX + w, h.nameY + 6 / k];
      if (!free(box)) return 0;
      taken.push(box);
      return 1;
    });
    for (const n of this.nodes) { const r = n.r * 0.75; taken.push([n.x - r, n.y - r, n.x + r, n.y + r]); }  // a circle leaves the corners of its box free
    const near = new Set(this.selected ? this._node.filter('.near').data() : []);
    for (const n of [...this.nodes].sort((a, b) => near.has(b) - near.has(a) || b.r - a.r)) {
      const w = (n.label.length * 7 + 6) / k, h = 17 / k, gap = n.r + 2 / k;
      const all = {
        below: [n.x - w / 2, n.y + gap, n.x + w / 2, n.y + gap + h],
        above: [n.x - w / 2, n.y - gap - h, n.x + w / 2, n.y - gap],
        right: [n.x + gap, n.y - h / 2, n.x + gap + w, n.y + h / 2],
        left: [n.x - gap - w, n.y - h / 2, n.x - gap, n.y + h / 2],
      };
      // On a small map names at the side would cover the sea
      const sides = k < 0.6 ? [] : n.x < n.home.nameX ? ['right', 'left'] : ['left', 'right'];
      n.spot = ['below', 'above', ...sides].find(s => free(all[s]));
      if (n.spot) taken.push(all[n.spot]);
    }
    const at = { below: [0, 1, '1.2em', 'middle'], above: [0, -1, '-.45em', 'middle'], right: [1, 0, '.34em', 'start'], left: [-1, 0, '.34em', 'end'] };
    this._node.classed('named', n => n.spot).select('text').each(function (n) {
      const [x, y, dy, anchor] = at[n.spot || 'below'];
      d3.select(this).attr('x', x * (n.r + 5 / k)).attr('y', y * n.r).attr('dy', dy).attr('text-anchor', anchor);
    });
  },

  /** Move the view so that these nodes fill it. Without any: the whole map. */
  fit(nodes, ms = 700) {
    nodes = nodes?.length ? nodes : this.nodes;
    if (!nodes.length || !this._visible()) return;
    const { x, y, w, h } = this._free();
    const [side, top] = nodes === this.nodes ? [84, 100] : [110, 120];  // room for shores and names
    const x0 = d3.min(nodes, n => n.x - n.r) - side, x1 = d3.max(nodes, n => n.x + n.r) + side;
    const y0 = d3.min(nodes, n => n.y - n.r) - top, y1 = d3.max(nodes, n => n.y + n.r) + side;
    const k = Math.min((compact() ? w : w - 60) / (x1 - x0), h / (y1 - y0), 1.6);
    const view = d3.zoomIdentity.translate(x + w / 2 - k * (x0 + x1) / 2, y + h / 2 - k * (y0 + y1) / 2).scale(k);
    (ms && !calm() ? this.svg.transition().duration(ms).ease(d3.easeCubicInOut) : this.svg.interrupt()).call(this.zoom.transform, view);
  },

  // ── Pointing and choosing ──

  _focus(n) {
    if (!this._node || this.svg.classed('example')) return;
    const near = new Set(n ? [n] : []);
    if (n && n === this.selected) for (const o of this._reach) near.add(o);
    this._link.classed('on', l => {
      const on = !!n && (l.source === n || l.target === n) && (!this._kind || l.kinds[this._kind]);
      if (on) near.add(l.source).add(l.target);
      return on;
    }).classed('into', l => !!n && l.target === n);
    this.svg.classed('focused', !!n).classed('drawing', false);
    this._node.classed('near', o => near.has(o));
  },

  /** The ways that are on now draw themselves, one after the other */
  _drawWays() {
    if (calm()) return;
    const on = this._link.filter('.on');
    on.style('--d', (l, i) => `${Math.round(i * Math.min(60, 500 / on.size()))}ms`);
    this.svg.classed('drawing', false);
    this.svg.node().getBoundingClientRect();  // so that the animation starts again
    this.svg.classed('drawing', true);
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
  /** Bring a file into the free part of the map, with the files it is linked to where they fit */
  _center(n, minScale = 0) {
    if (!this._visible()) return;
    this._moved = true;
    const { x, y, w, h } = this._free(), small = compact();
    const left = small || w < 700 ? 0 : 336, bottom = small ? $('inspector').offsetHeight : 0;
    const near = this._node.filter('.near').data(), pad = 40, names = small ? 40 : 170;
    const x0 = d3.min(near, o => o.x) - pad, x1 = d3.max(near, o => o.x) + pad, y0 = d3.min(near, o => o.y) - pad, y1 = d3.max(near, o => o.y) + pad;
    const now = Math.max(d3.zoomTransform(this.svg.node()).k, minScale), all = Math.min((w - left - names) / (x1 - x0), (h - bottom) / (y1 - y0));
    const k = all > now * 0.6 ? Math.min(now, all) : now;
    const [cx, cy] = k <= all ? [(x0 + x1) / 2, (y0 + y1) / 2] : [n.x, n.y];
    this.svg.transition().duration(calm() ? 0 : 640).ease(d3.easeCubicInOut)
      .call(this.zoom.transform, d3.zoomIdentity.translate(x + (left + w) / 2 - cx * k, y + (h - bottom) / 2 - cy * k).scale(k));
  },

  select(n) {
    if (n && Stage.narrow()) Stage.toggleFiles(false);
    this.selected = this._pointed = n;
    this._reach = [];
    if (this._route && !this.file) $('route-key').hidden = !!n;  // its red gives way to that of the file
    this._node?.classed('selected', o => o === n);
    this._focus(n);
    if (n?.type === 'file') Events.emit('file:current', n.id);
    const card = $('inspector');
    card.hidden = !n;
    this._labels();
    if (!n) return $('chosen').textContent = '';
    this._drawWays();
    const users = this.links.filter(l => l.target === n && l.source !== n).length;
    $('chosen').textContent = `${n.label}, used by ${users} ${this.file ? 'other' : 'file'}${users === 1 ? '' : 's'}`;

    const cut = AppState.map.nodes.length < AppState.map.total ? ' on this map' : '';
    const list = (title, end, other, cls) => {
      const links = this.links.filter(l => l[end] === n && l[other] !== n).sort((a, b) => b.n - a.n);
      const what = this.file ? 'other' : 'file';
      if (!links.length) return '';
      return `<h4><i class="${cls}"></i>${title} ${links.length} ${what}${links.length > 1 ? 's' : ''}${this.file ? '' : cut}</h4><ul>${links.map(l =>
        `<li><button data-id="${escapeHTML(l[other].id)}" title="${escapeHTML(l[other].id)}"><span>${escapeHTML(l[other].label)}</span>
         <small>${Object.entries(l.kinds).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([k, c]) => `${c} ${KIND_NOUNS[k][c > 1 ? 1 : 0]}`).join(', ')}</small></button></li>`).join('')}</ul>`;
    };
    const isFile = n.type === 'file';
    const usedBy = list('Used by', 'target', 'source', 'into'), uses = list('Uses', 'source', 'target', '');
    const ways = (usedBy || uses) && (usedBy || '<p class="hint">Nothing was found that uses it.</p>') + uses;
    card.innerHTML = `
      <header><h3>${escapeHTML(isFile || n.name === 'module_level' ? n.label : n.name)}</h3>
        <button class="icon-btn" data-close aria-label="Close"><svg class="icon"><use href="#i-close"/></svg></button></header>
      <p class="place">${isFile && n.home.colour && !this.file ? `<i class="land" style="--land:${n.home.colour}"></i>` : ''}${isFile
        ? escapeHTML(n.id.split('/').slice(0, -1).join('/') || 'Top folder') + (n.capital && !this.file ? ', its biggest file' : '')
        : `${{ class: 'Class', module: 'Code' }[n.type] || 'Function'}, lines ${n.start_line} to ${n.end_line}`}</p>
      ${ways ? `<div class="who" tabindex="-1">${ways}</div>` : `<p class="hint">${AppState.map.graph ? 'No links to or from it were found.' : 'Load this repository again to see what uses it.'}</p>`}
      ${AppState.map.graph ? '<p class="hint">Some uses can be missing: calls on variables of an unknown type are left out, and most test files are not loaded.</p>' : ''}
      <div class="actions"><button class="btn btn-main" data-do="code">Open code</button>
        ${isFile && AppState.map.graph ? '<button class="btn" data-do="inside">Look inside</button>' : ''}
        ${usedBy && isFile && !this.file ? '<button class="btn" data-do="impact">What could break?</button>' : ''}</div>`;

    const dot = this._node.filter(o => o === n).select('.body').node().getBoundingClientRect(), box = card.getBoundingClientRect();
    if (box.width && (compact() || (dot.left < box.right + 8 && dot.bottom > box.top - 24))) this._center(n);
  },

  /** On the card: every file that a change to this one can reach, also through others */
  async _impact(n, button) {
    button.disabled = true;
    const data = await API.get(`/impact?file=${encodeURIComponent(n.id)}`);
    button.disabled = false;
    if (!data || this.selected !== n) return;
    const files = (count) => `${count} file${count === 1 ? '' : 's'}`;
    $('inspector').querySelector('.who').innerHTML = `<p>${data.files.length
      ? `A change here can reach ${files(data.files.length)}, up to 3 steps away. It does not have to break them.`
      : 'Nothing was found that a change here can reach.'}</p>${[...d3.group(data.files, f => f.steps)].map(([steps, found]) =>
      `<h4>${steps === 1 ? 'Directly' : `${steps} steps away`}: ${files(found.length)}</h4><ul>${found.map(f =>
        `<li><button data-id="${escapeHTML(f.id)}" title="${escapeHTML(f.id)}"><span>${escapeHTML(fileLabel(f.id))}</span></button></li>`).join('')}</ul>`).join('')}`;
    button.dataset.do = 'uses';
    button.textContent = 'Who uses it?';
    this._reach = data.files.map(f => this._byId.get(f.id)).filter(Boolean);
    this._focus(n);
    this._center(n);
  },

  _inspectorClick(e) {
    const button = e.target.closest('button');
    if (!button) return;
    if (button.dataset.id) {
      const n = this._byId.get(button.dataset.id);
      if (n) this.select(n); else CodeViewer.open({ file: button.dataset.id });  // not on a map that was cut
    }
    else if (button.dataset.do === 'code') this._openCode(this.selected);
    else if (button.dataset.do === 'inside') this.showFile(this.selected.id);
    else if (button.dataset.do === 'impact') this._impact(this.selected, button);
    else if (button.dataset.do === 'uses') this.select(this.selected);
    else this.select(null);
  },

  _openCode(n) {
    const at = this._node.filter(o => o === n).select('.body').node().getBoundingClientRect();
    const from = { x: at.x + at.width / 2, y: at.y + at.height / 2 };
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
    $('kinds').hidden = present.length < 2;
    $('kinds').innerHTML = ['', ...present].map(k => `<option value="${k}">${k ? KINDS[k] : 'All links'}</option>`).join('');
  },

  _filter(kind) {
    this._kind = kind;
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

  /** Show where the sources of an answer are */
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
    this._node.classed('lit', false);
    $('route-key').hidden = true;
    Events.emit('route:changed', new Set());
    this._moved = false;
    this.fit();
  },

  /** The files of an answer's sources, best first */
  _files(sources) { return new Set(sources.map(s => s.file)); },

  _focusOfRoute() { return this._route && !this.file ? [...this._files(this._route)].map(p => this._byId.get(p)).filter(Boolean) : null; },

  async _markRoute(sources, animate) {
    const step = ++this._steps, paths = this._files(sources);
    const stop = () => step !== this._steps;
    const wait = (ms) => animate && new Promise(done => setTimeout(done, ms));
    this.routes.selectAll('*').remove();
    this._node.classed('lit', false);
    Events.emit('route:changed', paths);

    const found = [...paths].map(path => this._byId.get(path)).filter(Boolean);
    this.svg.classed('routed', found.length > 0);
    const key = $('route-key'), files = (n) => `${n} file${n > 1 ? 's' : ''}`;
    key.innerHTML = `<p>${found.length ? `${files(found.length)} of the answer` : 'Not on this map'}<small>${
      found.length === paths.size ? 'Red shows where they are and how they are linked' : found.length ? `${files(paths.size - found.length)} not on this map` : 'The files of this answer are not on it. They may come from an older load.'
    }</small></p><button class="btn">Clear</button>`;
    key.hidden = false;
    if (animate) { this._moved = false; this.fit(found); await wait(450); if (stop()) return; }

    const lit = new Set();
    const light = (n) => {
      lit.add(n);
      this._node.filter(o => o === n).classed('lit', true);
      if (animate) this.routes.append('circle').attr('class', 'ripple').attr('cx', n.x).attr('cy', n.y).attr('r', n.r)
        .on('animationend', function () { this.remove(); });
    };
    for (const n of found) {
      const path = this._path(lit, n);
      for (const pair of path) {
        this.routes.append('path').datum(pair).attr('class', 'route').attr('pathLength', 1).attr('d', this._curve(...pair)).classed('drawn', animate);
        await wait(260);
        if (stop()) return;
      }
      light(n);
      await wait(100);
      if (stop()) return;
    }
  },

  /** Shortest way along the map's links from any lit file to this one, as pairs of files. Search
      does not follow links, so this shows how the files connect, not how they were found. */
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
