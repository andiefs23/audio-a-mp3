'use strict';
const isMacNative = Boolean(window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.app);
let native = isMacNative || Boolean(window.pywebview && window.pywebview.api);
const send = (action, extra = {}) => {
  const payload = JSON.stringify({action, ...extra});
  if (isMacNative) window.webkit.messageHandlers.app.postMessage(payload);
  else if (window.pywebview && window.pywebview.api && window.pywebview.api.dispatch) window.pywebview.api.dispatch(payload);
};
const $ = id => document.getElementById(id);
let current = 'links', activeIndex = -1, linkState = null, selectedFormat = 'mp3', selectedQuality = '1080', userPickedQuality = false, probeTimer = null, lastOptionsKey = '';
const DEFAULT_QUALITIES = [
  {value: 'best', label: 'Màxima'},
  {value: '2160', label: '4K'},
  {value: '1440', label: '2K'},
  {value: '1080', label: '1080p Full HD'},
  {value: '720', label: '720p HD'},
  {value: '480', label: '480p'},
  {value: '360', label: '360p'}
];
const QUALITY_NAMES = {
  4320: '8K',
  2160: '4K',
  1440: '2K',
  1080: '1080p Full HD',
  720: '720p HD',
  480: '480p',
  360: '360p'
};
function tab(name) {
  current = name;
  for (const n of ['files', 'links']) {
    const active = n === name;
    $(n).hidden = !active;
    $('tab-' + n).classList.toggle('selected', active);
    $('tab-' + n).setAttribute('aria-selected', String(active));
    $('tab-' + n).tabIndex = active ? 0 : -1;
  }
}
$('tab-files').onclick = () => tab('files');
$('tab-links').onclick = () => tab('links');
for (const [id, other] of [['tab-files', 'tab-links'], ['tab-links', 'tab-files']]) {
  $(id).onkeydown = e => {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
      e.preventDefault();
      $(other).focus();
      $(other).click();
    }
  };
}
for (const id of ['add', 'add-more']) $(id).onclick = () => send('add');
$('clear').onclick = () => send('clear');
$('file-convert').onclick = () => send('convertFiles');
$('file-details').onclick = () => send('fileDetails');
$('reveal').onclick = () => send('reveal');

function invalidatePrepared() {
  if (linkState) linkState.rows = linkState.rows.map(row => row.busy ? row : {...row, busy: false, ready: false, readyFormat: '', message: '', error: false});
  send('urlChanged', {url: $('link-url').value.trim()});
}

function scheduleProbe() {
  clearTimeout(probeTimer);
  const url = $('link-url').value.trim();
  // Probe YouTube in both MP3 and MP4 modes so both formats hit the warm probe cache.
  if (!native || activeIndex !== 0 || !url) return;
  probeTimer = setTimeout(() => send('probe', {url}), 60);
}

function pickDefaultQuality(options) {
  // Default to 1080p when available (fast & QuickTime-native), else highest <= 1080, else first option.
  if (options.some(o => o.value === '1080')) return '1080';
  const below = options.find(o => Number(o.value) > 0 && Number(o.value) <= 1080);
  return below ? below.value : options[0].value;
}

function formatEta(seconds) {
  if (!seconds || seconds <= 0) return '';
  if (seconds < 15) return '~' + Math.max(2, Math.round(seconds)) + ' s';
  if (seconds < 55) return '~' + (Math.round(seconds / 5) * 5) + ' s';
  return '~' + Math.max(1, Math.round(seconds / 60)) + ' min';
}

