/* ═══════════════════════════════════════════════════════════
   GraphCodeRAG — Settings Panel
   ═══════════════════════════════════════════════════════════ */

const Settings = {
  init() {
    document.getElementById('ab-settings').addEventListener('click', () => this.open());
    document.getElementById('settings-close').addEventListener('click', () => this.close());
    document.getElementById('settings-cancel').addEventListener('click', () => this.close());
    document.getElementById('settings-save').addEventListener('click', () => this.save());
    document.getElementById('settings-overlay').addEventListener('click', (e) => {
      if (e.target === document.getElementById('settings-overlay')) this.close();
    });
  },

  async open() {
    document.getElementById('settings-overlay').style.display = 'flex';
    try {
      const data = await API.get('/settings');
      if (data) {
        document.getElementById('setting-llm-provider').value = data.use_local_llm ? 'local' : 'api';
        document.getElementById('setting-llm-model').value = data.local_llm_model || 'qwen2.5-coder:7b-instruct';
      }
    } catch (e) {
      console.error("Failed to load settings", e);
    }
  },

  close() {
    document.getElementById('settings-overlay').style.display = 'none';
  },

  async save() {
    const payload = {
      use_local_llm: document.getElementById('setting-llm-provider').value === 'local',
      local_llm_model: document.getElementById('setting-llm-model').value.trim()
    };
    
    if (!await API.put('/settings', payload)) return;  // API.put shows the reason
    this.close();
    Toast.success('Settings saved successfully.');
  }
};
