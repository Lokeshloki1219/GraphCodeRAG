/* Start-up, and what happens when the open repository changes */

(function () {
  'use strict';

  [Repos, Graph, Files, Chat, Loader, Search, Settings, Stage, Results].forEach(part => part.init());

  document.addEventListener('click', (e) => {
    const find = e.target.closest('[data-find]');
    if (find) { Stage.show('map'); Graph.find(find.dataset.find); }
  });

  let switches = 0;

  /** `stats` is the /stats answer, null when the server is down */
  function showStatus(stats) {
    $('status').textContent = stats ? '' : 'Server not answering';
    $('status').classList.toggle('bad', !stats);
  }

  function clearPanels() {
    AppState.map = { nodes: [], links: [], total: 0, graph: false };
    Events.emit('route:changed', new Set());
    Events.emit('workspace:changed');
    Chat.setDemos([]);
    CodeViewer.clear();
  }

  /** The first screen shows while no repository is open */
  function hello(on) {
    document.body.classList.toggle('no-repo', on);
    $('hello').hidden = !on || Stage.current !== 'map';
    if (on && Stage.current === 'code') Stage.show('map');
  }
  Events.on('stage:shown', () => hello(!AppState.activeWorkspaceId));

  Events.on('workspace:switch', async (id) => {
    const mine = ++switches;
    AppState.activeWorkspaceId = id;
    hello(false);
    const ws = AppState.workspaces.find(w => w.id === id);
    if (ws) ws.status = 'active';  // it may have been reopened from the closed ones
    Events.emit('workspaces:loaded');
    Events.emit('stats:loaded', ws?.stats || {});
    clearPanels();
    Graph.loading();
    Chat.clear();

    if (!await API.put(`/workspaces/${id}/activate`)) return showStatus(await API.get('/stats', () => {}));
    const [map, chat, stats, demos] = await Promise.all([
      API.get('/map'), API.get('/chat/history'), API.get('/stats'), API.get('/demo/questions'),
    ]);
    if (mine !== switches) return;

    showStatus(stats);
    if (map) AppState.map = map;
    Events.emit('map:loaded');
    Chat.renderHistory(chat?.history || []);
    Chat.setDemos(demos?.questions || []);
  });

  Events.on('workspace:close', async (id) => {
    if (!await API.del(`/workspaces/${id}`)) return;
    const closed = AppState.workspaces.find(w => w.id === id);
    if (closed) closed.status = 'history';
    if (id === AppState.activeWorkspaceId) {
      const next = AppState.workspaces.find(w => w.status === 'active');
      if (next) return Events.emit('workspace:switch', next.id);
      switches++;
      AppState.activeWorkspaceId = null;
      showNothing();
    }
    Events.emit('workspaces:loaded');
  });

  Events.on('workspace:reload', start);

  async function showNothing() {
    clearPanels();
    hello(true);
    Events.emit('map:loaded');
    Events.emit('stats:loaded', {});
    Chat.clear();
    showStatus(await API.get('/stats', () => {}));
  }

  async function start() {
    const data = await API.get('/workspaces');
    AppState.workspaces = data?.workspaces || [];
    AppState.activeWorkspaceId = AppState.workspaces.some(w => w.id === data?.active_id) ? data.active_id : null;
    Events.emit('workspaces:loaded');
    if (AppState.activeWorkspaceId) Events.emit('workspace:switch', AppState.activeWorkspaceId);
    else showNothing();
  }

  start();
})();
