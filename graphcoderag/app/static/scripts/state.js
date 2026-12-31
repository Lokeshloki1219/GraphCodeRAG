/* Shared state, events between panels, and small helpers */

const AppState = {
  activeWorkspaceId: null,
  workspaces: [],
  map: { nodes: [], links: [], total: 0, graph: false },  // the whole repository, file by file
};

const Events = {
  _h: {},
  on(evt, fn) { (this._h[evt] ??= []).push(fn); },
  emit(evt, data) { (this._h[evt] || []).forEach(fn => fn(data)); },
};

const $ = (id) => document.getElementById(id);

const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Phones and small tablets, where panels come up from below. Same width as in the style sheets. */
const compact = () => matchMedia('(max-width: 1024px)').matches;

/** Make text safe inside HTML, attributes included */
const escapeHTML = (value) =>
  String(value ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);

/** "https://github.com/pallets/click.git" or a folder path → "click" */
const repoName = (repo) =>
  String(repo || '').replace(/[\\/]+$/, '').split(/[\\/]/).pop().replace(/\.git$/, '');

/** Short name of a file. Python has many __init__.py files, so those keep their folder. */
function fileLabel(path) {
  const parts = path.split('/');
  const name = parts.pop();
  return /^__\w+__\.py$/.test(name) && parts.length ? `${parts.pop()}/${name}` : name;
}

/** Seconds since `start` as m:ss */
function clock(start) {
  const s = Math.floor((Date.now() - start) / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

/** Dialogs close with their buttons, with Escape, and with a click outside */
document.addEventListener('click', (e) => {
  const dialog = e.target.closest('dialog');
  if (dialog && (e.target === dialog || e.target.closest('[data-close]'))) dialog.close();
});
