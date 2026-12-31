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
    body.innerHTML = `
      <h2>How often search finds every file a fix needed</h2>
      <p>${search.questions} real questions about ${search.projects.length} Python projects, most of them issues from GitHub. A question counts when every file it needed was in the first 10 pieces of code.</p>
      <ul class="bars">${[
        ['Files cut into pieces of equal length', search.plain],
        ['Files cut at functions and classes', search.code],
        ['The same, plus linked code (the earlier search)', search.graph],
      ].map(([name, n], i) => `<li class="${i === 2 ? 'ours' : ''}"><span>${name}</span><b>${n} of ${search.questions}</b>
        <div><i style="--w:${n / search.questions * 100}%;--i:${i}"></i></div></li>`).join('')}</ul>
      <p><strong>The links did not clearly make search better.</strong> With them, ${search.better} questions got better and ${search.worse} got worse, which can easily be chance (p = ${search.p.toFixed(3)}).</p>
      ${newer ? `<h3>The search on this website now</h3>
      <p>It finds code by its meaning, by the same words and by past changes, and does not use the links. In a final test on ${newer.questions} questions kept apart, it found every needed file for ${newer.new}, and the earlier search for ${newer.graph} (p = ${newer.p.toFixed(3)}). Its very first result was not better.</p>` : ''}

      <h3>What the links are for</h3>
      <p>They answer who uses a file, and what a change to it can affect. In a random sample of 150 links between files in Click and pytest, all 150 were right. One person checked them. Calls on variables of an unknown type are left out, so a list can miss some.</p>

      <h3>Project by project</h3>
      <p>For information only: there are few questions for each project.</p>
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
