for (const form of document.querySelectorAll('.delete-form')) {
  form.addEventListener('submit', event => {
    if (!window.confirm('Удалить запись из каталога?')) event.preventDefault();
  });
}
const page = document.querySelector('#order-page');
if (page) {
  const root = page.dataset.root;
  const latest = Number(page.dataset.latest);
  const panel = document.querySelector('#recovery-panel');
  if (panel) {
    document.querySelector('#saved-code').onclick = () => {
      panel.hidden = true;
      document.querySelector('#recovery-code').value = '';
    };
    try {
      const key = 'neon-recovery:' + root.split('/').at(-1);
      const recovery = sessionStorage.getItem(key);
      if (recovery) {
        document.querySelector('#recovery-code').value = recovery;
        panel.hidden = false;
        sessionStorage.removeItem(key);
      }
    } catch {
      // The order remains available in the current browser session.
    }
  }
  const csrf = document.querySelector('meta[name=csrf-token]').content;
  const older = new URLSearchParams(location.search).has('before');
  async function refresh() {
    if (document.hidden || older || (panel && !panel.hidden) || document.querySelector('textarea:focus') ||
        [...page.querySelectorAll('textarea')].some(field => field.value.trim())) return;
    try {
      const response = await fetch(root + '/state');
      if (!response.ok || response.redirected) return;
      const state = await response.json();
      if (state.latest !== latest || state.status !== page.dataset.status ||
          state.payment !== page.dataset.payment) location.reload();
    } catch {
      // The refresh link and message form remain available.
    }
  }
  if (latest && !older) {
    fetch(root + '/read', {method: 'POST', body: new URLSearchParams({csrf, latest})}).catch(() => {});
  }
  window.setInterval(refresh, 15000);
}