function syncQualityOptions(url) {
  const probe = linkState && linkState.probe;
  const matches = probe && probe.url === url;
  const details = matches && Array.isArray(probe.qualityDetails) && probe.qualityDetails.length ? probe.qualityDetails : null;
  const detected = matches && Array.isArray(probe.qualities) && probe.qualities.length ? probe.qualities : null;
  const options = details
    ? details.map(d => {
        const eta = formatEta(d.seconds);
        const name = QUALITY_NAMES[d.height] || (d.height + 'p');
        return {value: String(d.height), label: eta ? (name + ' (' + eta + ')') : name};
      })
    : detected
      ? detected.map(h => ({
          value: String(h),
          label: QUALITY_NAMES[h] || (h + 'p')
        }))
      : DEFAULT_QUALITIES;
  const key = options.map(o => o.value + ':' + o.label).join('|');
  const select = $('link-quality');
  if (key !== lastOptionsKey) {
    select.replaceChildren();
    for (const opt of options) {
      const el = document.createElement('option');
      el.value = opt.value;
      el.textContent = opt.label;
      select.append(el);
    }
    lastOptionsKey = key;
    if (!userPickedQuality) {
      selectedQuality = pickDefaultQuality(options);
    } else if (!options.some(o => o.value === selectedQuality)) {
      selectedQuality = pickDefaultQuality(options);
    }
  }
  select.value = selectedQuality;
  const statusEl = $('quality-status');
  if (matches && probe.loading) {
    statusEl.textContent = 'Calculant…';
    statusEl.hidden = false;
  } else {
    statusEl.hidden = true;
  }
}

