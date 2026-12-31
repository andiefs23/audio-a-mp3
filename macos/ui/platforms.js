(function (root) {
  'use strict';
  const platforms = [
    {name: 'YouTube', logo: 'assets/youtube-logo.svg', video: true, hosts: ['youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be']},
    {name: 'X', logo: 'assets/x-logo.svg', video: true, hosts: ['x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com', 'mobile.x.com', 'm.x.com']},
    {name: 'Instagram', logo: 'assets/instagram-logo.svg', video: true, hosts: ['instagram.com', 'm.instagram.com']},
    {name: 'Spotify', logo: 'assets/spotify-logo.svg', video: false, hosts: ['open.spotify.com']},
    {name: 'TikTok', logo: 'assets/tiktok-logo.svg', video: true, hosts: ['tiktok.com', 'm.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com']}
  ];
  function detect(value) {
    try {
      if (typeof value !== 'string' || value.length > 4096 || /[\\\x00-\x1f\x7f]/.test(value) || !/^https:\/\/[a-z0-9.-]+(?::443)?(?:[\/?#]|$)/i.test(value.trim())) return -1;
      if (/\s/.test(value.trim()) || /https?:\/\/.*https?:\/\//i.test(value)) return -1;
      const url = new URL(value.trim());
      if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return -1;
      const host = url.hostname.toLowerCase().replace(/^www\./, '');
      if (url.hostname !== host && host.split('.').length > 2) return -1;
      return platforms.findIndex(p => p.hosts.includes(host));
    } catch (_) { return -1; }
  }
  function pastedText(text) {
    // Only inspect text the user has just pasted. Never read the system clipboard.
    if (!text || text.length > 8192) return null;
    const value = text.trim();
    const schemes = value.match(/[a-z][a-z0-9+.-]*:\/\//ig) || [];
    if (schemes.length !== 1) {
      // A URL input silently joins consecutive lines. Keep multiple addresses separate and invalid.
      return schemes.length > 1 && /[\r\n]/.test(value) ? value.replace(/[\r\n]+/g, ' ') : null;
    }
    const match = value.match(/(?:^|[\s<(«“"])((?:https):\/\/[^\s<>"«»“”]+)/i);
    if (!match) return null;
    let url = match[1];
    if (match[0].startsWith('(') && url.endsWith(')')) url = url.slice(0, -1);
    if (url !== value && !/[?#]/.test(url)) url = url.replace(/[.,!…]+$/, '');
    return url !== text && detect(url) >= 0 ? url : null;
  }

  function paste(event) {
    const field = event.currentTarget;
    if (field.disabled || field.readOnly || field.selectionStart !== 0 || field.selectionEnd !== field.value.length) return;
    const link = pastedText(event.clipboardData?.getData('text/plain'));
    if (!link) return;
    event.preventDefault();
    field.setRangeText(link, 0, field.value.length, 'end');
    field.dispatchEvent(new Event('input', {bubbles:true}));
  }
  const api = {platforms, paste, pastedText, detect};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.LinkPlatforms = api;
})(typeof window !== 'undefined' ? window : globalThis);
