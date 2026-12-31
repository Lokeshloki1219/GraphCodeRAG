/* The repository menu in the top bar */

const Repos = {
  init() {
    Events.on('workspaces:loaded', () => this.render());
    $('repo-list').addEventListener('click', (e) => {
      const row = e.target.closest('.repo-row');
      if (!row) return;
      if (e.target.closest('.repo-close')) return Events.emit('workspace:close', row.dataset.id);
      $('repo-menu').hidePopover();
      Events.emit('workspace:switch', row.dataset.id);
    });
    $('hello-again').addEventListener('click', (e) => {
      const id = e.target.closest('button')?.dataset.id;
      if (id) Events.emit('workspace:switch', id);
    });
    $('repo-menu').addEventListener('beforetoggle', () => {
      const left = $('repo-btn').getBoundingClientRect().left;
      $('repo-menu').style.left = `${Math.max(8, Math.min(left, innerWidth - 348))}px`;
    });
  },

  render() {
    const active = AppState.workspaces.find(w => w.id === AppState.activeWorkspaceId);
    $('repo-name').textContent = active ? repoName(active.repo) : 'No repository';
    $('branch-name').textContent = active ? active.branch || 'main' : '';
    document.title = active ? `${repoName(active.repo)} - GraphCodeRAG` : 'GraphCodeRAG';

    // The first screen offers the last few again
    $('hello-again').hidden = !AppState.workspaces.length;
    $('hello-again').innerHTML = `<span>Open again:</span>${AppState.workspaces.slice(0, 4).map(w =>
      `<button class="link-btn" data-id="${escapeHTML(w.id)}" title="${escapeHTML(w.repo)}">${escapeHTML(repoName(w.repo))}</button>`).join('')}`;

    const open = AppState.workspaces.filter(w => w.status === 'active');
    const closed = AppState.workspaces.filter(w => w.status !== 'active');
    $('repo-list').innerHTML =
      open.map(w => this._row(w, true)).join('') +
      (closed.length ? `<h3>Closed</h3>${closed.map(w => this._row(w, false)).join('')}` : '') ||
      '<p class="quiet">Nothing loaded yet</p>';
  },

  _row(w, open) {
    const name = escapeHTML(repoName(w.repo)), on = w.id === AppState.activeWorkspaceId;
    return `
      <div class="repo-row ${on ? 'active' : ''}" data-id="${escapeHTML(w.id)}">
        <button class="repo-pick" ${on ? 'aria-current="true"' : ''} title="${escapeHTML(w.repo)}">
          <strong>${name}</strong>
          <small>${escapeHTML(w.branch || 'main')}, ${((w.stats || {}).files || 0).toLocaleString()} files, ${w.chat_count || 0} messages</small>
        </button>
        ${open ? `<button class="icon-btn repo-close" aria-label="Close ${name}" title="Close. It stays in this list."><svg class="icon"><use href="#i-close"/></svg></button>` : ''}
      </div>`;
  },
};
