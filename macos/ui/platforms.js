(function (root) {
  'use strict';
  const platforms = [
    {name: 'YouTube', logo: 'assets/youtube-logo.svg', video: true, hosts: ['youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be']},
    {name: 'X / Twitter', logo: 'assets/x-logo.svg', video: true, hosts: ['x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com']},
    {name: 'Instagram', logo: 'assets/instagram-logo.svg', video: true, hosts: ['instagram.com', 'm.instagram.com']},
    {name: 'Spotify', logo: 'assets/spotify-logo.svg', video: false, hosts: ['open.spotify.com']},
    {name: 'TikTok', logo: 'assets/tiktok-logo.svg', video: true, hosts: ['tiktok.com', 'm.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com']}
  ];
  function detect(value) {
    try {
      const url = new URL(value.trim());
      if (url.protocol !== 'https:' || url.username || url.password || (url.port && url.port !== '443')) return -1;
      const host = url.hostname.toLowerCase().replace(/^www\./, '');
      return platforms.findIndex(p => p.hosts.includes(host));
    } catch (_) { return -1; }
  }
  const api = {platforms, detect};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.LinkPlatforms = api;
})(typeof window !== 'undefined' ? window : globalThis);