function renderLink() {
  const rows = linkState ? linkState.rows : [];
  const busyIndex = rows.findIndex(row => row.busy);
  const busy = busyIndex >= 0;
  if (busy) activeIndex = busyIndex;
  const row = rows[activeIndex];
  const platform = LinkPlatforms.platforms[activeIndex];
  const videoAllowed = !platform || platform.video !== false;
  const effectiveFormat = videoAllowed ? selectedFormat : 'mp3';
  const isVideo = effectiveFormat === 'mp4';
  const url = $('link-url').value.trim();

  $('link-url').disabled = busy;
  $('link-clear').hidden = !url || busy;
  $('platform-badge').hidden = !platform;
  if (platform) {
    $('platform-logo').src = platform.logo;
    $('platform-name').textContent = platform.name;
  }
  $('link-hint').hidden = Boolean(platform);
  $('link-hint').textContent = url ? 'Enganxa un enllaç HTTPS de les plataformes compatibles.' : 'YouTube, Instagram, X, TikTok i Spotify.';

  $('fmt-mp3').classList.toggle('selected', !isVideo);
  $('fmt-mp3').setAttribute('aria-checked', String(!isVideo));
  $('fmt-mp3').tabIndex = !isVideo ? 0 : -1;
  $('fmt-mp3').disabled = busy;
  $('fmt-mp4').classList.toggle('selected', isVideo);
  $('fmt-mp4').setAttribute('aria-checked', String(isVideo));
  $('fmt-mp4').tabIndex = isVideo ? 0 : -1;
  $('fmt-mp4').disabled = busy;
  document.querySelector('.link-intro h2').textContent = isVideo ? 'Què vols veure?' : 'Què vols escoltar?';
  $('quality-wrap').hidden = !isVideo;
  syncQualityOptions(url);
  $('link-quality').disabled = busy;

  $('link-convert').textContent = busy ? 'Atura' : (isVideo ? 'Prepara MP4' : 'Converteix a MP3');
  $('link-convert').classList.toggle('stop', busy);
  $('link-convert').disabled = !native || activeIndex < 0;
  const readyIsVideo = row && row.readyFormat === 'mp4';
  $('link-download').hidden = !(row && row.ready);
  $('link-download').textContent = readyIsVideo ? 'Descarrega MP4' : 'Descarrega MP3';
  $('link-download').disabled = busy || !native;
  $('link-details').hidden = !(row && row.error);
  const prog = busy && row && row.progress ? row.progress : null;
  $('link-progress').hidden = !prog;
  $('link-status').hidden = Boolean(prog);
  if (prog) {
    const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
    $('progress-stage').textContent = prog.stage || 'Processant…';
    $('progress-detail').textContent = prog.detail || '';
    $('progress-pct').textContent = prog.indeterminate ? '' : (pct + '%');
    if (prog.indeterminate) $('progress-bar').removeAttribute('aria-valuenow');
    else $('progress-bar').setAttribute('aria-valuenow', String(pct));
    $('progress-fill').classList.toggle('indeterminate', Boolean(prog.indeterminate));
    $('progress-fill').style.width = prog.indeterminate ? '' : (pct + '%');
  }
  $('link-status').textContent = row ? row.message : '';
  $('link-status').classList.toggle('error', Boolean(row && row.error));
  $('auth').hidden = activeIndex !== 2;
  $('auth').textContent = linkState && linkState.connected ? 'Desconnecta Instagram' : 'Inicia sessió a Instagram';
  $('auth').disabled = busy || !native;
}
$('link-url').oninput = () => {
  activeIndex = LinkPlatforms.detect($('link-url').value);
  userPickedQuality = false;
  selectedQuality = '1080';
  // Invalidate every prepared result immediately, before the native render arrives.
  invalidatePrepared();
  renderLink();
  scheduleProbe();
};
function clearLinkInput() {
  clearTimeout(probeTimer);
  $('link-url').value = '';
  activeIndex = -1;
  userPickedQuality = false;
  selectedQuality = '1080';
  invalidatePrepared();
  renderLink();
  $('link-url').focus();
}
$('link-clear').onclick = clearLinkInput;
$('fmt-mp3').onclick = () => {
  if (selectedFormat === 'mp3') return;
  selectedFormat = 'mp3';
  invalidatePrepared();
  renderLink();
};
$('fmt-mp4').onclick = () => {
  const platform = LinkPlatforms.platforms[activeIndex];
  if (platform && platform.video === false) {
    // Switching from an audio-only link (Spotify) to Vídeo clears the link so the user can paste a video right away.
    selectedFormat = 'mp4';
    clearLinkInput();
    return;
  }
  if (selectedFormat === 'mp4') return;
  selectedFormat = 'mp4';
  invalidatePrepared();
  renderLink();
  scheduleProbe();
};
for (const [id, other] of [['fmt-mp3', 'fmt-mp4'], ['fmt-mp4', 'fmt-mp3']]) {
  $(id).onkeydown = e => {
    if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key) && !$(other).disabled) {
      e.preventDefault();
      $(other).focus();
      $(other).click();
    }
  };
}
$('link-quality').onchange = () => {
  selectedQuality = $('link-quality').value;
  userPickedQuality = true;
  invalidatePrepared();
  renderLink();
};
$('link-convert').onclick = () => {
  clearTimeout(probeTimer);
  const platform = LinkPlatforms.platforms[activeIndex];
  const effectiveFormat = (!platform || platform.video !== false) ? selectedFormat : 'mp3';
  send('prepare', {row: activeIndex, url: $('link-url').value.trim(), format: effectiveFormat, quality: selectedQuality});
};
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
  const fprog = f.busy && f.progress ? f.progress : null;
  $('file-progress').hidden = !fprog;
  $('file-status').hidden = Boolean(fprog);
  if (fprog) {
    const pct = Math.max(0, Math.min(100, Number(fprog.percent) || 0));
    $('file-progress-stage').textContent = fprog.stage || 'Convertint…';
    $('file-progress-detail').textContent = fprog.detail || '';
    $('file-progress-pct').textContent = fprog.indeterminate ? '' : (pct + '%');
    if (fprog.indeterminate) $('file-progress-bar').removeAttribute('aria-valuenow');
    else $('file-progress-bar').setAttribute('aria-valuenow', String(pct));
    $('file-progress-fill').classList.toggle('indeterminate', Boolean(fprog.indeterminate));
    $('file-progress-fill').style.width = fprog.indeterminate ? '' : (pct + '%');
  }
  $('file-status').textContent = f.message;
  $('file-status').classList.toggle('error', Boolean(f.error));
  $('file-convert').textContent = f.busy ? 'Atura' : 'Converteix a MP3';
  $('file-convert').classList.toggle('stop', Boolean(f.busy));
  $('file-convert').disabled = !f.items.length;
  for (const id of ['clear', 'add', 'add-more']) $(id).disabled = f.busy;
  $('reveal').hidden = !f.output;
  $('file-details').hidden = !f.error;
  linkState = state;
  renderLink();
};
window.nativeDrop = () => tab('files');
window.dragHighlight = on => document.body.classList.toggle('dragging', on);
for (const event of ['dragover', 'drop']) document.addEventListener(event, e => e.preventDefault());
$('preview-note').hidden = native;
renderLink();
send('ready');
window.addEventListener('pywebviewready', () => {
  native = true;
  $('preview-note').hidden = true;
  renderLink();
  send('ready');
});
