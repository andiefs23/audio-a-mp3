'use strict';
const native = Boolean(window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.app);
const send = (action, extra = {}) => {
  if (native) window.webkit.messageHandlers.app.postMessage(JSON.stringify({action, ...extra}));
};
const $ = id => document.getElementById(id);
let current = 'files', activeIndex = -1, linkState = null;
function tab(name) {
  current = name;
  for (const n of ['files', 'links']) {
    $(n).hidden = n !== name;
    $('tab-' + n).classList.toggle('selected', n === name);
    $('tab-' + n).setAttribute('aria-selected', String(n === name));
  }
}
$('tab-files').onclick = () => tab('files');
$('tab-links').onclick = () => tab('links');
for (const id of ['add', 'add-more']) $(id).onclick = () => send('add');
$('clear').onclick = () => send('clear');
$('file-convert').onclick = () => send('convertFiles');
$('file-details').onclick = () => send('fileDetails');
$('reveal').onclick = () => send('reveal');

function renderLink() {
  const rows = linkState ? linkState.rows : [];
  const busyIndex = rows.findIndex(row => row.busy);
  const busy = busyIndex >= 0;
  if (busy) activeIndex = busyIndex;
  const row = rows[activeIndex];
  const platform = LinkPlatforms.platforms[activeIndex];
  $('link-url').disabled = busy;
  $('platform-badge').hidden = !platform;
  if (platform) {
    $('platform-logo').src = platform.logo;
    $('platform-logo').alt = platform.name;
    $('platform-name').textContent = platform.name;
  }
  $('link-hint').textContent = platform ? 'Plataforma reconeguda' : $('link-url').value.trim() ? 'Enganxa un enllaç HTTPS de les plataformes compatibles.' : 'Reconeixerem la plataforma automàticament.';
  $('spotify-note').hidden = activeIndex !== 3;
  $('link-convert').textContent = busy ? 'Atura' : 'Converteix a MP3';
  $('link-convert').disabled = !native || activeIndex < 0;
  $('link-download').hidden = !(row && row.ready);
  $('link-download').disabled = busy || !native;
  $('link-details').hidden = !(row && row.error);
  $('link-status').textContent = row ? row.message : '';
  $('auth').hidden = activeIndex !== 2;
  $('auth').textContent = linkState && linkState.connected ? 'Desconnecta Instagram' : 'Inicia sessió a Instagram';
  $('auth').disabled = busy || !native;
}
$('link-url').oninput = () => {
  activeIndex = LinkPlatforms.detect($('link-url').value);
  // Invalidate every prepared result immediately, before the native render arrives.
  if (linkState) linkState.rows = linkState.rows.map(row => row.busy ? row : {busy: false, ready: false, message: '', error: false});
  renderLink();
  send('urlChanged');
};
$('link-convert').onclick = () => send('prepare', {row: activeIndex, url: $('link-url').value.trim()});
$('link-url').onkeydown = event => {
  if (event.key === 'Enter' && !$('link-convert').disabled) $('link-convert').click();
};
$('link-download').onclick = () => send('download', {row: activeIndex});
$('link-details').onclick = () => send('details', {row: activeIndex});
$('auth').onclick = () => send('auth');

window.render = state => {
  const f = state.files;
  $('drop').hidden = f.items.length > 0;
  $('queue').hidden = !f.items.length;
  $('file-list').replaceChildren();
  for (const item of f.items) {
    const li = document.createElement('li'), name = document.createElement('span'), status = document.createElement('small');
    name.textContent = item.name; name.title = item.path; status.textContent = item.status;
    li.append(name, status); $('file-list').append(li);
  }
  $('file-status').textContent = f.message;
  $('file-convert').textContent = f.busy ? 'Atura' : 'Converteix a MP3';
  $('file-convert').disabled = !f.items.length;
  for (const id of ['clear', 'add', 'add-more']) $(id).disabled = f.busy;
  $('reveal').hidden = !f.output;
  $('file-details').hidden = !f.error;
  linkState = state;
  renderLink();
};
window.nativeDrop = () => tab('files');
window.dragHighlight = on => $('drop').classList.toggle('dragging', on);
for (const event of ['dragover', 'drop']) document.addEventListener(event, e => e.preventDefault());
$('preview-note').hidden = native;
renderLink();
send('ready');
