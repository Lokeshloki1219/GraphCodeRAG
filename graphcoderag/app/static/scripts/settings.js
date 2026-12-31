/* Settings */

const Settings = {
  init() {
    $('btn-settings').addEventListener('click', () => this.open());
    $('settings-form').addEventListener('submit', (e) => { e.preventDefault(); this.save(); });
  },

  async open() {
    const data = await API.get('/settings');
    if (!data) return;
    $('setting-llm-provider').value = data.use_local_llm ? 'local' : 'api';
    $('setting-llm-model').value = data.local_llm_model;
    $('settings-dialog').showModal();
  },

  async save() {
    const saved = await API.put('/settings', {
      use_local_llm: $('setting-llm-provider').value === 'local',
      local_llm_model: $('setting-llm-model').value.trim(),
    });
    if (!saved) return;
    $('settings-dialog').close();
    Toast.success('Settings saved');
  },
};
