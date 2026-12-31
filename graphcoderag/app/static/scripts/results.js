/* Results: what the saved tests show, and what they do not */

const Results = {
  init() {
    Events.on('stage:shown', (view) => { if (view === 'results') this.show(); });
    if (Stage.current === 'results') this.show();  // opened from a link
  },

  async show() {
    const body = $('results-body');
    if (!this._data) {
      body.innerHTML = `<div class="bones" style="padding:0">${[50, 80, 95, 95, 95].map(w => `<i style="--w:${w}%"></i>`).join('')}</div>`;
      let problem = '';
      this._data = await API.get('/evaluation', m => { problem = m; });
      if (!this._data) {
        body.innerHTML = `<div class="empty"><h3>The results cannot be read</h3><p>${escapeHTML(problem)}</p></div>`;
        return;
      }
    }
    const { search, newer } = this._data;
    if (!search) {
      body.innerHTML = '<div class="empty"><h3>No results here</h3><p>The files of the saved tests are not in the folder <code>evaluation_results</code>.</p></div>';
      return;
    }
    const bars = (rows, all) => `<ul class="bars">${rows.map(([name, n, ours], i) => `<li class="${ours ? 'ours' : ''}"><span>${name}</span><b>${n} of ${all}</b>
        <div><i style="--w:${n / all * 100}%;--i:${i}"></i></div></li>`).join('')}</ul>`;
    body.innerHTML = `
      <h2>How often search finds every file a fix needed</h2>
      <p>A question counts when every file it needed was in the first 10 pieces of code. The two tests used different questions, so their numbers cannot be compared with each other.</p>
      ${newer ? `<h3>The search on this website: ${newer.questions} questions kept for the end</h3>
      ${bars([['By meaning, the same words and past changes', newer.new, true], ['The earlier search, with linked code', newer.graph]], newer.questions)}
      <p>${newer.better} questions got better and ${newer.worse} got worse (p = ${newer.p.toFixed(3)}). Half of the gain comes from one project, modin: without it, ${newer.without_modin.better} got better and ${newer.without_modin.worse} got worse, which is no clear difference (p = ${newer.without_modin.p.toFixed(3)}). The very first result was not better.</p>` : ''}

      <h3>Do the links help the search? ${search.questions} other questions</h3>
      <p>Real questions about ${search.projects.length} Python projects, most of them issues from GitHub. None of these is the search on this website.</p>
      ${bars([['Files cut into pieces of equal length', search.plain], ['Files cut at functions and classes', search.code], ['The same, plus linked code (the earlier search)', search.graph]], search.questions)}
      <p><strong>The links did not clearly make search better.</strong> With them, ${search.better} questions got better and ${search.worse} got worse, which can easily be chance (p = ${search.p.toFixed(3)}).</p>

      <h3>What the links are for</h3>
      <p>They answer who uses a file, and what a change to it can affect. In a random sample of 150 links between files in Click and pytest, all 150 were right. One person checked them. Calls on variables of an unknown type are left out, so a list can miss some.</p>

      <h3>Project by project</h3>
      <p>The same ${search.questions} questions. For information only: there are few for each project.</p>
      <div class="eval-key"><span><i class="eval-dot"></i>Pieces of equal length</span><span><i class="eval-dot ours"></i>The earlier search</span></div>
      ${search.projects.map(p => this._row(p)).join('')}`;
  },

  /** One project: a line from one method to the other, both labelled with their number of questions */
  _row({ repo, questions, plain, graph }) {
    const at = (n) => `${n / questions * 100}%`, low = Math.min(plain, graph), same = plain === graph;
    return `<div class="eval-row">
      <div><strong>${escapeHTML(repo)}</strong><small>${questions} questions</small></div>
      <div class="eval-track" role="img" aria-label="Pieces of equal length ${plain}, the earlier search ${graph}, of ${questions}">
        <i class="eval-line" style="left:${at(low)};width:${at(Math.abs(graph - plain))}"></i>
        ${same ? '' : `<i class="eval-dot" style="left:${at(plain)}"></i><span class="eval-value ${plain < graph ? 'before' : 'after'}" style="left:${at(plain)}">${plain}</span>`}
        <i class="eval-dot ours" style="left:${at(graph)}"></i><span class="eval-value ours ${plain < graph || same ? 'after' : 'before'}" style="left:${at(graph)}">${same ? `both ${graph}` : graph}</span>
      </div>
    </div>`;
  },
};
