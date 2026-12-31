/* Questions and answers */

const Chat = {
  init() {
    const input = $('cinput');
    $('composer').addEventListener('submit', (e) => { e.preventDefault(); this.send(input.value); });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.send(input.value); }
    });
    input.addEventListener('input', () => this._ready());

    const msgs = $('chat-msgs');
    msgs.addEventListener('click', (e) => {
      const source = e.target.closest('.source'), button = e.target.closest('button');
      if (source) {
        const { file, name, start, end } = source.dataset;
        CodeViewer.open({ file, name, start: Number(start) || undefined, end: Number(end) || undefined });
      } else if (button?.dataset.ask) {
        this.send(button.dataset.ask);
      } else if (button?.matches('.show-route')) {
        Stage.show('map');
        Graph.route(button.closest('.turn-a').sources);
      }
    });
    msgs.addEventListener('pointerover', (e) => Graph.point(e.target.closest('.source')?.dataset.file));
    msgs.addEventListener('pointerleave', () => Graph.point(null));

    $('btn-demo').addEventListener('click', () => $('demo-dialog').showModal());
    $('demo-list').addEventListener('click', (e) => {
      const row = e.target.closest('.demo');
      if (!row) return;
      $('demo-dialog').close();
      input.value = this._demos[row.dataset.i].problem_statement;
      this._ready();
      input.focus();
    });
    Events.on('map:loaded', () => { if (msgs.querySelector('.welcome')) this.renderHistory([]); });
    this._ready();
  },

  /** The ask button works when there is a question, a repository, and no answer on its way */
  _ready() {
    $('btn-send').disabled = this._waiting || !AppState.activeWorkspaceId || !$('cinput').value.trim();
  },

  renderHistory(history) {
    const msgs = $('chat-msgs');
    msgs.replaceChildren();
    for (const m of history) {
      if (m.role === 'user') this._question(m.content);
      else this._answer(m);
    }
    if (!history.length) msgs.innerHTML = this._welcome();
    msgs.scrollTop = msgs.scrollHeight;
    this._ready();
  },

  clear() { this._waiting = false; this.renderHistory([]); },

  _welcome() {
    if (!AppState.activeWorkspaceId) {
      return `<div class="welcome"><h2>Ask a codebase how it works</h2>
        <p>Load a Python repository first. Then ask about it in plain words, and see on the map where each answer came from.</p>
        <button class="btn btn-main" onclick="Loader.open()">Load a repository</button></div>`;
    }
    // Suggestions name real files: the biggest one, the most used one, and the two that work together most
    const { nodes, links } = AppState.map;
    const biggest = [...nodes].sort((a, b) => b.pieces - a.pieces)[0];
    const uses = new Map(), pairs = new Map();
    for (const l of links) {
      uses.set(l.target, (uses.get(l.target) || 0) + l.n);
      const pair = [l.source, l.target].sort().join('\n');
      pairs.set(pair, (pairs.get(pair) || 0) + l.n);
    }
    const top = (map) => [...map].sort((a, b) => b[1] - a[1])[0]?.[0];
    const used = top(uses), pair = top(pairs)?.split('\n');
    const ideas = [
      biggest && `What is ${fileLabel(biggest.id)} responsible for?`,
      used && used !== biggest?.id && `Which parts of the code depend on ${fileLabel(used)}?`,
      pair && `How do ${fileLabel(pair[0])} and ${fileLabel(pair[1])} work together?`,
    ].filter(Boolean);
    return `<div class="welcome"><h2>What do you want to know?</h2>
      <p>The answer lists the code it is based on, and the map shows how that code was found.</p>
      <div class="ideas">${ideas.map(q => `<button data-ask="${escapeHTML(q)}">${escapeHTML(q)}</button>`).join('')}</div></div>`;
  },

  /** The bug reports that belong to this repository. The button shows only when there are some. */
  setDemos(questions) {
    this._demos = questions;
    $('btn-demo').hidden = !questions.length;
    $('demo-list').innerHTML = questions.map((q, i) => {
      const [title, ...rest] = q.problem_statement.trim().split('\n');
      return `<button class="demo" data-i="${i}"><strong>${escapeHTML(title)}</strong>
        <span>${escapeHTML(rest.join(' ').trim().slice(0, 240))}</span><small>${escapeHTML(q.instance_id)}</small></button>`;
    }).join('');
  },

  async send(text) {
    text = text.trim();
    if (!text || this._waiting || !AppState.activeWorkspaceId) return;
    const msgs = $('chat-msgs'), askedIn = AppState.activeWorkspaceId, start = Date.now();
    msgs.querySelector('.welcome')?.remove();
    this._question(text, true);
    $('cinput').value = '';

    const waiting = document.createElement('div');
    waiting.className = 'waiting';
    waiting.innerHTML = `<svg class="logo" viewBox="0 0 24 24" aria-hidden="true">${document.querySelector('.logo').innerHTML}</svg>
      <span>Finding code and writing an answer</span><time aria-hidden="true">0:00</time>`;
    msgs.append(waiting);
    msgs.scrollTop = msgs.scrollHeight;
    const timer = setInterval(() => {
      waiting.querySelector('time').textContent = clock(start);
      if (Date.now() - start > 9000) waiting.querySelector('span').textContent = 'Still working. The first question after a start takes longer';
    }, 1000);
    this._waiting = true;
    this._ready();
    Graph.searching(true);

    let problem = '';
    const mode = document.querySelector('[name=mode]:checked').value;
    const data = await API.post('/chat', { message: text, mode }, m => { problem = m; });
    clearInterval(timer);
    waiting.remove();

    // Another repository is open now: the server saved the reply in the one that asked
    if (AppState.activeWorkspaceId !== askedIn) return;

    this._waiting = false;
    this._ready();
    Graph.searching(false);
    const answer = this._answer(data?.response || { content: `[LLM Error] ${problem}` }, true, text);
    msgs.scrollTo({ top: answer.previousElementSibling.offsetTop - 4, behavior: calm() ? 'auto' : 'smooth' });
    if (answer.sources.length) Graph.route(answer.sources);
  },

  _question(text, fresh) {
    const el = document.createElement('div');
    el.className = `turn-q${fresh ? ' new' : ''}`;
    el.innerHTML = escapeHTML(text).replace(/`([^`]+)`/g, '<code>$1</code>');
    $('chat-msgs').append(el);
  },

  _answer(resp, fresh, question) {
    const content = resp.content || '';
    const trace = resp.trace || {};
    const el = document.createElement('div');
    el.className = `turn-a${fresh ? ' new' : ''}`;
    el.sources = trace.sources || [];

    const failed = content.match(/^(?:\[LLM Error\]|Error:)\s*([\s\S]*)/);
    const body = failed ? this._problem(failed[1], el.sources.length, question) : `<div class="prose">${this._markdown(content)}</div>`;
    el.innerHTML = body + this._found(trace, el.sources) + (resp.fixed_files?.length ? this._fixed(resp.fixed_files, el.sources) : '');
    el.querySelectorAll('.prose > *').forEach((p, i) => p.style.setProperty('--i', i));
    $('chat-msgs').append(el);
    return el;
  },

  _problem(message, hasSources, question) {
    return `<div class="problem"><strong>${hasSources ? 'The code was found, but no answer was written' : 'No answer this time'}</strong>
      ${hasSources ? 'The language model did not reply. Check the model in Settings, then ask again.' : ''}
      <code>${escapeHTML(message)}</code>
      ${question ? `<p><button class="link-btn" data-ask="${escapeHTML(question)}">Ask again</button></p>` : ''}</div>`;
  },

  /** Markdown to clean HTML. Without the two libraries (no internet) it stays plain text. */
  _markdown(text) {
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
      return `<p style="white-space:pre-wrap">${escapeHTML(text)}</p>`;
    }
    return DOMPurify.sanitize(marked.parse(text));
  },

  /** For a known bug report: the files the developers changed, and whether the search found them */
  _fixed(files, sources) {
    return `<section class="found"><h3>The developers fixed it in</h3><ul class="sources">${files.map(f => {
      const hit = sources.find(s => s.file === f);
      return `<li><button class="source" data-file="${escapeHTML(f)}" title="${escapeHTML(f)}">
        <span class="source-name">${escapeHTML(f)}</span><span class="source-score ${hit ? 'hit' : ''}">${hit ? 'found' : 'not in the best matches'}</span></button></li>`;
    }).join('')}</ul></section>`;
  },

  /** Which code the answer is based on, and how it was found */
  _found(trace, sources) {
    if (!sources.length) return '';
    const meaning = trace.vector_count || 0, links = trace.graph_count || 0, total = trace.merged_count || sources.length;
    const how = { vector: ['', 'Found by meaning'], graph: ['links', 'Found through links'], hybrid: ['both', 'Found by meaning and through links'] };
    return `<section class="found">
      <div class="found-head"><h3>Based on ${total} pieces of code</h3><button class="link-btn show-route">Show on map</button></div>
      <div class="found-bar" aria-hidden="true">${meaning ? `<i style="--n:${meaning}"></i>` : ''}${links ? `<i class="links" style="--n:${links}"></i>` : ''}</div>
      <div class="found-key">${meaning ? `<span><i class="mark"></i>${meaning} by meaning only</span>` : ''}${links ? `<span><i class="mark links"></i>${links} through links</span>` : ''}</div>
      <ul class="sources">${sources.map(s => {
        const [mark, title] = how[s.source] || how.vector;
        return `<li><button class="source" data-file="${escapeHTML(s.file)}" data-name="${escapeHTML(s.name)}" data-start="${s.start || ''}" data-end="${s.end || ''}" title="${escapeHTML(s.file)}">
          <i class="mark ${mark}" title="${title}"></i><span class="sr-only">${title}:</span>
          <span class="source-name">${escapeHTML(s.name === 'module_level' ? 'top of file' : s.name)}</span>
          <span class="source-file">${escapeHTML(fileLabel(s.file || ''))}</span>
          <span class="source-score">${(s.score || 0).toFixed(2)}</span></button></li>`;
      }).join('')}</ul>
      ${total > sources.length ? `<p class="hint">The ${sources.length} best matches of ${total}</p>` : ''}
    </section>`;
  },
};
