/* Evaluation: how high each method ranks the right file, from the saved test results */

const Evaluation = {
  init() {
    Events.on('stage:shown', (view) => { if (view === 'evaluation') this.show(); });
    if (Stage.current === 'evaluation') this.show();  // opened from a link
  },

  async show() {
    const body = $('eval-body');
    if (!this._data) {
      body.innerHTML = `<div class="bones" style="padding:0">${[30, 60, 90, 90, 90].map(w => `<i style="--w:${w}%"></i>`).join('')}</div>`;
      let problem = '';
      this._data = await API.get('/evaluation', m => { problem = m; });
      if (!this._data) {
        body.innerHTML = `<div class="empty"><h3>The results cannot be read</h3><p>${escapeHTML(problem)}</p></div>`;
        return;
      }
    }
    const { study, per_repo: repos } = this._data;
    if (!repos.length) {
      body.innerHTML = `<div class="empty"><h3>No results yet</h3><p>Run <code>swebench_runner_v2.py</code> and open this page again.</p></div>`;
      return;
    }
    const pct = (v) => `${(v * 100).toFixed(2)}%`;
    body.innerHTML = `
      <h2>Does it find the right file?</h2>
      <p class="eval-lead">Both methods searched for the code behind ${study.instances} real bug reports. A score of 1 means the file that needed the fix always came first. Second place counts as 0.5, and not in the first five as 0.</p>
      <div class="eval-wrap">
        <div class="eval-key"><span><i class="eval-dot"></i>Standard RAG</span><span><i class="eval-dot ours"></i>GraphCodeRAG</span></div>
        ${repos.map((r, i) => {
          const a = r.standard_mrr, b = r.graphcoderag_mrr, low = Math.min(a, b), high = Math.max(a, b);
          return `<div class="eval-row" style="--row:${i}">
            <div><strong>${escapeHTML(r.repo)}</strong><small>${r.instances} reports</small></div>
            <div class="eval-track" role="img" aria-label="Standard RAG ${a.toFixed(2)}, GraphCodeRAG ${b.toFixed(2)}">
              <i class="eval-line" style="left:${pct(low)};width:${pct(high - low)};--from:${a <= b ? '0%' : '100%'}"></i>
              <i class="eval-dot" style="left:${pct(a)}"></i><i class="eval-dot ours" style="left:${pct(b)}"></i>
              <span class="eval-value ${a <= b ? 'before' : 'after'}" style="left:${pct(a)}">${a.toFixed(2)}</span>
              <span class="eval-value ours ${a <= b ? 'after' : 'before'}" style="left:${pct(b)}">${b.toFixed(2)}</span>
            </div>
            <span class="eval-change">${b >= a ? '+' : '−'}${Math.abs(b - a).toFixed(2)}</span>
          </div>`;
        }).join('')}
        <div class="eval-axis" aria-hidden="true"><span>0</span><span>0.25</span><span>0.5</span><span>0.75</span><span>1</span></div>
      </div>
      <ul class="eval-notes">
        <li>The score is the mean reciprocal rank over the first five results (MRR@5).</li>
        <li>Standard RAG cuts files every so many characters. GraphCodeRAG cuts them at functions and classes.</li>
        <li>${escapeHTML(study.title.replace('Retrieval Evaluation -- ', 'Results file: '))}</li>
      </ul>`;
  },
};
