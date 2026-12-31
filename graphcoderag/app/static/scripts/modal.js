/* Load a repository. The server answers once, when everything is done, so only the time is shown. */

const Loader = {
  busy: false,

  init() {
    $('btn-new').addEventListener('click', () => { $('repo-menu').hidePopover(); this.open(); });
    $('hello-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const repo = $('hello-repo').value.trim();
      $('hello-error').textContent = repo ? '' : 'Enter a Git address or a folder.';
      Events.emit('layout:changed');
      if (repo) this.load(repo, ''); else $('hello-repo').focus();
    });
    $('hello-branch').addEventListener('click', () => { $('input-repo').value = $('hello-repo').value; this.open(); });
    $('hello-results').addEventListener('click', () => Stage.show('results'));
    $('hello-mcp').addEventListener('click', () => $('mcp-dialog').showModal());
    $('load-form').addEventListener('submit', (e) => {
      e.preventDefault();
      const repo = $('input-repo').value.trim();
      if (!repo) return this._error('Enter a Git address or a folder.');
      this.load(repo, $('input-branch').value.trim());
    });
  },

  open() {
    this._error('');
    if (!$('load-dialog').open) $('load-dialog').showModal();
    if (!this.busy) $('input-repo').focus();
  },

  /** Load the open repository again */
  again() {
    const ws = AppState.workspaces.find(w => w.id === AppState.activeWorkspaceId);
    if (ws) this.load(ws.repo, ws.branch); else this.open();
  },

  _error(message) {
    $('load-error').textContent = message;
    $('input-repo').setAttribute('aria-invalid', !!message);
  },

  _show(busy) {
    this.busy = busy;
    $('load-fields').hidden = busy;
    $('load-progress').hidden = !busy;
    $('btn-ingest').hidden = busy;
    document.body.classList.toggle('busy', busy);
  },

  async load(repo, branch) {
    if (this.busy) return this.open();
    this.open();
    const name = repoName(repo), start = Date.now();
    const status = $('status').textContent;
    $('load-what').textContent = `Loading ${name}`;
    this._show(true);
    const tick = () => {
      $('load-time').textContent = clock(start);
      $('status').textContent = `Loading ${name} ${clock(start)}`;
    };
    tick();
    const timer = setInterval(tick, 1000);
    let problem = '';
    const result = await API.post('/workspaces', { repo_url: repo, branch }, m => { problem = m; });
    clearInterval(timer);
    $('status').textContent = status;
    this._show(false);
    if (!result) {
      $('input-repo').value = repo;
      $('input-branch').value = branch;
      this.open();
      return this._error(problem.replace('Ingestion failed: ', ''));
    }
    $('load-form').reset();
    $('hello-form').reset();
    $('load-dialog').close();
    Toast.success(`${name} is ready`);
    Events.emit('workspace:reload');
  },
};
