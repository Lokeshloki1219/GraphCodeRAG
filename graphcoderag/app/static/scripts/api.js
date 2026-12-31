/* Calls to the FastAPI backend. A failed call shows a message and returns null. */

const API = {
  async _call(method, path, body, quiet) {
    try {
      const res = await fetch(`/api${path}`, {
        method,
        ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(typeof err.detail === 'string' ? err.detail : `The server answered ${res.status} ${res.statusText}`);
      }
      return await res.json();
    } catch (e) {
      console.error(`API ${method} ${path}:`, e);
      const message = e instanceof TypeError ? 'The server is not answering. Check that it is still running.' : e.message;
      if (quiet) quiet(message); else Toast.error(message);
      return null;
    }
  },

  // `quiet` receives the message instead of the corner of the screen
  get(path, quiet) { return this._call('GET', path, null, quiet); },
  post(path, body = {}, quiet) { return this._call('POST', path, body, quiet); },
  put(path, body = {}) { return this._call('PUT', path, body); },
  del(path) { return this._call('DELETE', path); },
};

const Toast = {
  show(msg, type = '', duration = 4000) {
    const box = $('toasts');
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = msg;
    box.append(el);
    if (box.matches(':popover-open')) box.hidePopover();
    box.showPopover();  // shown last, so it is above any open dialog
    setTimeout(() => {
      el.classList.add('leaving');
      setTimeout(() => { el.remove(); if (!box.children.length) box.hidePopover(); }, 300);
    }, duration);
  },
  error(msg) { this.show(msg, 'error', 7000); },
  success(msg) { this.show(msg); },
};
