'use strict';
(() => {
  const panel = $('preferences');
  const message = $('suggestion');
  const next = $('continue');
  const state = $('settings-state');
  const notice = $('settings-notice');
  const transfer = $('app-update');
  transfer.addEventListener('cancel', event => event.preventDefault());
  window.updateProgress = percent => {
    if (percent === null) {
      if (transfer.open) transfer.close();
      return;
    }
    $('update-label').textContent = percent === 100
      ? 'Verificant l’actualització…'
      : 'Descarregant l’actualització… ' + percent + ' %';
    $('update-next').textContent = window.pywebview
      ? 'El Baixador es tornarà a obrir automàticament.'
      : 'Quan s’obri el disc, arrossega El Baixador a Aplicacions.';
    $('update-progress').value = percent;
    if (!transfer.open) transfer.showModal();
  };
  const check = () => {
    window.settingsChanged({state: native ? 'checking' : 'preview'});
    if (native) send('settingsCheck');
  };
  window.settingsChanged = data => {
    if (data.installed !== undefined) $('installed').textContent = data.installed || '—';
    if (data.state) {
      const labels = {
        checking: 'Comprovant la versió…',
        current: 'Estàs al dia',
        available: 'Versió ' + data.latest + ' disponible',
        offline: 'Sense connexió amb GitHub',
        unknown: 'No s’ha pogut verificar la versió',
        preview: 'Obre l’app per comprovar la versió'
      };
      state.textContent = labels[data.state] || labels.unknown;
      state.dataset.state = data.state;
      $('settings-update').hidden = data.state !== 'available';
      $('settings-retry').hidden = !['offline', 'unknown'].includes(data.state);
    }
    if (data.notice) {
      notice.textContent = ({
        failed: 'No s’ha pogut obrir el navegador. Torna-ho a provar.',
        shorten: 'Escurça una mica el missatge.',
        draft: 'Revisa l’esborrany a GitHub. Encara no s’ha publicat.',
        download: 'S’ha obert la descàrrega al navegador.'
      })[data.notice] || '';
      next.disabled = !native || !message.value.trim();
    }
  };
  $('settings-open').onclick = () => {
    notice.textContent = '';
    next.disabled = !native || !message.value.trim();
    panel.showModal();
    check();
  };
  $('settings-close').onclick = () => panel.close();
  panel.onclose = () => $('settings-open').focus();
  $('settings-retry').onclick = check;
  $('settings-update').onclick = () => send('settingsDownload');
  message.oninput = () => {
    notice.textContent = '';
    next.disabled = !native || !message.value.trim();
  };
  next.onclick = () => {
    if (!native || !message.value.trim()) return;
    next.disabled = true;
    send('settingsSuggest', {message:message.value.trim()});
  };
  window.addEventListener('pywebviewready', () => {
    if (panel.open) { message.oninput(); check(); }
  });
})();
