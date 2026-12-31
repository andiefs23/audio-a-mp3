'use strict';
(() => {
  const panel = $('preferences');
  const message = $('suggestion');
  const next = $('continue');
  const state = $('settings-state');
  const notice = $('settings-notice');
  let sending = false;
  let submitted = '';
  let unseen = false;
  function setSending(value) {
    sending = value;
    if (!value) submitted = '';
    message.readOnly = value;
    next.disabled = value || !native || !message.value.trim();
    next.textContent = value ? 'Enviant…' : 'Envia el suggeriment';
    next.setAttribute('aria-busy', String(value));
  }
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
        offline: 'Sense connexió',
        unknown: 'No s’ha pogut verificar la versió',
        preview: 'Obre l’app per comprovar la versió'
      };
      state.textContent = labels[data.state] || labels.unknown;
      state.dataset.state = data.state;
      $('settings-update').hidden = data.state !== 'available';
      $('settings-retry').hidden = !['offline', 'unknown'].includes(data.state);
    }
    if (data.notice) {
      if (data.notice === 'sent' && sending && message.value === submitted) message.value = '';
      unseen = !panel.open;
      if (['sent','unsent','limited','empty','shorten'].includes(data.notice)) setSending(false);
      notice.dataset.result = data.notice;
      notice.textContent = ({
        failed: 'No s’ha pogut obrir el navegador. Torna-ho a provar.',
        shorten: 'Escurça una mica el missatge.',
        empty: 'Escriu un missatge.',
        sent: 'Gràcies! Hem enviat el suggeriment.',
        limited: 'Espera un minut abans de tornar-ho a provar.',
        unsent: 'No s’ha pogut confirmar l’enviament. Hem conservat el text.',
        download: 'S’ha obert la descàrrega al navegador.'
      })[data.notice] || '';
      next.disabled = sending || !native || !message.value.trim();
    }
  };
  $('settings-open').onclick = () => {
    if (!sending && !unseen) notice.textContent = '';
    unseen = false;
    next.disabled = sending || !native || !message.value.trim();
    panel.showModal();
    check();
  };
  $('settings-close').onclick = () => panel.close();
  panel.onclose = () => $('settings-open').focus();
  $('settings-retry').onclick = check;
  $('settings-update').onclick = () => send('settingsDownload');
  message.oninput = () => {
    notice.textContent = '';
    next.disabled = sending || !native || !message.value.trim();
  };
  next.onclick = () => {
    if (sending || !native || !message.value.trim()) return;
    notice.textContent = '';
    submitted = message.value;
    setSending(true);
    try {
      send('settingsSuggest', {message:submitted.trim()});
    } catch {
      window.settingsChanged({notice:'unsent'});
    }
  };
  window.addEventListener('pywebviewready', () => {
    if (panel.open) { message.oninput(); check(); }
  });
})();
