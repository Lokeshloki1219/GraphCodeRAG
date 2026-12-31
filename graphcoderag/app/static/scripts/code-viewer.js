/* The code view: a whole file, with the asked lines marked */

const CodeViewer = {
  _last: 0,

  /**
   * Show a file. `start` and `end` mark lines, `name` is a function or class to fall back to
   * when the file itself is gone, and `from` is the point on the map the view opens from.
   */
  async open({ file, start, end, name }, from) {
    const request = ++this._last;
    Stage.show('code', from);
    $('code-title').innerHTML = this._title(file);
    $('code-body').innerHTML =
      `<div class="bones">${[40, 62, 55, 0, 70, 48, 66, 30, 0, 58, 74, 45].map(w => `<i style="--w:${w}%"></i>`).join('')}</div>`;

    let problem = '';
    const data = await API.get(`/file-content?path=${encodeURIComponent(file)}`, m => { problem = m; });
    if (request !== this._last) return;
    if (data) {
      this._render(data.content, 1, start, end);
    } else {
      // The folder may have moved since the repository was loaded. The index still has the piece itself.
      const piece = name && await API.get(`/graph/node/${encodeURIComponent(name)}`, () => {});
      if (request !== this._last) return;
      if (piece?.source_code) this._render(piece.source_code, piece.line_start || 1);
      else this._empty('This file cannot be shown', `${problem}. It may have moved since the repository was loaded.`);
    }
    Events.emit('file:current', file);
  },

  clear() {
    this._last++;
    $('code-title').innerHTML = '';
    this._empty('No file open', 'Pick one on the map or in the list of files.');
    Events.emit('file:current', null);
  },

  _title(file) {
    return `<span class="path"><i class="land" style="--land:${Graph.colour(file)}"></i>${escapeHTML(file)}</span>
      <button class="link-btn" data-find="${escapeHTML(file)}">Find on map</button>`;
  },

  _empty(title, text) {
    $('code-body').innerHTML = `<div class="empty"><h3>${escapeHTML(title)}</h3><p>${escapeHTML(text)}</p></div>`;
  },

  _render(source, first, start, end) {
    const body = $('code-body');
    body.innerHTML = `<div class="lines arrived">${this._highlight(source).map((html, i) => {
      const n = first + i;
      return `<div class="cl${n >= start && n <= end ? ' hl' : ''}"><span class="ln">${n}</span><span class="lc">${html}</span></div>`;
    }).join('')}</div>`;
    const target = body.querySelector('.hl');
    if (target) target.scrollIntoView({ block: end - start > 20 ? 'start' : 'center' });
    else body.scrollTop = 0;
  },

  /** Whole source to one HTML string per line. Texts in triple quotes can run over many lines. */
  _highlight(source) {
    const token = /#.*|"""(?:.*?)"""|'''(?:.*?)'''|"""|'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g;
    const text = t => t && `<span class="st">${escapeHTML(t)}</span>`;
    let quote = null;
    return source.split(/\r?\n/).map(line => {
      let html = '';
      if (quote) {
        const close = line.indexOf(quote);
        if (close < 0) return text(line);
        html = text(line.slice(0, close + 3));
        line = line.slice(close + 3);
        quote = null;
      }
      const open = [...line.matchAll(token)].find(m => m[0] === '"""' || m[0] === "'''");
      if (!open) return html + this._highlightPython(line);
      quote = open[0];
      return html + this._highlightPython(line.slice(0, open.index)) + text(line.slice(open.index));
    });
  },

  /** Simple Python syntax highlighter. One pass, so it never re-reads its own HTML. */
  _highlightPython(line) {
    const esc = t => t.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
    const token = /(#.*)|(""".*?"""|'''.*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|\b(def|class|if|elif|else|for|while|return|import|from|as|with|try|except|finally|raise|yield|async|await|None|True|False|and|or|not|is|in|lambda|pass|break|continue|global|nonlocal)\b|\b(self|cls)\b/g;
    let html = '', last = 0;
    for (const m of line.matchAll(token)) {
      const cls = m[1] ? 'cm' : m[2] ? 'st' : m[3] ? 'kw' : 'pr';
      html += `${esc(line.slice(last, m.index))}<span class="${cls}">${esc(m[0])}</span>`;
      last = m.index + m[0].length;
    }
    return html + esc(line.slice(last));
  },
};
